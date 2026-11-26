# lowball

Moneyball for secondhand compute. lowball takes what an eBay listing says a
machine is, and answers: how many of our CI nodes is this worth, what does
that cost in dollars, and what does it cost in watts?

The unit is the **fleet-node equivalent (FNE)**: the Bazel compile throughput
of one of our five Ryzen 7 5700G build workers. Every appraisal is a P10/P50/P90
interval, never a point estimate.

```
$ bazel run //projects/lowball -- appraise optiplex-3060.json
  FNE 0.70 (0.58-0.84)      6 slots at 0.116 FNE each, $78/slot
  3-year cost per FNE $983  ceiling vs sff-plus: $233 (asking $436)
```

## Pipeline

1. **Scrape** — the Firefox extension (`extension/`) captures listing and
   search pages passively while you browse. eBay is never crawled, and the
   extension makes no request to eBay of its own.
2. **Extract** — a local LLM fills a build-sheet JSON schema, quoting the
   listing text for each field; unquoted fields are dropped. It never
   produces performance numbers.
3. **Resolve** — `Catalog.resolve` maps the CPU text onto catalog entries:
   exact key, model number, model number up to a P/F suffix, or a wildcard
   family ("E5-26xx v3" -> every match, weighted evenly).
4. **Appraise** — `score.appraise` runs a Monte Carlo over every uncertain
   input at once (see `score.py`'s docstring) and values the listing two ways:
   **made whole** (enough RAM for every CPU slot, a scratch SSD if none is
   listed, a 2.5 GbE card if its NIC is slower than the fleet's) and **as
   listed** (the RAM it ships with). Whichever is cheaper per FNE is the one
   the board ranks on.
5. **Price** — each listing gets a **bid ceiling** per benchmark machine: the
   price at which its three-year cost per FNE ties that benchmark's.

## Slots, and why fewer can be faster

A Bazel slot is an action holding about two hardware threads and 3.8 GiB.
Throughput is not linear in slots on an SMT machine: once every core is busy,
the next thread is a sibling worth only a fraction of a core. `slot_capacity`
models that with one measured constant, `smt_yield = 0.16` in the fleet file:
when `241f1ea3` doubled the fleet from 4 to 8 slots, its throughput rose only
1.16x (bignode, unchanged at 16 slots, was the control). So a box whose RAM
holds 8 of its 12 possible slots keeps far more than 8/12 of its throughput,
and a policy cap (`max_slots`, bignode's 16) is scored the same way. Checked
independently: bignode at 16 slots models at 4.46 FNE against 4.37 measured.

Every appraisal reports slots, **FNE per slot** (a fleet node's is 0.125) and
**$ per slot**. Slot speed matters as much as slot count: slow slots stretch
the critical path and push tests toward their timeouts.

## Benchmarks and bid ceilings

`[[benchmark]]` entries in the fleet file are real machines at real prices.
Each is appraised with the same model as any listing, and every listing gets a
ceiling against each; the first is the board's default. Today:

| benchmark | machine | 3-year cost per FNE |
|---|---|---:|
| `sff-plus` (default) | OptiPlex SFF Plus 7010, i7-13700, 32 GB DDR5, $1,061 | ~$690 |
| `e-waste-10th` | OptiPlex 7080 SFF, i7-10700, 16 GB, $230 | ~$629 |
| `5700g-mini` | MSI PRO DP20ZA, Ryzen 7 5700G, 16 GB, $225 (a stale ask) | ~$518 |

A ceiling is computed in whichever valuation gives the higher price, and says
which. A sanity check of the arithmetic: the SFF Plus priced against itself
gets a ceiling of ~$1,064.

## Where the numbers come from

| Quantity | Source | Notes |
|---|---|---|
| Compile throughput | SPECrate2017 **502.gcc_r** base, per socket | Modern servers (Skylake-SP onward, EPYC). |
| ... older parts | SPECrate2006 **403.gcc** base, bridged to the 2017 scale | The used-Xeon market (X5600 through E5 v4). The bridge is fitted over ~100 parts published in both suites; its spread is carried into every bridged score. |
| Wall power | SPECpower_ssj2008 idle / 100% watts | Tuned, stripped systems: scaled by the used-server bias priors in the fleet file. Fallback: a per-year model fitted over the same data. |
| Desktop parts | `src/lowball/extras.toml` proxies | SPEC barely covers desktops: neither our 5700G nor bignode's 7970X has a result. A proxy is a scale on a part SPEC did publish, with its own spread. |
| Off-lease desktops | `extras.toml` proxies on same-die Xeons | 8th-13th gen i5/i7 (and their 35 W T parts) on Xeon E-21xx/22xx/23xx/24xx siblings; Ryzen PRO G/GE on the anchor's 5800X; derates documented in the file. A proxy may not shadow a published part or sit on another proxy. |
| RAM | fleet file `[topup]` | November 2026 used market: DDR4 ~$5.60/GB (desktop and registered alike), DDR5 ~$17/GB. |
| Our fleet | `src/lowball/fleets/tirefire.toml` | Read off the machines on 2026-11-23. Also carries the economics and slotting assumptions. |

Uncertainty is correlated where it should be: a candidate and the anchor that
share a catalog entry (or a proxy base) share its error within each draw, so
the fleet node scores exactly 1.00 FNE against itself.

**Known gaps.** Desktop CPUs outside `extras.toml` do not resolve; they are
flagged, not guessed. Every value marked `prior` in the fleet and extras files
is an estimate awaiting measurement — notably the anchor's place on the SPEC
scale (5700G ~ 0.88 x 5800X) and the power bias multipliers.

## Calibration

The model is checked against our own machines with two instruments
(`calibrate.py` explains why neither is enough alone):

- `lowball bench` times a fixed, generated C compile workload at full
  occupancy. It is stdlib-only, so it runs on a build node over ssh:
  `ssh root@NODE python3 - --json < projects/lowball/src/lowball/bench.py`.
- `lowball calibrate --prometheus http://prometheus:9090 --days 7` reads the
  cluster's Prometheus: each worker's speed as the median of *same-day*
  seconds-per-action ratios against the fleet (absolute times swing 4-5x with
  the day's workload mix), FNE as configured per node class, slot
  utilisation, outliers among identical siblings, and queue wait per
  scheduler class. Keep `--days` inside one slot configuration. Without
  Prometheus, `lowball calibrate DUMP...` does the per-worker part from
  bb_worker dumps (`curl http://<worker-pod-ip>:9980/metrics`).

Results are recorded under `[calibration]` in the fleet file, and
`test_bundle` holds the model to the measured bignode/fleet ratio. The first
calibration (2026-11-23) measured bignode at 5.2 FNE, against 3.7 from the
uncalibrated proxy, and found node-1 thermally throttling (95 C, ~45%
slower per action than its siblings).

Capacity is not only FNE. The fleet's slots are mostly idle (about a quarter
busy on average), but during bursts standard actions spend half their time
queued, and isolated actions, which run one per node, spend 90% of it queued.
Isolated capacity scales with node count, which FNE does not measure.

This calibrates ratios *within* the fleet. Where the anchor sits on the SPEC
scale, and so every candidate's FNE, still rests on the 5800X proxy prior;
benching a machine with a published SPEC part would pin it.

## Rebuilding the catalog

```sh
bazel run //projects/lowball -- import-spec --fetch \
    --raw $PWD/.tmp/spec --out $PWD/projects/lowball/src/lowball/bundles/spec-YYYY-MM/cpus.json
```

then point `catalog.DEFAULT_BUNDLE` at the new bundle. Bundles are kept side by
side so an appraisal can be reproduced against the catalog it was made with.

## Running it

```sh
bazel run //projects/lowball -- serve        # http://localhost:8790
```

`serve` is the local service the browser extension posts captures to, and
`http://localhost:8790/` is the board: every listing you have browsed, lowest
TCO per FNE first, with a fleet-node reference row. Captures live in
`~/.local/share/lowball/lowball.db`.

- **Full listing pages** are parsed (`listing.py`, JSON-LD first, then eBay's
  `x-`/`ux-` markup), sent to the LLM for a build sheet, grounded, appraised
  and stored. Extraction is cached on the exact listing text, so revisiting a
  page costs nothing.
- **Search pages** get a title-only appraisal per card (socket count and RAM
  from the title, CPU by model number) in milliseconds, with no LLM.

Extraction uses any OpenAI-compatible endpoint (`--llm-url`, default the local
llama-server on `:11434`; doorman works with `--llm-token-file`). The model's
output is schema-constrained, and every field must carry a verbatim quote from
the listing: `extract.ground()` drops fields whose quote isn't there. The
thinking budget defaults to 0 (`--reasoning-budget`): on qwen3.8 that was 3s
against 131s uncapped, with the same output, on the one listing measured.

The parser tests use synthetic pages written after eBay's markup, because eBay
refuses scripted fetches. Turn real captures into fixtures with
`lowball fixture <item-id> --out projects/lowball/tests/fixtures`.

## The Firefox extension

```sh
bazel build //projects/lowball/extension:xpi
```

Load `bazel-bin/projects/lowball/extension/lowball.xpi` (or the
`extension/manifest.json` directly) from `about:debugging` -> This Firefox ->
Load Temporary Add-on; a permanent install needs the xpi signed through AMO.
Firefox treats MV3 host permissions as opt-in: grant them under
about:addons -> lowball -> Permissions, or the content scripts will not run.
The service URL defaults to `http://localhost:8790` and is set in the
extension's options.

- On an **item page** it posts the page, plus the description frame's markup,
  to `lowball serve` and shows the appraisal in a corner panel. The
  description is read by a content script running *inside* the ebaydesc.com
  frame the page already loaded, never re-fetched.
- On a **search page** it posts the page and badges every card whose CPU the
  catalog knows: FNE, TCO/FNE, W/FNE. Badges tint only for seller or
  condition risks; hover for every flag.

## CLI

- `lowball resolve "2x Xeon E5-2680 v4"` — how a CPU name maps onto the catalog.
- `lowball appraise sheet.json [--price N --shipping N]` — appraise a build sheet.
- `lowball fleet` — appraise our own nodes (whole machine and at their configured slots) and the benchmarks.
- `lowball serve` — the capture service and board.
- `lowball fixture <item-id> --out DIR` — dump a captured page as a test fixture.
- `lowball bench` — time the compile workload on this machine.
- `lowball calibrate DUMP...` — compare workers from bb_worker metrics dumps.
- `lowball import-spec` — rebuild a catalog bundle.
