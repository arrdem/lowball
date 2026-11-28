"""Parse The Server Store (theserverstore.com) product pages.

TSS sells configure-to-order: a chassis at a base price, and a dropdown per
component (processor, memory, drives, NICs) whose options say what they add,
"2x AMD EPYC 7543 2.8GHz 32 Core Processors (+$1,400.00)". The defaults are
usually nothing at all ("No Processor Installed", "No Memory Installed").

A listing is the product (`tss-<slug>`); its processor options are its
variations, each priced as base + that option, like eBay's configuration
menus. Everything else stays at its default and is made whole by lowball's own
top-ups, which undercut TSS's add-on prices for RAM, scratch disk and NIC. The
page is read as served: the price shown is the base for the default
selections.
"""

import re
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from lowball.listing import Listing, Variation, _money, _text

_ADD = re.compile(r"\(\+\$([\d,]+(?:\.\d{1,2})?)\)")
_CPU_MENU = re.compile(r"processor|cpu", re.I)


def is_tss(url: str | None) -> bool:
    return (urlparse(url or "").hostname or "").endswith("theserverstore.com")


def item_id(url: str | None) -> str | None:
    """ "tss-<slug>": TSS product pages live at the site root."""
    path = urlparse(url or "").path.strip("/")
    return f"tss-{path}" if path and "/" not in path and "." not in path else None


def _label(select) -> str | None:
    """A dropdown's label, which sits a few levels up rather than in a <label for>."""
    p = select
    for _ in range(4):
        p = p.parent
        if p is None:
            return None
        lab = p.find(["label", "span", "div", "h3", "h4", "strong"], string=True)
        if lab is not None and (text := _text(lab)):
            return text.rstrip(":")
    return None


def _clean(option_text: str) -> str:
    return re.sub(r"\s+", " ", _ADD.sub("", option_text.replace("**SALE**", ""))).strip()


def parse_tss(html: str, url: str | None = None) -> Listing:
    soup = BeautifulSoup(html, "lxml")
    if not url:
        link = soup.find("link", rel="canonical")
        url = link and link.get("href")
    base = _money(_text(soup.select_one("[itemprop='offers'] .sale-price, .sale-price, [itemprop='price']")))
    specifics, variations, selected = {}, [], None
    for select in soup.find_all("select"):
        label = _label(select)
        options = select.find_all("option")
        if not label or not options:
            continue
        default = next((o for o in options if o.has_attr("selected")), options[0])
        specifics.setdefault(label, _clean(_text(default) or ""))
        if not _CPU_MENU.search(label):
            continue
        for o in options:
            text = _text(o) or ""
            if re.match(r"\s*no\b", text, re.I):
                continue  # "No Processor Installed": nothing to score
            add = _ADD.search(text)
            variations.append(
                Variation(
                    id=o.get("value") or text,
                    options={label: _clean(text)},
                    price_usd=None if base is None else round(base + (float(add[1].replace(",", "")) if add else 0), 2),
                )
            )
            if o is default:
                selected = variations[-1].id
    for el in soup.find_all(attrs={"itemprop": ("brand", "mpn")}):
        if text := (el.get("content") or _text(el)):
            specifics.setdefault(el["itemprop"].upper() if el["itemprop"] == "mpn" else "Brand", text)
    condition = soup.find(attrs={"itemprop": "itemCondition"})
    condition = condition and (condition.get("content") or condition.get("href"))
    return Listing(
        url=url,
        item_id=item_id(url),
        title=_text(soup.find("h1")),
        # With a processor option chosen the page's price includes it; with none, it is the base.
        price_usd=next((v.price_usd for v in variations if v.id == selected), None) if variations else base,
        shipping_usd=None,
        condition=re.sub(r"(?<!^)(?=[A-Z])", " ", condition.rsplit("/", 1)[-1]) if condition else None,
        seller="The Server Store",
        specifics=specifics,
        variations=sorted(variations, key=lambda v: (v.price_usd is None, v.price_usd)),
        selected_variation=selected,
    )
