"""The vPLC scan cycle: read inputs, run the program, write outputs.

Inputs and outputs are named values called tags, as in a real PLC. The I/O
object hides where tags come from: in-process here, over the network later.
"""

import math
import time
from collections.abc import Callable, Mapping
from typing import Protocol

from edgelab.plant.coolant import CoolantLoop
from edgelab.vplc.pid import PID
from edgelab.vplc.timing import ScanTiming

Tags = dict[str, float]


class ProcessIO(Protocol):
    """Anything the scan cycle can read sensors from and write actuators to."""

    def read_inputs(self) -> Tags: ...

    def write_outputs(self, outputs: Mapping[str, float]) -> None: ...


class Program(Protocol):
    """The control logic: turns an input snapshot into output commands."""

    def run(self, inputs: Mapping[str, float], dt: float) -> Tags: ...


class LocalCoolantIO:
    """Direct, in-process connection to a CoolantLoop object."""

    def __init__(self, loop: CoolantLoop) -> None:
        self.loop = loop

    def read_inputs(self) -> Tags:
        return {
            "supply_temp_c": self.loop.supply_c,
            "return_temp_c": self.loop.return_c,
            "flow_kg_s": self.loop.flow_kg_s,
        }

    def write_outputs(self, outputs: Mapping[str, float]) -> None:
        self.loop.set_valve(outputs["valve_cmd"])


class CoolantControl:
    """Hold the coolant supply temperature at a setpoint with the valve.

    Too warm gives a positive error, and a positive error opens the valve.
    """

    def __init__(self, setpoint_c: float, pid: PID) -> None:
        self.setpoint_c = setpoint_c
        self.pid = pid

    def run(self, inputs: Mapping[str, float], dt: float) -> Tags:
        error = inputs["supply_temp_c"] - self.setpoint_c
        return {"valve_cmd": self.pid.update(error, dt)}


class ScanCycle:
    """One PLC task with a fixed period."""

    def __init__(self, io: ProcessIO, program: Program, period_s: float = 0.1) -> None:
        if period_s <= 0.0:
            raise ValueError(f"period must be positive, got {period_s}")
        self.io = io
        self.program = program
        self.period_s = period_s

    def scan(self, dt: float | None = None) -> Tags:
        """Run one scan and return the input snapshot together with the outputs.

        dt is the time since the previous scan, passed on to the program;
        without it, the nominal period.
        """
        inputs = self.io.read_inputs()
        outputs = self.program.run(inputs, self.period_s if dt is None else dt)
        self.io.write_outputs(outputs)
        return {**inputs, **outputs}

    def run(
        self,
        duration_s: float | None = None,
        on_scan: Callable[[int, Tags], None] | None = None,
        on_timing: Callable[[ScanTiming], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> int:
        """Scan on the wall clock every period_s until duration_s; return the scan count.

        Scan n is due at start + n * period_s, computed from the start each time,
        so small delays never add up. A scan that overruns its slot skips the
        missed slots and waits for the next one, keeping scans on the same time grid.
        The program gets the real time since the previous scan started as dt, so
        a controller still integrates correctly when slots are skipped.
        on_timing receives when each scan was due, started and ended.
        """
        start = clock()
        end = math.inf if duration_s is None else start + duration_s
        slot = 0
        scans = 0
        previous: float | None = None
        while True:
            began = clock()
            dt = self.period_s if previous is None else began - previous
            previous = began
            tags = self.scan(dt)
            finished = clock()
            if on_timing is not None:
                on_timing(ScanTiming(scans, slot, slot * self.period_s, began - start, finished - start))
            if on_scan is not None:
                on_scan(scans, tags)
            scans += 1
            elapsed = clock() - start
            slot = max(slot + 1, math.floor(elapsed / self.period_s) + 1)
            due = start + slot * self.period_s
            if due >= end:
                return scans
            sleep(max(0.0, due - clock()))
