import pytest

from lowball.names import family_pattern, model_token, normalize


@pytest.mark.parametrize(
    "raw, key, token",
    [
        ("Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz", "xeon e5-2680 v4", "e5-2680 v4"),
        ("Xeon E5-2680v4", "xeon e5-2680 v4", "e5-2680 v4"),
        ("E5 2670 0", "e5-2670", "e5-2670"),
        ("AMD EPYC 7551P 32-Core Processor", "epyc 7551p", "epyc 7551p"),
        ("AMD Ryzen 7 5700G with Radeon Graphics", "ryzen 7 5700g", "5700g"),
        ("AMD Ryzen Threadripper 7970X 32-Cores", "ryzen threadripper 7970x", "7970x"),
        ("Intel Core i7-4770 CPU", "i7-4770", "i7-4770"),
        ("Intel Xeon Platinum 8180, Intel Xeon Platinum 8180M", "xeon platinum 8180", "platinum 8180"),
        ("Intel Xeon X5650", "xeon x5650", "x5650"),
        ("2x Xeon E5-2690 V2", "2x xeon e5-2690 v2", "e5-2690 v2"),
    ],
)
def test_normalize_and_token(raw, key, token):
    assert normalize(raw) == key
    assert model_token(key) == token


def test_family_pattern():
    pat = family_pattern("Dual Xeon E5-26xx V3")
    assert pat.match("e5-2680 v3")
    assert not pat.match("e5-2680 v4")
    assert not pat.match("e5-1650 v3")
    assert family_pattern("Xeon E5-2680 v3") is None
