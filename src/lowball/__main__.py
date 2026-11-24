"""lowball — appraise secondhand hardware as Bazel workers."""

import json
import sys
from pathlib import Path

import click
import uvicorn

from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import DEFAULT_BUNDLE, Catalog
from lowball.extract import LlmConfig
from lowball.importers import spec
from lowball.score import appraise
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
    result = appraise(
        BuildSheet.from_dict(data.get("sheet", data)),
        offer,
        Catalog.load(ctx.obj["bundle"]),
        Fleet.load(ctx.obj["fleet"]),
    )
    _dump(result.to_dict())


@cli.command()
@click.pass_context
def fleet(ctx):
    """Appraise our own nodes: a sanity check on the anchor and the priors."""
    cat, fl = Catalog.load(ctx.obj["bundle"]), Fleet.load(ctx.obj["fleet"])
    for node in fl.nodes:
        if "cpu" not in node:
            click.echo(f"{node['name']:10} {node['role']:14} (no CPU on record)")
            continue
        sheet = BuildSheet(cpu=node["cpu"], cpu_count=node["sockets"], ram_gb=node["ram_gib"], drives=[])
        a = appraise(sheet, Offer(seller_feedback=10**6), cat, fl)
        click.echo(
            f"{node['name']:10} {node['role']:14} {node['cpu']:30} "
            f"FNE {a.fne.p10:5.2f} / {a.fne.p50:5.2f} / {a.fne.p90:5.2f}  "
            f"(x{len(node.get('hosts', [])) or 1}, {node.get('slots', '?')} slots configured)"
        )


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
@click.option("--llm-token-file", type=click.File(), help="Bearer token for the LLM endpoint (e.g. doorman).")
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
@click.argument("item_id")
@click.option(
    "--db", type=click.Path(path_type=Path, exists=True), default=Path.home() / ".local/share/lowball/lowball.db"
)
@click.option("--out", type=click.Path(file_okay=False, path_type=Path), required=True)
def fixture(item_id, db, out):
    """Dump a captured listing page as a parser test fixture."""
    page = Store(db).page(item_id)
    if page is None:
        raise click.ClickException(f"no full capture of item {item_id}")
    html, desc, url = page
    out.mkdir(parents=True, exist_ok=True)
    (out / f"item-{item_id}.html").write_text(html)
    if desc:
        (out / f"item-{item_id}.desc.html").write_text(desc)
    click.echo(f"wrote {out}/item-{item_id}.html ({url})", err=True)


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
