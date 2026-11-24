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

Capex is "make whole": listing price + shipping + whatever RAM and scratch
SSD it takes to run every CPU slot at the fleet's GiB-per-slot.
"""

import hashlib
import json
import math
import random
from dataclasses import dataclass, field

from lowball.buildsheet import BuildSheet, Fleet, Offer
from lowball.catalog import Catalog, Cpu, Resolution

SAMPLES = 4000
HOURS_PER_YEAR = 8766
LOW_FEEDBACK = 50
LOW_POSITIVE_PCT = 98.0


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
    cpu_slots: Interval | None = None
    fne: Interval | None = None
    fne_as_listed: Interval | None = None
    watts_idle: Interval | None = None
    watts_load: Interval | None = None
    power_basis: str | None = None
    annual_power_usd: Interval | None = None
    capex_usd: Interval | None = None
    topups: dict[str, float] = field(default_factory=dict)
    usd_per_fne: Interval | None = None
    watts_per_fne: Interval | None = None
    tco_per_fne: Interval | None = None
    reference: dict = field(default_factory=dict)

    @property
    def scored(self) -> bool:
        return self.fne is not None

    def to_dict(self) -> dict:
        out = {"resolution": self.resolution.to_dict(), "flags": self.flags, "reference": self.reference}
        for k in (
            "cpu_slots",
            "fne",
            "fne_as_listed",
            "watts_idle",
            "watts_load",
            "annual_power_usd",
            "capex_usd",
            "usd_per_fne",
            "watts_per_fne",
            "tco_per_fne",
        ):
            v = getattr(self, k)
            out[k] = v.to_dict() if v else None
        out["sockets"] = self.sockets
        out["power_basis"] = self.power_basis
        out["topups_usd"] = {k: round(v, 2) for k, v in self.topups.items()}
        return out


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
) -> Appraisal:
    res = catalog.resolve(sheet.cpu) if sheet.cpu else Resolution("", "none")
    out = Appraisal(resolution=res, flags=_risk_flags(sheet, offer))
    if not res.ok:
        out.flags.insert(0, f"CPU not in catalog: {sheet.cpu!r}" if sheet.cpu else "no CPU in listing")
        return out
    if res.how == "suffix" or (res.how == "token" and len(res.candidates) > 1):
        names = ", ".join(c.name for c, _ in res.candidates)
        out.flags.append(f"CPU {sheet.cpu!r} matched loosely: {names}")
    elif res.how == "family":
        out.flags.append(f"CPU named by family only; {len(res.candidates)} candidates")
    if any(c.gcc.basis.startswith("proxy:") for c, _ in res.candidates):
        out.flags.append("score is a proxy prior, not a published result")

    anchor = catalog.resolve(fleet.anchor["cpu"])
    if anchor.how != "exact":
        raise ValueError(f"fleet anchor CPU {fleet.anchor['cpu']!r} must resolve exactly, got {anchor.how}")
    anchor_cpu = anchor.candidates[0][0]

    sockets = sheet.cpu_count
    if sockets is None:
        sockets = 1
        server = sheet.form_factor in ("1u", "2u", "4u", "blade")
        out.flags.append("socket count unknown; assumed 1" + (" (server chassis: may be 2)" if server else ""))
    out.sockets = sockets

    sl, p, top, econ = fleet.slotting, fleet.power, fleet.topup, fleet.economics
    basis = {_power_basis(c, catalog) for c, _ in res.candidates}
    out.power_basis = "/".join(sorted(b for b in basis if b)) or None
    if out.power_basis and out.power_basis != "specpower":
        out.flags.append(f"power estimated from {out.power_basis}, not measured")

    has_ssd = any(d.kind in ("ssd", "nvme") for d in sheet.drives)
    if not has_ssd:
        out.topups["scratch ssd"] = top["ssd_usd"]
        out.flags.append("no SSD listed; priced one for worker scratch")
    if sheet.ram_gb is None:
        out.flags.append("RAM not listed; priced all of it")

    rng = random.Random(seed if seed is not None else _seed(sheet, offer))
    cpus, weights = zip(*res.candidates)
    gb_price = _ram_price(sheet, top)
    draws = {k: [] for k in ("slots", "fne", "as_listed", "idle", "load", "kwh_usd", "capex", "ram_topup")}
    for _ in range(samples):
        cpu = rng.choices(cpus, weights)[0]
        shared = {}
        z = lambda key: shared.setdefault(key, rng.gauss(0.0, 1.0))  # noqa: B023, E731
        fne = _throughput(rng, z, cpu, sockets, sl) / _throughput(rng, z, anchor_cpu, 1, sl)
        slots = cpu.threads * sockets // sl["threads_per_slot"]
        need_gb = slots * sl["gib_per_slot"] + sl["os_reserve_gib"]
        have_gb = sheet.ram_gb or 0.0
        ram_slots = max(0.0, (have_gb - sl["os_reserve_gib"]) / sl["gib_per_slot"])
        idle, load = _power(rng, cpu, sockets, sheet, catalog, p)
        avg_w = econ["duty_cycle"] * load + (1 - econ["duty_cycle"]) * idle
        ram_topup = max(0.0, need_gb - have_gb) * gb_price
        draws["slots"].append(slots)
        draws["fne"].append(fne)
        draws["as_listed"].append(fne * min(1.0, ram_slots / slots) if slots else 0.0)
        draws["idle"].append(idle)
        draws["load"].append(load)
        draws["kwh_usd"].append(avg_w * HOURS_PER_YEAR / 1000 * econ["usd_per_kwh"])
        draws["ram_topup"].append(ram_topup)
        if offer.price_usd is not None:
            draws["capex"].append(offer.price_usd + (offer.shipping_usd or 0.0) + ram_topup + sum(out.topups.values()))

    out.cpu_slots = Interval.of(draws["slots"])
    out.fne = Interval.of(draws["fne"])
    if sheet.ram_gb is not None:
        out.fne_as_listed = Interval.of(draws["as_listed"])
    out.watts_idle = Interval.of(draws["idle"])
    out.watts_load = Interval.of(draws["load"])
    out.watts_per_fne = Interval.of([w / f for w, f in zip(draws["load"], draws["fne"])])
    out.annual_power_usd = Interval.of(draws["kwh_usd"])
    ram_topup = Interval.of(draws["ram_topup"]).p50
    if ram_topup > 0:
        out.topups["ram"] = ram_topup
        if sheet.ram_gb is not None:
            out.flags.append(f"{sheet.ram_gb:g} GB RAM runs short of the CPU's slots; priced the top-up")
    if draws["capex"]:
        out.capex_usd = Interval.of(draws["capex"])
        out.usd_per_fne = Interval.of([c / f for c, f in zip(draws["capex"], draws["fne"])])
        years = econ["horizon_years"]
        out.tco_per_fne = Interval.of(
            [(c + years * e) / f for c, e, f in zip(draws["capex"], draws["kwh_usd"], draws["fne"])]
        )
    out.reference = reference(fleet)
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
