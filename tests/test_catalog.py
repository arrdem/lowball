import math

import pytest

from lowball.catalog import Catalog
from lowball.names import normalize


def test_exact(catalog):
    r = catalog.resolve("AMD EPYC 7551P")
    assert r.how == "exact"
    assert [c.key for c, _ in r.candidates] == ["epyc 7551p"]


def test_token_ignores_noise(catalog):
    r = catalog.resolve("2x Intel Xeon E5-2680 V4 @ 2.40GHz 14-Core")
    assert r.how == "token"
    assert r.candidates[0][0].key == "xeon e5-2680 v4"


def test_suffix_only_when_bare_number_missing(catalog):
    r = catalog.resolve("EPYC 7551")
    assert r.how == "suffix"
    assert r.candidates[0][0].key == "epyc 7551p"


def test_family_is_scored_as_its_slowest_member(catalog):
    r = catalog.resolve("Xeon E5-26xx v3")
    assert r.how == "family"
    assert [(c.key, w) for c, w in r.candidates] == [("xeon e5-2680 v3", 1.0)]
    assert [c.key for c in r.family] == ["xeon e5-2680 v3", "xeon e5-2690 v3"]


def test_unknown(catalog):
    assert not catalog.resolve("Intel Core i5-8500T").ok


def test_proxy_composes_scale_and_spread(catalog):
    p = catalog.cpus["ryzen 7 5700g"]
    base = catalog.cpus["ryzen 7 5800x"]
    assert math.isclose(p.gcc.median, base.gcc.median * 0.9)
    assert math.isclose(p.gcc.sd, math.hypot(0.1, 0.05))
    assert p.gcc.basis == "proxy:ryzen 7 5800x"


def _bundle(catalog):
    cpus = {}
    for c in catalog.cpus.values():
        if c.proxy_of is None:
            g = c.gcc
            cpus[c.key] = {
                "name": c.name,
                "cores": c.cores,
                "threads": c.threads,
                "year": c.year,
                "gcc": {"mu": g.mu, "sd": g.sd, "n": g.n, "basis": g.basis},
                "power": None,
            }
    return {"cpus": cpus}


def test_proxy_may_not_shadow_a_published_part(catalog):
    shadow = {
        "proxy": [
            {"name": "AMD EPYC 7551P", "of": "AMD Ryzen 7 5800X", "cores": 8, "threads": 16, "scale": 1.0, "sd": 0.1}
        ]
    }
    with pytest.raises(ValueError, match="shadow"):
        Catalog.from_data(_bundle(catalog), shadow)


def test_proxy_may_not_chain(catalog):
    chain = {
        "proxy": [
            {
                "name": "AMD Ryzen 7 5700G",
                "of": "AMD Ryzen 7 5800X",
                "cores": 8,
                "threads": 16,
                "scale": 0.9,
                "sd": 0.05,
            },
            {
                "name": "AMD Ryzen 7 PRO 5750GE",
                "of": "AMD Ryzen 7 5700G",
                "cores": 8,
                "threads": 16,
                "scale": 0.85,
                "sd": 0.1,
            },
        ]
    }
    with pytest.raises(ValueError, match="another proxy"):
        Catalog.from_data(_bundle(catalog), chain)


def test_sharpen_prefers_the_one_model_named_in_the_family(catalog):
    text = "TITLE: Dell R730 E5-26xx v3\nDESCRIPTION:\nCPUs: 2x Intel Xeon E5-2690 v3 2.6GHz"
    assert catalog.sharpen("E5-26xx v3", text) == "Intel Xeon E5-2690 v3"
    # Two models in the family, or one outside it: no better than the family.
    assert catalog.sharpen("E5-26xx v3", "E5-2680 v3 or E5-2690 v3") is None
    assert catalog.sharpen("E5-26xx v3", "upgradable to E5-2680 v4") is None
    # A CPU the catalog already places is left alone.
    assert catalog.sharpen("E5-2680 v3", "E5-2690 v3") is None
    # A CPU it cannot place takes the only model the listing names.
    assert catalog.sharpen("Xeon Gold", "Supermicro board with an EPYC 7551P") == "AMD EPYC 7551P"
    assert catalog.sharpen(None, "EPYC 7551P") is None


def test_bias_moves_a_family_against_everything_else_but_not_within_it():
    base = Catalog.from_data(
        {"cpus": {normalize("Intel Xeon E5-2680 v4"): _intel(), normalize("AMD EPYC 7551P"): _amd()}}, {}, "t"
    )
    biased = Catalog.from_data(
        {"cpus": {normalize("Intel Xeon E5-2680 v4"): _intel(), normalize("AMD EPYC 7551P"): _amd()}},
        {"bias": [{"name": "x", "match": "^xeon", "scale": 0.5, "sd": 0.2}]},
        "t",
    )
    i, a = biased.cpus["xeon e5-2680 v4"], biased.cpus["epyc 7551p"]
    assert i.gcc.median == pytest.approx(base.cpus["xeon e5-2680 v4"].gcc.median * 0.5)
    assert i.gcc.basis.endswith("+bias:x") and a.bias_key is None
    # One shared draw: its error lands on the family as a whole.
    z = {"xeon e5-2680 v4": 0.0, "bias:x": 1.0}
    assert i.log_score(z.get) == pytest.approx(i.gcc.mu + 0.2)
    assert math.isclose(a.log_score(lambda k: 0.0), a.gcc.mu)


def _intel():
    return {
        "name": "Intel Xeon E5-2680 v4",
        "cores": 14,
        "threads": 28,
        "gcc": {"mu": 3.8, "sd": 0.05, "n": 3, "basis": "cint2017"},
    }


def _amd():
    return {
        "name": "AMD EPYC 7551P",
        "cores": 32,
        "threads": 64,
        "gcc": {"mu": 4.6, "sd": 0.05, "n": 3, "basis": "cint2017"},
    }


def test_a_brand_alone_is_not_a_cpu():
    bundle = {
        "cpus": {
            "xeon": {
                "name": "Intel Xeon",
                "cores": 1,
                "threads": 2,
                "gcc": {"mu": -0.2, "sd": 0.1, "n": 1, "basis": "cint2006"},
            }
        }
    }
    assert Catalog.from_data(bundle, {}, "t").resolve("Xeon").how == "none"
