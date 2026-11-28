"""Appraise a build sheet in fleet-node equivalents (FNE), dollars and watts.

Every uncertain input is a distribution, and the appraisal is a Monte Carlo
over all of them at once:

- which catalog CPU the listing means (a family spelling has many),
- that CPU's per-socket compile score (spread across SPEC disclosures,
  plus the 2006->2017 bridge or a proxy prior),
- the *anchor's* score — our own fleet node is itself a proxy until it is
  calibrated, and that uncertainty belongs in every ratio,
- dual-socket scaling,
- wall power (SPECpower samples, a TDP model, or a per-year fallback, each
  scaled by the used-server bias priors in the fleet file).

Every listing is valued two ways:

- **made whole**: price + shipping + the RAM to run every CPU slot at the
  fleet's GiB-per-slot, a scratch SSD if none is listed, and a NIC if the
  listing's is slower than the fleet's;
- **as listed**: the same, but with the RAM it ships with. A box that runs
  fewer actions than it has threads is not scaled down linearly: an action
  that gets a core to itself runs faster (see `slot_capacity`).

A bid ceiling is the price at which a listing's three-year cost per FNE ties
a benchmark machine's, in whichever valuation is cheaper.
"""

import hashlib
import json
import math
import random
import re
from dataclasses import dataclass, field, replace

from lowball.buildsheet import BuildSheet, Drive, Fleet, Offer
from lowball.catalog import Catalog, Cpu, Resolution

SAMPLES = 4000
HOURS_PER_YEAR = 8766
LOW_FEEDBACK = 50
LOW_POSITIVE_PCT = 98.0
# Parts that only ever come one to a board, so an unstated socket count is 1.
_SINGLE_SOCKET = re.compile(r"(i[3579]-|core ultra|ryzen|xeon (e-|e3-|w-)|epyc (4\d{3}|\d{4}p))")


@dataclass(frozen=True)
class Interval:
    p10: float
    p50: float
    p90: float

    @classmethod
    def of(cls, xs: list[float]) -> "Interval":
        s = sorted(xs)
        q = lambda p: s[min(len(s) - 1, int(p * len(s)))]  # noqa: E731
        return cls(q(0.10), q(0.50), q(0.90))

    def to_dict(self, digits: int = 2) -> dict:
        return {k: round(getattr(self, k), digits) for k in ("p10", "p50", "p90")}


@dataclass
class Appraisal:
    resolution: Resolution
    flags: list[str] = field(default_factory=list)
    sockets: int | None = None
    cpu_slots: Interval | None = None  # slots the CPU can feed (threads / threads-per-slot)
    slots_as_listed: Interval | None = None  # ... that the listed RAM can hold
    fne: Interval | None = None  # made whole
    fne_as_listed: Interval | None = None
    fne_per_slot: Interval | None = None  # made whole; the fleet node is 1/8
    # One slot's speed with every slot busy, in fleet slots: 1.0 is a slot on
    # the anchor node, so "64 slots at 0.63" compares directly with ours.
    slot_speed: Interval | None = None
    watts_idle: Interval | None = None
    watts_load: Interval | None = None
    power_basis: str | None = None
    annual_power_usd: Interval | None = None
    capex_usd: Interval | None = None  # made whole
    capex_as_listed: Interval | None = None
    topups: dict[str, float] = field(default_factory=dict)
    usd_per_fne: Interval | None = None
    usd_per_slot: Interval | None = None
    watts_per_fne: Interval | None = None
    tco_per_fne: Interval | None = None  # made whole
    tco_per_fne_as_listed: Interval | None = None
    # benchmark name -> {"usd": the price that ties it, "mode": "made whole" | "as listed"}
    ceilings: dict[str, dict] = field(default_factory=dict)
    reference: dict = field(default_factory=dict)

    @property
    def scored(self) -> bool:
        return self.fne is not None

    def best_tco(self) -> float | None:
        """The cheaper of the two valuations, three-year cost per FNE (P50)."""
        tcos = [t.p50 for t in (self.tco_per_fne, self.tco_per_fne_as_listed) if t]
        return min(tcos) if tcos else None

    def to_dict(self) -> dict:
        out = {"resolution": self.resolution.to_dict(), "flags": self.flags, "reference": self.reference}
        for k in (
            "cpu_slots",
            "slots_as_listed",
            "fne",
            "fne_as_listed",
            "fne_per_slot",
            "slot_speed",
            "watts_idle",
            "watts_load",
            "annual_power_usd",
            "capex_usd",
            "capex_as_listed",
            "usd_per_fne",
            "usd_per_slot",
            "watts_per_fne",
            "tco_per_fne",
            "tco_per_fne_as_listed",
        ):
            v = getattr(self, k)
            out[k] = v.to_dict(3 if k == "fne_per_slot" else 2) if v else None
        out["sockets"] = self.sockets
        out["power_basis"] = self.power_basis
        out["topups_usd"] = {k: round(v, 2) for k, v in self.topups.items()}
        out["ceilings"] = self.ceilings
        return out


