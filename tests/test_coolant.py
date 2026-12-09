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


def test_pump_speed_must_be_positive():
    with pytest.raises(ValueError):
        CoolantLoop().set_pump_speed(0.0)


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
