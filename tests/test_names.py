import pytest

from lowball.names import family_pattern, model_token, model_tokens, normalize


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
        ("AMD Ryzen 7 PRO 5750GE", "ryzen 7 pro 5750ge", "5750ge"),
        ("AMD Ryzen 5 PRO 4650G", "ryzen 5 pro 4650g", "4650g"),
        ("Intel(R) Core(TM) i5-8500 CPU @ 3.00GHz", "i5-8500", "i5-8500"),
        ("Intel Core i7-13700T", "i7-13700t", "i7-13700t"),
        ("Intel Core i7 8th Gen. (8700)", "i7-8700", "i7-8700"),
        ("Intel Core i5 10th Generation 10500T", "i5-10500t", "i5-10500t"),
        ("Core i7 12th Gen 12700", "i7-12700", "i7-12700"),
        # A number that doesn't match the generation is left alone.
        ("Core i7 8th Gen 2400", "i7 8th gen 2400", None),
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


def test_tier_and_generation_is_a_family():
    pat = family_pattern("i5-12th Gen")
    assert pat.match("i5-12500") and pat.match("i5-12600k")
    assert not pat.match("i5-13500") and not pat.match("i7-12700")
    assert family_pattern("Intel Core i7 8th Generation").match("i7-8700t")
    # A model number after the generation is not a family.
    assert family_pattern("i7 8th Gen 8700") is None


def test_tier_and_ordinal_without_gen_is_a_family():
    assert family_pattern("i7-10th").match("i7-10700")
    assert family_pattern("Dell OptiPlex 7090 SFF i7-10th 32GB DDR4").match("i7-10700t")


def test_model_tokens_finds_every_model():
    assert model_tokens("Processor: Intel i7-10700 10th gen, 2.9GHz\nRAM: 32GB DDR4 2666") == ["i7-10700"]
    assert model_tokens("2x Xeon E5-2680 v4, or E5-2690 v4 on request") == ["e5-2680 v4", "e5-2690 v4"]
