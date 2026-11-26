"""The CPU catalog: per-socket compile throughput and power, keyed by name.

A catalog is a generated bundle (`bundles/<name>/cpus.json`, written by
`lowball import-spec`) plus `extras.toml`, the hand-maintained proxies for
parts SPEC never published — mostly desktop chips, including our own fleet's.
"""

import json
import math
import tomllib
from dataclasses import dataclass, field
from importlib.resources import files

from lowball.names import family_pattern, model_token, normalize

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

    def log_score(self, z) -> float:
        """One draw of log(gcc). `z(key)` returns a standard normal that is
        shared by every use of that key within a single Monte Carlo draw."""
        if self.proxy_of is not None:
            base = self.proxy_of
            return self.gcc.mu + base.gcc.sd * z(base.key) + self.proxy_sd * z(self.key)
        return self.gcc.mu + self.gcc.sd * z(self.key)


@dataclass
class Resolution:
    """How a listing's CPU text mapped onto the catalog."""

    text: str
    how: str  # exact | token | suffix | family | none
    candidates: list[tuple[Cpu, float]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.candidates)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "how": self.how,
            "candidates": [{"key": c.key, "name": c.name, "weight": round(w, 3)} for c, w in self.candidates],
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
        family — a wildcard spelling ("E5-26xx v3"); every match is a
                 candidate, weighted evenly.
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
            hits = scored(c for t, cs in self._by_token.items() if pat.match(t) for c in cs)
            if hits:
                return Resolution(text, "family", [(c, 1 / len(hits)) for c in hits])
        return Resolution(text, "none")
