"""The local service the browser extension talks to.

- POST /capture/item    a listing page (+ its description iframe): parse,
                        extract (LLM, cached by listing text), appraise, store.
- POST /capture/search  a search-results page: a quick title-only appraisal
                        per card, no LLM, so cards can be annotated in place.
- GET  /api/board       every listing seen, lowest TCO per FNE first.
- GET  /                the same, as a page.
- GET  /api/picks       every listing rated a buy; /picks as a page.

It binds to localhost and has no auth: it holds nothing but pages you have
already looked at.
"""

import html
import re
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
from lowball.listing import Listing, parse_search, sheet_from_title
from lowball.pages import parse_page
from lowball.score import BUYS, appraise, benchmark_tcos, reference, slot_speed, verdict
from lowball.store import Store, text_sha
from lowball.variants import hedged, is_cpu_menu, overlay

# The extension version this service's responses are drawn for. The panel's
# wording lives in the extension, so a stale one shows old text with new
# numbers; it compares this against its own manifest and says so.
EXTENSION_VERSION = "0.5.0"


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

    @property
    def min_slot_speed(self) -> float | None:
        """Slots slower than this many fleet slots are never a buy (fleet `[slotting] min_slot_speed`)."""
        return self.fleet.slotting.get("min_slot_speed")


def best_tco(a: dict) -> float | None:
    """The cheaper valuation's three-year cost per FNE (P50), from an appraisal dict."""
    tcos = [(a.get(k) or {}).get("p50") for k in ("tco_per_fne", "tco_per_fne_as_listed")]
    tcos = [t for t in tcos if t is not None]
    return min(tcos) if tcos else None


def _brief(a: dict, bench: str | None, price: float | None, floor: float | None = None) -> dict:
    """The subset of an appraisal a card annotation needs."""
    pick = lambda k: (a.get(k) or {}).get("p50")  # noqa: E731
    ceiling = (a.get("ceilings") or {}).get(bench) if bench else None
    return {
        "fne": a.get("fne"),
        "slots": pick("cpu_slots"),
        "slots_as_listed": pick("slots_as_listed"),
        "fne_per_slot": pick("fne_per_slot"),
        "slot_speed": slot_speed(a),
        "usd_per_slot": pick("usd_per_slot"),
        "usd_per_fne": pick("usd_per_fne"),
        "tco_per_fne": best_tco(a),
        "watts_per_fne": pick("watts_per_fne"),
        "price": price,
        "ceiling": ceiling and ceiling["usd"],
        "benchmark": bench,
        "flags": a.get("flags", []),
        "cpu": [c["name"] for c in a.get("resolution", {}).get("candidates", [])][:3],
        "verdict": verdict(a, price, bench, floor),
    }


async def capture_item(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    body = await request.json()
    listing: Listing = parse_page(body["html"], body.get("url"), body.get("description_html"))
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
    warnings = [*warnings, *_pin_cpu(ctx, sheet, text)]
    if sheet.ram_gb is None and "ram" not in sheet.missing and (said := _NO_RAM_SAID.search(text)):
        sheet.missing = [*sheet.missing, "ram"]
        warnings.append(f"no RAM included: the listing says {said[0].strip()!r}")
    if listing.lot_size > 1:
        warnings.append(_lot_flag(listing.lot_size, listing.price_usd, listing.lot_price_usd))
    variants, best = _appraise_variations(ctx, listing, sheet)
    if variants:
        # The selected configuration heads the panel; with none selected, the best does.
        head = next((v for v in variants if v["id"] == listing.selected_variation), variants[0])
        listing.price_usd = head["price"]
        sheet = overlay(sheet, head["options"], ctx.catalog, hedged(listing.title))
    result = appraise(sheet, listing.offer(), ctx.catalog, ctx.fleet, benchmarks=ctx.benchmarks).to_dict()
    result["flags"] = warnings + result["flags"]
    rated = best["verdict"] if best else verdict(result, listing.price_usd, ctx.default_benchmark, ctx.min_slot_speed)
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
        verdict=rated,
        variation=best,
    )
    for v in variants:
        v.pop("appraisal")
    return JSONResponse(
        {
            "listing": listing.to_dict(),
            "sheet": sheet.to_dict(),
            "appraisal": result,
            "benchmark": ctx.default_benchmark,
            "benchmarks": ctx.benchmarks,
            "extension": EXTENSION_VERSION,
            "verdict": rated,
            "variations": variants,
            "headline_variation": variants and head["id"],
        }
    )


