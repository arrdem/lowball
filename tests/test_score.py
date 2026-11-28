import json

import pytest

from lowball.buildsheet import BuildSheet, Drive, Offer
from lowball.score import appraise, slot_capacity, verdict

GOOD_SELLER = Offer(price_usd=400.0, shipping_usd=50.0, seller_feedback=5000, seller_positive_pct=99.9)


def test_anchor_against_itself_is_exactly_one(catalog, fleet):
    a = appraise(BuildSheet(cpu="AMD Ryzen 7 5700G", cpu_count=1, ram_gb=32), GOOD_SELLER, catalog, fleet)
    assert (a.fne.p10, a.fne.p50, a.fne.p90) == (1.0, 1.0, 1.0)


def test_proxy_base_shares_error_with_anchor(catalog, fleet):
    # 5800X vs a 5800X-proxied anchor: only the proxy's own 0.05 spread remains.
    a = appraise(BuildSheet(cpu="Ryzen 7 5800X", cpu_count=1, ram_gb=32), GOOD_SELLER, catalog, fleet)
    assert a.fne.p50 == pytest.approx(1 / 0.9, rel=0.02)
    assert a.fne.p90 / a.fne.p10 < 1.2


def test_dual_socket_scales_with_efficiency(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_gb=128, drives=[Drive("ssd", 480)])
    a = appraise(sheet, GOOD_SELLER, catalog, fleet)
    assert a.fne.p50 == pytest.approx(46.0 * 2 * 0.9 / 45.0, rel=0.05)
    assert a.cpu_slots.p50 == 28
    assert a.topups == {}
    assert a.capex_usd.p50 == 450.0
    assert a.usd_per_fne.p50 == pytest.approx(450.0 / a.fne.p50, rel=0.05)


def test_make_whole_prices_ram_and_scratch(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_gb=32, ram_type="ddr4", ram_registered=True)
    a = appraise(sheet, GOOD_SELLER, catalog, fleet)
    # 28 slots x 4 GiB + 2 GiB reserve = 114 GiB; 82 GiB short at $0.50.
    # 82 GiB short, bought as six 16 GB sticks.
    assert a.topups["ram"] == pytest.approx(96 * 0.5)
    assert a.topups["scratch ssd"] == 40.0
    assert a.capex_usd.p50 == pytest.approx(450.0 + 48.0 + 40.0)
    # 7 slots fit in 32 GB. Their 14 busy threads each get a core of the 28, so
    # they keep 14 / (28 + 0.16 x 28) of the made-whole throughput, not 7/28.
    assert a.slots_as_listed.p50 == 7
    assert a.fne_as_listed.p50 == pytest.approx(a.fne.p50 * 14 / 32.48, rel=0.02)
    # 7 of 28 slots is less than half: headlined, not footnoted.
    assert a.flags[0].startswith("RAM-starved: 32 GB runs 7 of 28 slots")
    assert "6 x 16 GB" in a.flags[0]


def test_unknown_ram_has_no_as_listed_figure(catalog, fleet):
    a = appraise(BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2), GOOD_SELLER, catalog, fleet)
    assert a.fne_as_listed is None
    assert "RAM not listed; priced all of it" in a.flags


def test_specpower_samples_drive_watts(catalog, fleet):
    a = appraise(BuildSheet(cpu="Xeon E5-2680 v3", cpu_count=2, ram_gb=0), GOOD_SELLER, catalog, fleet)
    assert a.power_basis == "specpower"
    assert a.watts_idle.p50 == pytest.approx(60.0)
    assert a.watts_load.p50 == pytest.approx(260.0)


def test_family_widens_interval(catalog, fleet):
    one = appraise(BuildSheet(cpu="Xeon E5-2680 v3", cpu_count=2), GOOD_SELLER, catalog, fleet)
    fam = appraise(BuildSheet(cpu="Xeon E5-26xx v3", cpu_count=2), GOOD_SELLER, catalog, fleet)
    assert fam.fne.p90 - fam.fne.p10 > one.fne.p90 - one.fne.p10
    assert any("family" in f for f in fam.flags)


def test_risk_flags(catalog, fleet):
    shady = Offer(price_usd=50.0, seller_feedback=3, seller_positive_pct=90.0)
    a = appraise(BuildSheet(cpu="Xeon E5-2680 v4", condition="as-is", missing=["rails"]), shady, catalog, fleet)
    flags = " | ".join(a.flags)
    assert "low seller feedback (3)" in flags
    assert "positive feedback 90.0%" in flags
    assert "sold as-is" in flags
    assert "missing: rails" in flags
    assert "socket count unknown" in flags


def test_unresolved_cpu_is_flagged_not_guessed(catalog, fleet):
    a = appraise(BuildSheet(cpu="Core i5-8500T"), GOOD_SELLER, catalog, fleet)
    assert not a.scored
    assert a.flags[0].startswith("CPU not in catalog")


def test_no_price_omits_dollars(catalog, fleet):
    a = appraise(BuildSheet(cpu="EPYC 7551P", cpu_count=1, ram_gb=256), Offer(seller_feedback=500), catalog, fleet)
    assert a.capex_usd is None and a.usd_per_fne is None
    assert a.fne is not None


