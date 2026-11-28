"""Parse eBay pages captured by the browser extension.

The extension posts whole pages; parsing lives here so it is testable. eBay
reshuffles its markup often, so every field has a fallback chain, and the
schema.org JSON-LD block (the most stable source eBay ships) is tried first
for price and condition. Parsing only lifts what the page states as data:
the LLM reads the rest from `Listing.prompt_text()`.
"""

import json
import re
from dataclasses import asdict, dataclass, field

from bs4 import BeautifulSoup
from markdownify import markdownify

from lowball.buildsheet import BuildSheet, Drive, Offer

DESCRIPTION_LIMIT = 8000
_MONEY = re.compile(r"(?:US\s*)?\$\s*([\d,]+(?:\.\d{1,2})?)")
_ITEM_ID = re.compile(r"/itm/(?:[^/?#]+/)?(\d{9,})")
# Labels from the shipping/returns/payment blocks, which share markup with
# item specifics on some layouts.
# "Pickup" carries the viewer's own ZIP ("Free local pickup over 60 mi from 12345").
_NOT_SPECIFICS = re.compile(
    r"^(shipping|delivery|pickup|returns?|payments?|located in|item location|import charges)", re.I
)


@dataclass
class Variation:
    """One configuration of a multi-variation listing, as its menus name it."""

    id: str
    options: dict[str, str]  # menu label -> value: {"CPU": "i7-12th Gen", "RAM": "32GB DDR4"}
    price_usd: float | None = None
    out_of_stock: bool = False
    url: str | None = None  # the page with this variation selected, where the site has one

    @property
    def label(self) -> str:
        return " · ".join(self.options.values())


@dataclass
class Listing:
    url: str | None = None
    item_id: str | None = None
    title: str | None = None
    price_usd: float | None = None
    shipping_usd: float | None = None
    condition: str | None = None
    seller: str | None = None
    seller_feedback: int | None = None
    seller_positive_pct: float | None = None
    specifics: dict[str, str] = field(default_factory=dict)
    description: str = ""
    # A multi-variation listing's configurations. Its `price_usd` is the
    # selected one's, or None when nothing is selected: the page's own price
    # (JSON-LD and the price box) is then the cheapest configuration's.
    variations: list[Variation] = field(default_factory=list)
    selected_variation: str | None = None
    # A lot ("Lot of 24 ... Servers") is priced per unit: `price_usd` and
    # `shipping_usd` are one machine's share, `lot_price_usd` the whole lot.
    lot_size: int = 1
    lot_price_usd: float | None = None

    def offer(self) -> Offer:
        return Offer(
            price_usd=self.price_usd,
            shipping_usd=self.shipping_usd,
            seller=self.seller,
            seller_feedback=self.seller_feedback,
            seller_positive_pct=self.seller_positive_pct,
            url=self.url,
            title=self.title,
        )

    def prompt_text(self) -> str:
        """The listing as the extraction model sees it, and as evidence is checked against."""
        parts = [f"TITLE: {self.title or ''}"]
        if self.condition:
            parts.append(f"CONDITION: {self.condition}")
        if self.specifics:
            parts.append("ITEM SPECIFICS:")
            parts.extend(f"{k}: {v}" for k, v in self.specifics.items())
        if self.description:
            parts.append("DESCRIPTION:")
            parts.append(self.description[:DESCRIPTION_LIMIT])
        return "\n".join(parts)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Listing":
        return cls(**{**d, "variations": [Variation(**v) for v in d.get("variations", [])]})


@dataclass
class Card:
    """One search-results card: enough for a quick, title-only appraisal."""

    item_id: str
    url: str
    title: str
    price_usd: float | None = None
    shipping_usd: float | None = None
    seller_feedback: int | None = None
    seller_positive_pct: float | None = None
    # A multi-variation listing shows a range ("$324.99 to $639.99"). Its
    # low end is the cheapest configuration, not the one the title names, so
    # the card gets no price.
    price_range: tuple[float, float] | None = None
    lot_size: int = 1  # price_usd and shipping_usd are per unit, as on Listing


_LOT = re.compile(
    r"\b(?:lot|set|bundle|pack|qty|quantity)\s*(?:of\s*)?:?\s*\(?(\d{1,3})\b"
    r"|\b(\d{1,3})\s*(?:x\s+)?(?:pcs|pieces|units|servers|desktops|computers|pc's|machines|workstations)\b",
    re.I,
)


