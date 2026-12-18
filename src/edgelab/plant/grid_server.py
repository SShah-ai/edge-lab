"""The rack inlet grid as a Modbus TCP device, with an optional hot-spot operator.

`edgelab grid` takes a new sample of every cell once per second and serves it
in input registers (see the GRID_ section of edgelab.modbus_map). A detector
writes its alarm cell into a holding register. With --hotspot-every, a
simulated operator starts a hot spot in a random cell at a random moment once
per period, clears it after a fixed time, and records on the device's own
clock when each hot spot started, when the detector's alarm for it arrived,
and every alarm that did not belong to a hot spot (a false alarm).
"""

import argparse
import asyncio
import csv
import random
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from edgelab import modbus_map as mm
from edgelab.modbus_server import serve
from edgelab.plant.inlet_grid import InletGrid

SAMPLE_PERIOD_S = 1.0


@dataclass(frozen=True)
class HotSpotSchedule:
    period_s: float = 120.0  # one hot spot per period; the first one after one period
    window_s: float = 10.0  # each start is random within this window after the period mark
    duration_s: float = 60.0  # then the hot spot is cleared

    def __post_init__(self) -> None:
        if self.window_s < 0.0 or self.duration_s <= 0.0:
            raise ValueError("window must not be negative and duration must be positive")
        if self.window_s + self.duration_s >= self.period_s:
            raise ValueError("each hot spot must be cleared before the next period starts")


@dataclass
class HotSpotRecord:
    """One hot spot; times in seconds since the device started, cells numbered from 1."""

    number: int
    cell: int
    start_s: float
    alarm_s: float | None = None
    alarm_cell: int | None = None
    excess_k: float | None = None  # true excess of the alarm cell when the alarm arrived

    @property
    def latency_ms(self) -> float | None:
        return None if self.alarm_s is None else (self.alarm_s - self.start_s) * 1000


@dataclass(frozen=True)
class FalseAlarm:
    time_s: float
    cell: int


class GridDevice:
    """Grid model, register image and hot-spot operator; no networking in here."""

    def __init__(
        self,
        grid: InletGrid,
        schedule: HotSpotSchedule | None = None,
        seed: int = 0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.grid = grid
        self.schedule = schedule
        self._rng = random.Random(seed + 1)  # a separate stream from the grid's noise
        self._clock = clock
        self._start = clock()
        self.holding = [0, 0]  # alarm cell, detector heartbeat
        self.readings = grid.sample(0.0)
        self.sample_count = 0
        self.hotspots: list[HotSpotRecord] = []
        self.false_alarms: list[FalseAlarm] = []
        self.finished: list[HotSpotRecord] = []  # cleared hot spots not yet reported
        self._alarm_cell = 0
        self._next_start_s = self._draw_start(1) if schedule is not None else None

    def now_s(self) -> float:
        return self._clock() - self._start

    def _draw_start(self, number: int) -> float:
        s = self.schedule
        return number * s.period_s + self._rng.uniform(0.0, s.window_s)

    def step(self, dt: float) -> None:
        """Take one sample of every cell (called once per sample period)."""
        now = self.now_s()
        if self.schedule is not None:
            self._run_schedule(now)
        self.readings = self.grid.sample(now)
        self.sample_count = (self.sample_count + 1) % 0x10000

    def _run_schedule(self, now: float) -> None:
        grid = self.grid
        if grid.hotspot is not None and now >= grid.hotspot.start_s + self.schedule.duration_s:
            grid.clear_hotspot()
            self.finished.append(self.hotspots[-1])
        if grid.hotspot is None and now >= self._next_start_s:
            p = grid.params
            rack, position = self._rng.randrange(p.racks), self._rng.randrange(p.positions)
            # The hot spot starts at the drawn moment, which lies between samples.
            grid.start_hotspot(rack, position, self._next_start_s)
            self.hotspots.append(HotSpotRecord(len(self.hotspots) + 1, grid.cell(rack, position) + 1,
                                               self._next_start_s))
            self._next_start_s = self._draw_start(len(self.hotspots) + 1)

    def input_registers(self) -> list[int]:
        return [mm.encode(value, mm.TEMP_SCALE) for value in self.readings] + [self.sample_count]

    def write_holding(self, address: int, values: list[int]) -> None:
        for offset, value in enumerate(values):
            if 0 <= address + offset < mm.GRID_HOLDING_COUNT:
                self.holding[address + offset] = value
        cell = self.holding[mm.GHR_ALARM_CELL]
        if cell != 0 and cell != self._alarm_cell:
            self._on_new_alarm(cell)
        self._alarm_cell = cell

    def _on_new_alarm(self, cell: int) -> None:
        now = self.now_s()
        shares = self.grid.hotspot_cells()
        if shares and (cell - 1) in shares:
            record = self.hotspots[-1]
            if record.alarm_s is None:  # later alarms inside the same hot spot add nothing
                record.alarm_s = now
                record.alarm_cell = cell
                record.excess_k = shares[cell - 1] * self.grid.centre_excess_k(now)
        else:
            self.false_alarms.append(FalseAlarm(now, cell))


def describe_hotspot(record: HotSpotRecord) -> str:
    if record.alarm_s is None:
        found = "not detected"
    else:
        found = (f"detected after {record.latency_ms / 1000:.2f} s at cell {record.alarm_cell} "
                 f"(excess {record.excess_k:.2f} K)")
    return f"hot spot {record.number} at cell {record.cell}, started {record.start_s:.2f} s: {found}"


def write_grid_events_csv(device: GridDevice, path: str | Path) -> None:
    def ms(value: float | None) -> str:
        return "" if value is None else f"{value * 1000:.3f}"

    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["kind", "number", "cell", "start_ms", "alarm_ms", "latency_ms", "alarm_cell", "excess_k"])
        for h in device.hotspots:
            latency = "" if h.latency_ms is None else f"{h.latency_ms:.3f}"
            excess = "" if h.excess_k is None else f"{h.excess_k:.3f}"
            writer.writerow(["hotspot", h.number, h.cell, ms(h.start_s), ms(h.alarm_s), latency,
                             "" if h.alarm_cell is None else h.alarm_cell, excess])
        for n, fa in enumerate(device.false_alarms, start=1):
            writer.writerow(["false_alarm", n, "", "", ms(fa.time_s), "", fa.cell, ""])


