import csv
import json
import math

from lowball.importers.spec import build_catalog, dumps, read_rows

R17 = ["Benchmark", "Processor", "# Cores", "# Chips", "# Enabled Threads Per Core", "HW Avail", "502 Base"]
R06 = ["Benchmark", "Processor", "# Cores", "# Chips", "# Cores Per Chip", "# Threads Per Core", "HW Avail", "403 Base"]
PW = [
    "Benchmark",
    "Nodes\t",
    "Processor ",
    "# Cores",
    "# Chips ",
    "# Cores Per Chip ",
    "# Threads Per Core",
    "HW Avail",
    "Average watts @ active idle\t",
    "Average watts @ 100% of target load\t",
]


def _write(path, header, rows):
    with open(path, "w", newline="", encoding="latin-1") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)
    return path


def test_build_catalog(tmp_path):
    r17 = _write(
        tmp_path / "r17.csv",
        R17,
        [
            ["CINT2017rate", "Intel Xeon Gold 6148", 40, 2, 2, "Jul-2017", 170.0],
            ["CINT2017rate", "Intel Xeon Gold 6148", 40, 2, 2, "Jul-2017", 172.0],
            ["CINT2017rate", "Intel Xeon E5-2680 v4", 28, 2, 2, "Mar-2016", 92.0],
        ],
    )
    r06 = _write(
        tmp_path / "r06.csv",
        R06,
        [
            # In both suites: these two set the 2006 -> 2017 bridge.
            ["CINT2006rate", "Intel Xeon Gold 6148", 40, 2, 20, 2, "Jul-2017", 1360.0],
            ["CINT2006rate", "Intel Xeon E5-2680 v4", 28, 2, 14, 2, "Mar-2016", 736.0],
            ["CINT2006rate", "Intel Xeon X5650", 12, 2, 6, 2, "Mar-2010", 240.0],
            ["CINT2006rate", "Intel Xeon X5650", 12, 2, 6, 2, "Mar-2010", ""],  # no score: skipped
        ],
    )
    pw = _write(
        tmp_path / "pw.csv",
        PW,
        [
            ["SPECpower_ssj2008", 1, "Intel Xeon X5650", 12, 2, 6, 2, "Mar-2010", 80.0, 280.0],
            ["SPECpower_ssj2008", 2, "Intel Xeon X5650", 24, 4, 6, 2, "Mar-2010", 160.0, 560.0],
        ],
    )
    cat = build_catalog(read_rows(r17), read_rows(r06), read_rows(pw))
    cpus = cat["cpus"]

    assert set(cpus) == {"xeon gold 6148", "xeon e5-2680 v4", "xeon x5650"}
    gold = cpus["xeon gold 6148"]
    assert (gold["cores"], gold["threads"], gold["year"]) == (20, 40, 2017)
    assert gold["gcc"]["basis"] == "cint2017+cint2006"

    # X5650 only exists in 2006: its score is carried onto the 2017 scale.
    x = cpus["xeon x5650"]
    assert x["gcc"]["basis"] == "cint2006"
    assert math.isclose(x["gcc"]["mu"], math.log(120.0) + cat["bridge_2006_to_2017"]["mu"], abs_tol=1e-4)
    assert cat["bridge_2006_to_2017"]["n"] == 2
    # Multi-node SPECpower results fold to one node.
    assert x["power"] == [[2, 80.0, 280.0], [2, 80.0, 280.0]]
    # The per-year fallback needs three samples in a year; two is too few.
    assert cat["power_model"] == {}


def test_dumps_round_trips_one_cpu_per_line(tmp_path):
    cat = {
        "units": "u",
        "bridge_2006_to_2017": {"mu": -2.0},
        "power_model": {},
        "cpus": {"b": {"x": 1}, "a": {"y": [1, 2]}},
    }
    text = dumps(cat)
    assert json.loads(text) == cat
    assert [line.split(":")[0].strip() for line in text.splitlines() if line.startswith("    ")] == ['"a"', '"b"']