def lot_size(title: str | None, specifics: dict[str, str] | None = None) -> int:
    """How many machines one purchase buys: "Lot of 24 ... Servers", "5 units", a lot-size specific."""
    for label, value in (specifics or {}).items():
        if re.search(r"items? in lot|lot size|quantity in lot", label, re.I) and (m := re.search(r"\d+", value)):
            return max(1, int(m[0]))
    m = _LOT.search(title or "")
    n = int(m[1] or m[2]) if m else 1
    return n if 2 <= n <= 500 else 1


def _per_unit(price: float | None, n: int) -> float | None:
    return None if price is None else round(price / n, 2)


def _text(el) -> str | None:
    if el is None:
        return None
    t = " ".join(el.get_text(" ", strip=True).split())
    return t or None


def _money(text: str | None) -> float | None:
    if not text:
        return None
    if re.search(r"\bfree\b", text, re.I):
        return 0.0
    m = _MONEY.search(text)
    return float(m.group(1).replace(",", "")) if m else None


def _count(text: str) -> int | None:
    """eBay abbreviates: "(1,234)", "12K", "1.2M"."""
    m = re.search(r"([\d.,]+)\s*([KM])?\b", text, re.I)
    if not m:
        return None
    n = float(m.group(1).replace(",", ""))
    return int(n * {"k": 1e3, "m": 1e6}.get((m.group(2) or "").lower(), 1))


def item_id(url: str | None) -> str | None:
    m = _ITEM_ID.search(url or "")
    return m.group(1) if m else None


def _json_ld_product(soup) -> dict:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        for obj in data if isinstance(data, list) else [data]:
            if isinstance(obj, dict) and obj.get("@type") == "Product":
                return obj
    return {}


def _variations(html: str, url: str | None) -> tuple[list[Variation], str | None]:
    """Configurations from eBay's MSKU model, and the selected one's id.

    A multi-variation page embeds every configuration in a script: menus
    (`selectMenus`, label + value ids), values (`menuItemMap`, each naming the
    variations it appears in) and per-variation prices (`variationsMap`).
    """
    dec = json.JSONDecoder()
    msku = None
    for m in re.finditer(r'"MSKU"\s*:\s*(?=\{)', html):
        try:
            obj, _ = dec.raw_decode(html, m.end())
        except ValueError:
            continue
        if isinstance(obj, dict) and obj.get("variationsMap"):
            msku = obj
            break
    if msku is None:
        return [], None
    labels = {
        v: menu.get("displayLabel", "?") for menu in msku.get("selectMenus", []) for v in menu["menuItemValueIds"]
    }
    order = {label: i for i, label in enumerate(dict.fromkeys(labels.values()))}
    values = list(msku.get("menuItemMap", {}).values())
    out = []
    for vid, v in msku["variationsMap"].items():
        opts = sorted(
            (
                (labels.get(item["valueId"], "?"), item["valueName"])
                for item in values
                if int(vid) in item.get("matchingVariationIds", [])
            ),
            key=lambda kv: order.get(kv[0], 99),
        )
        price = ((v.get("binModel") or {}).get("price") or {}).get("value") or {}
        out.append(
            Variation(
                id=str(vid),
                options=dict(opts),
                price_usd=float(price["value"])
                if price.get("value") is not None and price.get("currency", "USD") == "USD"
                else None,
                out_of_stock=bool((v.get("quantity") or {}).get("outOfStock")),
            )
        )
    selected = str(msku.get("selectedVariationId"))
    if selected not in {v.id for v in out}:
        m = re.search(r"[?&]var=(\d+)", url or "")
        selected = m.group(1) if m and m.group(1) in {v.id for v in out} else None
    return sorted(out, key=lambda v: (v.price_usd is None, v.price_usd)), selected


