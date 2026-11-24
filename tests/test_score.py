import pytest

from lowball.buildsheet import BuildSheet, Drive, Offer
from lowball.score import appraise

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
    assert a.topups["ram"] == pytest.approx(82 * 0.5)
    assert a.topups["scratch ssd"] == 40.0
    assert a.capex_usd.p50 == pytest.approx(450.0 + 41.0 + 40.0)
    assert a.fne_as_listed.p50 < a.fne.p50 / 3
    assert any("runs short" in f for f in a.flags)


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
    a = appraise(BuildSheet(cpu="EPYC 7551P", condition="as-is", missing=["rails"]), shady, catalog, fleet)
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
