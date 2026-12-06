import pytest

from edgelab import modbus_map as mm
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.load_profile import Idle, LoadProfile
from edgelab.plant.server import FAILSAFE_VALVE, CoolantPlantDevice


def make_device(watchdog_s=2.0):
    loop = CoolantLoop()
    profile = LoadProfile(loop.params.design_load_w, segments=(Idle(10.0),))
    return CoolantPlantDevice(loop, profile, watchdog_s)


def command(device, valve, heartbeat):
    device.write_holding(mm.HR_VALVE_CMD, [mm.encode(valve, mm.PERCENT_SCALE), mm.PERCENT_SCALE, heartbeat])


def test_starts_in_failsafe_with_valve_open():
    device = make_device()
    device.step(0.1)
    assert device.failsafe
    assert device.loop.valve == FAILSAFE_VALVE


def test_heartbeat_hands_control_to_vplc():
    device = make_device()
    command(device, 0.3, heartbeat=1)
    device.step(0.1)
    assert not device.failsafe
    assert device.loop.valve == pytest.approx(0.3)


def test_stopped_heartbeat_trips_watchdog():
    device = make_device(watchdog_s=1.0)
    command(device, 0.3, heartbeat=1)
    for _ in range(10):  # heartbeat seen at t = 0; last check at t = 0.9 s
        device.step(0.1)
    assert not device.failsafe
    for _ in range(2):  # the check at t = 1.1 s is past the 1 s limit
        device.step(0.1)
    assert device.failsafe
    assert device.loop.valve == FAILSAFE_VALVE


def test_new_heartbeat_recovers_from_failsafe():
    device = make_device(watchdog_s=0.5)
    command(device, 0.3, heartbeat=1)
    for _ in range(10):
        device.step(0.1)
    assert device.failsafe
    command(device, 0.3, heartbeat=2)
    device.step(0.1)
    assert not device.failsafe


def test_write_outside_map_is_ignored():
    device = make_device()
    device.write_holding(mm.HR_VPLC_HEARTBEAT, [7, 99])
    assert device.holding == [0, mm.PERCENT_SCALE, 7]


def test_input_registers_encode_plant_state():
    device = make_device()
    device.step(0.1)
    regs = device.input_registers()
    loop = device.loop
    assert len(regs) == mm.INPUT_COUNT
    assert regs[mm.IR_SUPPLY_TEMP] == round(loop.supply_c * 100)
    assert regs[mm.IR_RETURN_TEMP] == round(loop.return_c * 100)
    assert regs[mm.IR_VALVE_POS] == mm.PERCENT_SCALE
    assert regs[mm.IR_PLANT_TICK] == 1
    # Heat duty from flow, cp and the measured temperature difference
    assert regs[mm.IR_HEAT_DUTY] / 10 == pytest.approx(loop.heat_load_w / 1000, abs=0.1)


def test_tick_wraps_at_16_bits():
    device = make_device()
    device.tick = 0xFFFF
    device.step(0.1)
    assert device.tick == 0


def test_load_scenario_repeats():
    device = make_device()
    device.t = 25.0  # past the 10 s scenario
    device.step(0.1)
    assert device.loop.heat_load_w == pytest.approx(device.profile.load_w(5.0))
