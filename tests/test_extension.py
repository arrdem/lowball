"""The extension's manifest agrees with its files and with the service."""

import json
import re
from pathlib import Path

import pytest

from lowball.extract import LlmConfig
from lowball.server import EXTENSION_VERSION, create_app
from lowball.store import Store

EXT = Path(__file__).parent.parent / "extension"


@pytest.fixture
def manifest():
    return json.loads((EXT / "manifest.json").read_text())


def test_every_referenced_file_exists(manifest):
    files = [*manifest["background"]["scripts"], manifest["options_ui"]["page"]]
    for cs in manifest["content_scripts"]:
        files += cs.get("js", []) + cs.get("css", [])
    for f in files:
        assert (EXT / f).is_file(), f


def test_gecko_id(manifest):
    assert manifest["browser_specific_settings"]["gecko"]["id"] == "lowball@tirefireind.us"


def test_content_scripts_cover_items_searches_and_descriptions(manifest):
    matches = {m: cs for cs in manifest["content_scripts"] for m in cs["matches"]}
    assert matches["*://www.ebay.com/itm/*"]["js"] == ["common.js", "item.js"]
    assert matches["*://www.ebay.com/sch/*"]["js"] == ["common.js", "search.js"]
    # Description iframes are read from inside the frame the browser already
    # loaded, never re-fetched.
    assert matches["*://www.backmarket.com/*/p/*"]["js"] == ["common.js", "item.js"]
    desc = matches["*://*.ebaydesc.com/*"]
    assert desc["all_frames"] is True
    assert "fetch(" not in (EXT / "desc.js").read_text()


def test_item_urls_keep_only_what_picks_the_offer():
    # eBay's configuration and Back Market's grade; tracking parameters go.
    assert 'const KEEP = ["var", "l", "Item"];' in (EXT / "item.js").read_text()


def test_extension_never_fetches_ebay(manifest):
    # The only network calls go to the lowball service.
    for f in EXT.glob("*.js"):
        for call in re.findall(r"fetch\((.{0,40})", f.read_text()):
            assert call.startswith("`${await service()}"), (f.name, call)


def test_host_permissions_reach_the_service(manifest):
    # Granted once: new sites and a non-local service URL need no re-grant.
    assert manifest["host_permissions"] == ["<all_urls>"]


def test_content_scripts_run_only_on_pages_lowball_parses(manifest):
    # Blanket permission, narrow reach: item.js posts the whole page to the
    # service, so it must never run on an arbitrary site.
    matches = [m for cs in manifest["content_scripts"] for m in cs["matches"]]
    assert matches and not any(m in ("<all_urls>", "*://*/*") or m.startswith("*://*/") for m in matches)
    assert all(
        re.match(
            r"^\*://(www\.ebay\.com|www\.backmarket\.com|www\.theserverstore\.com|www\.newegg\.com|\*\.ebaydesc\.com)/",
            m,
        )
        for m in matches
    )
    # The one site-wide match only captures a page with TSS's add-to-cart form.
    assert "form#add, form[action*='add_cart']" in (EXT / "item.js").read_text()
    default = re.search(r'DEFAULT_SERVICE = "([^"]+)"', (EXT / "background.js").read_text()).group(1)
    assert default == "http://localhost:8790"


def test_routes_exist_on_the_service(catalog, fleet):
    used = set(re.findall(r'post\("(/[^"]+)"', (EXT / "background.js").read_text()))
    assert used == {"/capture/item", "/capture/search"}
    app = create_app(Store(":memory:"), catalog, fleet, LlmConfig())
    assert used <= {r.path for r in app.routes}


def test_the_service_expects_this_extension(manifest):
    # Bump both together: a mismatch tells the panel it is drawing new numbers with old words.
    assert manifest["version"] == EXTENSION_VERSION
