"""The local service the browser extension talks to.

- POST /capture/item    a listing page (+ its description iframe): parse,
                        extract (LLM, cached by listing text), appraise, store.
- POST /capture/search  a search-results page: a quick title-only appraisal
                        per card, no LLM, so cards can be annotated in place.
- GET  /api/board       every listing seen, lowest TCO per FNE first.
- GET  /                the same, as a page.

It binds to localhost and has no auth: it holds nothing but pages you have
already looked at.
"""

import html
from dataclasses import dataclass

import httpx
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route

from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import Catalog
from lowball.extract import LlmConfig, extract
from lowball.listing import Listing, parse_item, parse_search, sheet_from_title
from lowball.score import appraise, benchmark_tcos, reference
from lowball.store import Store, text_sha


@dataclass
class Ctx:
    store: Store
    catalog: Catalog
    fleet: Fleet
    llm: LlmConfig
    client: httpx.AsyncClient
    benchmarks: dict

    @property
    def default_benchmark(self) -> str | None:
        return next(iter(self.benchmarks), None)


def best_tco(a: dict) -> float | None:
    """The cheaper valuation's three-year cost per FNE (P50), from an appraisal dict."""
    tcos = [(a.get(k) or {}).get("p50") for k in ("tco_per_fne", "tco_per_fne_as_listed")]
    tcos = [t for t in tcos if t is not None]
    return min(tcos) if tcos else None


def _brief(a: dict, bench: str | None, price: float | None) -> dict:
    """The subset of an appraisal a card annotation needs."""
    pick = lambda k: (a.get(k) or {}).get("p50")  # noqa: E731
    ceiling = (a.get("ceilings") or {}).get(bench) if bench else None
    return {
        "fne": a.get("fne"),
        "slots": pick("cpu_slots"),
        "slots_as_listed": pick("slots_as_listed"),
        "fne_per_slot": pick("fne_per_slot"),
        "usd_per_slot": pick("usd_per_slot"),
        "usd_per_fne": pick("usd_per_fne"),
        "tco_per_fne": best_tco(a),
        "watts_per_fne": pick("watts_per_fne"),
        "price": price,
        "ceiling": ceiling and ceiling["usd"],
        "benchmark": bench,
        "flags": a.get("flags", []),
        "cpu": [c["name"] for c in a.get("resolution", {}).get("candidates", [])][:3],
    }


