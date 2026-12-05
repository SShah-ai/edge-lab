"""The vPLC scan cycle: read inputs, run the program, write outputs.

Inputs and outputs are named values called tags, as in a real PLC. The I/O
object hides where tags come from: in-process here, over the network later.
"""

from collections.abc import Mapping
from typing import Protocol

from edgelab.plant.coolant import CoolantLoop
from edgelab.vplc.pid import PID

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

    def scan(self) -> Tags:
        """Run one scan and return the input snapshot together with the outputs."""
        inputs = self.io.read_inputs()
        outputs = self.program.run(inputs, self.period_s)
        self.io.write_outputs(outputs)
        return {**inputs, **outputs}
