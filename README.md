# lowball

Moneyball for secondhand compute. lowball takes what an eBay listing says a
machine is, and answers: how many of our CI nodes is this worth, what does
that cost in dollars, and what does it cost in watts?

The unit is the **fleet-node equivalent (FNE)**: the Bazel compile throughput
of one of our five Ryzen 7 5700G build workers. Every appraisal is a P10/P50/P90
interval, never a point estimate.

```
$ bazel run //projects/lowball -- appraise r730.json
  FNE 1.71 / 2.05 / 2.45      28 slots, CPU-bound
  watts idle 108, load 304    (year-model)
  capex $410 -> $200/FNE      W/FNE 148 (fleet: 105)
```

## Pipeline

1. **Scrape** — the browser extension (later PR) captures listing pages
   passively while you browse. eBay is never crawled.
2. **Extract** — a local LLM fills a build-sheet JSON schema, quoting the
   listing text for each field. It never produces performance numbers.
3. **Resolve** — `Catalog.resolve` maps the CPU text onto catalog entries:
   exact key, model number, model number up to a P/F suffix, or a wildcard
   family ("E5-26xx v3" -> every match, weighted evenly).
4. **Appraise** — `score.appraise` runs a Monte Carlo over every uncertain
   input at once (see `score.py`'s docstring) and prices the listing "made
   whole": enough RAM for every CPU slot, plus a scratch SSD if none is listed.

## Where the numbers come from

| Quantity | Source | Notes |
|---|---|---|
| Compile throughput | SPECrate2017 **502.gcc_r** base, per socket | Modern servers (Skylake-SP onward, EPYC). |
| ... older parts | SPECrate2006 **403.gcc** base, bridged to the 2017 scale | The used-Xeon market (X5600 through E5 v4). The bridge is fitted over ~100 parts published in both suites; its spread is carried into every bridged score. |
| Wall power | SPECpower_ssj2008 idle / 100% watts | Tuned, stripped systems: scaled by the used-server bias priors in the fleet file. Fallback: a per-year model fitted over the same data. |
| Desktop parts | `src/lowball/extras.toml` proxies | SPEC barely covers desktops: neither our 5700G nor bignode's 7970X has a result. A proxy is a scale on a part SPEC did publish, with its own spread. |
| Our fleet | `src/lowball/fleets/tirefire.toml` | Read off the machines on 2026-11-23. Also carries the economics and slotting assumptions. |

Uncertainty is correlated where it should be: a candidate and the anchor that
share a catalog entry (or a proxy base) share its error within each draw, so
the fleet node scores exactly 1.00 FNE against itself.

**Known gaps.** Desktop CPUs outside `extras.toml` do not resolve; they are
flagged, not guessed. Every value marked `prior` in the fleet and extras files
is an estimate awaiting measurement — notably the anchor (5700G ~ 0.88 x 5800X)
and the power bias multipliers.

## Rebuilding the catalog

```sh
bazel run //projects/lowball -- import-spec --fetch \
    --raw $PWD/.tmp/spec --out $PWD/projects/lowball/src/lowball/bundles/spec-YYYY-MM/cpus.json
```

then point `catalog.DEFAULT_BUNDLE` at the new bundle. Bundles are kept side by
side so an appraisal can be reproduced against the catalog it was made with.

## CLI

- `lowball resolve "2x Xeon E5-2680 v4"` — how a CPU name maps onto the catalog.
- `lowball appraise sheet.json [--price N --shipping N]` — appraise a build sheet.
- `lowball fleet` — appraise our own nodes; a sanity check on the anchor.
- `lowball import-spec` — rebuild a catalog bundle.
