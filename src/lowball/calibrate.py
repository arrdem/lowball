"""Measure our own fleet, to check the model against it.

Two instruments, because neither is enough alone:

- **buildbarn metrics** (`summarize`): mean `Running`-stage seconds per
  successful action, per worker, from each bb_worker's Prometheus endpoint.
  This is the real workload, but it measures per-action speed at each
  worker's *admission* level: bignode admits 16 actions on 64 threads (no
  SMT contention), a fleet node 8 on 16 (full contention). It cannot say
  what a fully loaded machine delivers.
- **`lowball bench`**: a fixed compile workload at full occupancy. A
  controlled ratio between machines, on a synthetic workload.

They agree when the bench ratio sits a little above the metrics' as-configured
FNE (SMT and turbo headroom explain the gap). They also find sick nodes: a
worker much slower than its identical siblings is a hardware problem.

Metrics come from either per-pod dumps (`parse`/`summarize`, counters since
each pod started) or the cluster's Prometheus (`fetch_daily`/`relative`).
Prometheus is better: absolute seconds per action swing 4-5x from day to day
with the workload mix, so it compares hosts *within each day* and takes the
median of those same-day ratios. Keep the window inside one slot
configuration; per-action speed depends on how many actions share a node.
"""

import re
import statistics
import time
from dataclasses import dataclass, field

import httpx

from lowball.buildsheet import Fleet

_SERIES = re.compile(
    r"^buildbarn_builder_build_executor_duration_seconds_(sum|count)"
    r'\{grpc_code="",result="Success",stage="(\w+)"\} ([0-9.eE+-]+)$'
)
# A worker this much slower than its class median is flagged.
OUTLIER = 1.20


@dataclass
class WorkerStats:
    host: str
    actions: int
    running_s: float
    fetching_s: float
    uploading_s: float


def parse(host: str, text: str) -> WorkerStats | None:
    """Mean per-stage seconds over successful actions, from one metrics dump."""
    sums, counts = {}, {}
    for line in text.splitlines():
        m = _SERIES.match(line.strip())
        if m:
            (sums if m[1] == "sum" else counts)[m[2]] = float(m[3])
    n = counts.get("Running")
    if not n:
        return None
    return WorkerStats(
        host=host,
        actions=int(n),
        running_s=sums["Running"] / n,
        fetching_s=sums.get("FetchingInputs", 0.0) / n,
        uploading_s=sums.get("UploadingOutputs", 0.0) / n,
    )


def host_of(name: str, text: str) -> str:
    """`# node <host>` on the first line wins; else the dump's file stem."""
    first = text.split("\n", 1)[0]
    m = re.match(r"#\s*node\s+(\S+)", first)
    return m.group(1) if m else name


@dataclass
class ClassStats:
    node: str  # node class name in the fleet file
    slots: int
    running_s: float  # median over the class's healthy workers
    fne_as_configured: float  # throughput at configured slots, vs the anchor
    workers: list[WorkerStats]
    outliers: list[WorkerStats]


def summarize(workers: list[WorkerStats], fleet: Fleet) -> list[ClassStats]:
    by_host = {h: n for n in fleet.nodes for h in n.get("hosts", [])}
    groups: dict[str, list[WorkerStats]] = {}
    for w in workers:
        if w.host in by_host:
            groups.setdefault(by_host[w.host]["name"], []).append(w)

    def stats(ws):
        med = statistics.median(w.running_s for w in ws)
        outliers = [w for w in ws if w.running_s > med * OUTLIER]
        healthy = [w for w in ws if w not in outliers] or ws
        return statistics.median(w.running_s for w in healthy), outliers

    anchor = fleet.anchor["name"]
    if anchor not in groups:
        raise ValueError(f"no metrics for any {anchor!r} host; cannot express FNE")
    anchor_run, _ = stats(groups[anchor])
    out = []
    for name, ws in groups.items():
        node = next(n for n in fleet.nodes if n["name"] == name)
        run, outliers = stats(ws)
        fne = (node["slots"] / fleet.anchor["slots"]) * (anchor_run / run)
        out.append(ClassStats(name, node["slots"], run, fne, ws, outliers))
    return sorted(out, key=lambda c: c.node)


# --- From Prometheus ---------------------------------------------------------

_M = "buildbarn_builder_build_executor_duration_seconds"
_Q = "buildbarn_builder_in_memory_build_queue_tasks_queued_duration_seconds"
_X = "buildbarn_builder_in_memory_build_queue_tasks_executing_duration_seconds"
_WORKERS = 'job=~"buildbarn-worker-(metrics|fat-metrics)"'
# Worker series carry no node label, so they are joined through
# kube-state-metrics. max_over_time keeps pods a rollout replaced mid-window;
# node!="" drops the Pending-phase series that would make the join ambiguous.
_JOIN = (
    "on (pod) group_left(node) max by (pod, node) "
    '(max_over_time(kube_pod_info{{namespace="buildbarn",node!=""}}[{step}]))'
)
# Scheduler queue classes, from the platform each action asked for.
_CLASS = (
    'label_replace(label_replace(label_replace({m}, "cls", "standard", "platform", ".*"), '
    '"cls", "isolated", "platform", ".*isolated.*"), "cls", "graphics", "instance_name_prefix", "graphics.*")'
)
DAY = 86400
MIN_ACTIONS = 500


