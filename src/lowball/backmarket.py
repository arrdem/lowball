"""Parse Back Market product pages captured by the browser extension.

A Back Market product is one model in one configuration, sold in condition
grades (Fair, Good, Excellent: `?l=12`, `?l=11`, `?l=10`) at different
prices. A listing is the product (`bm-<uuid>`), and its grades are its
variations, read off the grade picker (`data-qa="picker-option-<i>-<grade>"`),
so lowball prices each one and picks the best, as it does eBay's configuration
menus. The schema.org Offer is the grade on screen.

The CPU model is in the technical specifications (`dl`: "Processor: Core
i7-8700") and the seller's description, not the title ("Core i7 3 GHz").

Back Market refuses scripted fetches, so pages are only ever read as the
browser loads them.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from lowball.listing import Listing, Variation, _money, _text

_PRODUCT = re.compile(r"/p/([^/?#]+)/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})")
_PICKER = re.compile(r"^picker-option-\d+-(\d+)$")


def is_backmarket(url: str | None) -> bool:
    return (urlparse(url or "").hostname or "").endswith("backmarket.com")


def _grade(url: str | None) -> str | None:
    return (parse_qs(urlparse(url or "").query).get("l") or [None])[0]


def item_id(url: str | None) -> str | None:
    """ "bm-<uuid>": the product; its grades are variations."""
    m = _PRODUCT.search(url or "")
    return f"bm-{m[2]}" if m else None


def product_url(url: str | None, grade: str | None = None) -> str | None:
    """The product page, at a grade if given, without tracking parameters."""
    m = _PRODUCT.search(url or "")
    if not m:
        return url
    p = urlparse(url)
    path = p.path[: p.path.index(m[2]) + len(m[2])]
    return f"{p.scheme or 'https'}://{p.hostname}{path}" + (f"?l={grade}" if grade else "")


def _ld_product(soup) -> dict:
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            obj = stack.pop(0)
            if isinstance(obj, dict):
                if obj.get("@type") == "Product":
                    return obj
                stack.extend(obj.get("@graph") or [])
    return {}


def _grades(soup, url: str | None) -> list[Variation]:
    """The grade picker: one variation per grade, priced; sold-out grades have no price."""
    out = []
    for el in soup.find_all(attrs={"data-qa": _PICKER}):
        grade = _PICKER.match(el["data-qa"])[1]
        text = _text(el) or ""
        name = re.sub(r"\s*(\$.*|sold out.*)$", "", text, flags=re.I).strip() or f"grade {grade}"
        price = _money(text)
        out.append(
            Variation(
                id=grade,
                options={"Grade": name},
                price_usd=price,
                out_of_stock=price is None,
                url=product_url(url, grade),
            )
        )
    return out


def _specifics(soup) -> dict[str, str]:
    """Technical specifications: the page's `dt`/`dd` pairs."""
    out = {}
    for dt in soup.find_all("dt"):
        label, value = _text(dt), _text(dt.find_next_sibling("dd"))
        if label and value and len(label) <= 40 and len(value) <= 160:
            out.setdefault(label, value)
    return out


def _description(soup) -> str:
    """The seller's comments and the product description: where the CPU model is spelled out."""
    parts = []
    head = soup.find("span", string=lambda t: t and t.strip().startswith("Seller comments"))
    if head is not None:
        parts.append(_text(head.parent) or "")
    for div in soup.find_all("div", class_="body-1"):
        text = _text(div) or ""
        if len(text) > 120 and not div.find("div") and text not in parts:
            parts.append(text)
    return "\n\n".join(p for p in parts if p)


def parse_backmarket(html: str, url: str | None = None) -> Listing:
    soup = BeautifulSoup(html, "lxml")
    if not url:
        link = soup.find("link", rel="canonical")
        url = link and link.get("href")
    product = _ld_product(soup)
    offer = product.get("offers") if isinstance(product.get("offers"), dict) else {}
    on_screen = None
    if offer.get("price") and offer.get("priceCurrency", "USD") == "USD":
        on_screen = float(str(offer["price"]).replace(",", ""))
    grades = _grades(soup, url)
    selected = _grade(url)
    if selected not in {g.id for g in grades}:
        # No grade in the URL: the one whose price is the offer on screen, if only one is.
        match = [g.id for g in grades if g.price_usd is not None and g.price_usd == on_screen]
        selected = match[0] if len(match) == 1 else None
    if grades:
        price = next((g.price_usd for g in grades if g.id == selected), None)
    else:
        price = on_screen
    condition = None
    if offer.get("itemCondition"):
        condition = re.sub(r"(?<!^)(?=[A-Z])", " ", str(offer["itemCondition"]).rsplit("/", 1)[-1])
    specifics = _specifics(soup)
    brand = product.get("brand")
    brand = brand.get("name") if isinstance(brand, dict) else brand
    if isinstance(brand, str) and brand:
        specifics.setdefault("Brand", brand)
    return Listing(
        url=product_url(url),
        item_id=item_id(url),
        title=_text(soup.find("h1")) or product.get("name"),
        price_usd=price,
        shipping_usd=0.0,  # Back Market ships free within the US
        condition=condition,
        # Merchants are vetted and unnamed on the page; Back Market is the seller of record.
        seller=(offer.get("seller") or {}).get("name") if isinstance(offer.get("seller"), dict) else None,
        specifics=specifics,
        description=_description(soup),
        variations=grades,
        selected_variation=selected,
    )
