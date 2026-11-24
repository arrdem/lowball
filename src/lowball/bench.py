"""A fixed C compile workload, timed at full occupancy.

Standalone on purpose (stdlib only, no lowball imports) so it runs anywhere
there is a `cc` and a python3, including a build node over ssh:

    ssh root@node python3 - --json < projects/lowball/src/lowball/bench.py

The workload is generated deterministically, so every machine compiles the
same bytes. Throughput is compiles per second with `--jobs` (default: every
logical CPU) compiles in flight, which is what a fully admitted Bazel worker
looks like. One single-job pass is also timed, for per-core speed.
"""

import argparse
import json
import os
import platform
import shutil
import statistics
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

FUNCTIONS = 120


def source(seed: int) -> str:
    """One translation unit with enough control flow to keep -O2 busy."""
    out = ["#include <stdint.h>", "#include <string.h>", "typedef struct { int64_t a, b; double c; } rec;"]
    for i in range(FUNCTIONS):
        k = seed * 7919 + i
        out.append(
            f"""
static int64_t f{i}(rec *r, int n) {{
  int64_t acc = {k % 97};
  for (int j = 0; j < n; j++) {{
    switch ((j + {k % 13}) % 5) {{
      case 0: acc += r[j].a * {k % 31 + 1}; break;
      case 1: acc ^= r[j].b << {k % 7}; break;
      case 2: acc -= (int64_t)(r[j].c * {k % 11 + 1}.5); break;
      case 3: if (r[j].a > acc) acc = r[j].a - {k % 17}; break;
      default: acc = acc * 31 + (r[j].b & {k % 255});
    }}
  }}
  return acc;
}}"""
        )
    calls = " + ".join(f"f{i}(r, n)" for i in range(FUNCTIONS))
    out.append(f"int64_t entry{seed}(rec *r, int n) {{ return {calls}; }}")
    return "\n".join(out)


def _compile(cc: str, src: Path) -> None:
    subprocess.run([cc, "-O2", "-c", str(src), "-o", str(src.with_suffix(".o"))], check=True)


def run(jobs: int, files_per_job: int = 4, rounds: int = 3, cc: str | None = None) -> dict:
    cc = cc or shutil.which("cc") or shutil.which("gcc")
    if not cc:
        raise SystemExit("no C compiler (cc/gcc) on PATH")
    version = subprocess.run([cc, "--version"], capture_output=True, text=True).stdout.splitlines()[0]
    with tempfile.TemporaryDirectory(prefix="lowball-bench-") as tmp:
        srcs = []
        for i in range(jobs * files_per_job):
            p = Path(tmp) / f"tu{i}.c"
            p.write_text(source(i))
            srcs.append(p)

        t = time.perf_counter()
        _compile(cc, srcs[0])
        single = time.perf_counter() - t

        walls = []
        for _ in range(rounds):
            t = time.perf_counter()
            with ThreadPoolExecutor(jobs) as pool:
                list(pool.map(lambda s: _compile(cc, s), srcs))
            walls.append(time.perf_counter() - t)
    wall = statistics.median(walls)
    return {
        "host": platform.node(),
        "cc": version,
        "jobs": jobs,
        "compiles": len(srcs),
        "single_compile_s": round(single, 3),
        "wall_s": [round(w, 3) for w in walls],
        "compiles_per_s": round(len(srcs) / wall, 3),
        "loadavg_after": os.getloadavg(),
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    ap.add_argument("--rounds", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    print(f"load before: {os.getloadavg()}", flush=True) if not args.json else None
    result = run(args.jobs, rounds=args.rounds)
    print(json.dumps(result) if args.json else json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
