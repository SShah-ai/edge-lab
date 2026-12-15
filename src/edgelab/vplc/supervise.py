"""Run a scan cycle over a network connection, reconnecting after a lost link.

A run is made of segments. Each segment connects, reads the inputs once, asks
the caller for the program to run (a fresh one, or the same one prepared to
resume), and scans until the duration is over or the connection fails. After
a failure the supervisor closes the connection and tries again every retry_s
seconds; without retry_s the ConnectionError goes to the caller.

Scan numbers, slots and times continue across segments as if the run had
never stopped: slot numbers count from the start of the run, so the scans
that an outage made impossible show up as skipped slots.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from edgelab.vplc.scan import Program, ProcessIO, ScanCycle, Tags
from edgelab.vplc.timing import ScanTiming


class ConnectedIO(ProcessIO, Protocol):
    def connect(self) -> None: ...

    def close(self) -> None: ...


@dataclass
class SupervisedRun:
    scans: int = 0
    outages: list[tuple[float, float]] = field(default_factory=list)  # (lost, back) seconds since start


def run_supervised(
    io: ConnectedIO,
    prepare: Callable[[Tags, bool], Program],
    period_s: float,
    duration_s: float | None = None,
    retry_s: float | None = None,
    on_scan: Callable[[int, Tags], None] | None = None,
    on_timing: Callable[[ScanTiming], None] | None = None,
    on_event: Callable[[str], None] = print,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> SupervisedRun:
    """prepare(first_inputs, resumed) returns the program for the next segment."""
    start = clock()
    end = None if duration_s is None else start + duration_s
    run = SupervisedRun()
    lost_at: float | None = None

    def remaining() -> float | None:
        return None if end is None else end - clock()

    while remaining() is None or remaining() > 0:
        scan_base = run.scans
        try:
            io.connect()
            program = prepare(io.read_inputs(), lost_at is not None)
            if lost_at is not None:
                back = clock() - start
                run.outages.append((lost_at, back))
                on_event(f"connection back after {back - lost_at:.1f} s; resuming")
                lost_at = None
            base_s = clock() - start
            slot_base = round(base_s / period_s)

            def timing(t: ScanTiming) -> None:
                if on_timing is not None:
                    on_timing(ScanTiming(t.scan + scan_base, t.slot + slot_base, t.due_s + base_s,
                                         t.start_s + base_s, t.end_s + base_s))

            def scan(n: int, tags: Tags) -> None:
                run.scans = scan_base + n + 1
                if on_scan is not None:
                    on_scan(scan_base + n, tags)

            left = remaining()
            if left is not None and left <= 0:
                break
            ScanCycle(io, program, period_s).run(duration_s=left, on_scan=scan, on_timing=timing,
                                                 clock=clock, sleep=sleep)
            break
        except ConnectionError as exc:
            if retry_s is None:
                raise
            io.close()
            if lost_at is None:
                lost_at = clock() - start
                on_event(f"connection lost: {exc}; retrying every {retry_s:g} s")
            left = remaining()
            sleep(retry_s if left is None else max(0.0, min(retry_s, left)))
    if lost_at is not None:
        on_event("run ended while the connection was down")
    return run
