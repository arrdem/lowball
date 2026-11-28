"""Captured pages, reduced to commit-safe parser fixtures.

A live page is megabytes of scripts, tracking and the viewer's own session:
their ZIP code, delivery estimate, sign-in state. A fixture keeps only what
the site's parser reads (so `parse(reduce(page)) == parse(page)`) and is
refused if a session marker survives the cut.
"""

import json
import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from lowball import backmarket, newegg, tss
from lowball.listing import _money
from lowball.listing import item_id as ebay_item_id

# Text a reduced page must not contain: the viewer's location or session.
_SESSION = re.compile(
    r"deliver(?:y|s)? to|postal[- ]code|update zip|zip code|\b(?:to|from|near|of) \d{5}(?:-\d{4})?\b"
    r"|get it (?:by|between)|hi [A-Z][a-z]+!|sign out",
    re.I,
)
# The delivery estimate inside eBay's shipping row ("Get it between ... to 12345").
_DELIVERY = re.compile(r"get it|deliver|\b\d{5}\b", re.I)
_STRIP = ["script", "style", "svg", "img", "noscript", "iframe"]


class SessionDataError(ValueError):
    """A reduced page still carries something from the viewer's session."""


def item_id(url: str | None) -> str | None:
    """The lowball item id for a listing URL on any site lowball reads."""
    if backmarket.is_backmarket(url):
        return backmarket.item_id(url)
    if tss.is_tss(url):
        return tss.item_id(url)
    if newegg.is_newegg(url):
        return newegg.item_id(url)
    return ebay_item_id(url)


def name(iid: str) -> str:
    """The fixture's file stem: real-item-<id> (eBay), real-backmarket-<uuid8> (Back Market)."""
    if iid.startswith("bm-"):
        return f"real-backmarket-{iid.removeprefix('bm-')[:8]}"
    if iid.startswith(("tss-", "ne-")):
        return f"real-{iid}"
    return f"real-item-{iid}"


def _ld_product(soup) -> dict | None:
    for sc in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(sc.string or "")
        except ValueError:
            continue
        for obj in data if isinstance(data, list) else [data]:
            if isinstance(obj, dict) and obj.get("@type") == "Product":
                obj.pop("image", None)
                offers = obj.get("offers")
                for o in offers if isinstance(offers, list) else [offers]:
                    if isinstance(o, dict):
                        for k in ("shippingDetails", "hasMerchantReturnPolicy"):
                            o.pop(k, None)
                return obj
    return None


def _clean(els) -> str:
    els = [e for e in els if e is not None]
    ids = {id(e) for e in els}
    out = []
    for el in els:
        if any(id(p) in ids for p in el.parents):
            continue  # already inside a kept element
        for t in el.find_all(_STRIP):
            t.decompose()
        out.append(str(el))
    return "\n".join(dict.fromkeys(out))


def _msku_script(html: str) -> str:
    """eBay's variation model, trimmed to what `listing._variations` reads."""
    dec = json.JSONDecoder()
    for m in re.finditer(r'"MSKU"\s*:\s*(?=\{)', html):
        try:
            msku, _ = dec.raw_decode(html, m.end())
        except ValueError:
            continue
        if not isinstance(msku, dict) or not msku.get("variationsMap"):
            continue
        trim = {
            "selectMenus": [
                {k: menu.get(k) for k in ("id", "displayLabel", "menuItemValueIds")}
                for menu in msku.get("selectMenus", [])
            ],
            "menuItemMap": {
                k: {f: v.get(f) for f in ("valueId", "valueName", "matchingVariationIds")}
                for k, v in msku.get("menuItemMap", {}).items()
            },
            "variationsMap": {
                k: {
                    "binModel": {"price": {"value": ((v.get("binModel") or {}).get("price") or {}).get("value")}},
                    "quantity": {"outOfStock": (v.get("quantity") or {}).get("outOfStock")},
                }
                for k, v in msku["variationsMap"].items()
            },
            "selectedVariationId": msku.get("selectedVariationId"),
        }
        return f'<script>(function(){{var m={{"MSKU":{json.dumps(trim)}}};}})()</script>'
    return ""


