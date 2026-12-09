"""Scan timing records and their statistics: lateness (jitter), scan time, overruns."""

import csv
import math
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ScanTiming:
    """When one scan was due, started and ended, in seconds since the first scan."""

    scan: int
    slot: int  # due slot number; a gap between scans means skipped slots
    due_s: float
    start_s: float
    end_s: float

    @property
    def lateness_s(self) -> float:
        return self.start_s - self.due_s

    @property
    def scan_time_s(self) -> float:
        return self.end_s - self.start_s


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value with at least p % of values at or below it."""
    if not values:
        raise ValueError("no values")
    if not 0.0 < p <= 100.0:
        raise ValueError(f"p must be in (0, 100], got {p}")
    ordered = sorted(values)
    return ordered[math.ceil(p / 100.0 * len(ordered)) - 1]


class TimingRecorder:
    """Collect ScanTiming records during a run; summarise and save them afterwards."""

    def __init__(self, period_s: float) -> None:
        self.period_s = period_s
        self.timings: list[ScanTiming] = []

    def add(self, timing: ScanTiming) -> None:
        self.timings.append(timing)

    def summary(self) -> dict[str, float]:
        lateness_ms = [t.lateness_s * 1000 for t in self.timings]
        scan_ms = [t.scan_time_s * 1000 for t in self.timings]
        result = {"scans": len(self.timings)}
        for name, values in (("lateness_ms", lateness_ms), ("scan_ms", scan_ms)):
            for p in (50, 95, 99):
                result[f"{name}_p{p}"] = percentile(values, p)
            result[f"{name}_max"] = max(values)
        result["overruns"] = sum(t.scan_time_s > self.period_s for t in self.timings)
        last_slot = self.timings[-1].slot
        result["skipped_slots"] = last_slot + 1 - len(self.timings)
        return result

    def format_summary(self) -> str:
        s = self.summary()
        return "\n".join([
            f"timing over {s['scans']} scans (period {self.period_s * 1000:g} ms)",
            "                   p50       p95       p99       max",
            "  lateness ms " + "".join(f"{s[f'lateness_ms_{k}']:10.3f}" for k in ("p50", "p95", "p99", "max")),
            "  scan time ms" + "".join(f"{s[f'scan_ms_{k}']:10.3f}" for k in ("p50", "p95", "p99", "max")),
            f"  overruns (scan time > period): {s['overruns']}",
            f"  skipped slots: {s['skipped_slots']}",
        ])

    def write_csv(self, path: str | Path) -> None:
        with open(path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["scan", "slot", "due_ms", "start_ms", "end_ms", "lateness_ms", "scan_ms"])
            for t in self.timings:
                writer.writerow([
                    t.scan, t.slot,
                    f"{t.due_s * 1000:.3f}", f"{t.start_s * 1000:.3f}", f"{t.end_s * 1000:.3f}",
                    f"{t.lateness_s * 1000:.3f}", f"{t.scan_time_s * 1000:.3f}",
                ])
