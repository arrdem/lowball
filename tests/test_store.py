import sqlite3

import pytest

from lowball.score import verdict
from lowball.store import Store

A = {"ceilings": {"b": {"usd": 500.0, "mode": "made whole"}}, "flags": [], "fne": {"p50": 2.0}}


def _listing(price, item_id="1"):
    return {"item_id": item_id, "url": f"https://www.ebay.com/itm/{item_id}", "title": "a box", "price_usd": price}


def _add(store, kind, price, appraisal=A, item_id="1"):
    store.add(kind, _listing(price, item_id), appraisal, verdict=verdict(appraisal, price, "b"))


def test_verdict_against_the_ceiling():
    assert verdict(A, 400.0, "b")["verdict"] == "buy"
    assert verdict(A, 400.0, "b")["margin_usd"] == 100.0
    assert verdict(A, 600.0, "b")["verdict"] == "pass"
    risky = verdict(A | {"flags": ["sold untested", "no SSD listed; priced one"]}, 400.0, "b")
    assert (risky["verdict"], risky["risks"]) == ("risky", ["sold untested"])
    # RAM the listing lacks is already priced into the ceiling.
    assert verdict(A | {"flags": ["RAM-starved: 8 GB runs 1 of 8 slots"]}, 400.0, "b")["verdict"] == "buy"
    assert verdict(A, None, "b") is None
    assert verdict(A, 400.0, "other") is None
    assert verdict({}, 400.0, "b") is None


def test_a_pass_never_makes_a_pick():
    s = Store(":memory:")
    _add(s, "item", 600.0)
    assert s.picks(include_passed=True) == []


def test_a_pick_outlives_a_later_pass():
    s = Store(":memory:")
    _add(s, "item", 400.0)
    _add(s, "item", 650.0)  # the seller raised the price
    assert s.picks() == []
    [p] = s.picks(include_passed=True)
    assert (p["verdict"], p["price"], p["rated_verdict"], p["rated_price"]) == ("pass", 650.0, "buy", 400.0)
    assert p["margin"] == -150.0 and p["fne"] == 2.0


def test_a_card_never_overrides_the_item_page():
    s = Store(":memory:")
    _add(s, "card", 400.0)
    _add(s, "item", 400.0, appraisal=A | {"flags": ["sold as-is"]})
    _add(s, "card", 400.0)  # the title alone can't see the as-is
    [p] = s.picks()
    assert (p["verdict"], p["source"]) == ("risky", "item")


def test_picks_rank_buys_then_risky_by_margin():
    s = Store(":memory:")
    _add(s, "item", 450.0, item_id="thin")
    _add(s, "item", 200.0, item_id="wide")
    _add(s, "item", 100.0, appraisal=A | {"flags": ["low seller feedback (3)"]}, item_id="scam")
    assert [p["item_id"] for p in s.picks()] == ["wide", "thin", "scam"]


def test_backfill_replays_captures_from_before_picks(tmp_path):
    db = tmp_path / "lowball.db"
    s = Store(db)
    s.add("item", _listing(400.0, "old"), A)  # recorded without a verdict
    s.add("item", _listing(700.0, "dear"), A)

    def rate(li, a):
        return verdict(a, li.get("price_usd"), "b")

    assert Store(db).backfill_picks(rate) == 1
    again = Store(db)
    assert again.backfill_picks(rate) == 0
    [p] = again.picks()
    assert p["item_id"] == "old"
    assert p["first_rated_at"] == p["last_seen_at"]


@pytest.mark.parametrize("passed", [False, True])
def test_picks_skip_listings_without_an_item_id(passed):
    s = Store(":memory:")
    s.add("item", {"title": "no id", "price_usd": 1.0}, A, verdict=verdict(A, 1.0, "b"))
    assert s.picks(include_passed=passed) == []


def test_picks_from_before_variations_gain_their_columns(tmp_path):
    db = tmp_path / "lowball.db"
    old = sqlite3.connect(db)
    old.execute("CREATE TABLE picks (item_id TEXT PRIMARY KEY, verdict TEXT, margin REAL)")
    old.execute("INSERT INTO picks VALUES ('1', 'buy', 5.0)")
    old.commit()
    old.close()
    [p] = Store(db).picks()
    assert (p["item_id"], p["variation_id"], p["configs"]) == ("1", None, None)


def test_seen_is_item_captures_only():
    s = Store(":memory:")
    s.add("card", _listing(400.0, "card-only"), A)
    _add(s, "item", 400.0, item_id="opened")
    _add(s, "item", 650.0, item_id="opened")
    seen = s.seen(["card-only", "opened", "never", None])
    assert set(seen) == {"opened"}
    o = seen["opened"]
    assert (o["times"], o["listing"]["price_usd"], o["pick"]["verdict"]) == (2, 650.0, "pass")
    assert s.seen([]) == {}


def test_a_slow_verdict_never_makes_a_pick():
    s = Store(":memory:")
    slow = A | {"slot_speed": {"p50": 0.4}}
    s.add("item", _listing(100.0, "slow"), slow, verdict=verdict(slow, 100.0, "b", min_slot_speed=1.0))
    assert s.picks(include_passed=True) == []
