"""CPU name normalization.

Listings, SPEC disclosures and our own inventory all spell the same part
differently ("Intel(R) Xeon(R) CPU E5-2680 v4 @ 2.40GHz", "Xeon E5-2680v4",
"E5 2680 V4"). Everything is folded to one lowercase catalog key before it is
looked up, and a shorter *model token* ("e5-2680 v4") is pulled out of the key
for the fuzzy pass.
"""

import re

_NOISE = [
    r"\(r\)",
    r"\(tm\)",
    "®",
    "™",
    r"@\s*[\d.]+\s*ghz",
    r"\b[\d.]+\s*ghz\b",
    r"\b\d+[- ]cores?\b",
    r"\bwith radeon( vega)?( graphics)?\b",
    r"\bcpu\b",
    r"\bprocessors?\b",
    r"\bintel\b",
    r"\bamd\b",
]

# Model-number patterns, most specific first. Each yields the token used to
# match a listing against the catalog when the full key does not match.
_TOKENS = [
    # Xeon E3/E5/E7, versioned: e5-2680 v4. A bare number is v1.
    re.compile(r"\b(e[357]-\d{4}[a-z]{0,2})(?: (v\d))?\b"),
    # Xeon Scalable: gold 6148, platinum 8180m.
    re.compile(r"\b((?:platinum|gold|silver|bronze) \d{4}[a-z]{0,2})\b"),
    # Xeon W / D / E (post-2017): w-2145, d-1541, e-2244g.
    re.compile(r"\b([wde]-\d{4,5}[a-z]{0,2})\b"),
    # Older Xeon: x5650, e5645, l5640, w3680.
    re.compile(r"\b([xewl]\d{4}[a-z]?)\b"),
    # Xeon 6 / Xeon Max: 6980p, 6710e. Only after "xeon".
    re.compile(r"\bxeon (\d{4}[a-z]{0,2})\b"),
    # EPYC: epyc 7551p, epyc 9374f.
    re.compile(r"\b(epyc \d{4}[a-z]{0,2})\b"),
    # Ryzen / Threadripper: 5700g, 7970x, threadripper pro 5995wx, ryzen 7 pro 5750ge.
    re.compile(r"\b(?:ryzen|threadripper)(?: \d)?(?: pro)?(?: \d)? (\d{4,5}[a-z0-9]{0,3})\b"),
    # Intel Core: i7-4770, i9-12900k.
    re.compile(r"\b(i[3579]-\d{4,5}[a-z]{0,3})\b"),
]


def normalize(name: str) -> str:
    """Fold a CPU name to its catalog key."""
    s = name.lower()
    # Multi-part disclosures ("Xeon 8180, Xeon 8180M") are keyed on the first.
    s = s.split(",")[0]
    for pat in _NOISE:
        s = re.sub(pat, " ", s)
    s = " ".join(s.split())
    s = re.sub(r"\bcore (i[3579])\b", r"\1", s)
    s = re.sub(r"\b(i[3579]) (\d{4})", r"\1-\2", s)
    s = re.sub(r"\b(e[357]) (\d{4})", r"\1-\2", s)
    # "e5-2680v4" -> "e5-2680 v4"; "E5-2670 0" is Intel's own spelling of v1.
    s = re.sub(r"(\d)v(\d)\b", r"\1 v\2", s)
    s = re.sub(r"\b(e[357]-\d{4}[a-z]{0,2}) (?:0|v1)\b", r"\1", s)
    s = re.sub(r"[^a-z0-9 -]+", " ", s)
    return " ".join(s.split()).strip(" -")


def model_token(key: str) -> str | None:
    """The distinguishing model number in a normalized key, or None."""
    for pat in _TOKENS:
        m = pat.search(key)
        if m:
            return " ".join(g for g in m.groups() if g)
    return None


def family_pattern(text: str) -> re.Pattern | None:
    """A regex over model tokens for wildcard spellings like "E5-26xx v3".

    Sellers write "x", "*" or "?" for digits they don't know or won't commit
    to. Returns None if the text carries no wildcard.
    """
    key = normalize(text.replace("*", "x").replace("?", "x"))
    m = re.search(r"\b(e[357]-\d{0,3}x+[a-z]{0,2})(?: (v\d))?\b", key)
    if not m:
        return None
    body = re.escape(m.group(1)).replace("x", r"\d")
    version = rf" {m.group(2)}" if m.group(2) else ""
    return re.compile(rf"^{body}{version}$")
