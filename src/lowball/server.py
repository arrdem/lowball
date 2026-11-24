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
from lowball.score import appraise, reference
from lowball.store import Store, text_sha


@dataclass
class Ctx:
    store: Store
    catalog: Catalog
    fleet: Fleet
    llm: LlmConfig
    client: httpx.AsyncClient


def _brief(a: dict) -> dict:
    """The subset of an appraisal a card annotation needs."""
    pick = lambda k: (a.get(k) or {}).get("p50")  # noqa: E731
    return {
        "fne": a.get("fne"),
        "usd_per_fne": pick("usd_per_fne"),
        "tco_per_fne": pick("tco_per_fne"),
        "watts_per_fne": pick("watts_per_fne"),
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
    result = appraise(sheet, listing.offer(), ctx.catalog, ctx.fleet).to_dict()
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
    return JSONResponse({"listing": listing.to_dict(), "sheet": sheet.to_dict(), "appraisal": result})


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
        a = appraise(sheet_from_title(card.title), offer, ctx.catalog, ctx.fleet, samples=1000)
        if not a.scored:
            continue
        d = a.to_dict()
        ctx.store.add("card", {"item_id": card.item_id, "url": card.url, "title": card.title, **offer.to_dict()}, d)
        out[card.item_id] = _brief(d)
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
th:nth-child(1),td:nth-child(1),td:nth-child(8){{text-align:left}}
small{{color:#777;white-space:nowrap}} .k{{color:#999;font-size:12px}}
.flags{{color:#a40;font-size:12px;width:30%}} tr.ref td{{background:#f4f6f8}}
</style>
<h1>lowball</h1>
<p>Every listing you have browsed, lowest total cost of ownership per fleet-node
equivalent (FNE) first. Power at ${kwh}/kWh and {duty:.0%} duty; TCO over {years} years.
Intervals are P10–P90.</p>
<table><tr><th>listing</th><th>price</th><th>FNE</th><th>$/FNE</th><th>W/FNE</th>
<th>$/yr power</th><th>TCO/FNE</th><th>flags</th></tr>
<tr class=ref><td>fleet node: {cpu} <span class=k>reference</span></td><td>—</td><td>1.00</td>
<td>—</td><td>{w:.0f}</td><td>${yr:.0f}</td><td>—</td><td class=flags></td></tr>
{rows}</table>"""


async def board_page(request: Request) -> HTMLResponse:
    ctx: Ctx = request.app.state.ctx
    rows = []
    for e in await run_in_threadpool(ctx.store.board):
        a, li = e["appraisal"], e["listing"]
        price = li.get("price_usd")
        ship = li.get("shipping_usd")
        rows.append(
            "<tr><td><a href='{url}'>{title}</a> <span class=k>{kind}</span></td><td>{price}</td>"
            "<td>{fne}</td><td>{usd}</td><td>{w}</td><td>{yr}</td><td>{tco}</td>"
            "<td class=flags>{flags}</td></tr>".format(
                url=html.escape(li.get("url") or "#"),
                title=html.escape(li.get("title") or e["item_id"] or "?"),
                kind=e["kind"],
                price=(f"${price:,.0f}" if price is not None else "—") + (f" +${ship:,.0f}" if ship else ""),
                fne=_iv(a.get("fne")),
                usd=_iv(a.get("usd_per_fne"), "${:,.0f}"),
                w=_iv(a.get("watts_per_fne"), "{:.0f}"),
                yr=_iv(a.get("annual_power_usd"), "${:,.0f}"),
                tco=_iv(a.get("tco_per_fne"), "${:,.0f}"),
                flags="<br>".join(html.escape(f) for f in a.get("flags", [])),
            )
        )
    ref = reference(ctx.fleet)
    return HTMLResponse(
        _PAGE.format(
            cpu=html.escape(ref["cpu"]),
            w=ref["watts_load"],
            yr=ref["annual_power_usd"],
            kwh=ref["usd_per_kwh"],
            duty=ref["duty_cycle"],
            years=ref["horizon_years"],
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
    app.state.ctx = Ctx(store, catalog, fleet, llm, client or httpx.AsyncClient())
    return app
