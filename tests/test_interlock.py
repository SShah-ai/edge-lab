import pytest

from edgelab.vplc.interlock import (
    REASON_LEAK_SENSOR,
    REASON_TANK_LOW_LOW,
    LeakInterlock,
    ProtectedCoolantControl,
    describe_reason,
)
from edgelab.vplc.pid import PID
from edgelab.vplc.scan import CoolantControl


def inputs(leak=False, level=0.8, button=False, supply=35.0):
    return {"leak_detected": float(leak), "tank_level": level, "reset_button": float(button),
            "supply_temp_c": supply}


def test_normal_conditions_do_not_trip():
    assert not LeakInterlock().update(inputs())


def test_leak_sensor_trips():
    il = LeakInterlock()
    assert il.update(inputs(leak=True))
    assert il.reason == REASON_LEAK_SENSOR


def test_low_low_tank_level_trips():
    il = LeakInterlock()
    assert il.update(inputs(level=0.49))
    assert il.reason == REASON_TANK_LOW_LOW


def test_both_reasons_are_reported():
    il = LeakInterlock()
    il.update(inputs(leak=True, level=0.4))
    assert describe_reason(il.reason) == "leak sensor and tank level low-low"


def test_trip_latches_after_condition_clears():
    il = LeakInterlock()
    il.update(inputs(leak=True))
    assert il.update(inputs())  # sensor dry again, but no reset yet


def test_reset_needs_a_button_press_with_conditions_clear():
    il = LeakInterlock()
    il.update(inputs(leak=True))
    il.update(inputs(leak=True, button=True))  # pressed while the leak is still there
    assert il.tripped
    il.update(inputs())  # released
    il.update(inputs(button=True))  # pressed again, leak repaired
    assert not il.tripped


def test_held_button_is_not_a_reset():
    il = LeakInterlock()
    il.update(inputs(button=True))  # button stuck pressed from the start
    il.update(inputs(leak=True, button=True))
    assert il.update(inputs(button=True))  # leak gone, button still held: no edge


def make_program(start_valve=0.6):
    pid = PID(kp=0.25, ki=0.002)
    pid.reset(start_valve)
    return ProtectedCoolantControl(CoolantControl(35.0, pid), LeakInterlock(), start_valve)


def test_trip_stops_pump_isolates_and_holds_valve():
    program = make_program()
    out = program.run(inputs(leak=True, supply=36.0), 0.1)
    assert out == {"valve_cmd": 0.6, "pump_cmd": 0.0, "isolate": 1.0, "alarm": 1.0,
                   "tripped": 1.0, "trip_reason": float(REASON_LEAK_SENSOR)}


def test_pi_is_held_during_trip_and_acts_on_the_error_after_reset():
    program = make_program()
    program.run(inputs(leak=True), 0.1)
    for _ in range(100):  # 10 s tripped while the coolant warms up
        out = program.run(inputs(leak=True, supply=37.0), 0.1)
    assert out["valve_cmd"] == 0.6
    assert program.control.pid._integral == 0.6  # held: not updated during the trip
    program.run(inputs(supply=37.0), 0.1)  # leak repaired, not yet reset
    out = program.run(inputs(supply=37.0, button=True), 0.1)  # reset
    assert out["tripped"] == 0.0
    assert out["pump_cmd"] == 1.0
    # The PI continues from its held state: 0.6 + kp * 2 K = 1.1, limited to fully open.
    assert out["valve_cmd"] == 1.0


def test_after_reset_the_valve_opens_with_the_error_built_up_during_the_trip():
    program = make_program()
    program.run(inputs(leak=True), 0.1)
    program.run(inputs(supply=35.8), 0.1)  # repaired, 0.8 K warmer than before the trip
    out = program.run(inputs(supply=35.8, button=True), 0.1)
    assert out["valve_cmd"] == pytest.approx(0.6 + 0.25 * 0.8, abs=1e-3)
