"""The CPU catalog: per-socket compile throughput and power, keyed by name.

A catalog is a generated bundle (`bundles/<name>/cpus.json`, written by
`lowball import-spec`) plus `extras.toml`, the hand-maintained proxies for
parts SPEC never published — mostly desktop chips, including our own fleet's.
"""

import json
import math
import re
import tomllib
from dataclasses import dataclass, field, replace
from importlib.resources import files

from lowball.names import family_pattern, family_span, model_token, model_tokens, normalize

_CORES = re.compile(r"\b(\d{1,3})\s*(?:-\s*)?(?:cpu\s+|physical\s+|total\s+)?cores?\b", re.I)

DEFAULT_BUNDLE = "spec-2026-11"


@dataclass(frozen=True)
class Score:
    """A lognormal over per-socket SPECrate2017 502.gcc_r base."""

    mu: float
    sd: float
    n: int
    basis: str

    @property
    def median(self) -> float:
        return math.exp(self.mu)


@dataclass(frozen=True)
class Cpu:
    key: str
    name: str
    cores: int
    threads: int
    year: int | None
    gcc: Score | None
    # Measured SPECpower samples: (sockets, idle watts, 100%-load watts).
    power: tuple[tuple[int, float, float], ...] = ()
    tdp_w: float | None = None
    note: str | None = None
    # Proxies share their base part's error: a 5800X candidate scored against
    # a 5700G anchor (a 5800X proxy) differs only by the proxy's own spread.
    proxy_of: "Cpu | None" = None
    proxy_sd: float = 0.0
    # A correction shared by a whole family of submissions (see [[bias]] in
    # extras.toml): its median is folded into `gcc`, its error drawn once per
    # Monte Carlo draw for every part it covers, so two such parts compare
    # as if it were not there.
    bias_key: str | None = None
    bias_sd: float = 0.0

    def log_score(self, z) -> float:
        """One draw of log(gcc). `z(key)` returns a standard normal that is
        shared by every use of that key within a single Monte Carlo draw."""
        bias = self.bias_sd * z(self.bias_key) if self.bias_key else 0.0
        if self.proxy_of is not None:
            base = self.proxy_of
            return self.gcc.mu + base.gcc.sd * z(base.key) + self.proxy_sd * z(self.key) + bias
        return self.gcc.mu + self.gcc.sd * z(self.key) + bias


@dataclass
class Resolution:
    """How a listing's CPU text mapped onto the catalog."""

    text: str
    how: str  # exact | token | suffix | family | none
    candidates: list[tuple[Cpu, float]] = field(default_factory=list)
    # For a family: every member, slowest first. Only the slowest is scored.
    family: list[Cpu] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.candidates)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "how": self.how,
            "candidates": [{"key": c.key, "name": c.name, "weight": round(w, 3)} for c, w in self.candidates],
            "family": [c.name for c in self.family],
        }


