"""Build sheets for the configurations of a multi-variation listing.

The LLM reads the listing once, from its title, specifics and description,
which usually describe the top configuration ("UP i7-12700 32GB"). Each
configuration's menu values then override what they name: CPU, RAM, storage.
"""

import re
from dataclasses import replace

from lowball.buildsheet import BuildSheet, Drive
from lowball.catalog import Catalog
from lowball.names import normalize

_CPU = re.compile(r"\b(cpu|processor)\b", re.I)
_RAM = re.compile(r"\b(ram|memory)\b", re.I)
_DISK = re.compile(r"\b(ssd|hdd|storage|drive|disk|hard)\b", re.I)
_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(GB|TB)\b", re.I)
_NONE = re.compile(r"\b(no|none|without)\b", re.I)


_HEDGE = re.compile(r"\b(?:up\s*to|upto|up)\s+(?:intel\s+)?(?:core\s+)?i[3579]\b", re.I)


def hedged(title: str | None) -> bool:
    """Whether a title names its CPU as a ceiling: "UP i7-12700", "up to Core i7"."""
    return bool(_HEDGE.search(title or ""))


def is_cpu_menu(label: str) -> bool:
    return bool(_CPU.search(label))


def _cpu(value: str, base: str | None, catalog: Catalog, hedged: bool) -> str:
    """The menu's CPU, unless it is a family the listing's own CPU belongs to.

    "i7-12th Gen" beside a title saying "i7-12700" is the i7-12700; "i5-12th
    Gen" beside the same title is some i5-12xxx, left to the catalog's family
    resolution (its slowest member). A hedged title ("UP i7-12700", up to)
    names the best the listing offers, not what the menu ships: the family.
    """
    if base:
        res, own = catalog.resolve(value), catalog.resolve(base)
        members = {c.key for c in res.family}
        if not hedged and own.ok and res.how == "family" and {c.key for c, _ in own.candidates} <= members:
            return base
        if not res.ok and normalize(value) and normalize(value) in normalize(base):
            return base
    return value


def overlay(base: BuildSheet, options: dict[str, str], catalog: Catalog, hedged: bool = False) -> BuildSheet:
    """`base` with whatever each menu value names put in its place.

    `hedged`: the listing names its CPU as a ceiling ("up to"), see `_cpu`.
    """
    sheet = replace(base, evidence=dict(base.evidence))
    for label, value in options.items():
        size = _SIZE.search(value)
        gb = float(size[1]) * (1000 if size[2].lower() == "tb" else 1) if size else None
        if _CPU.search(label):
            sheet.cpu, field = _cpu(value, base.cpu, catalog, hedged), "cpu"
            # A menu that supplies the CPU settles a "missing: cpu" read off its default.
            sheet.missing = [m for m in sheet.missing if not re.search(r"\b(cpus?|processors?)\b", m, re.I)]
            # "2x AMD EPYC 7543": the menu sets the socket count too.
            if m := re.match(r"\s*(\d)\s*x\s+", value, re.I):
                sheet.cpu_count = int(m[1])
                if sheet.cpu == value:
                    sheet.cpu = value[m.end() :]
        elif _RAM.search(label) and gb:
            field = "ram_gb"
            sheet.ram_gb = gb
            kind = re.search(r"\bDDR([2-5])\b", value, re.I)
            sheet.ram_type = f"ddr{kind[1]}" if kind else sheet.ram_type
        elif _DISK.search(label):
            field = "drives"
            if gb:
                kind = (
                    "nvme"
                    if re.search(r"nvme|m\.2", value, re.I)
                    else "hdd"
                    if re.search(r"hdd", value, re.I)
                    else "ssd"
                )
                sheet.drives = [Drive(kind, gb)]
            elif _NONE.search(value):
                sheet.drives = []
        else:
            continue
        sheet.evidence[field] = f"{label}: {value}"
    return sheet
