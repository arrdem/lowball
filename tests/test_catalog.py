import math

import pytest

from lowball.catalog import Catalog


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


def test_family_is_even_over_matches(catalog):
    r = catalog.resolve("Xeon E5-26xx v3")
    assert r.how == "family"
    assert sorted(c.key for c, _ in r.candidates) == ["xeon e5-2680 v3", "xeon e5-2690 v3"]
    assert all(math.isclose(w, 0.5) for _, w in r.candidates)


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
