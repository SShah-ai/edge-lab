import pytest

from edgelab.vplc.interlock import LeakInterlock, ProtectedCoolantControl
from edgelab.vplc.pid import PID
from edgelab.vplc.scan import CoolantControl
from edgelab.vplc.supervise import run_supervised


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FlakyIO:
    """Process I/O whose link is down between two clock times."""

    def __init__(self, clock, down_from, down_until):
        self.clock = clock
        self.down = (down_from, down_until)
        self.connects = 0
        self.closes = 0

    def link_up(self):
        return not (self.down[0] <= self.clock.now < self.down[1])

    def connect(self):
        self.connects += 1
        if not self.link_up():
            raise ConnectionError("no route")

    def close(self):
        self.closes += 1

    def read_inputs(self):
        if not self.link_up():
            raise ConnectionError("timed out")
        return {"x": 1.0}

    def write_outputs(self, outputs):
        pass


class Echo:
    def run(self, inputs, dt):
        return {"y": inputs["x"]}


def test_without_retry_the_error_reaches_the_caller():
    clock = FakeClock()
    io = FlakyIO(clock, down_from=0.45, down_until=10.0)
    with pytest.raises(ConnectionError):
        run_supervised(io, lambda first, resumed: Echo(), 0.1, duration_s=2.0, clock=clock.time,
                       sleep=clock.sleep, on_event=lambda text: None)


def test_reconnects_and_counts_the_outage():
    clock = FakeClock()
    io = FlakyIO(clock, down_from=0.45, down_until=1.2)
    prepared = []
    timings = []
    events = []

    def prepare(first, resumed):
        prepared.append(resumed)
        return Echo()

    run = run_supervised(io, prepare, 0.1, duration_s=2.0, retry_s=0.25, on_timing=timings.append,
                         on_event=events.append, clock=clock.time, sleep=clock.sleep)
    assert prepared == [False, True]
    assert len(run.outages) == 1
    lost, back = run.outages[0]
    assert lost == pytest.approx(0.5)  # the first scan that found the link down
    assert back == pytest.approx(1.25)  # the first retry after the link came back
    assert "connection lost" in events[0] and "connection back" in events[1]
    scans = [t.scan for t in timings]
    assert scans == list(range(len(timings)))  # numbering continues across the outage
    slots = [t.slot for t in timings]
    assert slots[:5] == [0, 1, 2, 3, 4] and slots[5] >= 12  # slots 5 to 11 were lost to the outage
    assert timings[-1].start_s < 2.0


def test_resume_continues_the_pi_and_keeps_a_trip():
    pid = PID(kp=0.25, ki=0.002)
    pid.reset(0.6)
    program = ProtectedCoolantControl(CoolantControl(35.0, pid), LeakInterlock(), 0.6)
    inputs = {"leak_detected": 0.0, "tank_level": 0.8, "reset_button": 0.0, "supply_temp_c": 36.0,
              "valve_pos": 1.0}
    program.resume(inputs)  # the plant failed safe to a fully open valve during the outage
    # The PI continues from its state before the outage: 0.6 + kp * 1 K.
    assert program.run(inputs, 0.1)["valve_cmd"] == pytest.approx(0.85, abs=1e-3)

    program.run({**inputs, "leak_detected": 1.0}, 0.1)
    program.resume(inputs)
    assert program.interlock.tripped  # still latched after the outage
