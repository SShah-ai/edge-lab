"""`edgelab allocate`: keep latency-critical tasks within their target by limiting the CPU of other work.

Every second the allocator reads each critical task's completion time histogram
(edgelab.metrics, served by `edgelab vplc --metrics-port` and `edgelab detector
--metrics-port`) and works out its 95th percentile over the last 5 s from the change in
the bucket counts. Then it adjusts the CPU limit of one cgroup that holds the
non-critical work, by additive increase and multiplicative decrease, as TCP does with its
congestion window:

- any task above 80 % of the target: halve the limit;
- otherwise: give back 0.1 CPU, so the limit keeps probing for the most it can allow;
- no decision while a task has no new scans, or less than a full window of them.

A decrease starts a new window: the scans from before it say nothing about the new limit,
so the next decision waits until 5 s of scans have run under it.

The limit stays between --min-cpu and --max-cpu and is written to the cgroup's cpu.max
file as a quota per 97 ms period: 1.5 CPUs is "145500 97000". The usual 100 ms period would
stay in step with the vPLC's 100 ms scan: every scan of a run would meet the same part of
the quota period, and the result would depend on when the run started. At 97 ms the scans
move through the whole period every 3.2 s, inside one window.

On a cgroup v2 system the file is /sys/fs/cgroup + the unit's ControlGroup, as
`systemctl --user show -p ControlGroup` prints it. systemd does not rewrite cpu.max unless
the unit's CPU properties are changed.

With --dry-run nothing is written: the allocator only logs what it would do.
"""

import argparse
import csv
import math
import time
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from edgelab.metrics import METRIC

PERIOD_US = 97_000


@dataclass(frozen=True)
class Snapshot:
    """Cumulative bucket counts of one histogram at one moment."""

    t_s: float
    bounds_s: tuple[float, ...]  # upper bounds, the last one is +Inf
    counts: tuple[float, ...]


def parse_histogram(text: str, metric: str = METRIC) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """Upper bounds and cumulative counts of the metric's buckets in a Prometheus text page."""
    from prometheus_client.parser import text_string_to_metric_families

    buckets = {}
    for family in text_string_to_metric_families(text):
        if family.name != metric:
            continue
        for sample in family.samples:
            if sample.name == f"{metric}_bucket":
                buckets[float(sample.labels["le"])] = sample.value
    if not buckets:
        raise ValueError(f"no {metric} histogram in the page")
    bounds = tuple(sorted(buckets))
    return bounds, tuple(buckets[b] for b in bounds)


def window_quantile(old: Snapshot | None, new: Snapshot, q: float) -> tuple[float | None, int]:
    """The q quantile of the observations between two snapshots, and how many there were.

    Linear interpolation inside the bucket that holds the quantile, from the bucket below's
    upper bound (0 for the first bucket). A quantile in the +Inf bucket gives the largest
    finite bound, as Prometheus's histogram_quantile does.
    """
    previous = old.counts if old is not None else (0.0,) * len(new.counts)
    delta = [n - o for n, o in zip(new.counts, previous)]
    total = delta[-1]
    if total <= 0:
        return None, 0
    rank = q * total
    lower, below = 0.0, 0.0
    for bound, cumulative in zip(new.bounds_s, delta):
        if cumulative >= rank:
            if math.isinf(bound):
                return lower, int(total)
            in_bucket = cumulative - below
            return lower + (bound - lower) * (rank - below) / in_bucket, int(total)
        lower, below = bound, cumulative
    return lower, int(total)


@dataclass
class Aimd:
    """The limit for non-critical work, in CPUs, and the rule that moves it."""

    target_s: float
    cpu: float = 8.0
    min_cpu: float = 0.5
    max_cpu: float = 8.0
    high: float = 0.8
    increase: float = 0.1
    decrease: float = 0.5

    def step(self, latencies_s: list[float | None]) -> str:
        """Apply one step for the tasks' latest percentiles; return what happened to the limit."""
        if not latencies_s or any(x is None for x in latencies_s):
            return "hold"
        before = self.cpu
        if max(latencies_s) > self.high * self.target_s:
            self.cpu = max(self.min_cpu, self.cpu * self.decrease)
        else:
            self.cpu = min(self.max_cpu, round(self.cpu + self.increase, 6))
        if self.cpu == before:
            return "hold"  # already at the lowest or highest limit
        return "decrease" if self.cpu < before else "increase"


def write_cpu_max(cgroup: Path, cpu: float, period_us: int = PERIOD_US) -> None:
    """Limit the cgroup to cpu CPUs: a quota of cpu x period in every period."""
    (cgroup / "cpu.max").write_text(f"{round(cpu * period_us)} {period_us}\n")


def fetch(url: str, timeout_s: float = 0.5) -> str:
    with urllib.request.urlopen(url, timeout=timeout_s) as response:
        return response.read().decode()


