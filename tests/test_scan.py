"""Tests for the vPLC scan cycle and the coolant control program."""

import pytest

from edgelab.plant.coolant import CoolantLoop, CoolantLoopParams, operating_point
from edgelab.vplc.pid import PID, lambda_tuning
from edgelab.vplc.scan import CoolantControl, LocalCoolantIO, ScanCycle


class RecordingIO:
    def __init__(self):
        self.calls = []

    def read_inputs(self):
        self.calls.append("read")
        return {"x": 1.0}

    def write_outputs(self, outputs):
        self.calls.append(("write", dict(outputs)))


class DoublingProgram:
    def __init__(self, io):
        self.io = io

    def run(self, inputs, dt):
        self.io.calls.append("run")
        return {"y": 2 * inputs["x"]}


def test_scan_reads_then_runs_then_writes():
    io = RecordingIO()
    tags = ScanCycle(io, DoublingProgram(io)).scan()
    assert io.calls == ["read", "run", ("write", {"y": 2.0})]
    assert tags == {"x": 1.0, "y": 2.0}


def test_local_io_exposes_plant_tags_and_drives_valve():
    loop = CoolantLoop()
    io = LocalCoolantIO(loop)
    assert set(io.read_inputs()) == {"supply_temp_c", "return_temp_c", "flow_kg_s"}
    io.write_outputs({"valve_cmd": 0.3})
    assert loop.valve == 0.3


def test_too_warm_opens_the_valve():
    pid = PID(kp=0.1)
    out = CoolantControl(35.0, pid).run({"supply_temp_c": 37.0}, 0.1)
    assert out["valve_cmd"] == pytest.approx(0.2)


def test_closed_loop_returns_to_setpoint():
    params = CoolantLoopParams(initial_supply_c=37.0)  # start 2 K too warm
    loop = CoolantLoop(params)
    loop.set_heat_load(params.design_load_w)
    valve, gain, tau = operating_point(params, 35.0, params.design_load_w)
    pid = PID(*lambda_tuning(gain, tau, 60.0))
    pid.reset(valve)
    cycle = ScanCycle(LocalCoolantIO(loop), CoolantControl(35.0, pid), 0.1)
    for _ in range(12_000):  # 20 simulated minutes
        cycle.scan()
        loop.step(0.1)
    assert loop.supply_c == pytest.approx(35.0, abs=0.05)
    assert loop.valve == pytest.approx(valve, abs=0.01)


class FakeClock:
    """Time that only moves when the code sleeps or a scan takes time."""

    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def test_run_keeps_absolute_deadlines():
    clock = FakeClock()
    io = RecordingIO()
    cycle = ScanCycle(io, DoublingProgram(io), period_s=0.1)

    def costly_scan(n, tags):
        clock.now += 0.03  # each scan takes 30 ms

    scans = cycle.run(duration_s=1.0, on_scan=costly_scan, clock=clock.time, sleep=clock.sleep)
    assert scans == 10
    assert clock.sleeps == pytest.approx([0.07] * 9)  # no sleep after the last scan


def test_run_skips_slots_after_overrun():
    clock = FakeClock()
    io = RecordingIO()
    cycle = ScanCycle(io, DoublingProgram(io), period_s=0.1)

    def one_slow_scan(n, tags):
        clock.now += 0.25 if n == 0 else 0.01

    scans = cycle.run(duration_s=1.0, on_scan=one_slow_scan, clock=clock.time, sleep=clock.sleep)
    # Scan 0 runs until 0.25 s, so slots 0.1 and 0.2 are skipped and the next scan waits for 0.3.
    assert clock.sleeps[0] == pytest.approx(0.05)
    assert scans == 8  # 0.0, then 0.3, 0.4, ..., 0.9


class SlowIO(RecordingIO):
    """I/O whose read takes a set time on a fake clock, like a network round trip."""

    def __init__(self, clock, read_times_s):
        super().__init__()
        self.clock = clock
        self.read_times_s = list(read_times_s)

    def read_inputs(self):
        self.clock.now += self.read_times_s.pop(0)
        return super().read_inputs()


def test_run_reports_timing_of_each_scan():
    clock = FakeClock()
    io = SlowIO(clock, [0.002, 0.15, 0.002, 0.002])
    timings = []
    cycle = ScanCycle(io, DoublingProgram(io), period_s=0.1)
    cycle.run(duration_s=0.4, on_timing=timings.append, clock=clock.time, sleep=clock.sleep)
    assert [t.slot for t in timings] == [0, 1, 3]  # scan 1 overran, slot 2 skipped
    assert [t.scan_time_s for t in timings] == pytest.approx([0.002, 0.15, 0.002])
    assert all(t.lateness_s == pytest.approx(0.0) for t in timings)


class DtRecorder:
    def __init__(self):
        self.dts = []

    def run(self, inputs, dt):
        self.dts.append(dt)
        return {}


def test_run_passes_the_real_time_since_the_previous_scan_as_dt():
    clock = FakeClock()
    io = SlowIO(clock, [0.002, 0.25, 0.002, 0.002])
    program = DtRecorder()
    ScanCycle(io, program, period_s=0.1).run(duration_s=0.6, clock=clock.time, sleep=clock.sleep)
    # Scans start at 0.0, 0.1, then (after the 250 ms overrun) 0.4 and 0.5.
    assert program.dts == pytest.approx([0.1, 0.1, 0.3, 0.1])


def test_scan_without_dt_uses_the_nominal_period():
    program = DtRecorder()
    ScanCycle(RecordingIO(), program, period_s=0.1).scan()
    assert program.dts == [0.1]
