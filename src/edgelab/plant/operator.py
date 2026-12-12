"""A simulated operator that injects leaks on a schedule, for repeatable tests.

Each cycle: a leak starts, the leak is repaired some seconds later (sensor dry,
tank refilled), then the operator presses the reset button for a moment so
the vPLC can restart the loop. The operator also records, on the plant's own
clock, when the leak sensor turned wet and when the isolation command arrived.
"""

import csv
from dataclasses import dataclass, field
from pathlib import Path

from edgelab.plant.coolant import CoolantLoop


@dataclass(frozen=True)
class LeakSchedule:
    """Seconds, relative to each leak start, except period_s."""

    period_s: float = 60.0  # one leak per period; the first one after one period
    repair_after_s: float = 20.0
    reset_after_s: float = 25.0
    reset_hold_s: float = 1.0

    def __post_init__(self) -> None:
        if not 0.0 < self.repair_after_s < self.reset_after_s:
            raise ValueError("the leak must be repaired before the reset")
        if self.reset_after_s + self.reset_hold_s >= self.period_s:
            raise ValueError("each cycle must end before the next leak")


@dataclass
class LeakCycle:
    """What happened in one leak cycle; times in seconds since the plant started."""

    cycle: int
    leak_start_s: float
    sensor_wet_s: float | None = None
    isolated_s: float | None = None
    pump_stopped: bool = False
    reopened_s: float | None = None
    peak_supply_c: float = field(default=float("-inf"))

    @property
    def reaction_ms(self) -> float | None:
        if self.sensor_wet_s is None or self.isolated_s is None:
            return None
        return (self.isolated_s - self.sensor_wet_s) * 1000


class SimulatedOperator:
    def __init__(self, schedule: LeakSchedule, sensor_fault: bool = False) -> None:
        self.schedule = schedule
        self.sensor_fault = sensor_fault  # True: the leak sensor never reports wet
        self.cycles: list[LeakCycle] = []
        self.reset_pressed = False
        self._leak_t: float | None = None  # plant time of the current leak start
        self._repaired = False
        self._isolate_cmd = False

    @property
    def current(self) -> LeakCycle | None:
        return self.cycles[-1] if self.cycles else None

    def before_step(self, t: float, now_s: float, loop: CoolantLoop) -> None:
        """Apply this moment's scheduled events. t: plant time; now_s: wall clock."""
        s = self.schedule
        next_leak_t = s.period_s * (len(self.cycles) + 1)
        if t >= next_leak_t:
            loop.start_leak()
            self._leak_t = next_leak_t
            self._repaired = False
            self.cycles.append(LeakCycle(len(self.cycles) + 1, now_s))
        if self._leak_t is None:
            return
        age = t - self._leak_t
        if not self._repaired and age >= s.repair_after_s:
            loop.repair_leak()
            self._repaired = True
        self.reset_pressed = s.reset_after_s <= age < s.reset_after_s + s.reset_hold_s

    def after_step(self, now_s: float, loop: CoolantLoop) -> None:
        cycle = self.current
        if cycle is None:
            return
        if cycle.sensor_wet_s is None and self.sensor_wet(loop):
            cycle.sensor_wet_s = now_s
        cycle.peak_supply_c = max(cycle.peak_supply_c, loop.supply_c)

    def sensor_wet(self, loop: CoolantLoop) -> bool:
        return loop.leak_sensor_wet and not self.sensor_fault

    def on_interlock_command(self, now_s: float, isolate: bool, pump_stopped: bool) -> None:
        """Called on every holding register write; records isolate and reopen moments."""
        cycle = self.current
        if cycle is not None and isolate and not self._isolate_cmd and cycle.isolated_s is None:
            cycle.isolated_s = now_s
            cycle.pump_stopped = pump_stopped
        if cycle is not None and not isolate and self._isolate_cmd and cycle.reopened_s is None:
            cycle.reopened_s = now_s
        self._isolate_cmd = isolate


def describe(cycle: LeakCycle) -> str:
    def at(value: float | None) -> str:
        return "-" if value is None else f"{value:.1f} s"

    reaction = "no isolation" if cycle.reaction_ms is None else f"isolated after {cycle.reaction_ms:.1f} ms"
    pump = ", pump stopped" if cycle.pump_stopped else ""
    return (f"leak {cycle.cycle}: started {at(cycle.leak_start_s)}, sensor wet {at(cycle.sensor_wet_s)}, "
            f"{reaction}{pump}, reopened {at(cycle.reopened_s)}, peak supply {cycle.peak_supply_c:.2f} C")


def write_cycles_csv(cycles: list[LeakCycle], path: str | Path) -> None:
    def ms(value: float | None) -> str:
        return "" if value is None else f"{value * 1000:.3f}"

    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["cycle", "leak_start_ms", "sensor_wet_ms", "isolated_ms", "reaction_ms",
                         "pump_stopped", "reopened_ms", "peak_supply_c"])
        for c in cycles:
            reaction = "" if c.reaction_ms is None else f"{c.reaction_ms:.3f}"
            writer.writerow([c.cycle, ms(c.leak_start_s), ms(c.sensor_wet_s), ms(c.isolated_s), reaction,
                             int(c.pump_stopped), ms(c.reopened_s), f"{c.peak_supply_c:.2f}"])