def slot_capacity(slots: float, cores: int, threads: int, threads_per_slot: int, smt_yield: float) -> float:
    """Throughput of `slots` concurrent actions, in cores' worth of work.

    Each action keeps `threads_per_slot` hardware threads busy. Threads land on
    idle cores first and are worth a whole core each; once every core is busy,
    each further thread is an SMT sibling worth only `smt_yield` of a core. So
    halving the actions on an SMT machine costs much less than half its
    throughput: the actions that remain each get a core to themselves.
    """
    busy = slots * threads_per_slot
    return min(busy, cores) + smt_yield * max(0.0, min(busy, threads) - cores)


def _lognormal(rng: random.Random, median: float, sd: float) -> float:
    return median * math.exp(rng.gauss(0.0, sd))


def _throughput(rng: random.Random, z, cpu: Cpu, sockets: int, slotting: dict) -> float:
    g = math.exp(cpu.log_score(z))
    if sockets == 1:
        return g
    eff = min(1.0, rng.gauss(slotting["socket_efficiency"], slotting["socket_efficiency_sd"]))
    return g * sockets * eff ** math.log2(sockets)


def _power_basis(cpu: Cpu, catalog: Catalog) -> str | None:
    if cpu.power:
        return "specpower"
    if cpu.tdp_w:
        return "tdp"
    if catalog.power_model:
        return "year-model"
    return None