def _label(options: dict[str, str], cpus: list[str]) -> str:
    """Menu values, with the CPU menu's value followed by what it resolved to:
    "i7-12th Gen (i7-12700) · 8GB DDR4", "i5-12th Gen (i5-12400/12500/12600) · …"."""
    short = [re.sub(r"^(Intel Core|AMD Ryzen \d|Intel Xeon|AMD) ", "", c) for c in cpus]
    if len(short) > 1:
        stem = short[0].rsplit("-", 1)[0] + "-" if all("-" in c for c in short) else ""
        short = [short[0]] + [c.removeprefix(stem) for c in short[1:]]
    return " · ".join(
        f"{value} ({'/'.join(short)})" if is_cpu_menu(menu) and short else value for menu, value in options.items()
    )


def _appraise_variations(ctx: Ctx, listing: Listing, sheet: BuildSheet) -> tuple[list[dict], dict | None]:
    """Every in-stock configuration of a multi-variation listing, widest margin first.

    Returns them and, for the shortlist, the best one (see `Store.add`).
    """
    out = []
    for v in listing.variations:
        if v.out_of_stock or v.price_usd is None:
            continue
        offer = listing.offer()
        offer.price_usd = v.price_usd
        a = appraise(
            overlay(sheet, v.options, ctx.catalog, hedged(listing.title)),
            offer,
            ctx.catalog,
            ctx.fleet,
            samples=1000,
            benchmarks=ctx.benchmarks,
        ).to_dict()
        brief = _brief(a, ctx.default_benchmark, v.price_usd, ctx.min_slot_speed)
        out.append(
            {"id": v.id, "label": _label(v.options, brief["cpu"]), "options": v.options, "price": v.price_usd}
            | {"url": v.url}
            | {"appraisal": a, **brief}
        )
    margin = lambda v: v["verdict"]["margin_usd"] if v["verdict"] else float("-inf")  # noqa: E731
    # Buys first: a slow configuration's wider margin buys nothing.
    buy = lambda v: bool(v["verdict"]) and v["verdict"]["verdict"] in BUYS  # noqa: E731
    out.sort(key=lambda v: (not buy(v), -margin(v), v["tco_per_fne"] if v["tco_per_fne"] is not None else float("inf")))
    if not out or not out[0]["verdict"]:
        return out, None
    under = sum(1 for v in out if v["verdict"] and v["verdict"]["verdict"] in BUYS)
    top = out[0]
    return out, {
        "id": top["id"],
        "label": top["label"],
        "price_usd": top["price"],
        "appraisal": top["appraisal"],
        "configs": f"{under} of {len(out)} under",
        "url": top["url"],
        "verdict": top["verdict"],
    }


def _seen(ctx: Ctx, s: dict, price: float | None) -> dict:
    """What opening the item page concluded, priced at the card's price now.

    A listing whose item page was read judges by that page's ceiling, not the
    title's. A multi-variation listing keeps its pick's best configuration.
    """
    pick, listing, a = s["pick"], s["listing"], s["appraisal"]
    out = {
        "at": s["last_seen"],
        "times": s["times"],
        "price": listing.get("price_usd"),
        "picked": bool(pick and pick["verdict"] in BUYS),
        "variation": pick and pick.get("variation"),
        "ceiling": None,
        "verdict": None,
    }
    if pick and pick.get("variation"):
        out.update(price=pick["price"], ceiling=pick["ceiling"], verdict=pick["verdict"], margin_usd=pick["margin"])
        return out
    v = verdict(a, price if price is not None else listing.get("price_usd"), ctx.default_benchmark, ctx.min_slot_speed)
    if v:
        out.update(ceiling=v["ceiling_usd"], verdict=v["verdict"], margin_usd=v["margin_usd"])
    elif a and not a.get("fne"):
        out["verdict"] = "unscored"
    return out


# A listing saying outright that no RAM comes with it, whatever the model made of it.
_NO_RAM_SAID = re.compile(
    r"\bno (?:ram|memory)(?: installed| included)?\b(?!\s*(?:errors?|issues?|problems?))"
    r"|\b(?:ram|memory) (?:is )?not included\b|\bwithout (?:ram|memory)\b",
    re.I,
)


def _lot_flag(n: int, unit: float | None, total: float | None) -> str:
    each = "" if unit is None else f" at ${unit:,.2f} each" + ("" if total is None else f" of ${total:,.2f}")
    return f"lot of {n}: priced per unit{each}; buying means taking all {n}"


