"""The shipped bundle and fleet file: they load, and our own fleet is sane."""

import pytest

from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import Catalog
from lowball.score import appraise, benchmark_tcos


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


@pytest.mark.parametrize(
    "text",
    [
        "Intel Core i5-8500",
        "Intel(R) Core(TM) i7-8700 CPU @ 3.20GHz",
        "Intel Core i7-10700",
        "Intel Core i7-11700",
        "Intel Core i7-12700",
        "Intel Core i7-13700T",
        "AMD Ryzen 7 PRO 5750GE",
        "AMD Ryzen 5 PRO 4650G",
        "AMD Ryzen 9 5950X",
    ],
)
def test_e_waste_parts_resolve_exactly(text):
    r = Catalog.load().resolve(text)
    assert r.how == "exact" and r.candidates[0][0].gcc.basis.startswith("proxy:")


def test_bignode_as_configured_matches_prometheus():
    """bignode's 16 policy slots, scored with the SMT model, against the measured same-day ratio."""
    cat, fleet = Catalog.load(), Fleet.load()
    bignode = next(n for n in fleet.nodes if n["name"] == "bignode")
    a = appraise(
        BuildSheet(cpu=bignode["cpu"], cpu_count=1, ram_gb=128), Offer(), cat, fleet, max_slots=bignode["slots"]
    )
    ratio = fleet.calibration["prometheus_ratio_7d"]["bignode"]
    measured = (bignode["slots"] / fleet.anchor["slots"]) / ratio
    assert a.fne.p50 == pytest.approx(measured, rel=0.10)


def test_benchmarks_appraise():
    tcos = benchmark_tcos(Catalog.load(), Fleet.load())
    assert list(tcos) == ["sff-plus", "e-waste-10th", "5700g-mini"]
    assert all(300 < b["tco_per_fne"] < 1500 for b in tcos.values())