def status_line(device: GridDevice) -> str:
    values = device.readings
    hot = device.grid.hotspot
    hot_text = "none" if hot is None else (
        f"cell {device.grid.cell(hot.rack, hot.position) + 1} +{device.grid.centre_excess_k(device.now_s()):.2f} K")
    alarm = device.holding[mm.GHR_ALARM_CELL]
    return (f"t {device.now_s():7.1f} s  sample {device.sample_count:5d}  "
            f"min {min(values):5.2f} C  max {max(values):5.2f} C  hot spot {hot_text}  "
            f"alarm {'cell ' + str(alarm) if alarm else 'none'}")


def cmd_grid(args: argparse.Namespace) -> int:
    schedule = None
    if args.hotspot_every is not None:
        try:
            schedule = HotSpotSchedule(args.hotspot_every, duration_s=args.hotspot_duration)
        except ValueError as exc:
            print(f"edgelab grid: {exc}", file=sys.stderr)
            return 2
    device = GridDevice(InletGrid(seed=args.seed), schedule, seed=args.seed)
    reported_false = 0

    def on_step(dev: GridDevice) -> None:
        nonlocal reported_false
        if dev.sample_count % 10 == 0:
            print(status_line(dev), flush=True)
        while dev.finished:
            print(describe_hotspot(dev.finished.pop(0)), flush=True)
        while reported_false < len(dev.false_alarms):
            fa = dev.false_alarms[reported_false]
            print(f"FALSE ALARM at {fa.time_s:.2f} s: cell {fa.cell}", flush=True)
            reported_false += 1

    print(f"inlet grid serving Modbus TCP on {args.host}:{args.port} (Ctrl+C to stop)", flush=True)
    try:
        asyncio.run(serve(device, args.host, args.port, step_s=SAMPLE_PERIOD_S, duration_s=args.duration,
                          on_step=on_step))
    except KeyboardInterrupt:
        print("grid stopped")
    except OSError as exc:
        print(f"grid: {exc}", file=sys.stderr)
        return 1
    finally:
        if device.hotspots:
            detected = sum(h.alarm_s is not None for h in device.hotspots)
            print(f"{len(device.hotspots)} hot spots, {detected} detected, "
                  f"{len(device.false_alarms)} false alarms")
            if args.events:
                write_grid_events_csv(device, args.events)
                print(f"events written to {args.events}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("grid", help="Run the rack inlet temperature grid as a Modbus TCP server")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1; 0.0.0.0 for all interfaces)")
    parser.add_argument("--port", type=int, default=mm.GRID_DEFAULT_PORT,
                        help=f"TCP port (default {mm.GRID_DEFAULT_PORT})")
    parser.add_argument("--seed", type=int, default=0, help="seed for sensor values and hot spots (default 0)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--hotspot-every", type=float, metavar="S",
                        help="start a hot spot every S seconds, first one after S seconds (default: none)")
    parser.add_argument("--hotspot-duration", type=float, default=60.0, metavar="S",
                        help="clear each hot spot S seconds after it starts (default 60)")
    parser.add_argument("--events", metavar="FILE", help="write hot spots and false alarms to FILE as CSV")
    parser.set_defaults(func=cmd_grid)