def _pin_cpu(ctx: Ctx, sheet: BuildSheet, text: str) -> list[str]:
    """Make a vague CPU specific from the rest of the listing; say how.

    A model number named elsewhere wins (`sharpen`); failing that, the
    slowest part of a family, narrowed by a stated core count (`narrow`).
    """
    vague = ctx.catalog.resolve(sheet.cpu).how if sheet.cpu else "none"
    sharp = ctx.catalog.sharpen(sheet.cpu, text)
    if sharp:
        what = "names only a family" if vague == "family" else "names no model"
        note = f"cpu {sheet.cpu!r} {what}; the listing also names the {sharp}"
        sheet.cpu = sharp
        return [note]
    narrowed = ctx.catalog.narrow(sheet.cpu, text, sheet.cpu_count)
    if narrowed:
        cpu, how = narrowed
        note = f"cpu {sheet.cpu!r}: {how}, the {cpu.name}"
        sheet.cpu = cpu.name
        return [note]
    return []


def _appraise_cards(ctx: Ctx, page: str) -> dict:
    out = {}
    cards = parse_search(page)
    seen = ctx.store.seen([c.item_id for c in cards])
    for card in cards:
        offer = Offer(
            price_usd=card.price_usd,
            shipping_usd=card.shipping_usd,
            seller_feedback=card.seller_feedback,
            seller_positive_pct=card.seller_positive_pct,
            url=card.url,
            title=card.title,
        )
        sheet = sheet_from_title(card.title)
        pinned = _pin_cpu(ctx, sheet, card.title)
        a = appraise(sheet, offer, ctx.catalog, ctx.fleet, samples=1000, benchmarks=ctx.benchmarks)
        a.flags[:0] = pinned
        if card.lot_size > 1:
            a.flags.insert(0, _lot_flag(card.lot_size, card.price_usd, None))
        looked = _seen(ctx, seen[card.item_id], card.price_usd) if card.item_id in seen else None
        # A listing you have opened shows what its item page said, whatever its title says.
        opened = seen[card.item_id]["appraisal"] if looked else None
        if not a.scored:
            if looked:
                brief = (
                    _brief(opened, ctx.default_benchmark, card.price_usd, ctx.min_slot_speed)
                    if opened.get("fne")
                    else {"flags": a.flags}
                )
                out[card.item_id] = {**brief, "price": card.price_usd, "seen": looked}
            continue
        d = a.to_dict()
        if card.price_range:
            lo, hi = card.price_range
            d["flags"].insert(
                0, f"multi-variation listing, ${lo:,.2f} to ${hi:,.2f}: open it to price each configuration"
            )
        brief = _brief(d, ctx.default_benchmark, card.price_usd, ctx.min_slot_speed)
        listing = {"item_id": card.item_id, "url": card.url, "title": card.title, **offer.to_dict()}
        ctx.store.add("card", listing, d, verdict=brief["verdict"])
        if opened and opened.get("fne"):
            brief = _brief(opened, ctx.default_benchmark, card.price_usd, ctx.min_slot_speed)
        out[card.item_id] = {**brief, "seen": looked}
    return out


