"""Parse Newegg product pages captured by the browser extension.

Newegg renders from `window.__initialState__`, whose `ItemDetail` is the one
offer the page is about: its item number, `FinalPrice`, shipping, seller and
the spec table as data (`DetailSpecificationObject`). Nothing else on the page
is trusted for price: product pages carry sponsored listings with their own
prices (an OptiPlex page showed a different machine's $889 above its own
$1,061.99). A marketplace seller's condition is the title's prefix ("Used -
Like New: ...").

A listing is the offer (`ne-<item number>`), not the product: one product
page can be sold new and used by different sellers, at different prices.
"""

import json
import re
from urllib.parse import parse_qs, urlparse

from bs4 import BeautifulSoup

from lowball.listing import Listing, _description, _text

_STATE = re.compile(r"window\.__initialState__\s*=\s*")
_CONDITION = re.compile(r"^\s*((?:used|refurbished|open box)[^:]{0,30}):", re.I)


def is_newegg(url: str | None) -> bool:
    return (urlparse(url or "").hostname or "").endswith("newegg.com")


def _state(html: str) -> dict:
    m = _STATE.search(html)
    if not m:
        return {}
    try:
        state, _ = json.JSONDecoder().raw_decode(html, m.end())
    except ValueError:
        return {}
    return state if isinstance(state, dict) else {}


def item_id(url: str | None, detail: dict | None = None) -> str | None:
    """ "ne-<item number>": the offer, from the page's state or the URL's `Item=`."""
    item = (detail or {}).get("Item") or (parse_qs(urlparse(url or "").query).get("Item") or [None])[0]
    if not item:
        m = re.search(r"/p/([0-9A-Z-]{9,})", url or "", re.I)
        item = m and m[1]
    return f"ne-{item}" if item else None


def _specifics(detail: dict) -> dict[str, str]:
    out = {}
    for group in (detail.get("DetailSpecificationObject") or {}).get("Groups") or []:
        for prop in group.get("Properties") or []:
            key, value = prop.get("Key"), prop.get("Value")
            if key and value and isinstance(value, str):
                out.setdefault(key.strip(), re.sub(r"<[^>]+>", " ", value).strip())
    return out


def parse_newegg(html: str, url: str | None = None) -> Listing:
    soup = BeautifulSoup(html, "lxml")
    if not url:
        link = soup.find("link", rel="canonical")
        url = link and link.get("href")
    detail = _state(html).get("ItemDetail") or {}
    desc = detail.get("Description") or {}
    seller = detail.get("Seller") or {}
    page_title = _text(soup.find("title")) or ""
    condition = _CONDITION.match(page_title)
    specifics = _specifics(detail)
    if seller.get("SellerRatingOneDecimal") is not None:
        # Newegg rates sellers in stars, which do not map onto eBay's % positive.
        specifics["Seller rating"] = (
            f"{seller['SellerRatingOneDecimal']}/5 ({seller.get('SellerReviewCount', 0)} reviews)"
        )
    bullets = " ".join(filter(None, (desc.get("BulletDescription"), desc.get("LineDescription"))))
    price = detail.get("FinalPrice")
    shipping = detail.get("ShippingCharge")
    return Listing(
        url=url,
        item_id=item_id(url, detail),
        title=desc.get("Title") or _text(soup.find("h1")),
        price_usd=float(price) if price else None,
        # $0.01 is how Newegg spells free shipping.
        shipping_usd=None if shipping is None else (0.0 if float(shipping) < 0.05 else float(shipping)),
        condition=condition[1].strip() if condition else "New",
        seller=seller.get("SellerName") or ("Newegg" if detail else None),
        seller_feedback=seller.get("SellerReviewCount"),
        specifics=specifics,
        description=_description(bullets) if bullets else "",
    )
