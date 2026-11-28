import json
import re
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from lowball.buildsheet import Fleet
from lowball.catalog import Catalog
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
    assert any(f.startswith("ignored nic_gbps") for f in a["flags"])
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


def test_rated_buys_land_on_picks(app):
    # A dearer benchmark lifts both cards' ceilings over their prices.
    app.state.ctx.benchmarks["epyc"]["tco_per_fne"] *= 2
    with TestClient(app) as c:
        items = c.post("/capture/search", json={"html": (FIX / "synthetic-search.html").read_text()}).json()["items"]
        assert {k: v["verdict"]["verdict"] for k, v in items.items()} == {"111111111111": "buy", "333333333333": "buy"}
        picks = c.get("/api/picks").json()["picks"]
        assert [p["item_id"] for p in picks] == ["333333333333", "111111111111"]  # widest margin first
        assert all(p["source"] == "card" for p in picks)
        # Opening the R730 re-rates it from the full page.
        item = c.post("/capture/item", json=_item_body() | {"url": "https://www.ebay.com/itm/111111111111"}).json()
        r730 = {p["item_id"]: p for p in c.get("/api/picks?passed").json()["picks"]}["111111111111"]
        page = c.get("/picks")
    assert item["verdict"]["verdict"] == r730["verdict"]
    assert (r730["source"], r730["rated_verdict"]) == ("item", "buy")
    assert page.status_code == 200 and "https://www.ebay.com/itm/111111111111" in page.text


def _msku_answer():
    ev = {k: None for k in SCHEMA["properties"]["evidence"]["required"]}
    ev.update(cpu="UP i7-12700 CPU", ram_gb="32GB DDR4", ram_type="32GB DDR4", form_factor="SFF")
    return {
        **{k: None for k in SCHEMA["required"]},
        "cpu": "i7-12700",
        "ram_gb": 32,
        "ram_type": "ddr4",
        "drives": [],
        "missing": [],
        "form_factor": "sff",
        "evidence": ev,
    }


def _real_app(answer: dict, min_slot_speed: float | None = 1.0):
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fleet = Fleet.load()
    fleet.slotting = {**fleet.slotting, "min_slot_speed": min_slot_speed}
    return create_app(Store(":memory:"), Catalog.load(), fleet, LlmConfig(base_url="http://llm/v1"), client)


@pytest.fixture
def real_app():
    # Variation pricing, not the slot-speed gate (see test_slow_configurations_are_never_picked).
    return _real_app(_msku_answer(), min_slot_speed=None)


def test_slow_configurations_are_never_picked():
    html = (FIX / "real-item-227601937744.html").read_text()
    with TestClient(_real_app(_msku_answer())) as c:
        r = c.post("/capture/item", json={"url": "https://www.ebay.com/itm/227601937744", "html": html}).json()
        picks = c.get("/api/picks?passed").json()["picks"]
    # The i7s score as a 12700T (hedged title): 10 slots, each under x1.00 a fleet slot, so slow at any
    # price. An i3-12100T's 4 slots each get a whole fast core (x1.10); those configurations fail on price.
    verdicts = {v["label"].split(" (")[0]: set() for v in r["variations"]}
    for v in r["variations"]:
        verdicts[v["label"].split(" (")[0]].add(v["verdict"]["verdict"])
    assert verdicts["i7-12th Gen"] == {"slow"} and verdicts["i3-12th Gen"] == {"pass"}
    assert picks == []


