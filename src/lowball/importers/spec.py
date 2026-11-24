"""Build a CPU catalog bundle from SPEC's public result dumps.

Three dumps, all served as CSV by spec.org's result browser:

- CINT2017 rate — modern parts (Skylake-SP onward, EPYC). Score: 502.gcc_r base.
- CINT2006 rate — the used-server market (Xeon 5500 through E5 v4). Score:
  403.gcc base, bridged onto the 2017 scale (see `_bridge`).
- SPECpower_ssj2008 — measured wall watts at active idle and 100% load.

gcc is the compile-shaped subtest in both suites, which is the closest thing
SPEC publishes to a Bazel action. Rate scores are divided by chip count so a
catalog entry describes one socket.
"""

import csv
import json
import math
import re
import statistics
import urllib.request
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from pathlib import Path

from lowball.names import normalize

SOURCES = {
    "rint2017": "https://www.spec.org/cgi-bin/osgresults?conf=rint2017;op=dump;format=csvdump",
    "rint2006": "https://www.spec.org/cgi-bin/osgresults?conf=rint2006;op=dump;format=csvdump",
    "power": "https://www.spec.org/cgi-bin/osgresults?conf=power_ssj2008;op=dump;format=csvdump",
}

# Log-space spread assumed for a part with a single published result. Vendor
# tuning alone moves SPEC rate results by several percent between disclosures.
SINGLE_RESULT_SD = 0.10
MIN_SD = 0.03
# Power samples kept per CPU; enough to carry the spread, small enough to ship.
MAX_POWER_SAMPLES = 24


