import csv

import pytest

from edgelab import modbus_map as mm
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.load_profile import Idle, LoadProfile
from edgelab.plant.operator import LeakCycle, LeakSchedule, SimulatedOperator, write_cycles_csv
from edgelab.plant.server import CoolantPlantDevice

SCHEDULE = LeakSchedule(period_s=10.0, repair_after_s=6.0, reset_after_s=8.0, reset_hold_s=1.0,
                        sensor_jitter_s=0.0)


class WallClock:
    """Fake wall clock that tests move by hand."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_device(sensor_fault=False):
    loop = CoolantLoop()
    profile = LoadProfile(loop.params.design_load_w, segments=(Idle(100.0),))
    clock = WallClock()
    operator = SimulatedOperator(SCHEDULE, sensor_fault=sensor_fault)
    return CoolantPlantDevice(loop, profile, operator=operator, clock=clock), clock


def run_until(device, clock, t_end, on_step=None):
    """Step the plant in 0.1 s steps; each step happens when the wall clock reaches it."""
    while device.t < t_end - 1e-9:
        clock.now = device.t + 0.1
        device.step(0.1)
        if on_step is not None:
            on_step(device)


def status(device):
    return device.input_registers()[mm.IR_STATUS]


def test_schedule_rejects_reset_before_repair():
    with pytest.raises(ValueError):
        LeakSchedule(period_s=60.0, repair_after_s=25.0, reset_after_s=20.0)


def test_schedule_rejects_cycle_longer_than_period():
    with pytest.raises(ValueError):
        LeakSchedule(period_s=20.0, repair_after_s=5.0, reset_after_s=19.5, reset_hold_s=1.0)


def test_first_leak_starts_after_one_period():
    device, clock = make_device()
    run_until(device, clock, 9.9)
    assert not device.loop.leaking
    run_until(device, clock, 10.1)
    assert device.loop.leaking
    assert device.operator.current.cycle == 1


def test_leak_sensor_repair_and_reset_follow_the_schedule():
    device, clock = make_device()
    run_until(device, clock, 12.9)  # leak at 10 s, sensor delay 3 s
    assert not status(device) & mm.ST_LEAK
    run_until(device, clock, 13.2)
    assert status(device) & mm.ST_LEAK
    run_until(device, clock, 16.1)  # repaired at 16 s
    assert not status(device) & mm.ST_LEAK
    run_until(device, clock, 18.1)  # reset button 18 s to 19 s
    assert status(device) & mm.ST_RESET_BUTTON
    run_until(device, clock, 19.1)
    assert not status(device) & mm.ST_RESET_BUTTON


def test_reaction_time_from_sensor_wet_to_isolate_command():
    device, clock = make_device()

    def vplc(dev):
        # Isolate 40 ms after the plant step in which the sensor turned wet.
        if status(dev) & mm.ST_LEAK and not dev.holding[mm.HR_INTERLOCK]:
            clock.now += 0.040
            dev.write_holding(mm.HR_PUMP_CMD, [0, 1, mm.IL_ISOLATE | mm.IL_ALARM])

    run_until(device, clock, 15.0, on_step=vplc)
    cycle = device.operator.current
    assert cycle.reaction_ms == pytest.approx(40.0)
    assert cycle.pump_stopped
    device.write_holding(mm.HR_INTERLOCK, [0])
    assert cycle.reopened_s == pytest.approx(clock.now)


def test_sensor_fault_hides_the_leak():
    device, clock = make_device(sensor_fault=True)
    run_until(device, clock, 15.0)
    assert device.loop.leak_sensor_wet  # the leak is real
    assert not status(device) & mm.ST_LEAK  # but the sensor does not report it
    assert device.operator.current.sensor_wet_s is None


def test_write_cycles_csv(tmp_path):
    cycles = [LeakCycle(1, 60.0, 63.0, 63.0412, True, 85.5, 35.91), LeakCycle(2, 120.0)]
    path = tmp_path / "leaks.csv"
    write_cycles_csv(cycles, path)
    rows = list(csv.DictReader(path.open()))
    assert rows[0]["reaction_ms"] == "41.200"
    assert rows[0]["pump_stopped"] == "1"
    assert rows[1]["isolated_ms"] == ""


def test_sensor_is_read_on_the_wall_clock_between_plant_steps():
    device, clock = make_device()
    run_until(device, clock, 13.0)  # leak at 10.1 s wall time, wet at 13.1 s
    clock.now = 13.05  # between plant steps
    assert not status(device) & mm.ST_LEAK
    clock.now = 13.1
    assert status(device) & mm.ST_LEAK


def test_sensor_jitter_spreads_wet_moments_across_the_scan_period():
    schedule = LeakSchedule(period_s=10.0, repair_after_s=6.0, reset_after_s=8.0)  # 1 s jitter
    operator = SimulatedOperator(schedule, seed=1)
    loop = CoolantLoop()
    phases = []
    for k in range(1, 201):
        operator.before_step(10.0 * k, 10.0 * k, loop)  # leaks start exactly on the 100 ms grid
        phases.append((operator.sensor_wet_at_s - 10.0 * k - 3.0) % 0.1)
    # Uniform over a 100 ms scan period: about 20 % in each fifth of it
    for fifth in range(5):
        share = sum(fifth * 0.02 <= p < (fifth + 1) * 0.02 for p in phases) / len(phases)
        assert 0.10 < share < 0.30


def test_same_seed_gives_same_sensor_timing():
    def wet_moments(seed):
        schedule = LeakSchedule(period_s=10.0, repair_after_s=6.0, reset_after_s=8.0)
        operator = SimulatedOperator(schedule, seed=seed)
        loop = CoolantLoop()
        moments = []
        for k in range(1, 6):
            operator.before_step(10.0 * k, 10.0 * k, loop)
            moments.append(operator.sensor_wet_at_s)
        return moments

    assert wet_moments(7) == wet_moments(7)
    assert wet_moments(7) != wet_moments(8)
