"""Tests for the coolant loop plant model."""

import pytest

from edgelab.plant.coolant import CoolantLoop, CoolantLoopParams, operating_point

P = CoolantLoopParams()
C = P.thermal_capacity_j_per_k


def loop_at_design_load() -> CoolantLoop:
    loop = CoolantLoop()
    loop.set_heat_load(P.design_load_w)
    return loop


def test_design_flow_matches_heat_balance():
    # Q = m_dot * cp * dT  ->  m_dot = 400 kW / (4178 * 10 K) = about 9.57 kg/s
    assert P.design_flow_kg_s == pytest.approx(400_000 / (4178 * 10))


def test_return_is_supply_plus_design_rise():
    loop = loop_at_design_load()
    assert loop.return_c == pytest.approx(loop.supply_c + 10.0)


def test_half_pump_speed_doubles_temperature_rise():
    loop = loop_at_design_load()
    loop.set_pump_speed(0.5)
    assert loop.return_c - loop.supply_c == pytest.approx(20.0)


def test_valve_opening_is_clamped():
    loop = CoolantLoop()
    loop.set_valve(1.7)
    assert loop.valve == 1.0
    loop.set_valve(-0.2)
    assert loop.valve == 0.0


def test_pump_speed_must_be_between_0_and_1():
    with pytest.raises(ValueError):
        CoolantLoop().set_pump_speed(-0.1)
    with pytest.raises(ValueError):
        CoolantLoop().set_pump_speed(1.1)


def test_no_load_valve_closed_holds_temperature():
    loop = CoolantLoop()
    for _ in range(100):
        loop.step(0.1)
    assert loop.supply_c == pytest.approx(P.initial_supply_c)


def test_load_with_valve_closed_heats_at_q_over_c():
    loop = loop_at_design_load()
    for _ in range(100):
        loop.step(0.1)
    # Nothing removed: 10 s * 400 kW / C, about 0.96 K
    assert loop.supply_c - P.initial_supply_c == pytest.approx(10.0 * P.design_load_w / C)


def test_equilibrium_valve_holds_supply_steady():
    loop = loop_at_design_load()
    # Valve where heat removed equals load at T_s = 35: u = Q / (G_max * (T_r - T_fw))
    loop.set_valve(P.design_load_w / (P.hx_conductance_max_w_per_k * (45.0 - 32.0)))
    for _ in range(1000):
        loop.step(0.1)
    assert loop.supply_c == pytest.approx(35.0, abs=1e-6)


def test_full_valve_settles_where_removal_equals_load():
    loop = loop_at_design_load()
    loop.set_valve(1.0)
    for _ in range(3600):
        loop.step(1.0)
    # The exchanger is capped at m_dot * cp = 40 kW/K, so the supply settles at the
    # facility water temperature (32 deg C), not below it.
    assert loop.supply_c == pytest.approx(P.facility_water_c, abs=0.01)


def test_step_rejects_non_positive_dt():
    with pytest.raises(ValueError):
        CoolantLoop().step(0.0)


def test_euler_diverges_when_dt_too_large():
    # Euler is stable only while dt < 2 * C / min(G_max, m_dot * cp), about 208 s here.
    loop = loop_at_design_load()
    loop.set_valve(1.0)
    for _ in range(5):
        loop.step(600.0)
    assert abs(loop.supply_c - P.facility_water_c) > 1000.0


def test_operating_point_at_design_load():
    valve, gain, tau = operating_point(P, 35.0, P.design_load_w)
    # approach = 35 + 10 - 32 = 13 K; valve = 400 kW / (50 kW/K * 13 K)
    assert valve == pytest.approx(400_000 / (50_000 * 13))
    assert gain == pytest.approx(-13 / valve)  # about -21 K per full stroke
    assert tau == pytest.approx(C / (valve * 50_000))  # about 135 s


def test_stopped_pump_means_no_flow_and_no_cooling():
    loop = loop_at_design_load()
    loop.set_valve(1.0)
    loop.set_pump_speed(0.0)
    assert loop.flow_kg_s == 0.0
    assert loop.heat_removed_w == 0.0
    assert loop.return_c == loop.supply_c


def test_isolated_loop_heats_at_q_over_c():
    loop = loop_at_design_load()
    loop.set_valve(1.0)
    loop.set_isolation(True)
    for _ in range(100):  # 10 s
        loop.step(0.1)
    # No heat reaches the exchanger: 400 kW * 10 s / C
    assert loop.supply_c == pytest.approx(P.initial_supply_c + P.design_load_w * 10.0 / C)


def test_leak_drains_tank_at_leak_rate():
    loop = CoolantLoop()
    loop.start_leak()
    for _ in range(100):  # 10 s
        loop.step(0.1)
    lost_fraction = P.leak_rate_kg_s * 10.0 / P.density_kg_per_m3 / P.tank_volume_m3
    assert loop.tank_level == pytest.approx(P.normal_tank_level - lost_fraction)


def test_leak_sensor_turns_wet_after_delay():
    loop = CoolantLoop()
    loop.start_leak()
    steps = round(P.leak_sensor_delay_s / 0.1)
    for _ in range(steps - 1):
        loop.step(0.1)
    assert not loop.leak_sensor_wet
    loop.step(0.1)
    assert loop.leak_sensor_wet


def test_isolation_stops_the_leak():
    loop = CoolantLoop()
    loop.start_leak()
    loop.step(1.0)
    loop.set_isolation(True)
    level = loop.tank_level
    for _ in range(10):
        loop.step(1.0)
    assert loop.tank_level == level
    assert loop.leak_sensor_wet  # the sensor stays wet until the leak is repaired


def test_repair_dries_sensor_and_refills_tank():
    loop = CoolantLoop()
    loop.start_leak()
    for _ in range(10):
        loop.step(1.0)
    loop.repair_leak()
    assert not loop.leak_sensor_wet
    assert loop.tank_level == P.normal_tank_level
