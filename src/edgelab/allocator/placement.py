"""`edgelab place`: decide whether each workload runs at the edge site or the cloud site.

A greedy planner over a small model, read from a TOML file with [sites.NAME] and
[workloads.NAME] tables (example: deploy/placement/lab.toml).

A site has a round-trip time to the devices, CPU to offer, an uplink for device data and
a flag saying whether it is local: on the devices' side of the WAN. A workload has a
latency target, a scan period, the device round trips in each scan, its processing time
per scan, a fixed part of its latency, a CPU request and the device data it reads.

For a workload at a site:

    scan    = round_trips * rtt + processing
    latency = period + scan + fixed

The latency is a worst case: an event that comes just after a read waits one period, then
one whole scan. The site is feasible when all of these hold:

- the workload does not have to keep running without the WAN, or the site is local;
- the scan fits in the period, so the task keeps its schedule;
- the latency meets the target;
- the site has the CPU left;
- for a site across the WAN, the device data fits in what is left of its uplink.

Critical workloads are placed first, then the rest, each group tightest target first. Each
workload takes the first feasible site in the preference order, and its CPU and uplink use
are taken off that site. A greedy plan is easy to explain and to check by hand; it does not
look for a better assignment overall.
"""

import argparse
import math
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Site:
    name: str
    local: bool
    rtt_ms: float
    cpu: float
    uplink_kbps: float = math.inf


@dataclass(frozen=True)
class Workload:
    name: str
    critical: bool = False
    needs_local: bool = False
    slo_ms: float | None = None
    period_ms: float = 0.0
    round_trips: int = 0
    processing_ms: float = 0.0
    fixed_ms: float = 0.0
    cpu: float = 0.0
    input_kbps: float = 0.0

    def scan_ms(self, site: Site) -> float:
        return self.round_trips * site.rtt_ms + self.processing_ms

    def latency_ms(self, site: Site) -> float:
        return self.period_ms + self.scan_ms(site) + self.fixed_ms


@dataclass
class Placement:
    workload: Workload
    site: Site | None = None
    rejected: dict[str, str] = field(default_factory=dict)  # site name -> reason


def rejection(workload: Workload, site: Site, cpu_left: float, uplink_left: float) -> str | None:
    """Why the workload cannot run at the site, or None when it can."""
    if workload.needs_local and not site.local:
        return "must keep running without the WAN"
    scan = workload.scan_ms(site)
    if workload.period_ms > 0 and scan > workload.period_ms:
        return f"scan {scan:.1f} ms does not fit its {workload.period_ms:g} ms period"
    latency = workload.latency_ms(site)
    if workload.slo_ms is not None and latency > workload.slo_ms:
        return f"latency {latency:.1f} ms misses its {workload.slo_ms:g} ms target"
    if workload.cpu > cpu_left + 1e-9:
        return f"needs {workload.cpu:g} CPU, {cpu_left:g} left"
    if not site.local and workload.input_kbps > uplink_left + 1e-9:
        return f"needs {workload.input_kbps:g} kbit/s of device data, uplink has {uplink_left:g} left"
    return None


def plan(sites: list[Site], workloads: list[Workload]) -> list[Placement]:
    """Place the workloads; sites are given in preference order."""
    cpu_left = {s.name: s.cpu for s in sites}
    uplink_left = {s.name: s.uplink_kbps for s in sites}
    order = sorted(workloads, key=lambda w: (not w.critical, math.inf if w.slo_ms is None else w.slo_ms))
    placements = []
    for workload in order:
        placement = Placement(workload)
        for site in sites:
            reason = rejection(workload, site, cpu_left[site.name], uplink_left[site.name])
            if reason is not None:
                placement.rejected[site.name] = reason
                continue
            placement.site = site
            cpu_left[site.name] -= workload.cpu
            if not site.local:
                uplink_left[site.name] -= workload.input_kbps
            break
        placements.append(placement)
    return placements


def from_config(config: dict) -> tuple[list[Site], list[Workload]]:
    """Sites in preference order (the `prefer` list, then any others) and the workloads."""
    try:
        sites = {name: Site(name=name, **values) for name, values in config["sites"].items()}
        workloads = [Workload(name=name, **values) for name, values in config["workloads"].items()]
    except KeyError as exc:
        raise ValueError(f"missing table {exc}") from exc
    except TypeError as exc:
        raise ValueError(f"bad site or workload: {exc}") from exc
    prefer = config.get("prefer", list(sites))
    unknown = [name for name in prefer if name not in sites]
    if unknown:
        raise ValueError(f"prefer names unknown sites: {', '.join(unknown)}")
    ordered = [sites[name] for name in prefer] + [s for name, s in sites.items() if name not in prefer]
    return ordered, workloads


def format_plan(placements: list[Placement]) -> str:
    lines = [f"{'workload':<14} {'site':<8} {'latency':>12} {'target':>12}"]
    for p in placements:
        w = p.workload
        site = p.site.name if p.site else "NONE"
        latency = f"{w.latency_ms(p.site):.1f} ms" if p.site and w.slo_ms is not None else "-"
        target = f"{w.slo_ms:g} ms" if w.slo_ms is not None else "-"
        lines.append(f"{w.name:<14} {site:<8} {latency:>12} {target:>12}")
        for name, reason in p.rejected.items():
            lines.append(f"{'':<14} not {name}: {reason}")
    return "\n".join(lines)


def cmd_place(args: argparse.Namespace) -> int:
    try:
        sites, workloads = from_config(tomllib.loads(Path(args.config).read_text()))
    except (OSError, tomllib.TOMLDecodeError, ValueError) as exc:
        print(f"place: {exc}")
        return 2
    placements = plan(sites, workloads)
    print(format_plan(placements))
    unplaced = [p.workload.name for p in placements if p.site is None and p.workload.critical]
    if unplaced:
        print(f"no feasible site for critical workloads: {', '.join(unplaced)}")
        return 1
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("place", help="Decide where each workload runs, edge or cloud")
    parser.add_argument("config", help="TOML file with [sites.NAME] and [workloads.NAME] tables")
    parser.set_defaults(func=cmd_place)