def fetch(name: str, dest: Path) -> Path:
    """Download one SPEC dump to `dest`."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(SOURCES[name], timeout=300) as resp:
        dest.write_bytes(resp.read())
    return dest


def read_rows(path: Path) -> Iterator[dict[str, str]]:
    """SPEC dumps are latin-1 with stray whitespace and tabs in the headers."""
    with open(path, newline="", encoding="latin-1") as fh:
        reader = csv.reader(fh)
        header = [h.strip() for h in next(reader)]
        for row in reader:
            yield dict(zip(header, (c.strip() for c in row)))


def _float(s: str | None) -> float | None:
    try:
        v = float(s)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _int(s: str | None) -> int | None:
    v = _float(s)
    return int(v) if v else None


def _year(s: str | None) -> int | None:
    m = re.search(r"(19|20)\d\d", s or "")
    return int(m.group(0)) if m else None


def _log_stats(values: list[float]) -> dict:
    """Median and a robust spread (MAD scaled to sigma) in log space."""
    logs = [math.log(v) for v in values]
    mu = statistics.median(logs)
    if len(logs) == 1:
        sd = SINGLE_RESULT_SD
    else:
        mad = statistics.median(abs(x - mu) for x in logs)
        sd = max(1.4826 * mad, MIN_SD)
        # Few results understate spread; widen toward the single-result prior.
        if len(logs) < 5:
            sd = max(sd, SINGLE_RESULT_SD / math.sqrt(len(logs)))
    return {"mu": round(mu, 5), "sd": round(sd, 5), "n": len(logs)}


class _Acc:
    """Everything observed about one CPU key across the three dumps."""

    def __init__(self):
        self.names = Counter()
        self.cores = Counter()
        self.tpc = 1
        self.years = []
        self.gcc17 = []
        self.gcc06 = []
        self.power = []

    def see(self, row: dict, cores_per_chip: int | None, year: int | None):
        self.names[row["Processor"].split(",")[0].strip()] += 1
        if cores_per_chip:
            self.cores[cores_per_chip] += 1
        tpc = _int(row.get("# Threads Per Core") or row.get("# Enabled Threads Per Core"))
        self.tpc = max(self.tpc, tpc or 1)
        if year:
            self.years.append(year)


def _cores_per_chip(row: dict) -> int | None:
    cpc = _int(row.get("# Cores Per Chip"))
    if cpc:
        return cpc
    cores, chips = _int(row.get("# Cores")), _int(row.get("# Chips"))
    return cores // chips if cores and chips else None


def _accumulate(acc: dict[str, _Acc], rows: Iterable[dict], field: str, sink: str):
    for row in rows:
        chips = _int(row.get("# Chips"))
        score = _float(row.get(field))
        if not chips or not score or not row.get("Processor"):
            continue
        a = acc[normalize(row["Processor"])]
        a.see(row, _cores_per_chip(row), _year(row.get("HW Avail")))
        getattr(a, sink).append(score / chips)


def _accumulate_power(acc: dict[str, _Acc], rows: Iterable[dict]):
    for row in rows:
        chips = _int(row.get("# Chips"))
        nodes = _int(row.get("Nodes")) or 1
        idle = _float(row.get("Average watts @ active idle"))
        load = _float(row.get("Average watts @ 100% of target load"))
        if not chips or not idle or not load or load <= idle or not row.get("Processor"):
            continue
        a = acc[normalize(row["Processor"])]
        a.see(row, _cores_per_chip(row), _year(row.get("HW Avail")))
        # Multi-node results report the whole chassis; fold to one node.
        a.power.append([chips // nodes or 1, round(idle / nodes, 1), round(load / nodes, 1)])


def _bridge(acc: dict[str, _Acc]) -> dict:
    """Fit log(gcc_r 2017) - log(gcc 2006) over parts published in both suites."""
    diffs = [
        statistics.median(math.log(v) for v in a.gcc17) - statistics.median(math.log(v) for v in a.gcc06)
        for a in acc.values()
        if a.gcc17 and a.gcc06
    ]
    if not diffs:
        raise ValueError("no CPU appears in both CINT2006 and CINT2017; cannot bridge")
    mu = statistics.median(diffs)
    mad = statistics.median(abs(d - mu) for d in diffs)
    return {"mu": round(mu, 5), "sd": round(max(1.4826 * mad, MIN_SD), 5), "n": len(diffs)}


def _power_model(acc: dict[str, _Acc]) -> dict:
    """Per-year fallback for CPUs with no SPECpower result of their own.

    Two quantities, both in log space, binned by hardware-availability year:
    idle watts per socket, and the load-minus-idle delta per core.
    """
    by_year = defaultdict(lambda: {"idle": [], "delta": []})
    for a in acc.values():
        if not a.power or not a.cores or not a.years:
            continue
        cores = a.cores.most_common(1)[0][0]
        year = min(a.years)
        for chips, idle, load in a.power:
            by_year[year]["idle"].append(idle / chips)
            by_year[year]["delta"].append((load - idle) / (chips * cores))
    return {
        str(y): {"idle_per_chip": _log_stats(v["idle"]), "delta_per_core": _log_stats(v["delta"])}
        for y, v in sorted(by_year.items())
        if len(v["idle"]) >= 3
    }


def build_catalog(rint2017: Iterable[dict], rint2006: Iterable[dict], power: Iterable[dict]) -> dict:
    acc: dict[str, _Acc] = defaultdict(_Acc)
    _accumulate(acc, rint2017, "502 Base", "gcc17")
    _accumulate(acc, rint2006, "403 Base", "gcc06")
    _accumulate_power(acc, power)
    bridge = _bridge(acc)

    cpus = {}
    for key, a in sorted(acc.items()):
        if not a.cores:
            continue
        cpus[key] = {
            "name": a.names.most_common(1)[0][0],
            "cores": (cores := a.cores.most_common(1)[0][0]),
            "threads": cores * a.tpc,
            "year": min(a.years) if a.years else None,
            "gcc": _gcc(a, bridge),
            "power": a.power[:MAX_POWER_SAMPLES] or None,
        }
    return {
        "units": "SPECrate2017 502.gcc_r base, per socket",
        "bridge_2006_to_2017": bridge,
        "power_model": _power_model(acc),
        "cpus": cpus,
    }


def _gcc(a: _Acc, bridge: dict) -> dict | None:
    """One per-socket score from whichever suites published the part.

    A part in both suites (common for E5 v4: one 2017 result, ninety 2006 ones)
    gets a precision-weighted mean. The spread is the tighter of the two, not
    the pooled one: the suites share vendor tuning, so they are not
    independent evidence and pooling would overstate confidence.
    """
    ests = []
    if a.gcc17:
        ests.append(_log_stats(a.gcc17) | {"basis": "cint2017"})
    if a.gcc06:
        s = _log_stats(a.gcc06)
        ests.append(
            {
                "mu": s["mu"] + bridge["mu"],
                "sd": math.hypot(s["sd"], bridge["sd"]),
                "n": s["n"],
                "basis": "cint2006",
            }
        )
    if not ests:
        return None
    if len(ests) == 1:
        e = ests[0]
        return {"mu": round(e["mu"], 5), "sd": round(e["sd"], 5), "n": e["n"], "basis": e["basis"]}
    w = [1 / e["sd"] ** 2 for e in ests]
    return {
        "mu": round(sum(wi * e["mu"] for wi, e in zip(w, ests)) / sum(w), 5),
        "sd": round(min(e["sd"] for e in ests), 5),
        "n": sum(e["n"] for e in ests),
        "basis": "+".join(e["basis"] for e in ests),
    }


def dumps(catalog: dict) -> str:
    """JSON with one CPU per line, so a regenerated bundle diffs readably."""
    compact = lambda v: json.dumps(v, sort_keys=True, separators=(",", ":"))  # noqa: E731
    head = {k: v for k, v in catalog.items() if k != "cpus"}
    lines = [f"  {compact(k)}: {compact(v)}" for k, v in sorted(head.items())]
    cpus = [f"    {compact(k)}: {compact(v)}" for k, v in sorted(catalog["cpus"].items())]
    return "{\n" + ",\n".join(lines) + ',\n  "cpus": {\n' + ",\n".join(cpus) + "\n  }\n}\n"
