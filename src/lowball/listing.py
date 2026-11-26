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

from lowball.buildsheet import BuildSheet, Drive, Offer

DESCRIPTION_LIMIT = 8000
_MONEY = re.compile(r"(?:US\s*)?\$\s*([\d,]+(?:\.\d{1,2})?)")
_ITEM_ID = re.compile(r"/itm/(?:[^/?#]+/)?(\d{9,})")
# Labels from the shipping/returns/payment blocks, which share markup with
# item specifics on some layouts.
_NOT_SPECIFICS = re.compile(r"^(shipping|delivery|returns?|payments?|located in|item location)", re.I)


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
        return cls(**d)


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


def _specifics(soup) -> dict[str, str]:
    out = {}
    sections = soup.select(".ux-layout-section-evo, [data-testid='ux-layout-section-evo']") or [soup]
    for section in sections:
        for row in section.select(".ux-labels-values"):
            label = _text(row.select_one(".ux-labels-values__labels"))
            value = _text(row.select_one(".ux-labels-values__values"))
            if label and value:
                label = label.rstrip(":")
                if not _NOT_SPECIFICS.match(label):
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
    text = _text(card) or ""
    pct = re.search(r"([\d.]+)%\s*positive", text, re.I)
    feedback = None
    m = re.search(r"\(([\d,.]+[KM]?)\)", text, re.I)
    if m:
        feedback = _count(m.group(1))
    return name, feedback, float(pct.group(1)) if pct else None


def _description(html: str | None) -> str:
    if not html:
        return ""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    lines = (" ".join(line.split()) for line in soup.get_text("\n").splitlines())
    return "\n".join(line for line in lines if line)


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

    condition = _text(
        soup.select_one(".x-item-condition-text .ux-textspans, [data-testid='x-item-condition'] .ux-textspans")
    )
    if not condition and offers.get("itemCondition"):
        condition = re.sub(r"(?<!^)(?=[A-Z])", " ", str(offers["itemCondition"]).rsplit("/", 1)[-1])

    seller, feedback, pct = _seller(soup)
    canonical = soup.find("link", rel="canonical")
    url = url or (canonical and canonical.get("href"))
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
        specifics=_specifics(soup),
        description=_description(description_html),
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
        cards.append(
            Card(
                item_id=iid,
                url=link["href"].split("?")[0],
                title=title.removeprefix("New Listing").strip(),
                price_usd=_money(_text(li.select_one(".s-item__price, .s-card__price"))),
                shipping_usd=_money(ship) if ship else None,
                seller_feedback=_count(fb.group(1)) if fb else None,
                seller_positive_pct=float(pct.group(1)) if pct else None,
            )
        )
    return cards


_SOCKETS = re.compile(r"\b(?:(2|4)\s*x|dual|quad)\b", re.I)
_DRIVE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(GB|TB)\s+(NVMe SSD|NVMe|M\.2 SSD|M\.2|SSD)\b", re.I)
_RAM = re.compile(r"\b(\d{1,4})\s*GB\b(?=[^,|/]{0,24}\b(?:ram|memory|ddr\d|ecc|reg|rdimm)\b)", re.I)


def sheet_from_title(title: str) -> BuildSheet:
    """A rough build sheet from a card title alone; no LLM.

    Only what a title states compactly: socket count ("2x", "dual"), total RAM
    ("128GB RAM", "256GB DDR4"), SSDs ("512GB SSD", "1TB NVMe"). The CPU is the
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
    return BuildSheet(cpu=title, cpu_count=sockets, ram_gb=float(ram.group(1)) if ram else None, drives=drives)
