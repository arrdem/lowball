"""lowball — appraise secondhand hardware as Bazel workers."""

import json
import os
import sys
from pathlib import Path

import click
import uvicorn

from lowball import bench as bench_mod
from lowball import calibrate as cal
from lowball import fixtures
from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import DEFAULT_BUNDLE, Catalog
from lowball.extract import LlmConfig
from lowball.importers import spec
from lowball.score import appraise, benchmark_tcos, verdict
from lowball.server import create_app
from lowball.store import Store


def _dump(obj):
    click.echo(json.dumps(obj, indent=2))


@click.group()
@click.option("--bundle", default=DEFAULT_BUNDLE, show_default=True, help="Catalog bundle name.")
@click.option("--fleet", "fleet_name", default="tirefire", show_default=True, help="Fleet definition name.")
@click.pass_context
def cli(ctx, bundle, fleet_name):
    """Appraise secondhand hardware in fleet-node equivalents, dollars and watts."""
    ctx.obj = {"bundle": bundle, "fleet": fleet_name}


@cli.command()
@click.argument("text")
@click.pass_context
def resolve(ctx, text):
    """Show how a CPU name maps onto the catalog."""
    cat = Catalog.load(ctx.obj["bundle"])
    res = cat.resolve(text)
    out = res.to_dict()
    for c, d in zip((c for c, _ in res.candidates), out["candidates"]):
        d.update(cores=c.cores, threads=c.threads, gcc_per_socket=round(c.gcc.median, 1), basis=c.gcc.basis)
    _dump(out)


@cli.command(name="appraise")
@click.argument("sheet", type=click.File())
@click.option("--price", type=float, help="Listing price, USD.")
@click.option("--shipping", type=float, help="Shipping, USD.")
@click.pass_context
def appraise_cmd(ctx, sheet, price, shipping):
    """Appraise a build sheet (JSON; may carry an "offer" object)."""
    data = json.load(sheet)
    offer = Offer.from_dict(data.get("offer") or {})
    if price is not None:
        offer.price_usd = price
    if shipping is not None:
        offer.shipping_usd = shipping
    cat, fl = Catalog.load(ctx.obj["bundle"]), Fleet.load(ctx.obj["fleet"])
    result = appraise(BuildSheet.from_dict(data.get("sheet", data)), offer, cat, fl, benchmarks=benchmark_tcos(cat, fl))
    _dump(result.to_dict())


@cli.command()
@click.pass_context
def fleet(ctx):
    """Appraise our own nodes and the benchmarks: a sanity check on the anchor and the priors."""
    cat, fl = Catalog.load(ctx.obj["bundle"]), Fleet.load(ctx.obj["fleet"])
    for node in fl.nodes:
        if "cpu" not in node:
            click.echo(f"{node['name']:10} {node['role']:14} (no CPU on record)")
            continue
        sheet = BuildSheet(cpu=node["cpu"], cpu_count=node["sockets"], ram_gb=node["ram_gib"], drives=[])
        whole = appraise(sheet, Offer(seller_feedback=10**6), cat, fl)
        conf = appraise(sheet, Offer(seller_feedback=10**6), cat, fl, max_slots=node.get("slots"))
        click.echo(
            f"{node['name']:10} {node['role']:14} {node['cpu']:30} "
            f"FNE {whole.fne.p50:5.2f} whole machine, {conf.fne.p50:5.2f} at {node.get('slots', '?')} slots "
            f"(x{len(node.get('hosts', [])) or 1})"
        )
    click.echo("benchmarks (3-year cost per FNE):")
    for name, b in benchmark_tcos(cat, fl).items():
        click.echo(f"  {name:14} ${b['tco_per_fne']:7.0f}  {b['label']} at ${b['price_usd']:,.0f}")