async def capture_item(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    body = await request.json()
    listing: Listing = parse_item(body["html"], body.get("url"), body.get("description_html"))
    text = listing.prompt_text()
    sha = text_sha(text)
    cached = await run_in_threadpool(ctx.store.cached_sheet, sha, ctx.llm.model)
    if cached:
        sheet, warnings = BuildSheet.from_dict(cached[0]), cached[1]
    else:
        try:
            sheet, warnings = await extract(text, ctx.llm, ctx.client)
        except (httpx.HTTPError, ValueError, KeyError) as e:
            return JSONResponse({"error": f"extraction failed: {e}", "listing": listing.to_dict()}, status_code=502)
    result = appraise(sheet, listing.offer(), ctx.catalog, ctx.fleet, benchmarks=ctx.benchmarks).to_dict()
    result["flags"] = warnings + result["flags"]
    await run_in_threadpool(
        ctx.store.add,
        "item",
        listing.to_dict(),
        result,
        sheet=sheet.to_dict(),
        warnings=warnings,
        html=body["html"],
        description_html=body.get("description_html"),
        sha=sha,
        model=ctx.llm.model,
    )
    return JSONResponse(
        {
            "listing": listing.to_dict(),
            "sheet": sheet.to_dict(),
            "appraisal": result,
            "benchmark": ctx.default_benchmark,
            "benchmarks": ctx.benchmarks,
        }
    )


def _appraise_cards(ctx: Ctx, page: str) -> dict:
    out = {}
    for card in parse_search(page):
        offer = Offer(
            price_usd=card.price_usd,
            shipping_usd=card.shipping_usd,
            seller_feedback=card.seller_feedback,
            seller_positive_pct=card.seller_positive_pct,
            url=card.url,
            title=card.title,
        )
        a = appraise(
            sheet_from_title(card.title), offer, ctx.catalog, ctx.fleet, samples=1000, benchmarks=ctx.benchmarks
        )
        if not a.scored:
            continue
        d = a.to_dict()
        ctx.store.add("card", {"item_id": card.item_id, "url": card.url, "title": card.title, **offer.to_dict()}, d)
        out[card.item_id] = _brief(d, ctx.default_benchmark, card.price_usd)
    return out


async def capture_search(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    body = await request.json()
    return JSONResponse({"items": await run_in_threadpool(_appraise_cards, ctx, body["html"])})


async def board_api(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    return JSONResponse({"reference": ctx.fleet.anchor, "listings": await run_in_threadpool(ctx.store.board)})


def _iv(v: dict | None, fmt: str = "{:.2f}") -> str:
    if not v:
        return "—"
    return f"{fmt.format(v['p50'])}<br><small>{fmt.format(v['p10'])}–{fmt.format(v['p90'])}</small>"


_PAGE = """<!doctype html><meta charset=utf-8><title>lowball</title>
<style>
body{{font:14px/1.4 system-ui,sans-serif;margin:2rem;color:#222}}
table{{border-collapse:collapse;width:100%}}
th,td{{padding:.35rem .5rem;border-bottom:1px solid #ddd;text-align:right;vertical-align:top}}
th:first-child,td:first-child,td.flags{{text-align:left}}
small{{color:#777;white-space:nowrap}} .k{{color:#999;font-size:12px}}
.flags{{color:#a40;font-size:12px;width:26%}} tr.ref td{{background:#f4f6f8}}
.under{{color:#1a7f37;font-weight:600}} .over{{color:#a40}}
ul.bench{{margin:.3rem 0 1rem;padding-left:1.2rem}}
</style>
<h1>lowball</h1>
<p>Every listing you have browsed, lowest three-year cost per fleet-node equivalent (FNE)
first, in whichever is cheaper: the listing as it ships, or made whole. Power at ${kwh}/kWh
and {duty:.0%} duty. Intervals are P10–P90. A <b>ceiling</b> is the price that ties
<b>{bench_label}</b>; green is under it.</p>
<ul class=bench>{benches}</ul>
<table><tr><th>listing</th><th>price</th><th>ceiling</th><th>FNE</th><th>slots<br><small>FNE/slot</small></th>
<th>$/slot</th><th>W/FNE</th><th>TCO/FNE</th><th>flags</th></tr>
<tr class=ref><td>fleet node: {cpu} <span class=k>reference</span></td><td>—</td><td>—</td><td>1.00</td>
<td>{anchor_slots}<br><small>{anchor_per_slot:.3f}</small></td><td>—</td><td>{w:.0f}</td><td>—</td><td class=flags></td></tr>
{rows}</table>"""


def _money(v: float | None) -> str:
    return "—" if v is None else f"${v:,.0f}"


async def board_page(request: Request) -> HTMLResponse:
    ctx: Ctx = request.app.state.ctx
    bench = ctx.default_benchmark
    rows = []
    for e in await run_in_threadpool(ctx.store.board):
        a, li = e["appraisal"], e["listing"]
        price = li.get("price_usd")
        ship = li.get("shipping_usd")
        ceiling = (a.get("ceilings") or {}).get(bench, {}).get("usd") if bench else None
        verdict = "" if price is None or ceiling is None else ("under" if price <= ceiling else "over")
        slots = (a.get("cpu_slots") or {}).get("p50")
        listed = (a.get("slots_as_listed") or {}).get("p50")
        rows.append(
            "<tr><td><a href='{url}'>{title}</a> <span class=k>{kind}</span></td><td>{price}</td>"
            "<td class={verdict}>{ceiling}</td><td>{fne}</td><td>{slots}<br><small>{per_slot}</small></td>"
            "<td>{usd_slot}</td><td>{w}</td><td>{tco}</td><td class=flags>{flags}</td></tr>".format(
                url=html.escape(li.get("url") or "#"),
                title=html.escape(li.get("title") or e["item_id"] or "?"),
                kind=e["kind"],
                price=_money(price) + (f" +${ship:,.0f}" if ship else ""),
                verdict=verdict,
                ceiling=_money(ceiling),
                fne=_iv(a.get("fne"))
                + (
                    f"<br><small>{a['fne_as_listed']['p50']:.2f} as listed</small>"
                    if listed is not None and slots is not None and listed < slots and a.get("fne_as_listed")
                    else ""
                ),
                slots="—"
                if slots is None
                else (f"{listed:g} of {slots:g}" if listed is not None and listed < slots else f"{slots:g}"),
                per_slot=f"{(a.get('fne_per_slot') or {}).get('p50', 0):.3f}",
                usd_slot=_money((a.get("usd_per_slot") or {}).get("p50")),
                w=_iv(a.get("watts_per_fne"), "{:.0f}"),
                tco=_money(best_tco(a)),
                flags="<br>".join(html.escape(f) for f in a.get("flags", [])),
            )
        )
    ref = reference(ctx.fleet)
    benches = "".join(
        f"<li><b>{html.escape(n)}</b>: {html.escape(b['label'])} at {_money(b['price_usd'])} → "
        f"{_money(b['tco_per_fne'])} per FNE over {ref['horizon_years']} years</li>"
        for n, b in ctx.benchmarks.items()
    )
    anchor_slots = ctx.fleet.anchor.get("slots", 8)
    return HTMLResponse(
        _PAGE.format(
            cpu=html.escape(ref["cpu"]),
            w=ref["watts_load"],
            kwh=ref["usd_per_kwh"],
            duty=ref["duty_cycle"],
            bench_label=html.escape(ctx.benchmarks[bench]["label"]) if bench else "no benchmark",
            benches=benches,
            anchor_slots=anchor_slots,
            anchor_per_slot=1 / anchor_slots,
            rows="\n".join(rows),
        )
    )


def create_app(store: Store, catalog: Catalog, fleet: Fleet, llm: LlmConfig, client: httpx.AsyncClient | None = None):
    app = Starlette(
        routes=[
            Route("/capture/item", capture_item, methods=["POST"]),
            Route("/capture/search", capture_search, methods=["POST"]),
            Route("/api/board", board_api),
            Route("/", board_page),
        ]
    )
    app.state.ctx = Ctx(store, catalog, fleet, llm, client or httpx.AsyncClient(), benchmark_tcos(catalog, fleet))
    return app