def _power(rng, cpu: Cpu, sockets: int, sheet: BuildSheet, catalog: Catalog, p: dict) -> tuple[float, float]:
    """One (idle, load) wall-watts draw."""
    idle_bias = _lognormal(rng, p["idle_bias"], p["idle_bias_sd"])
    load_bias = _lognormal(rng, p["load_bias"], p["load_bias_sd"])
    basis = _power_basis(cpu, catalog)
    if basis == "specpower":
        n, idle, load = rng.choice(cpu.power)
        idle_w = idle / n * sockets * idle_bias
        load_w = idle_w + (load - idle) / n * sockets * load_bias
    elif basis == "tdp":
        idle_w = _lognormal(rng, p["desktop_platform_w"], 0.25)
        load_w = idle_w + _lognormal(rng, cpu.tdp_w * p["tdp_load_factor"], 0.10) * sockets
    else:
        years = sorted(int(y) for y in catalog.power_model)
        year = min(years, key=lambda y: abs(y - (cpu.year or years[len(years) // 2])))
        m = catalog.power_model[str(year)]
        idle_w = math.exp(rng.gauss(m["idle_per_chip"]["mu"], m["idle_per_chip"]["sd"])) * sockets * idle_bias
        delta = math.exp(rng.gauss(m["delta_per_core"]["mu"], m["delta_per_core"]["sd"]))
        load_w = idle_w + delta * cpu.cores * sockets * load_bias
    dimms = math.ceil(sheet.ram_gb / 16) if sheet.ram_gb else 2 * sockets
    extra = dimms * p["watts_per_dimm"]
    for d in sheet.drives:
        extra += d.count * (p["watts_per_hdd"] if d.kind == "hdd" else p["watts_per_ssd"])
    return idle_w + extra, load_w + extra


def _ram_price(sheet: BuildSheet, topup: dict) -> float:
    prices = topup["ram_usd_per_gb"]
    kind = (sheet.ram_type or "unknown").lower()
    if kind == "ddr4" and sheet.ram_registered:
        kind = "ddr4-rdimm"
    return prices.get(kind, prices["unknown"])


def _seed(*parts) -> int:
    blob = json.dumps([p.to_dict() for p in parts], sort_keys=True, default=str)
    return int.from_bytes(hashlib.sha256(blob.encode()).digest()[:8], "big")


def _risk_flags(sheet: BuildSheet, offer: Offer) -> list[str]:
    flags = []
    if offer.seller_feedback is None:
        flags.append("seller feedback unknown")
    elif offer.seller_feedback < LOW_FEEDBACK:
        flags.append(f"low seller feedback ({offer.seller_feedback}); a deep discount here is more likely a scam")
    if offer.seller_positive_pct is not None and offer.seller_positive_pct < LOW_POSITIVE_PCT:
        flags.append(f"seller positive feedback {offer.seller_positive_pct}%")
    if sheet.condition in ("untested", "as-is", "parts"):
        flags.append(f"sold {sheet.condition}")
    for m in sheet.missing:
        flags.append(f"listing says missing: {m}")
    if offer.price_usd is None:
        flags.append("no price; $ figures omitted")
    return flags


def appraise(
    sheet: BuildSheet,
    offer: Offer,
    catalog: Catalog,
    fleet: Fleet,
    samples: int = SAMPLES,
    seed: int | None = None,
    max_slots: int | None = None,
    benchmarks: dict[str, dict] | None = None,
) -> Appraisal:
    """Appraise one listing.

    `max_slots` caps the slots by policy (bignode runs 16 of its 64 threads'
    worth). `benchmarks` maps a name to {"tco_per_fne": ...} (see
    `benchmark_tcos`); each gets a bid ceiling.
    """
    if sheet.ram_gb is None and any(_NO_RAM.search(m) for m in sheet.missing):
        # "No RAM included" is a known 0 GB, not an unknown: it runs nothing as listed.
        sheet = replace(sheet, ram_gb=0.0)
    res = catalog.resolve(sheet.cpu) if sheet.cpu else Resolution("", "none")
    out = Appraisal(resolution=res, flags=_risk_flags(sheet, offer))
    if not res.ok:
        out.flags.insert(0, f"CPU not in catalog: {sheet.cpu!r}" if sheet.cpu else "no CPU in listing")
        return out
    if res.how == "suffix" or (res.how == "token" and len(res.candidates) > 1):
        names = ", ".join(c.name for c, _ in res.candidates)
        out.flags.append(f"CPU {sheet.cpu!r} matched loosely: {names}")
    elif res.how == "family":
        out.flags.append(
            f"CPU named by family only ({len(res.family)} parts); scored as its slowest, the {res.candidates[0][0].name}"
        )
    if any(c.gcc.basis.startswith("proxy:") for c, _ in res.candidates):
        out.flags.append("score is a proxy prior, not a published result")
    # A correction matters only where it splits this part from the anchor.
    anchor_bias = {c.bias_key for c, _ in catalog.resolve(fleet.anchor["cpu"]).candidates}
    biases = sorted({k.removeprefix("bias:") for k in ({c.bias_key for c, _ in res.candidates} ^ anchor_bias) if k})
    if biases:
        out.flags.append(f"score is set against the fleet anchor through the unmeasured {', '.join(biases)} correction")

    anchor = catalog.resolve(fleet.anchor["cpu"])
    if anchor.how != "exact":
        raise ValueError(f"fleet anchor CPU {fleet.anchor['cpu']!r} must resolve exactly, got {anchor.how}")
    anchor_cpu = anchor.candidates[0][0]

    sockets = sheet.cpu_count
    if sockets is None:
        sockets = 1
        if not all(_SINGLE_SOCKET.match(c.key) for c, _ in res.candidates):
            server = sheet.form_factor in ("1u", "2u", "4u", "blade")
            out.flags.append("socket count unknown; assumed 1" + (" (server chassis: may be 2)" if server else ""))
    out.sockets = sockets

    sl, p, top, econ = fleet.slotting, fleet.power, fleet.topup, fleet.economics
    tps, gib, reserve, smt = sl["threads_per_slot"], sl["gib_per_slot"], sl["os_reserve_gib"], sl["smt_yield"]
    basis = {_power_basis(c, catalog) for c, _ in res.candidates}
    out.power_basis = "/".join(sorted(b for b in basis if b)) or None
    if out.power_basis and out.power_basis != "specpower":
        out.flags.append(f"power estimated from {out.power_basis}, not measured")

    has_ssd = any(d.kind in ("ssd", "nvme") for d in sheet.drives)
    if not has_ssd:
        out.topups["scratch ssd"] = top["ssd_usd"]
        out.flags.append("no SSD listed; priced one for worker scratch")
    fleet_nic = fleet.anchor.get("nic_gbps")
    if fleet_nic and sheet.nic_gbps is not None and sheet.nic_gbps < fleet_nic:
        out.topups[f"{fleet_nic:g} GbE NIC"] = top["nic_usd"]
        out.flags.append(f"{sheet.nic_gbps:g} GbE network; priced a {fleet_nic:g} GbE card")
    if sheet.ram_gb is None:
        out.flags.append("RAM not listed; priced all of it")
    fixed_extras = sum(out.topups.values()) + (offer.shipping_usd or 0.0)

    rng = random.Random(seed if seed is not None else _seed(sheet, offer))
    cpus, weights = zip(*res.candidates)
    gb_price = _ram_price(sheet, top)
    # RAM is bought in sticks, not gigabytes: a 39 GB shortfall is three 16 GB sticks.
    module_gb = top.get("ram_module_gb", 16)
    keys = ("slots", "slots_listed", "fne", "as_listed", "idle", "load", "kwh_usd", "ram_topup")
    draws = {k: [] for k in keys}
    for _ in range(samples):
        cpu = rng.choices(cpus, weights)[0]
        shared = {}
        z = lambda key: shared.setdefault(key, rng.gauss(0.0, 1.0))  # noqa: B023, E731
        full = _throughput(rng, z, cpu, sockets, sl) / _throughput(rng, z, anchor_cpu, 1, sl)
        cores, threads = cpu.cores * sockets, cpu.threads * sockets
        cap = lambda n: slot_capacity(n, cores, threads, tps, smt)  # noqa: B023, E731
        cpu_slots = threads // tps
        slots = min(cpu_slots, max_slots) if max_slots else cpu_slots
        fne = full * cap(slots) / cap(cpu_slots)
        have_gb = sheet.ram_gb or 0.0
        listed = min(slots, max(0, int((have_gb - reserve) // gib)))
        idle, load = _power(rng, cpu, sockets, sheet, catalog, p)
        avg_w = econ["duty_cycle"] * load + (1 - econ["duty_cycle"]) * idle
        draws["slots"].append(slots)
        draws["slots_listed"].append(listed)
        draws["fne"].append(fne)
        draws["as_listed"].append(full * cap(listed) / cap(cpu_slots))
        draws["idle"].append(idle)
        draws["load"].append(load)
        draws["kwh_usd"].append(avg_w * HOURS_PER_YEAR / 1000 * econ["usd_per_kwh"])
        short_gb = max(0.0, slots * gib + reserve - have_gb)
        draws["ram_topup"].append(math.ceil(short_gb / module_gb) * module_gb * gb_price)

    years = econ["horizon_years"]
    out.cpu_slots = Interval.of(draws["slots"])
    out.fne = Interval.of(draws["fne"])
    out.fne_per_slot = Interval.of([f / s for f, s in zip(draws["fne"], draws["slots"]) if s])
    anchor_slots = fleet.anchor.get("slots", 8)
    out.slot_speed = Interval.of([f / s * anchor_slots for f, s in zip(draws["fne"], draws["slots"]) if s])
    if sheet.ram_gb is not None:
        out.slots_as_listed = Interval.of(draws["slots_listed"])
        out.fne_as_listed = Interval.of(draws["as_listed"])
    out.watts_idle = Interval.of(draws["idle"])
    out.watts_load = Interval.of(draws["load"])
    out.watts_per_fne = Interval.of([w / f for w, f in zip(draws["load"], draws["fne"])])
    out.annual_power_usd = Interval.of(draws["kwh_usd"])
    ram_topup = Interval.of(draws["ram_topup"]).p50
    if ram_topup > 0:
        out.topups["ram"] = ram_topup
        if sheet.ram_gb is not None:
            sticks = round(ram_topup / (module_gb * gb_price)) if gb_price else 0
            listed, slots = out.slots_as_listed.p50, out.cpu_slots.p50
            kind = (sheet.ram_type or "").upper()
            if not sheet.ram_gb:
                out.flags.insert(
                    0,
                    f"no RAM included: runs 0 of {slots:g} slots as listed; using it takes "
                    f"{sticks} x {module_gb:g} GB {kind} sticks (~${ram_topup:,.0f})".replace("  ", " "),
                )
            elif listed < slots / 2:
                # Not a computer with a little RAM missing: a RAM purchase with a CPU attached.
                out.flags.insert(
                    0,
                    f"RAM-starved: {sheet.ram_gb:g} GB runs {listed:g} of {slots:g} slots "
                    f"({out.fne_as_listed.p50:.2f} FNE as listed); using the CPU takes "
                    f"{sticks} x {module_gb:g} GB {kind} sticks (~${ram_topup:,.0f})".replace("  ", " "),
                )
            else:
                out.flags.append(
                    f"{sheet.ram_gb:g} GB RAM runs {listed:g} of {slots:g} slots; "
                    f"priced {sticks} x {module_gb:g} GB {kind} sticks".replace("  ", " ")
                )

    # Everything but the price, per valuation: a bid ceiling is the price that
    # leaves the three-year cost per FNE at a benchmark's.
    whole = [fixed_extras + r for r in draws["ram_topup"]]
    modes = {"made whole": (whole, draws["fne"])}
    if sheet.ram_gb is not None:
        modes["as listed"] = ([fixed_extras] * samples, draws["as_listed"])
    power = [years * e for e in draws["kwh_usd"]]
    for name, bench in (benchmarks or {}).items():
        best = max(
            (
                (Interval.of([bench["tco_per_fne"] * f - pw - x for x, f, pw in zip(xs, fs, power)]).p50, mode)
                for mode, (xs, fs) in modes.items()
            ),
            key=lambda c: c[0],
        )
        out.ceilings[name] = {"usd": round(best[0], 2), "mode": best[1]}

    if offer.price_usd is not None:
        price = offer.price_usd
        capex = [price + x for x in whole]
        out.capex_usd = Interval.of(capex)
        out.usd_per_fne = Interval.of([c / f for c, f in zip(capex, draws["fne"])])
        out.usd_per_slot = Interval.of([c / s for c, s in zip(capex, draws["slots"]) if s])
        out.tco_per_fne = Interval.of([(c + pw) / f for c, pw, f in zip(capex, power, draws["fne"])])
        if sheet.ram_gb is not None:
            listed_capex = price + fixed_extras
            out.capex_as_listed = Interval.of([listed_capex] * 2)
            runs = [(listed_capex + pw) / f for pw, f in zip(power, draws["as_listed"]) if f > 0]
            # A machine that runs nothing as listed has no as-listed cost per FNE.
            out.tco_per_fne_as_listed = Interval.of(runs) if runs else None
    out.reference = reference(fleet)
    return out


def benchmark_tcos(catalog: Catalog, fleet: Fleet) -> dict[str, dict]:
    """Each fleet benchmark's three-year cost per FNE, in its cheaper valuation."""
    out = {}
    for b in fleet.benchmarks:
        sheet = BuildSheet(
            cpu=b["cpu"],
            cpu_count=b.get("sockets", 1),
            ram_gb=b["ram_gb"],
            ram_type=b.get("ram_type"),
            nic_gbps=b.get("nic_gbps"),
            drives=[Drive("ssd", 256)],
        )
        a = appraise(sheet, Offer(price_usd=b["price_usd"], seller_feedback=10**6), catalog, fleet)
        out[b["name"]] = {"label": b["label"], "price_usd": b["price_usd"], "tco_per_fne": round(a.best_tco(), 2)}
    return out


def reference(fleet: Fleet) -> dict:
    """What one FNE costs to run today, for comparison against candidates."""
    a, econ = fleet.anchor, fleet.economics
    avg_w = econ["duty_cycle"] * a["watts_load"] + (1 - econ["duty_cycle"]) * a["watts_idle"]
    return {
        "anchor": a["name"],
        "cpu": a["cpu"],
        "watts_idle": a["watts_idle"],
        "watts_load": a["watts_load"],
        "annual_power_usd": round(avg_w * HOURS_PER_YEAR / 1000 * econ["usd_per_kwh"], 2),
        "horizon_years": econ["horizon_years"],
        "usd_per_kwh": econ["usd_per_kwh"],
        "duty_cycle": econ["duty_cycle"],
    }


# Flags about the seller or the goods, as opposed to the estimate: they make a
# listing under its ceiling "risky" rather than a "buy". RAM-starved is not one:
# the ceiling already prices the sticks it needs.
_NO_RAM = re.compile(r"\b(ram|memory|dimms?)\b", re.I)
RISK_PREFIXES = ("low seller feedback", "seller positive", "sold ", "listing says missing")


# Verdicts that put a listing on the shortlist.
BUYS = ("buy", "risky")


def slot_speed(appraisal: dict, anchor_slots: int = 8) -> float | None:
    """A slot's speed in fleet slots (P50); captures from before `slot_speed` carry only FNE per slot."""
    if appraisal.get("slot_speed"):
        return appraisal["slot_speed"]["p50"]
    per = (appraisal.get("fne_per_slot") or {}).get("p50")
    return None if per is None else round(per * anchor_slots, 2)


def verdict(
    appraisal: dict, price: float | None, benchmark: str | None, min_slot_speed: float | None = None
) -> dict | None:
    """buy / risky / pass against a benchmark's ceiling, or None if unpriced or unscored.

    "slow": slots slower than `min_slot_speed` fleet slots, which no price
    makes a buy (the ceiling and margin are still reported).
    """
    ceiling = ((appraisal.get("ceilings") or {}).get(benchmark) or {}).get("usd") if benchmark else None
    if price is None or ceiling is None:
        return None
    margin = ceiling - price
    risks = [f for f in appraisal.get("flags", []) if f.startswith(RISK_PREFIXES)]
    speed = slot_speed(appraisal)
    out = {
        "verdict": "pass" if margin < 0 else ("risky" if risks else "buy"),
        "margin_usd": round(margin, 2),
        "ceiling_usd": ceiling,
        "benchmark": benchmark,
        "risks": risks,
    }
    if min_slot_speed is not None and speed is not None and speed < min_slot_speed:
        out["verdict"] = "slow"
        out["reason"] = f"x{speed:.2f} a fleet slot, under the x{min_slot_speed:.2f} minimum"
    return out
