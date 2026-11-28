"""Which parser reads a captured page: by the host of the URL it came from."""

from lowball import backmarket, newegg, tss
from lowball.listing import Listing, parse_item


def parse_page(html: str, url: str | None = None, description_html: str | None = None) -> Listing:
    """A product page from any site lowball reads."""
    if backmarket.is_backmarket(url):
        return backmarket.parse_backmarket(html, url)
    if tss.is_tss(url):
        return tss.parse_tss(html, url)
    if newegg.is_newegg(url):
        return newegg.parse_newegg(html, url)
    return parse_item(html, url, description_html)
