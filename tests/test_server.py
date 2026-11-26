import json
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from lowball.extract import SCHEMA, LlmConfig
from lowball.server import create_app
from lowball.store import Store

FIX = Path(__file__).parent / "fixtures"


def _llm_answer():
    ev = {k: None for k in SCHEMA["properties"]["evidence"]["required"]}
    ev.update(
        cpu="Intel Xeon E5-2680 v4",
        cpu_count="Number of Processors: 2",
        ram_gb="RAM Size: 128 GB",
        missing="No hard drives included. No rails.",
        nic_gbps="NOPE invented",
    )
    return {
        **{k: None for k in SCHEMA["required"]},
        "cpu": "Intel Xeon E5-2680 v4",
        "cpu_count": 2,
        "ram_gb": 128,
        "nic_gbps": 25,
        "drives": [],
        "missing": ["drives", "rails"],
        "evidence": ev,
    }


@pytest.fixture
def app(catalog, fleet):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(_llm_answer())}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_app(Store(":memory:"), catalog, fleet, LlmConfig(base_url="http://llm/v1"), client)
    app.state.calls = calls
    return app


def _item_body():
    return {
        "url": "https://www.ebay.com/itm/Dell-PowerEdge-R730/123456789012",
        "html": (FIX / "synthetic-item.html").read_text(),
        "description_html": (FIX / "synthetic-item.desc.html").read_text(),
    }


def test_capture_item_extracts_once_then_caches(app):
    with TestClient(app) as c:
        first = c.post("/capture/item", json=_item_body()).json()
        second = c.post("/capture/item", json=_item_body()).json()
    assert len(app.state.calls) == 1
    assert first["sheet"]["cpu_count"] == 2 and first["sheet"]["nic_gbps"] is None
    a = first["appraisal"]
    assert a["fne"]["p50"] > 1.5
    assert a["capex_usd"]["p50"] == pytest.approx(349.99 + 59.0 + 40.0)  # + scratch SSD
    assert any(f.startswith("dropped nic_gbps") for f in a["flags"])
    assert second["appraisal"] == first["appraisal"]


def test_capture_search_annotates_resolvable_cards(app):
    with TestClient(app) as c:
        items = c.post("/capture/search", json={"html": (FIX / "synthetic-search.html").read_text()}).json()["items"]
    # The test catalog knows the E5-2680 v4 and the EPYC 7551P, not the R620's E5-2670 v2 or the i5.
    assert set(items) == {"111111111111", "333333333333"}
    assert items["111111111111"]["cpu"] == ["Intel Xeon E5-2680 v4"]
    assert items["111111111111"]["usd_per_fne"] > 0
    assert items["111111111111"]["tco_per_fne"] > items["111111111111"]["usd_per_fne"]
    # Every card carries its bid ceiling against the fleet's default benchmark.
    r730 = items["111111111111"]
    assert r730["benchmark"] == "epyc" and r730["ceiling"] is not None
    assert (r730["slots"], r730["price"]) == (28, 349.99)
    assert not app.state.calls


def test_board_ranks_item_over_card_and_by_dollars(app):
    with TestClient(app) as c:
        c.post("/capture/search", json={"html": (FIX / "synthetic-search.html").read_text()})
        # The same listing, now opened in full: it supersedes its search card.
        c.post("/capture/item", json=_item_body() | {"url": "https://www.ebay.com/itm/111111111111"})
        board = c.get("/api/board").json()["listings"]
        page = c.get("/")
    entries = [e for e in board if e["item_id"] == "111111111111"]
    assert [e["kind"] for e in entries] == ["item"]
    tco = [e["appraisal"]["tco_per_fne"]["p50"] for e in board if e["appraisal"].get("tco_per_fne")]
    assert tco == sorted(tco)
    assert page.status_code == 200 and "Dell PowerEdge R730" in page.text