def run(
    tasks: dict[str, str],
    controller: Aimd,
    cgroup: Path | None,
    interval_s: float = 1.0,
    window_s: float = 5.0,
    duration_s: float | None = None,
    log: Callable[[dict], None] | None = None,
    read: Callable[[str], str] = fetch,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the control loop on a fixed time grid; return the number of steps."""
    history = {name: deque() for name in tasks}
    if cgroup is not None:
        write_cpu_max(cgroup, controller.cpu)
    full_window_s = window_s - interval_s / 2  # steps are not exactly interval_s apart
    last_step = None if duration_s is None else math.floor(duration_s / interval_s + 1e-9)
    start = clock()
    steps = 0
    while last_step is None or steps <= last_step:
        now = clock() - start
        row = {"t_s": round(now, 3)}
        latencies = []
        waiting = False
        for name, url in tasks.items():
            try:
                bounds, counts = parse_histogram(read(url))
            except (OSError, ValueError):
                latencies.append(None)
                row[f"{name}_p95_ms"], row[f"{name}_scans"] = "", 0
                continue
            snapshots = history[name]
            snapshots.append(Snapshot(now, bounds, counts))
            while len(snapshots) > 1 and now - snapshots[1].t_s >= full_window_s:
                snapshots.popleft()
            p95, scans = window_quantile(snapshots[0], snapshots[-1], 0.95)
            if now - snapshots[0].t_s < full_window_s:
                waiting = True  # logged, but not used for a decision
            latencies.append(p95)
            row[f"{name}_p95_ms"] = "" if p95 is None else round(p95 * 1000, 4)
            row[f"{name}_scans"] = scans
        row["action"] = "wait" if waiting else controller.step(latencies)
        if cgroup is not None and row["action"] in ("decrease", "increase"):
            write_cpu_max(cgroup, controller.cpu)
        if row["action"] == "decrease":
            for snapshots in history.values():  # start a new window from this moment
                while len(snapshots) > 1:
                    snapshots.popleft()
        row["cpu"] = controller.cpu
        if log is not None:
            log(row)
        steps += 1
        sleep(max(0.0, start + steps * interval_s - clock()))
    return steps


def parse_task(text: str) -> tuple[str, str]:
    name, sep, url = text.partition("=")
    if not sep or not name or not url:
        raise argparse.ArgumentTypeError(f"expected NAME=URL, got {text!r}")
    return name, url


def cmd_allocate(args: argparse.Namespace) -> int:
    if args.cgroup is None and not args.dry_run:
        print("allocate: give --cgroup DIR, or --dry-run to only log")
        return 2
    cgroup = None if args.dry_run else Path(args.cgroup)
    if cgroup is not None and not (cgroup / "cpu.max").exists():
        print(f"allocate: {cgroup / 'cpu.max'} does not exist; is the cpu controller enabled there?")
        return 2
    tasks = dict(args.task)
    controller = Aimd(target_s=args.slo_ms / 1000, cpu=args.max_cpu, min_cpu=args.min_cpu, max_cpu=args.max_cpu)
    fields = ["t_s"] + [f"{n}_{k}" for n in tasks for k in ("p95_ms", "scans")] + ["action", "cpu"]
    log_file = open(args.log, "w", newline="") if args.log else None
    writer = csv.DictWriter(log_file, fieldnames=fields) if log_file else None
    if writer:
        writer.writeheader()
    status_steps = max(1, round(5.0 / args.interval))
    count = 0

    def log(row: dict) -> None:
        nonlocal count
        if writer:
            writer.writerow(row)
            log_file.flush()
        if count % status_steps == 0:
            parts = "  ".join(f"{n} p95 {row[f'{n}_p95_ms'] or '-'} ms" for n in tasks)
            print(f"t {row['t_s']:7.1f} s  {parts}  {row['action']:<8}  limit {row['cpu']:g} CPU", flush=True)
        count += 1

    mode = "dry run, nothing written" if cgroup is None else f"writing {cgroup / 'cpu.max'}"
    print(f"allocator: target p95 {args.slo_ms:g} ms for {', '.join(tasks)}; limit {args.min_cpu:g} to "
          f"{args.max_cpu:g} CPU; {mode} (Ctrl+C to stop)", flush=True)
    try:
        run(tasks, controller, cgroup, args.interval, args.window, args.duration, log)
    except KeyboardInterrupt:
        print("allocator stopped")
    finally:
        if log_file:
            log_file.close()
            print(f"allocator log written to {args.log}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("allocate", help="Limit non-critical CPU so critical tasks meet their latency target")
    parser.add_argument("--task", action="append", type=parse_task, required=True, metavar="NAME=URL",
                        help="a critical task and its metrics page, e.g. vplc=http://127.0.0.1:9101/metrics")
    parser.add_argument("--slo-ms", type=float, default=2.0, help="target for each task's p95, ms (default 2)")
    parser.add_argument("--cgroup", metavar="DIR", help="cgroup directory of the non-critical work")
    parser.add_argument("--dry-run", action="store_true", help="only log; do not write cpu.max")
    parser.add_argument("--min-cpu", type=float, default=0.5, help="lowest limit in CPUs (default 0.5)")
    parser.add_argument("--max-cpu", type=float, default=8.0, help="highest limit and the start value (default 8)")
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between steps (default 1)")
    parser.add_argument("--window", type=float, default=5.0, help="seconds of scans in each percentile (default 5)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--log", metavar="FILE", help="write one CSV row per step to FILE")
    parser.set_defaults(func=cmd_allocate)
