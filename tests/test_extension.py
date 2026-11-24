"""The extension's manifest agrees with its files and with the service."""

import json
import re
from pathlib import Path

import pytest

from lowball.extract import LlmConfig
from lowball.server import create_app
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
    desc = matches["*://*.ebaydesc.com/*"]
    assert desc["all_frames"] is True
    assert "fetch(" not in (EXT / "desc.js").read_text()


def test_extension_never_fetches_ebay(manifest):
    # The only network calls go to the lowball service.
    for f in EXT.glob("*.js"):
        for call in re.findall(r"fetch\((.{0,40})", f.read_text()):
            assert call.startswith("`${await service()}"), (f.name, call)


def test_host_permissions_reach_the_service(manifest):
    hosts = manifest["host_permissions"]
    assert "http://localhost/*" in hosts and "*://*.ebaydesc.com/*" in hosts
    default = re.search(r'DEFAULT_SERVICE = "([^"]+)"', (EXT / "background.js").read_text()).group(1)
    assert default == "http://localhost:8790"


def test_routes_exist_on_the_service(catalog, fleet):
    used = set(re.findall(r'post\("(/[^"]+)"', (EXT / "background.js").read_text()))
    assert used == {"/capture/item", "/capture/search"}
    app = create_app(Store(":memory:"), catalog, fleet, LlmConfig())
    assert used <= {r.path for r in app.routes}
