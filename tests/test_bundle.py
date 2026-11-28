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
        "Intel Core i7-7700T",
        "Intel Core i5-7500T",
        "Intel Core i7-9700",
        "Intel Core i5-9500T",
        "Intel Core i5-10500",
        "Intel Core i3-10100T",
        "Intel Core i5-11500T",
        "AMD Ryzen 5 PRO 2400G",
        "AMD Ryzen 5 2400G",
        "AMD Ryzen 3 3200G",
        "AMD Ryzen 5 PRO 3400GE",
        "AMD Ryzen 7 PRO 5750G",  # not the 35 W 5750GE it used to fall back to
        "AMD Ryzen 5 5600G",
        "AMD Ryzen 7 5700X",
        "AMD Ryzen 9 5900X",
        "AMD Ryzen 9 5900XT",
        "AMD Ryzen 7 5800X3D",
        "AMD Ryzen 7 5700",  # not the 5700G it used to fall back to
    ],
)
def test_e_waste_parts_resolve_exactly(text):
    r = Catalog.load().resolve(text)
    assert r.how == "exact" and r.candidates[0][0].gcc.basis.startswith("proxy:")


@pytest.mark.parametrize(
    "cpu, independent",
    [
        # Against the 5700G anchor, per socket: PassMark, Blender and compile charts (see [[bias]] in extras.toml).
        ("i7-10700", 0.67),
        ("i7-12700", 1.20),
        ("i7-13700", 1.51),
        ("i3-12100", 0.52),
        ("EPYC 7351P", 1.02),
        ("EPYC 7551P", 1.57),
        ("Xeon Platinum 8160", 1.18),
        ("Ryzen 9 5950X", 1.88),
        ("Ryzen 5 PRO 2400G", 0.356),
        ("AMD Threadripper 1950X", 1.136),
        ("AMD Ryzen 9 9950X", 2.69),  # PassMark 65,840
        ("AMD Ryzen AI Max+ 395", 2.25),  # PassMark 55,137
    ],
)
def test_parts_land_near_independent_results(cpu, independent):
    cat, fleet = Catalog.load(), Fleet.load()
    a = appraise(BuildSheet(cpu=cpu, cpu_count=1, ram_gb=512), Offer(seller_feedback=10**5), cat, fleet, seed=1)
    assert a.fne.p50 == pytest.approx(independent, rel=0.2), cpu


def test_the_amd_desktop_correction_moves_everything_else_against_the_anchor():
    cat, fleet = Catalog.load(), Fleet.load()
    family = {k for k, c in cat.cpus.items() if c.bias_key == "bias:amd-desktop-spec"}
    # SPEC's AMD desktop-socket results (AM4, AM5 and the AM5 EPYCs) and every proxy of them, the anchor and
    # bignode's 7970X included...
    assert {
        "ryzen 7 5800x",
        "ryzen 9 7950x",
        "ryzen 7 5700g",
        "ryzen threadripper 7970x",
        "ryzen 5 pro 2400g",
    } <= family
    assert {"epyc 4565p", "ryzen 9 9950x", "ryzen 5 pro 8500ge"} <= family
    # ...but not a server-socket EPYC, nor any Intel part.
    assert not family & {"epyc 7351p", "epyc 9175f", "i7-12700", "xeon platinum 8160", "xeon e5-2680 v4"}

    def flags(cpu):
        return appraise(BuildSheet(cpu=cpu, ram_gb=128), Offer(seller_feedback=10**5), cat, fleet).flags

    note = "score is set against the fleet anchor through the unmeasured amd-desktop-spec correction"
    assert note in flags("i7-12700") and note in flags("EPYC 7351P")
    assert note not in flags("Ryzen 5 PRO 2400G")  # same family as the anchor: nothing between them


def test_xeon_scalable_by_tier_is_narrowed_by_stated_cores():
    cat = Catalog.load()
    assert cat.resolve("Xeon").how == "none"  # not SPEC's single-core "Intel Xeon"
    title = 'Dell Poweredge R740XD 12 LFF 3.5" DUAL Xeon Platinum 48 CPU CORES Homelab Server'
    for cpu in ("Xeon", "Xeon Platinum", title):
        part, how = cat.narrow(cpu, title, 2)
        assert part.cores == 24 and part.name.startswith("Intel Xeon Platinum 816"), (cpu, part.name)
        assert "narrowed by 48 cores over 2 sockets" in how and how.startswith("'xeon platinum'")
    # Without a core count: a family spelled only in the text is its slowest member (a 4-core
    # Platinum); a family the CPU itself names is left to `resolve`, which does the same.
    assert cat.narrow("Xeon", "DUAL Xeon Platinum", 2)[0].cores == 4
    assert cat.narrow("Xeon Platinum", "DUAL Xeon Platinum", 2) is None
    assert cat.narrow("Xeon Platinum 8160", title, 2) is None


@pytest.mark.parametrize(
    "text, part",
    [
        ("Xeon 8160", "Intel Xeon Platinum 8160"),
        ("2x Xeon 8160 24C 128GB", "Intel Xeon Platinum 8160"),
        ("Intel Xeon 6148", "Intel Xeon Gold 6148"),
        ("Xeon 4214R", "Intel Xeon Silver 4214R"),
        ("Xeon 6980P", "Intel Xeon 6980P"),  # Xeon 6, not a Scalable tier
    ],
)
def test_scalable_xeons_without_their_tier_word(text, part):
    r = Catalog.load().resolve(text)
    assert r.ok and r.candidates[0][0].name == part


def test_t_parts_sit_below_their_65w_siblings():
    cat = Catalog.load()
    gcc = lambda k: cat.resolve(k).candidates[0][0].gcc.median  # noqa: E731
    assert gcc("i7-6700T") < gcc("i7-7700T") < gcc("i7-7700")
    assert gcc("i5-7500T") < gcc("i5-7500") < gcc("i5-7600")
    assert gcc("i5-10500T") < gcc("i5-10500") < gcc("i5-10600")
    assert gcc("i7-9700T") < gcc("i7-9700") < gcc("i7-9700K")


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


def test_published_desktop_parts_are_powered_as_desktops():
    # The 5800X's SPEC entry has no TDP; without one, power fell back to a model fitted on servers (122 W idle).
    cat, fleet = Catalog.load(), Fleet.load()
    a = appraise(BuildSheet(cpu="Ryzen 7 5800X", ram_gb=64), Offer(seller_feedback=10**5), cat, fleet, seed=1)
    assert a.power_basis == "tdp" and a.watts_idle.p50 < 40