@cli.command()
@click.option("--host", default="127.0.0.1", show_default=True)
@click.option("--port", default=8790, show_default=True, type=int)
@click.option(
    "--db",
    type=click.Path(path_type=Path),
    default=Path.home() / ".local/share/lowball/lowball.db",
    show_default=True,
)
@click.option("--llm-url", default=LlmConfig.base_url, show_default=True, help="OpenAI-compatible /v1 base URL.")
@click.option("--model", default=LlmConfig.model, show_default=True)
@click.option("--reasoning-budget", default=LlmConfig.reasoning_budget, show_default=True, type=int)
@click.option("--llm-token-file", type=click.File(), help="Bearer token for an authenticating LLM endpoint.")
@click.pass_context
def serve(ctx, host, port, db, llm_url, model, reasoning_budget, llm_token_file):
    """Run the local service the browser extension posts captures to."""
    llm = LlmConfig(
        base_url=llm_url,
        model=model,
        reasoning_budget=reasoning_budget,
        api_key=llm_token_file.read().strip() if llm_token_file else None,
    )
    app = create_app(Store(db), Catalog.load(ctx.obj["bundle"]), Fleet.load(ctx.obj["fleet"]), llm)
    uvicorn.run(app, host=host, port=port)


@cli.command()
@click.option(
    "--db", type=click.Path(path_type=Path, exists=True), default=Path.home() / ".local/share/lowball/lowball.db"
)
@click.option("--passed", is_flag=True, help="Include picks a later look rated a pass.")
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def picks(ctx, db, passed, as_json):
    """Every listing rated a buy or a risky buy, widest margin first."""
    store = Store(db)
    cat, fl = Catalog.load(ctx.obj["bundle"]), Fleet.load(ctx.obj["fleet"])
    bench = next(iter(benchmark_tcos(cat, fl)), None)
    floor = fl.slotting.get("min_slot_speed")
    store.backfill_picks(lambda li, a: verdict(a, li.get("price_usd"), bench, floor))
    rows = store.picks(include_passed=passed)
    if as_json:
        _dump(rows)
        return
    for p in rows:
        click.echo(
            f"{p['verdict']:5} ${p['price']:>7,.0f}  ceiling ${p['ceiling']:>7,.0f}  margin {p['margin']:>+6,.0f}  "
            f"{p['first_rated_at'][:10]}  {p['title']}\n      "
            + (f"{p['variation']} ({p['configs']})\n      " if p.get("variation") else "")
            + p["url"]
        )


@cli.command()
@click.argument("item")
@click.option(
    "--db", type=click.Path(path_type=Path, exists=True), default=Path.home() / ".local/share/lowball/lowball.db"
)
@click.option("--out", type=click.Path(file_okay=False, path_type=Path), required=True)
@click.option("--raw", is_flag=True, help="Write the whole captured page, session and all. Never commit one.")
def fixture(item, db, out, raw):
    """Write a captured listing page as a parser test fixture.

    ITEM is a lowball item id (an eBay item number, `bm-<uuid>` for Back
    Market) or the listing's URL. The page is reduced to what lowball's parser
    for its site reads, and refused if anything from your session survives.
    """
    iid = fixtures.item_id(item) if "://" in item else item
    if not iid:
        raise click.ClickException(f"not a listing lowball reads: {item}")
    store = Store(db)
    page = store.page(iid)
    if page is None and "://" in item and (found := store.item_at(item)):
        # A Newegg URL without `?Item=` names the product, not the offer a capture is keyed by.
        iid, page = found, store.page(found)
    if page is None:
        raise click.ClickException(f"no full capture of item {iid}; open its page with the extension running first")
    html, desc, url, captured_at = page
    stem = f"item-{iid}" if raw else fixtures.name(iid)
    if not raw:
        try:
            html, desc = fixtures.reduce_page(html, url, captured_at), fixtures.reduce_description(desc)
        except fixtures.SessionDataError as e:
            raise click.ClickException(f"{e}; not written") from e
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.html").write_text(html)
    if desc:
        (out / f"{stem}.desc.html").write_text(desc)
    click.echo(f"wrote {out}/{stem}.html ({url})", err=True)