class Prometheus:
    def __init__(self, url: str, client: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.client = client or httpx.Client(timeout=300)

    def range(self, expr: str, days: int, step: str = "1d", by: str = "node") -> dict[str, dict[int, float]]:
        """{label value: {unix time: value}} over the last `days` whole days."""
        end = int(time.time()) // DAY * DAY
        resp = self.client.get(
            f"{self.url}/api/v1/query_range",
            params={"query": expr, "start": end - days * DAY, "end": end, "step": step},
        )
        data = resp.json()
        if data.get("status") != "success":
            raise RuntimeError(f"prometheus: {data.get('error', resp.status_code)}")
        return {r["metric"].get(by, "?"): {int(t): float(v) for t, v in r["values"]} for r in data["data"]["result"]}


@dataclass
class Day:
    running_sum: float
    count: float
    busy_s: float  # every stage, any result: the time a slot was held


def fetch_daily(prom: Prometheus, days: int) -> dict[str, dict[int, Day]]:
    join = _JOIN.format(step="1d")
    ok = f'{_WORKERS},grpc_code="",result="Success",stage="Running"'
    run = prom.range(f"sum by (node) (increase({_M}_sum{{{ok}}}[1d]) * {join})", days)
    cnt = prom.range(f"sum by (node) (increase({_M}_count{{{ok}}}[1d]) * {join})", days)
    busy = prom.range(f"sum by (node) (increase({_M}_sum{{{_WORKERS}}}[1d]) * {join})", days)
    return {
        host: {t: Day(run.get(host, {}).get(t, 0.0), c, busy.get(host, {}).get(t, 0.0)) for t, c in days_.items()}
        for host, days_ in cnt.items()
    }


@dataclass
class HostRatio:
    host: str
    ratio: float  # median same-day seconds/action vs the anchor class median
    days: int
    utilisation: float  # mean daily fraction of slot-seconds held
    peak_utilisation: float


@dataclass
class ClassRatio:
    node: str
    slots: int
    ratio: float  # per-action time vs a fleet node; < 1 is faster
    fne_as_configured: float
    hosts: list[HostRatio] = field(default_factory=list)
    outliers: list[HostRatio] = field(default_factory=list)


def relative(daily: dict[str, dict[int, Day]], fleet: Fleet) -> list[ClassRatio]:
    """Per-class speed from same-day ratios against the anchor class's median host."""
    nodes = {h: n for n in fleet.nodes for h in n.get("hosts", [])}
    anchor_hosts = [h for h in fleet.anchor.get("hosts", []) if h in daily]
    if not anchor_hosts:
        raise ValueError(f"no metrics for any {fleet.anchor['name']!r} host")

    def mean(host, t):
        d = daily[host].get(t)
        return d.running_sum / d.count if d and d.count >= MIN_ACTIONS else None

    ratios: dict[str, list[float]] = {}
    for t in sorted({t for days_ in daily.values() for t in days_}):
        base = [m for h in anchor_hosts if (m := mean(h, t)) is not None]
        if len(base) < max(1, len(anchor_hosts) // 2 + 1):
            continue
        med = statistics.median(base)
        for host in daily:
            if host in nodes and (m := mean(host, t)) is not None:
                ratios.setdefault(host, []).append(m / med)

    classes: dict[str, ClassRatio] = {}
    for host, rs in ratios.items():
        node = nodes[host]
        util = [d.busy_s / (node["slots"] * DAY) for d in daily[host].values()]
        hr = HostRatio(host, statistics.median(rs), len(rs), statistics.mean(util), max(util))
        cls = classes.setdefault(node["name"], ClassRatio(node["name"], node["slots"], 0.0, 0.0))
        cls.hosts.append(hr)
    for cls in classes.values():
        med = statistics.median(h.ratio for h in cls.hosts)
        cls.outliers = [h for h in cls.hosts if h.ratio > med * OUTLIER]
        healthy = [h for h in cls.hosts if h not in cls.outliers] or cls.hosts
        cls.ratio = statistics.median(h.ratio for h in healthy)
        cls.fne_as_configured = (cls.slots / fleet.anchor["slots"]) / cls.ratio
    return sorted(classes.values(), key=lambda c: c.node)


@dataclass
class QueueStats:
    cls: str
    actions: int
    queued_share: float  # queue wait / (queue wait + execution)
    mean_wait_s: float


def queue_wait(prom: Prometheus, days: int) -> list[QueueStats]:
    """How long actions wait for a slot, per scheduler class, over busy hours."""

    def per_class(metric):
        return prom.range(f"sum by (cls) ({_CLASS.format(m=f'increase({metric}[1h])')})", days, "1h", "cls")

    return summarize_queue(per_class(f"{_Q}_count"), per_class(f"{_Q}_sum"), per_class(f"{_X}_sum"))


def summarize_queue(count, wait, execute, min_per_hour: int = 20) -> list[QueueStats]:
    out = []
    for cls, hours in count.items():
        busy = [t for t, n in hours.items() if n >= min_per_hour]
        n = sum(hours[t] for t in busy)
        w = sum(wait.get(cls, {}).get(t, 0.0) for t in busy)
        x = sum(execute.get(cls, {}).get(t, 0.0) for t in busy)
        if n:
            out.append(QueueStats(cls, int(n), w / (w + x) if w + x else 0.0, w / n))
    return sorted(out, key=lambda q: -q.actions)