def test_a_family_cpu_takes_the_model_the_description_names():
    # The real page says only "i7-10th" (title and specifics), and the model
    # transcribes that; the seller's description names the part.
    ev = {k: None for k in SCHEMA["properties"]["evidence"]["required"]}
    ev.update(cpu="Processor: i7-10th", ram_gb="RAM Size: 32 GB")
    answer = {**{k: None for k in SCHEMA["required"]}, "cpu": "i7-10th", "ram_gb": 32, "drives": [], "missing": []}
    body = {
        "url": "https://www.ebay.com/itm/940122790136",
        "html": (FIX / "real-item-940122790136.html").read_text(),
        "description_html": "<div><p>Processor: Intel i7-10700 10th gen</p><p>Memory: 32GB DDR4</p></div>",
    }
    with TestClient(_real_app(answer | {"evidence": ev})) as c:
        r = c.post("/capture/item", json=body).json()
        bare = c.post("/capture/item", json=body | {"description_html": None}).json()
    assert r["sheet"]["cpu"] == "Intel Core i7-10700"
    assert r["appraisal"]["resolution"]["how"] == "exact"
    assert "the listing also names the Intel Core i7-10700" in r["appraisal"]["flags"][0]
    # Without the description it is still placed: the slowest 10th-gen i7.
    res = bare["appraisal"]["resolution"]
    assert res["how"] == "family" and res["family"] == ["Intel Core i7-10700T", "Intel Core i7-10700"]
    assert [c["name"] for c in res["candidates"]] == ["Intel Core i7-10700T"]


def test_every_configuration_is_appraised(real_app):
    html = (FIX / "real-item-227601937744.html").read_text()
    with TestClient(real_app) as c:
        r = c.post("/capture/item", json={"url": "https://www.ebay.com/itm/227601937744", "html": html}).json()
        picks = c.get("/api/picks").json()["picks"]
        # Selecting a configuration heads the panel with it; the pick stays the best.
        sel = c.post(
            "/capture/item", json={"url": "https://www.ebay.com/itm/227601937744?var=526783551162", "html": html}
        ).json()
        again = c.get("/api/picks").json()["picks"]
    variations = r["variations"]
    assert len(variations) == 36
    margins = [v["verdict"]["margin_usd"] for v in variations]
    assert margins == sorted(margins, reverse=True)
    best = variations[0]
    # The cheapest i7: its 8 GB is topped up for far less than the i7 costs over the i5.
    # The title hedges ("UP i7-12700"), so the i7 menu is scored as the slowest 12th-gen i7, a
    # 12700T. Its cheaper configurations sit within Monte Carlo noise of each other.
    assert best["label"].startswith("i7-12th Gen (i7-12700T) · ") and best["verdict"]["verdict"] == "buy"
    assert best["price"] < 600
    assert any(v["label"].startswith("i5-12th Gen (i5-12400T)") for v in variations)
    assert (r["headline_variation"], r["listing"]["price_usd"]) == (best["id"], best["price"])
    assert r["sheet"]["ram_gb"] == float(best["options"]["RAM"].split("GB")[0]) and r["verdict"] == best["verdict"]
    # Every i3 configuration is over: an i3 is not what the title sold.
    assert all(v["verdict"]["verdict"] == "pass" for v in variations if v["label"].startswith("i3"))
    [p] = picks
    assert (p["variation_id"], p["price"]) == (best["id"], best["price"])
    assert p["url"] == f"https://www.ebay.com/itm/227601937744?var={best['id']}"
    assert re.fullmatch(r"\d+ of 36 under", p["configs"])
    assert (sel["headline_variation"], sel["listing"]["price_usd"]) == ("526783551162", 639.99)
    # The pick follows the latest capture's best (near-ties can swap between captures).
    assert [q["variation_id"] for q in again] == [sel["variations"][0]["id"]]


def test_price_range_cards_get_no_verdict(app):
    page = """<ul><li class="s-item"><a class="s-item__link" href="https://www.ebay.com/itm/555555555555">
      <div class="s-item__title">Dell R730 2x Xeon E5-2680 v4 128GB RAM</div></a>
      <span class="s-item__price">$199.99 to $899.99</span></li></ul>"""
    with TestClient(app) as c:
        items = c.post("/capture/search", json={"html": page}).json()["items"]
        picks = c.get("/api/picks?passed").json()["picks"]
    card = items["555555555555"]
    assert card["price"] is None and card["verdict"] is None and card["ceiling"] is not None
    assert card["flags"][0].startswith("multi-variation listing, $199.99 to $899.99")
    assert picks == []