async def capture_search(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    body = await request.json()
    return JSONResponse(
        {"items": await run_in_threadpool(_appraise_cards, ctx, body["html"]), "extension": EXTENSION_VERSION}
    )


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
<p><a href=/picks>picks</a>: every listing rated a buy, kept until you come back for it.</p>
<p>Every listing you have browsed, lowest three-year cost per fleet-node equivalent (FNE)
first, in whichever is cheaper: the listing as it ships, or made whole. Power at ${kwh}/kWh
and {duty:.0%} duty. Intervals are P10–P90. A <b>ceiling</b> is the price that ties
<b>{bench_label}</b>; green is under it.</p>
<ul class=bench>{benches}</ul>
<table><tr><th>listing</th><th>price</th><th>ceiling</th><th>FNE</th><th>slots<br><small>× fleet slot</small></th>
<th>$/slot</th><th>W/FNE</th><th>TCO/FNE</th><th>flags</th></tr>
<tr class=ref><td>fleet node: {cpu} <span class=k>reference</span></td><td>—</td><td>—</td><td>1.00</td>
<td>{anchor_slots}<br><small>×1.00</small></td><td>—</td><td>{w:.0f}</td><td>—</td><td class=flags></td></tr>
{rows}</table>"""


def _money(v: float | None) -> str:
    if v is None:
        return "—"
    return f"−${-v:,.0f}" if v < 0 else f"${v:,.0f}"


async def board_page(request: Request) -> HTMLResponse:
    ctx: Ctx = request.app.state.ctx
    bench = ctx.default_benchmark
    anchor_slots = ctx.fleet.anchor.get("slots", 8)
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
                per_slot="—" if (sp := slot_speed(a, anchor_slots)) is None else f"×{sp:.2f}",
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
    return HTMLResponse(
        _PAGE.format(
            cpu=html.escape(ref["cpu"]),
            w=ref["watts_load"],
            kwh=ref["usd_per_kwh"],
            duty=ref["duty_cycle"],
            bench_label=html.escape(ctx.benchmarks[bench]["label"]) if bench else "no benchmark",
            benches=benches,
            anchor_slots=anchor_slots,
            rows="\n".join(rows),
        )
    )


async def picks_api(request: Request) -> JSONResponse:
    ctx: Ctx = request.app.state.ctx
    passed = request.query_params.get("passed") is not None
    return JSONResponse({"picks": await run_in_threadpool(ctx.store.picks, passed)})


_PICKS = """<!doctype html><meta charset=utf-8><title>lowball picks</title>
<style>
body{{font:14px/1.4 system-ui,sans-serif;margin:2rem;color:#222}}
table{{border-collapse:collapse;width:100%}}
th,td{{padding:.35rem .5rem;border-bottom:1px solid #ddd;text-align:right;vertical-align:top}}
th:first-child,td:first-child{{text-align:left}}
small{{color:#777;white-space:nowrap}} .k{{color:#999;font-size:12px}}
.buy{{color:#1a7f37;font-weight:600}} .risky{{color:#9a6700;font-weight:600}} .pass,.slow{{color:#a40}}
tr.stale td{{opacity:.6}}
</style>
<h1>lowball picks</h1>
<p>Every listing lowball has rated a <span class=buy>buy</span> (under its ceiling) or a
<span class=risky>risky</span> buy (under it, but with a seller or condition flag), widest
margin first. A pick stays here once rated; if a later look rates it a
<span class=pass>pass</span> (price raised, or the item page read worse than its search
card) it says so. {toggle} · <a href=/>board</a></p>
<table><tr><th>listing</th><th>verdict</th><th>price<br><small>when rated</small></th>
<th>ceiling</th><th>margin</th><th>FNE</th><th>TCO/FNE</th><th>rated<br><small>last seen</small></th></tr>
{rows}</table>"""


async def picks_page(request: Request) -> HTMLResponse:
    ctx: Ctx = request.app.state.ctx
    passed = request.query_params.get("passed") is not None
    rows = []
    for p in await run_in_threadpool(ctx.store.picks, passed):
        was = p["rated_price"] if p["rated_price"] != p["price"] else None
        rows.append(
            "<tr class={row}><td><a href='{url}'>{title}</a> <span class=k>{source}</span>{variation}</td>"
            "<td class={v}>{v}</td><td>{price}{was}</td><td>{ceiling}</td><td class={v}>{margin}</td>"
            "<td>{fne}</td><td>{tco}</td><td>{rated}<br><small>{seen}</small></td></tr>".format(
                v=p["verdict"],
                row="" if p["verdict"] in BUYS else "stale",
                url=html.escape(p["url"] or "#"),
                title=html.escape(p["title"] or p["item_id"]),
                variation=""
                if not p.get("variation")
                else f"<br><small>best configuration: {html.escape(p['variation'])} ({html.escape(p['configs'] or '')})</small>",
                source=p["source"],
                price=_money(p["price"]),
                was="" if was is None else f"<br><small>{_money(was)}</small>",
                ceiling=_money(p["ceiling"]),
                margin=_money(p["margin"]),
                fne="—" if p["fne"] is None else f"{p['fne']:.2f}",
                tco=_money(p["tco_per_fne"]),
                rated=p["first_rated_at"][:10],
                seen=p["last_seen_at"][:10],
            )
        )
    toggle = "<a href=/picks>hide passes</a>" if passed else "<a href='/picks?passed'>show passes</a>"
    return HTMLResponse(_PICKS.format(rows="\n".join(rows), toggle=toggle))


def create_app(store: Store, catalog: Catalog, fleet: Fleet, llm: LlmConfig, client: httpx.AsyncClient | None = None):
    app = Starlette(
        routes=[
            Route("/capture/item", capture_item, methods=["POST"]),
            Route("/capture/search", capture_search, methods=["POST"]),
            Route("/api/board", board_api),
            Route("/api/picks", picks_api),
            Route("/picks", picks_page),
            Route("/", board_page),
        ]
    )
    ctx = Ctx(store, catalog, fleet, llm, client or httpx.AsyncClient(), benchmark_tcos(catalog, fleet))
    store.backfill_picks(lambda li, a: verdict(a, li.get("price_usd"), ctx.default_benchmark, ctx.min_slot_speed))
    app.state.ctx = ctx
    return app
