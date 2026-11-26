"""The normalized build sheet: what a listing says the machine is.

Every field is optional. Unknown is a first-class answer, and the scorer
prices it (RAM top-up, missing scratch disk) or flags it rather than guessing.
`evidence` maps a field name to the listing text it was read from.
"""

import tomllib
from dataclasses import asdict, dataclass, field, fields
from importlib.resources import files


@dataclass
class Drive:
    kind: str = "unknown"  # nvme | ssd | hdd | unknown
    size_gb: float | None = None
    count: int = 1


@dataclass
class BuildSheet:
    cpu: str | None = None  # as written in the listing
    cpu_count: int | None = None
    ram_gb: float | None = None
    ram_type: str | None = None  # ddr3 | ddr4 | ddr5
    ram_registered: bool | None = None
    nic_gbps: float | None = None
    drives: list[Drive] = field(default_factory=list)
    psu_count: int | None = None
    form_factor: str | None = None  # 1u | 2u | 4u | tower | sff | mini | blade
    condition: str | None = None  # tested | untested | as-is | parts
    missing: list[str] = field(default_factory=list)  # caddies, rails, ram, cpu, ...
    evidence: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, d: dict) -> "BuildSheet":
        known = {f.name for f in fields(cls)}
        kw = {k: v for k, v in d.items() if k in known}
        kw["drives"] = [Drive(**x) for x in kw.get("drives") or []]
        return cls(**kw)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Offer:
    """The economics and trust signals around a listing."""

    price_usd: float | None = None
    shipping_usd: float | None = None
    seller: str | None = None
    seller_feedback: int | None = None
    seller_positive_pct: float | None = None
    url: str | None = None
    title: str | None = None

    @classmethod
    def from_dict(cls, d: dict) -> "Offer":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Fleet:
    """A fleet definition (`fleets/<name>.toml`): nodes plus pricing assumptions."""

    name: str
    anchor: dict
    nodes: list[dict]
    economics: dict
    slotting: dict
    power: dict
    topup: dict
    calibration: dict = field(default_factory=dict)
    benchmarks: list[dict] = field(default_factory=list)  # the first is the default

    @classmethod
    def from_data(cls, d: dict, name: str = "?") -> "Fleet":
        anchor = next(n for n in d["node"] if n["name"] == d["anchor"])
        return cls(
            name,
            anchor,
            d["node"],
            d["economics"],
            d["slotting"],
            d["power"],
            d["topup"],
            d.get("calibration", {}),
            d.get("benchmark", []),
        )

    @classmethod
    def load(cls, name: str = "tirefire") -> "Fleet":
        return cls.from_data(tomllib.loads((files("lowball") / "fleets" / f"{name}.toml").read_text()), name)