def _reduce_ebay(soup, html: str) -> str:
    shipping = soup.select_one(".ux-labels-values--shipping")
    if shipping is not None:
        # Keep the price; drop the delivery estimate, which names the viewer's ZIP.
        for span in shipping.select(".ux-textspans"):
            text = span.get_text(" ")
            if span.parent is None or not _DELIVERY.search(text):
                continue
            # "Free 2-4 day delivery ... to 12345" keeps "Free"; a bare estimate goes.
            cost = _money(text)
            if cost is None:
                span.decompose()
            else:
                span.string = "Free" if cost == 0 else f"US ${cost:,.2f}"
    keep = [
        soup.select_one("div.x-item-title, h1.x-item-title__mainTitle"),
        soup.select_one("div.x-price-primary"),
        soup.select_one("div.x-item-condition, [data-testid='x-item-condition']"),
        soup.select_one("div.x-sellercard-atf, div.x-store-information"),
        soup.select_one("div.x-msku-evo"),
        soup.select_one("div.elevated-info"),
        soup.select_one("div.ux-layout-section--features"),
        *soup.select("dl.ux-layout-section-evo__item"),
        shipping,
    ]
    return _clean(keep) + "\n" + _msku_script(html)


def _reduce_backmarket(soup) -> str:
    keep = [soup.find("h1"), soup.select_one("[data-qa='productpage-product-price']")]
    keep += soup.select("[data-qa^='picker-option']")
    head = soup.find("span", string=lambda t: t and t.strip().startswith("Seller comments"))
    keep.append(head.parent if head else None)
    keep += [
        d for d in soup.find_all("div", class_="body-1") if len(d.get_text(strip=True)) > 120 and not d.find("div")
    ]
    dls = soup.find_all("dl")
    keep.append(max(dls, key=lambda d: len(d.find_all("dt"))) if dls else None)
    return _clean(keep)


def _reduce_tss(soup) -> str:
    keep = [soup.find("h1"), soup.find(attrs={"itemprop": "offers"})]
    keep.append(soup.select_one("form#add, form[action*='add_cart']"))
    keep += soup.find_all(attrs={"itemprop": ("brand", "mpn", "itemCondition")})
    return _clean(keep)


# The offer fields `newegg.parse_newegg` reads; the rest of the state holds
# per-viewer data (wish lists) and megabytes of page furniture.
_NEWEGG_KEEP = ("Item", "ParentItem", "FinalPrice", "ShippingCharge", "DetailSpecificationObject")


def _reduce_newegg(soup, html: str) -> str:
    detail = newegg._state(html).get("ItemDetail") or {}
    keep = {k: detail[k] for k in _NEWEGG_KEEP if k in detail}
    seller = detail.get("Seller") or {}
    keep["Seller"] = {
        k: seller[k] for k in ("SellerName", "SellerRatingOneDecimal", "SellerReviewCount") if k in seller
    }
    desc = detail.get("Description") or {}
    keep["Description"] = {k: desc[k] for k in ("Title", "BulletDescription", "LineDescription") if k in desc}
    title = soup.find("title")
    state = json.dumps({"ItemDetail": keep}).replace("</", "<\\/")
    return _clean([title, soup.find("h1")]) + f"\n<script>window.__initialState__ = {state};</script>"


def reduce_page(html: str, url: str, captured_at: str | None = None) -> str:
    """The page as a fixture: only what lowball's parser for its site reads."""
    soup = BeautifulSoup(html, "lxml")
    canonical = soup.find("link", rel="canonical")
    canonical = canonical.get("href") if canonical else url
    site = (
        "Back Market product"
        if backmarket.is_backmarket(url)
        else "TSS product"
        if tss.is_tss(url)
        else "Newegg offer"
        if newegg.is_newegg(url)
        else "eBay item"
    )
    ld = _ld_product(soup)
    if backmarket.is_backmarket(url):
        body = _reduce_backmarket(soup)
    elif tss.is_tss(url):
        body = _reduce_tss(soup)
    elif newegg.is_newegg(url):
        body = _reduce_newegg(soup, html)
    else:
        body = _reduce_ebay(soup, html)
    page = (
        f"<!doctype html>\n<!-- REAL {site} {item_id(url)} ({(captured_at or '')[:10]}), from {urlparse(url).path}, "
        "reduced by `lowball fixture` to the parts lowball reads -->\n"
        f'<html><head><link rel="canonical" href="{canonical}"/>'
        + (f'<script type="application/ld+json">{json.dumps(ld)}</script>' if ld else "")
        + f"</head><body>\n{body}\n</body></html>\n"
    )
    check(page)
    return page


def reduce_description(html: str | None) -> str | None:
    """An eBay seller description, without scripts, styles and images."""
    if not html:
        return None
    soup = BeautifulSoup(html, "lxml")
    for t in soup.find_all(_STRIP):
        t.decompose()
    check(str(soup))
    return str(soup)


def check(page: str) -> None:
    """Refuse a fixture that still carries the viewer's session."""
    text = BeautifulSoup(page, "lxml").get_text(" ")
    hit = _SESSION.search(text)
    if hit:
        raise SessionDataError(f"session data survived reduction: {text[max(0, hit.start() - 40) : hit.end() + 40]!r}")