def _specifics(soup) -> dict[str, str]:
    """Item specifics, label -> value.

    Every specifics row on a live page pairs a `ux-labels-values__labels` cell
    with the `ux-labels-values__values` cell beside it, but the row wrapper
    varies (a `.ux-labels-values` div, or a `dl.ux-layout-section-evo__item`
    of `__col`s), so each label is paired with the nearest value in its own
    parent. The `elevated-info` summary by the price fills any gaps. Shipping,
    delivery and returns rows share the markup and are dropped by label.
    """
    out = {}
    for label_el in soup.select(".ux-labels-values__labels"):
        value_el = label_el.parent.select_one(".ux-labels-values__values") if label_el.parent else None
        label, value = _text(label_el), _text(value_el)
        if label and value:
            label = label.rstrip(":")
            # An expandable value ("... Read more") holds its full text in a hidden twin.
            full = value_el.select_one(".ux-expandable-textual-display-block-inline.hide [data-testid='text']")
            if full is not None:
                value = _text(full) or value
            if label == "Condition" and value_el is not None:
                # The value cell carries eBay's whole condition-definition tooltip.
                value = _text(value_el.select_one(".ux-textspans")) or value
            if not _NOT_SPECIFICS.match(label):
                out.setdefault(label, value)
    for item in soup.select(".elevated-info__item"):
        label = _text(item.select_one(".elevated-info__item__label"))
        value = _text(item.select_one(".elevated-info__item__value"))
        if label and value:
            out.setdefault(label, value)
    return out


def _seller(soup) -> tuple[str | None, int | None, float | None]:
    card = soup.select_one(
        ".x-sellercard-atf, [data-testid='x-sellercard-atf'], .x-store-information, [data-testid='x-store-information']"
    )
    if card is None:
        return None, None, None
    name = _text(
        card.select_one(
            ".x-sellercard-atf__info__about-seller a, .x-sellercard-atf__info__about-seller, "
            ".x-store-information__store-name"
        )
    )
    if name:
        name = re.sub(r"\s*\([\d,.]+[KM]?\)\s*$", "", name, flags=re.I) or None  # "WeOfferValue (1330)"
    text = _text(card) or ""
    pct = re.search(r"([\d.]+)%\s*positive", text, re.I)
    feedback = None
    m = re.search(r"\(([\d,.]+[KM]?)\)", text, re.I)
    if m:
        feedback = _count(m.group(1))
    return name, feedback, float(pct.group(1)) if pct else None


# Page chrome that never describes the machine.
_NOISE_TAGS = (
    "script",
    "style",
    "noscript",
    "template",
    "nav",
    "footer",
    "header",
    "aside",
    "form",
    "button",
    "svg",
    "iframe",
)
_NOISE_ROLES = ["navigation", "banner", "search", "contentinfo", "complementary"]


def _description(html: str | None) -> str:
    """A seller description as compact Markdown.

    Seller templates wrap a few lines of spec in navigation, banners, scripts
    and image galleries; every token of that is prefill the extraction model
    pays for. Chrome is dropped, links and images collapse to their text, and
    tables stay tables, since a spec table read as one cell per line loses which
    value belongs to which row.
    """
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(_NOISE_TAGS):
        tag.decompose()
    for tag in soup.find_all(attrs={"role": _NOISE_ROLES}):
        tag.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    md = markdownify(str(main), heading_style="ATX", bullets="-", strip=["a", "img"])
    lines = (" ".join(line.split()) for line in md.splitlines())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def parse_item(html: str, url: str | None = None, description_html: str | None = None) -> Listing:
    soup = BeautifulSoup(html, "lxml")
    product = _json_ld_product(soup)
    offers = product.get("offers") or {}
    if isinstance(offers, list):
        offers = offers[0] if offers else {}

    title = _text(soup.select_one("h1.x-item-title__mainTitle, h1[data-testid='x-item-title'], h1"))
    if not title:
        og = soup.find("meta", property="og:title")
        title = (og and og.get("content")) or product.get("name")

    price = None
    if offers.get("price") and offers.get("priceCurrency", "USD") == "USD":
        price = float(str(offers["price"]).replace(",", ""))
    if price is None:
        price = _money(_text(soup.select_one(".x-price-primary, [data-testid='x-price-primary']")))

    shipping = None
    for row in soup.select(".ux-labels-values--shipping, [data-testid='ux-labels-values--shipping']"):
        shipping = _money(_text(row.select_one(".ux-labels-values__values")) or _text(row))
        if shipping is not None:
            break

    # The value, not its "Condition:" label, which shares the block and comes first.
    condition = _text(soup.select_one(".x-item-condition-text .ux-textspans"))
    if not condition and offers.get("itemCondition"):
        condition = re.sub(r"(?<!^)(?=[A-Z])", " ", str(offers["itemCondition"]).rsplit("/", 1)[-1])

    seller, feedback, pct = _seller(soup)
    canonical = soup.find("link", rel="canonical")
    url = url or (canonical and canonical.get("href"))
    variations, selected = _variations(html, url)
    if variations:
        price = next((v.price_usd for v in variations if v.id == selected), None)
    specifics = _specifics(soup)
    lot = lot_size(title, specifics)
    lot_price = price if lot > 1 else None
    price, shipping = _per_unit(price, lot), _per_unit(shipping, lot)
    for v in variations:
        v.price_usd = _per_unit(v.price_usd, lot)
    return Listing(
        url=url,
        item_id=item_id(url),
        title=title,
        price_usd=price,
        shipping_usd=shipping,
        condition=condition,
        seller=seller,
        seller_feedback=feedback,
        seller_positive_pct=pct,
        specifics=specifics,
        description=_description(description_html),
        variations=variations,
        selected_variation=selected,
        lot_size=lot,
        lot_price_usd=lot_price,
    )