def test_search_marks_listings_already_opened(app):
    search = {"html": (FIX / "synthetic-search.html").read_text()}
    with TestClient(app) as c:
        before = c.post("/capture/search", json=search).json()["items"]
        # Open the R730, and the R620 whose title alone the catalog cannot score.
        r730 = c.post("/capture/item", json=_item_body() | {"url": "https://www.ebay.com/itm/111111111111"}).json()
        r620_item = c.post("/capture/item", json=_item_body() | {"url": "https://www.ebay.com/itm/222222222222"}).json()
        c.post("/capture/item", json=_item_body() | {"url": "https://www.ebay.com/itm/111111111111"})
        after = c.post("/capture/search", json=search).json()["items"]
    assert all(b["seen"] is None for b in before.values())
    seen = after["111111111111"]["seen"]
    # Judged by the item page's ceiling, at the card's price, even when it is a pass.
    item_ceiling = r730["appraisal"]["ceilings"]["epyc"]["usd"]
    assert (seen["times"], seen["ceiling"], seen["price"]) == (2, item_ceiling, 349.99)
    assert seen["verdict"] == ("buy" if 349.99 <= item_ceiling else "pass")
    assert seen["margin_usd"] == pytest.approx(item_ceiling - 349.99)
    assert seen["picked"] == (seen["verdict"] == "buy")
    # And shows the item page's numbers, not the title's guess.
    assert after["111111111111"]["fne"] == r730["appraisal"]["fne"]
    # Unscorable from its title, but opened: it still gets a badge.
    r620 = after["222222222222"]
    assert r620["seen"]["times"] == 1 and r620["fne"] == r620_item["appraisal"]["fne"]
    assert after["333333333333"]["seen"] is None


def test_a_back_market_page_prices_each_grade():
    # The model reads only "Core i7" off the title; the specs name the i7-8700.
    ev = {k: None for k in SCHEMA["properties"]["evidence"]["required"]}
    ev.update(cpu="Core i7", ram_gb="Memory (GB): 32 GB", drives="SSD Storage Capacity (GB): 2048")
    answer = {**{k: None for k in SCHEMA["required"]}, "cpu": "Core i7", "ram_gb": 32, "missing": []}
    answer["drives"] = [{"kind": "ssd", "size_gb": 2048, "count": 1}]
    url = "https://www.backmarket.com/en-us/p/dell-optiplex-3060-sff-core-i7-3-ghz-ssd-2-tb-ram-32gb/b097a693-7e4c-4d2c-aebd-b41ca416ef31"
    with TestClient(_real_app(answer | {"evidence": ev})) as c:
        r = c.post(
            "/capture/item", json={"url": f"{url}?l=10", "html": (FIX / "real-backmarket-b097a693.html").read_text()}
        )
        r = r.json()
        picks = c.get("/api/picks?passed").json()["picks"]
    assert r["listing"]["item_id"] == "bm-b097a693-7e4c-4d2c-aebd-b41ca416ef31"
    assert r["sheet"]["cpu"] == "Intel Core i7-8700"
    assert "cpu 'Core i7' names no model; the listing also names the Intel Core i7-8700" in r["appraisal"]["flags"]
    assert not any(f.startswith("no SSD listed") for f in r["appraisal"]["flags"])
    # The grade on screen heads the panel; every grade is priced.
    assert (r["headline_variation"], r["listing"]["price_usd"]) == ("10", 740.26)
    assert sorted(v["price"] for v in r["variations"]) == [718.60, 718.60, 740.26]
    assert [v["label"] for v in r["variations"]][-1] == "Excellent"
    # $740 for an 8th-gen i7: far over any ceiling, so nothing is picked.
    assert all(v["verdict"]["verdict"] in ("pass", "slow") for v in r["variations"]) and picks == []


def _answer(**fields):
    ev = {k: None for k in SCHEMA["properties"]["evidence"]["required"]}
    ev.update(fields.pop("evidence", {}))
    return {**{k: None for k in SCHEMA["required"]}, "drives": [], "missing": [], **fields, "evidence": ev}