def test_deterministic(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-26xx v3", cpu_count=2)
    assert (
        appraise(sheet, GOOD_SELLER, catalog, fleet).to_dict() == appraise(sheet, GOOD_SELLER, catalog, fleet).to_dict()
    )


def test_slot_capacity_matches_the_measured_fleet_experiment():
    # 5700G, 8 cores / 16 threads: doubling 4 -> 8 slots bought 1.16x (241f1ea3).
    assert slot_capacity(8, 8, 16, 2, 0.16) / slot_capacity(4, 8, 16, 2, 0.16) == pytest.approx(1.16)
    # No SMT: capacity is linear until the cores run out.
    assert slot_capacity(3, 6, 6, 2, 0.16) == 6
    assert slot_capacity(4, 6, 6, 2, 0.16) == 6


def test_policy_cap_scores_fewer_faster_slots(catalog, fleet):
    capped = appraise(
        BuildSheet(cpu="AMD Ryzen 7 5700G", cpu_count=1, ram_gb=32), GOOD_SELLER, catalog, fleet, max_slots=4
    )
    assert capped.cpu_slots.p50 == 4
    assert capped.fne.p50 == pytest.approx(8 / 9.28, rel=0.01)


def test_slower_nic_is_priced(catalog, fleet):
    a = appraise(
        BuildSheet(cpu="EPYC 7551P", cpu_count=1, ram_gb=256, nic_gbps=1, drives=[Drive("ssd", 480)]),
        GOOD_SELLER,
        catalog,
        fleet,
    )
    assert a.topups == {"2.5 GbE NIC": 30.0}
    assert any("1 GbE network" in f for f in a.flags)
    fast = appraise(
        BuildSheet(cpu="EPYC 7551P", cpu_count=1, ram_gb=256, nic_gbps=10, drives=[Drive("ssd", 480)]),
        GOOD_SELLER,
        catalog,
        fleet,
    )
    assert fast.topups == {}


def test_a_listing_priced_at_its_ceiling_ties_the_benchmark(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_gb=128, drives=[Drive("ssd", 480)])
    bench = {"b": {"tco_per_fne": 600.0}}
    ceiling = appraise(sheet, Offer(seller_feedback=5000), catalog, fleet, benchmarks=bench).ceilings["b"]
    at = appraise(sheet, Offer(price_usd=ceiling["usd"], seller_feedback=5000), catalog, fleet)
    assert at.best_tco() == pytest.approx(600.0, rel=0.03)


def test_ceiling_takes_the_cheaper_valuation(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_gb=32, ram_type="ddr4", drives=[Drive("ssd", 480)])
    bench = {"b": {"tco_per_fne": 600.0}}
    fleet.topup["ram_usd_per_gb"]["ddr4"] = 0.0
    assert appraise(sheet, GOOD_SELLER, catalog, fleet, benchmarks=bench).ceilings["b"]["mode"] == "made whole"
    fleet.topup["ram_usd_per_gb"]["ddr4"] = 1000.0
    assert appraise(sheet, GOOD_SELLER, catalog, fleet, benchmarks=bench).ceilings["b"]["mode"] == "as listed"


def test_single_socket_parts_need_no_socket_count(catalog, fleet):
    a = appraise(BuildSheet(cpu="EPYC 7551P"), GOOD_SELLER, catalog, fleet)
    assert not any("socket count" in f for f in a.flags)
    b = appraise(BuildSheet(cpu="Xeon E5-2680 v4", form_factor="2u"), GOOD_SELLER, catalog, fleet)
    assert "socket count unknown; assumed 1 (server chassis: may be 2)" in b.flags


def test_slot_speed_is_in_fleet_slots(catalog, fleet):
    # The anchor's own slots are 1.0 by definition; a slot's speed is FNE per slot x the anchor's slots.
    a = appraise(BuildSheet(cpu="AMD Ryzen 7 5700G", ram_gb=64), GOOD_SELLER, catalog, fleet)
    assert a.slot_speed.p50 == pytest.approx(1.0)
    b = appraise(BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_gb=512), GOOD_SELLER, catalog, fleet)
    assert b.slot_speed.p50 == pytest.approx(b.fne_per_slot.p50 * 8, rel=0.02)
    assert b.to_dict()["slot_speed"]["p50"] == pytest.approx(b.slot_speed.p50, abs=0.01)


def test_no_ram_included_is_zero_not_unknown(catalog, fleet):
    sheet = BuildSheet(cpu="Xeon E5-2680 v4", cpu_count=2, ram_type="ddr4", missing=["ram", "storage"])
    a = appraise(sheet, Offer(price_usd=500.0, seller_feedback=5000), catalog, fleet)
    assert a.slots_as_listed.p50 == 0 and a.fne_as_listed.p50 == 0
    assert a.tco_per_fne_as_listed is None  # runs nothing as listed: no cost per FNE, and no infinity in the JSON
    assert a.flags[0].startswith("no RAM included: runs 0 of 28 slots as listed; using it takes")
    assert not any(f.startswith("RAM not listed") for f in a.flags)
    json.dumps(a.to_dict(), allow_nan=False)


def test_slow_slots_are_never_a_buy():
    a = {"ceilings": {"b": {"usd": 900.0}}, "flags": [], "slot_speed": {"p50": 0.45}}
    v = verdict(a, 100.0, "b", min_slot_speed=1.0)
    assert (v["verdict"], v["margin_usd"]) == ("slow", 800.0)
    assert v["reason"] == "x0.45 a fleet slot, under the x1.00 minimum"
    assert verdict(a, 100.0, "b")["verdict"] == "buy"  # no floor, no gate
    assert verdict(a | {"slot_speed": {"p50": 1.02}}, 100.0, "b", min_slot_speed=1.0)["verdict"] == "buy"
    # Captures from before slot_speed: FNE per slot x 8.
    assert verdict({"ceilings": a["ceilings"], "fne_per_slot": {"p50": 0.05}}, 100.0, "b", 1.0)["verdict"] == "slow"