@cli.command()
@click.option("--jobs", type=int, default=None, help="Compiles in flight (default: every logical CPU).")
@click.option("--rounds", type=int, default=3, show_default=True)
def bench(jobs, rounds):
    """Time a fixed C compile workload at full occupancy on this machine.

    To bench another machine, pipe the module over ssh instead:
    `ssh HOST python3 - --json < projects/lowball/src/lowball/bench.py`
    """
    _dump(bench_mod.run(jobs or os.cpu_count(), rounds=rounds))


@cli.command()
@click.argument("dumps", nargs=-1, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--prometheus", metavar="URL", help="Read the cluster's Prometheus instead of dumps.")
@click.option("--days", default=14, show_default=True, help="Prometheus window; keep it within one slot configuration.")
@click.pass_context
def calibrate(ctx, dumps, prometheus, days):
    """Compare build workers: speed per action, utilisation, queue wait.

    From Prometheus (`--prometheus http://prometheus:9090`), or from bb_worker
    metrics dumps (`curl http://<worker-pod>:9980/metrics`, one file per
    worker; the host is a `# node <host>` first line, else the file name).
    """
    fl = Fleet.load(ctx.obj["fleet"])
    if prometheus:
        prom = cal.Prometheus(prometheus)
        click.echo(f"per-action speed vs a {fl.anchor['name']} node, median of same-day ratios over {days} days")
        for c in cal.relative(cal.fetch_daily(prom, days), fl):
            click.echo(
                f"{c.node:10} {c.slots:3} slots  {c.ratio:5.2f}x time/action  {c.fne_as_configured:5.2f} FNE as configured"
            )
            for h in sorted(c.hosts, key=lambda h: h.ratio):
                mark = "  <-- slow vs its class" if h in c.outliers else ""
                click.echo(
                    f"    {h.host:14} {h.ratio:5.2f}x over {h.days:2} days  "
                    f"slots busy {h.utilisation:5.1%} mean, {h.peak_utilisation:5.1%} peak day{mark}"
                )
        click.echo("queue wait over busy hours")
        for q in cal.queue_wait(prom, days):
            click.echo(
                f"    {q.cls:10} {q.actions:9} actions  {q.queued_share:5.1%} of time queued  {q.mean_wait_s:6.1f}s mean wait"
            )
        return
    if not dumps:
        raise click.UsageError("give metrics dumps or --prometheus")
    workers = []
    for d in dumps:
        text = d.read_text()
        w = cal.parse(cal.host_of(d.stem, text), text)
        if w:
            workers.append(w)
    for c in cal.summarize(workers, fl):
        click.echo(
            f"{c.node:10} {c.slots:3} slots  {c.running_s:5.2f}s/action  {c.fne_as_configured:5.2f} FNE as configured"
        )
        for w in sorted(c.workers, key=lambda w: w.running_s):
            mark = "  <-- slow vs its class" if w in c.outliers else ""
            click.echo(f"    {w.host:14} {w.actions:8} actions  {w.running_s:5.2f}s{mark}")


@cli.command(name="import-spec")
@click.option(
    "--raw",
    type=click.Path(file_okay=False, path_type=Path),
    required=True,
    help="Directory holding rint2017.csv, rint2006.csv and power.csv.",
)
@click.option("--fetch", is_flag=True, help="Download the dumps from spec.org into --raw first.")
@click.option("--out", type=click.Path(path_type=Path), required=True, help="Where to write cpus.json.")
def import_spec(raw, fetch, out):
    """Build a catalog bundle from SPEC's CSV result dumps."""
    if fetch:
        for name in spec.SOURCES:
            click.echo(f"fetching {name}", err=True)
            spec.fetch(name, raw / f"{name}.csv")
    catalog = spec.build_catalog(*(spec.read_rows(raw / f"{n}.csv") for n in ("rint2017", "rint2006", "power")))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(spec.dumps(catalog))
    click.echo(f"wrote {len(catalog['cpus'])} CPUs to {out}", err=True)


def main():
    sys.exit(cli())


if __name__ == "__main__":
    main()
