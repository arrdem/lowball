"""The shipped bundle and fleet file: they load, and our own fleet is sane."""

import pytest

from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import Catalog
from lowball.score import appraise


def test_shipped_bundle_resolves_market_staples():
    cat = Catalog.load()
    for text in ["Xeon E5-2680 v4", "Xeon E5-2670 v2", "Xeon X5650", "EPYC 7551P", "Xeon Gold 6148"]:
        r = cat.resolve(text)
        assert r.ok and len(r.candidates) == 1, text


def test_model_matches_measured_bignode():
    """The catalog + proxies must reproduce what `lowball bench` measured."""
    cat, fleet = Catalog.load(), Fleet.load()
    assert cat.resolve(fleet.anchor["cpu"]).how == "exact"
    bignode = next(n for n in fleet.nodes if n["name"] == "bignode")
    a = appraise(BuildSheet(cpu=bignode["cpu"], cpu_count=1, ram_gb=128), Offer(), cat, fleet)
    measured = fleet.calibration["bench_ratio"]["bignode"]
    assert a.fne.p50 == pytest.approx(measured, rel=0.10)
    assert a.fne.p10 < measured < a.fne.p90
