import math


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