def test_a_bare_xeon_takes_the_tier_and_cores_the_listing_states():
    # The model reads "Processor Type: Xeon"; the title says DUAL Xeon Platinum, 48 cores.
    answer = _answer(
        cpu="Xeon", cpu_count=2, evidence={"cpu": "Processor Type: Xeon", "cpu_count": "Number of Processors: 2"}
    )
    body = {"url": "https://www.ebay.com/itm/960223524570", "html": (FIX / "real-item-960223524570.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    a = r["appraisal"]
    assert r["sheet"]["cpu"].startswith("Intel Xeon Platinum 816")
    assert a["cpu_slots"]["p50"] >= 40 and a["fne"]["p50"] > 2  # 2 x 24 cores, not SPEC's 2004 "Intel Xeon"
    assert any("'xeon platinum' narrowed by 48 cores over 2 sockets" in f for f in a["flags"])


def test_a_lot_is_appraised_per_unit():
    answer = _answer(cpu="Xeon E5-2620 v3", cpu_count=2, evidence={"cpu": "Xeon E5-2620 v3", "cpu_count": "Dual"})
    body = {"url": "https://www.ebay.com/itm/820338661588", "html": (FIX / "real-item-820338661588.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    assert (r["listing"]["price_usd"], r["listing"]["lot_size"]) == (104.17, 24)
    assert (
        r["appraisal"]["flags"][0]
        == "lot of 24: priced per unit at $104.17 each of $2,499.98; buying means taking all 24"
    )
    assert r["appraisal"]["capex_usd"]["p50"] < 1000  # one server plus its top-ups, not the lot


def test_search_cards_price_lots_per_unit(app):
    page = """<ul><li class="s-item"><a class="s-item__link" href="https://www.ebay.com/itm/555555555555">
      <div class="s-item__title">Lot of 10 Dell R730 2x Xeon E5-2680 v4 128GB RAM</div></a>
      <span class="s-item__price">$3,499.90</span></li></ul>"""
    with TestClient(app) as c:
        card = c.post("/capture/search", json={"html": page}).json()["items"]["555555555555"]
    assert card["price"] == 349.99 and card["flags"][0].startswith("lot of 10: priced per unit at $349.99 each")


def test_a_xeon_named_by_number_alone():
    # "2x Xeon 8160 24C" in the title; "Processor Type: Xeon" in the specifics.
    answer = _answer(
        cpu="Xeon",
        cpu_count=2,
        ram_gb=128,
        evidence={"cpu": "Processor Type: Xeon", "cpu_count": "2x", "ram_gb": "RAM Size: 128 GB"},
    )
    body = {"url": "https://www.ebay.com/itm/137568790210", "html": (FIX / "real-item-137568790210.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    assert r["sheet"]["cpu"] == "Intel Xeon Platinum 8160"
    assert r["appraisal"]["cpu_slots"]["p50"] == 48 and r["appraisal"]["fne"]["p50"] > 2


def test_threadripper_and_cloud_xeons_named_in_the_title():
    cases = [
        # (fixture, what the model reads, the part it must land on)
        ("398359570128", "AMD Ryzen Threadripper", "AMD Ryzen Threadripper 1950X"),
        ("178564520233", "AMD Ryzen Threadripper PRO", "AMD Ryzen Threadripper PRO 7975WX"),
        ("235402997448", "Platinum 8173M", "Intel Xeon Platinum 8173M"),
    ]
    for item, cpu, part in cases:
        body = {"url": f"https://www.ebay.com/itm/{item}", "html": (FIX / f"real-item-{item}.html").read_text()}
        quote = "2x Platinum 8173M" if "8173M" in cpu else cpu
        with TestClient(_real_app(_answer(cpu=cpu, evidence={"cpu": quote}))) as c:
            r = c.post("/capture/item", json=body).json()
        assert r["sheet"]["cpu"] in (part, cpu) and r["appraisal"]["resolution"]["candidates"][0]["name"] == part, item


def test_a_server_sold_without_ram_runs_nothing_as_listed():
    # "CPU Only - no RAM or storage included"; "RAM Size: No RAM Installed (16x DDR4 DIMM, Up to 4TB)".
    answer = _answer(
        cpu="AMD EPYC 7742",
        cpu_count=1,
        ram_type="ddr4",
        missing=["ram", "storage"],
        evidence={
            "cpu": "AMD EPYC 7742",
            "cpu_count": "Single AMD EPYC 7742",
            "ram_type": "DDR4",
            "missing": "no RAM or storage included",
        },
    )
    body = {"url": "https://www.ebay.com/itm/128098708931", "html": (FIX / "real-item-128098708931.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    a = r["appraisal"]
    assert a["slots_as_listed"]["p50"] == 0 and a["tco_per_fne_as_listed"] is None
    assert a["flags"][0].startswith("no RAM included: runs 0 of 64 slots as listed")
    # 64 slots, each well under a fleet slot: never a buy.
    assert a["slot_speed"]["p50"] < 0.6 and r["verdict"]["verdict"] == "slow"


def test_no_ram_said_outright_is_missing_whatever_the_model_says():
    # The model's own missing list was dropped (an elided quote, before quotes could elide); the page still says
    # "RAM Size: No RAM Installed (8x DDR4 DIMM)".
    answer = _answer(
        cpu="AMD EPYC 7742",
        cpu_count=1,
        ram_type="ddr4",
        evidence={"cpu": "AMD EPYC 7742", "cpu_count": "Single AMD EPYC 7742", "ram_type": "DDR4"},
    )
    body = {"url": "https://www.ebay.com/itm/128137167964", "html": (FIX / "real-item-128137167964.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    a = r["appraisal"]
    assert "ram" in r["sheet"]["missing"] and a["slots_as_listed"]["p50"] == 0
    assert any(f.startswith("no RAM included: the listing says") for f in a["flags"])
    assert any(f.startswith("no RAM included: runs 0 of 64 slots as listed") for f in a["flags"])


def test_a_configure_to_order_server_is_priced_per_processor():
    # What the model reads off TSS's defaults: no CPU, RAM, drives, rails...
    answer = _answer(
        cpu=None,
        missing=["cpu", "ram", "drives"],
        nic_gbps=1,
        form_factor="1u",
        evidence={"missing": "No Processor Installed", "nic_gbps": "1GbE", "form_factor": "1U"},
    )
    url = "https://www.theserverstore.com/dell-poweredge-r6525-1u-server"
    body = {"url": url, "html": (FIX / "real-tss-dell-poweredge-r6525-1u-server.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    by_cpu = {v["options"]["Processor"].split()[3]: v for v in r["variations"]}
    assert set(by_cpu) == {"7V12", "74F3", "7543"}
    # Each configuration is two sockets of its CPU, with the RAM it lacks priced in.
    assert by_cpu["7V12"]["slots"] == 128 and by_cpu["74F3"]["slots"] == 48
    assert all(v["verdict"]["verdict"] == "slow" for v in r["variations"])  # all under x1.00 a fleet slot
    flags = r["appraisal"]["flags"]
    assert any(f.startswith("no RAM included: runs 0 of") for f in flags)
    assert "listing says missing: cpu" not in flags  # the processor menu supplies it


def test_a_newegg_offer_is_appraised():
    answer = _answer(
        cpu="AMD Ryzen 7 PRO 5750G",
        ram_gb=32,
        ram_type="ddr4",
        evidence={"cpu": "AMD Ryzen 7 PRO 5750G", "ram_gb": "32GB DDR4", "ram_type": "32GB DDR4"},
    )
    body = {"url": "https://www.newegg.com/p/1VK-0003-1SAR0", "html": (FIX / "real-ne-9SIADFMKW69329.html").read_text()}
    with TestClient(_real_app(answer)) as c:
        r = c.post("/capture/item", json=body).json()
    assert (r["listing"]["item_id"], r["listing"]["price_usd"]) == ("ne-9SIADFMKW69329", 1098.0)
    # A 5750G is a fleet node's sibling (8 slots near x1.00), at several times its price: not a buy.
    a = r["appraisal"]
    assert a["cpu_slots"]["p50"] == 8 and r["verdict"]["verdict"] in ("pass", "slow")