def parse_search(html: str) -> list[Card]:
    soup = BeautifulSoup(html, "lxml")
    cards, seen = [], set()
    for li in soup.select("li.s-item, li.s-card"):
        link = li.select_one("a.s-item__link, a.su-link, a[href*='/itm/']")
        iid = item_id(link and link.get("href"))
        title = _text(li.select_one(".s-item__title, .s-card__title"))
        if not iid or not title or iid in seen or title.lower().startswith("shop on ebay"):
            continue
        seen.add(iid)
        seller_text = (
            _text(li.select_one(".s-item__seller-info-text, .s-card__seller-info, .s-item__seller-info")) or ""
        )
        pct = re.search(r"([\d.]+)%", seller_text)
        fb = re.search(r"\(([\d,.]+[KM]?)\)", seller_text, re.I)
        ship = _text(li.select_one(".s-item__shipping, .s-item__logisticsCost, .s-card__shipping"))
        price_text = _text(li.select_one(".s-item__price, .s-card__price")) or ""
        ends = [float(m.group(1).replace(",", "")) for m in _MONEY.finditer(price_text)]
        price_range = (min(ends), max(ends)) if len(ends) > 1 and re.search(r"\bto\b", price_text) else None
        clean = title.removeprefix("New Listing").strip()
        lot = lot_size(clean)
        cards.append(
            Card(
                item_id=iid,
                url=link["href"].split("?")[0],
                title=clean,
                price_usd=None if price_range else _per_unit(_money(price_text), lot),
                price_range=price_range,
                shipping_usd=_per_unit(_money(ship), lot) if ship else None,
                lot_size=lot,
                seller_feedback=_count(fb.group(1)) if fb else None,
                seller_positive_pct=float(pct.group(1)) if pct else None,
            )
        )
    return cards


_SOCKETS = re.compile(r"\b(?:(2|4)\s*x|dual|quad)\b", re.I)
_DRIVE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(GB|TB)\s+(NVMe SSD|NVMe|M\.2 SSD|M\.2|SSD)\b", re.I)
# The RAM type sets its price, and DDR5 costs three times DDR4: a card that
# says "8GB DDR5" must be priced as DDR5.
_RAM_TYPE = re.compile(r"\b(DDR[345])\b", re.I)
_RDIMM = re.compile(r"\b(RDIMM|LRDIMM|ECC REG|REG ECC|registered)\b", re.I)
_RAM = re.compile(r"\b(\d{1,4})\s*GB\b(?=[^,|/]{0,24}\b(?:ram|memory|ddr\d|ecc|reg|rdimm)\b)", re.I)


def sheet_from_title(title: str) -> BuildSheet:
    """A rough build sheet from a card title alone; no LLM.

    Only what a title states compactly: socket count ("2x", "dual"), total RAM
    ("128GB RAM", "256GB DDR4") and its type, SSDs ("512GB SSD", "1TB NVMe"). The CPU is the
    whole title and left to the catalog's model-number resolution.
    """
    sockets = None
    m = _SOCKETS.search(title)
    if m:
        sockets = {"dual": 2, "quad": 4}.get(m.group(0).lower(), int(m.group(1) or 1))
    ram = _RAM.search(title)
    drives = [
        Drive(
            "nvme" if re.search(r"nvme|m\.2", m.group(3), re.I) else "ssd",
            float(m.group(1)) * (1000 if m.group(2).lower() == "tb" else 1),
        )
        for m in _DRIVE.finditer(title)
    ]
    kind = _RAM_TYPE.search(title)
    return BuildSheet(
        cpu=title,
        cpu_count=sockets,
        ram_gb=float(ram.group(1)) if ram else None,
        ram_type=kind.group(1).lower() if kind else None,
        ram_registered=True if _RDIMM.search(title) else None,
        drives=drives,
    )