class Catalog:
    def __init__(self, cpus: dict[str, Cpu], power_model: dict, bridge: dict, name: str = "?"):
        self.name = name
        self.cpus = cpus
        self.power_model = power_model
        self.bridge = bridge
        self._by_token: dict[str, list[Cpu]] = {}
        for cpu in cpus.values():
            tok = model_token(cpu.key)
            if tok:
                self._by_token.setdefault(tok, []).append(cpu)
                # Sellers drop Xeon Scalable's tier word: "Xeon 8160", "Xeon 6148".
                # The number alone names the part (Xeon 6 starts at 67xx, above
                # every Gold), so index it bare as well.
                if m := re.fullmatch(r"(?:platinum|gold|silver|bronze) (\d{4}[a-z]{0,2})", tok):
                    self._by_token.setdefault(m[1], []).append(cpu)

    @classmethod
    def from_data(cls, bundle: dict, extras: dict, name: str = "?") -> "Catalog":
        cpus = {}
        for key, v in bundle["cpus"].items():
            g = v.get("gcc")
            cpus[key] = Cpu(
                key=key,
                name=v["name"],
                cores=v["cores"],
                threads=v["threads"],
                year=v.get("year"),
                gcc=Score(**g) if g else None,
                power=tuple(tuple(p) for p in v.get("power") or ()),
            )
        # A key with no model number ("xeon", "pentium d") is a SPEC disclosure
        # that named only a brand. A listing saying just "Xeon" must resolve to
        # nothing, not to that relic.
        cpus = {k: v for k, v in cpus.items() if re.search(r"\d", k)}
        # Rated power for published desktop parts SPEC gave none: without it, power
        # falls back to a model fitted on servers (a 5800X idled at 122 W).
        for t in extras.get("tdp", []):
            key = normalize(t["name"])
            if key in cpus and cpus[key].tdp_w is None:
                cpus[key] = replace(cpus[key], tdp_w=t["tdp_w"])
        published = set(cpus)
        for p in extras.get("proxy", []):
            key = normalize(p["name"])
            if key in published:
                raise ValueError(f"proxy {p['name']!r} would shadow a published SPEC entry")
            base = cpus[normalize(p["of"])]
            if base.gcc is None:
                raise ValueError(f"proxy {p['name']!r} is based on {p['of']!r}, which has no score")
            if base.proxy_of is not None:
                # A proxy's draw shares its base's error; a chain would share only part of it.
                raise ValueError(f"proxy {p['name']!r} is based on another proxy, {p['of']!r}")
            cpus[key] = Cpu(
                key=key,
                name=p["name"],
                cores=p["cores"],
                threads=p["threads"],
                year=p.get("year"),
                gcc=Score(
                    mu=base.gcc.mu + math.log(p["scale"]),
                    sd=math.hypot(base.gcc.sd, p["sd"]),
                    n=base.gcc.n,
                    basis=f"proxy:{base.key}",
                ),
                tdp_w=p.get("tdp_w"),
                note=p.get("note"),
                proxy_of=base,
                proxy_sd=p["sd"],
            )
        for b in extras.get("bias", []):
            # A bias covers keys `match` finds, and/or the parts named in `of`
            # with every proxy scaled from them.
            pat = re.compile(b["match"]) if "match" in b else None
            bases = {normalize(n) for n in b.get("of", [])}
            for key, cpu in cpus.items():
                hit = (pat is not None and pat.search(key)) or key in bases
                hit = hit or (cpu.proxy_of is not None and cpu.proxy_of.key in bases)
                if cpu.gcc is not None and hit:
                    cpus[key] = replace(
                        cpu,
                        gcc=replace(
                            cpu.gcc, mu=cpu.gcc.mu + math.log(b["scale"]), basis=f"{cpu.gcc.basis}+bias:{b['name']}"
                        ),
                        bias_key=f"bias:{b['name']}",
                        bias_sd=b["sd"],
                    )
        return cls(cpus, bundle.get("power_model", {}), bundle.get("bridge_2006_to_2017", {}), name)

    @classmethod
    def load(cls, bundle: str = DEFAULT_BUNDLE) -> "Catalog":
        root = files("lowball")
        data = json.loads((root / "bundles" / bundle / "cpus.json").read_text())
        extras = tomllib.loads((root / "extras.toml").read_text())
        return cls.from_data(data, extras, bundle)

    def resolve(self, text: str) -> Resolution:
        """Map free text onto catalog entries, most to least certain.

        exact  — the normalized text is a catalog key.
        token  — the model number matches ("2x Xeon E5-2690 V2 2.6GHz").
        suffix — the model number matches up to a trailing P/F-style letter,
                 tried only when the bare number is not itself in the catalog.
        family — a wildcard or tier spelling ("E5-26xx v3", "i7-12th Gen"),
                 scored as its slowest member: a seller who won't name the
                 part is assumed to ship the worst one that fits the words.
        """
        key = normalize(text)
        scored = lambda cs: [c for c in cs if c.gcc is not None]  # noqa: E731
        if key in self.cpus and self.cpus[key].gcc:
            return Resolution(text, "exact", [(self.cpus[key], 1.0)])
        tok = model_token(key)
        if tok:
            hits = scored(self._by_token.get(tok, []))
            if hits:
                return Resolution(text, "token", [(c, 1 / len(hits)) for c in hits])
            hits = scored(
                c
                for t, cs in self._by_token.items()
                if t.startswith(tok) and len(t) == len(tok) + 1 and t[-1].isalpha()
                for c in cs
            )
            if hits:
                return Resolution(text, "suffix", [(c, 1 / len(hits)) for c in hits])
        pat = family_pattern(text)
        if pat:
            hits = self._family(pat)
            if hits:
                return Resolution(text, "family", [(hits[0], 1.0)], family=hits)
        return Resolution(text, "none")

    def _family(self, pat) -> list[Cpu]:
        """Every scored part whose model token matches `pat`, slowest first."""
        hits = {c.key: c for t, cs in self._by_token.items() if pat.match(t) for c in cs if c.gcc is not None}
        return sorted(hits.values(), key=lambda c: c.gcc.mu)

    def narrow(self, cpu: str | None, text: str, sockets: int | None) -> tuple[Cpu, str] | None:
        """The slowest part a vague CPU could be, narrowed by the listing's stated core count.

        `cpu` is a family ("Xeon Platinum") or names nothing the catalog knows
        ("Xeon"), in which case a family spelled anywhere in `text` stands in.
        A core count in `text` ("48 CPU CORES") is read per socket when it
        divides by `sockets` into a core count the family has, else as stated.
        Returns the part and how it was chosen, or None when that adds nothing:
        `cpu` is specific, or a family with no core count to narrow it by.
        """
        res = self.resolve(cpu) if cpu else Resolution("", "none")
        if res.how == "family":
            family, spelled = res.family, family_span(cpu) or cpu
        elif res.how == "none":
            family, spelled = [], None
            for clause in re.split(r"[,;|\n]", text):
                pat = family_pattern(clause)
                if pat and (family := self._family(pat)):
                    spelled = family_span(clause)
                    break
            if not family:
                return None
        else:
            return None
        m = _CORES.search(text)
        if m:
            n = int(m[1])
            per = [n // sockets] if sockets and sockets > 1 and n % sockets == 0 else []
            for k in [*per, n]:
                hits = [c for c in family if c.cores == k]
                if hits:
                    how = f"{n} cores over {sockets} sockets" if k != n else f"{n} cores"
                    return hits[0], f"{spelled!r} narrowed by {how} to {len(hits)} parts; scored as the slowest"
        if res.how == "family":
            return None  # nothing to add: `resolve` already scores a family as its slowest
        return family[0], f"{spelled!r} names only a family of {len(family)} parts; scored as the slowest"

    def sharpen(self, cpu: str | None, text: str) -> str | None:
        """A specific model `text` names, when `cpu` names only a family or nothing known.

        A title says "i7-10th" and the description "Intel i7-10700": the
        model wins if it is the only one the text names inside the family (or,
        for a CPU the catalog cannot place at all, the only one it names).
        """
        if not cpu:
            return None
        res = self.resolve(cpu)
        if res.how not in ("family", "none"):
            return None
        family = {c.key for c in res.family}
        found: dict[str, list[Cpu]] = {}
        for tok in model_tokens(text):
            hits = [c for c in self._by_token.get(tok, []) if c.gcc is not None and (not family or c.key in family)]
            if hits:
                found[tok] = hits
        if len(found) != 1:
            return None
        # One model number, maybe several parts ("Ryzen 5 2400G", "Ryzen 5 PRO
        # 2400G"): the one the text spells out, else the first.
        hits = next(iter(found.values()))
        folded = " ".join(normalize(line) for line in re.split(r"[,;|\n]", text))
        spelled = [c for c in hits if c.key in folded]
        return max(spelled or hits[:1], key=lambda c: len(c.key)).name
