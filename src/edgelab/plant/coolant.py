"""Coolant loop of one CDU serving GPU racks: a one-temperature (lumped) model.

State:   coolant supply temperature T_s (deg C); expansion tank level; leak.
Inputs:  valve opening u in [0, 1] (facility water through the heat exchanger),
         pump speed s in [0, 1] (secondary loop flow = s * design flow, 0 = stopped),
         isolation valve on the rack side (open or closed),
         GPU heat load Q (W).

While coolant flows (pump running and isolation valve open):

    return temperature   T_r   = T_s + Q / (m_dot * cp)
    heat removed         Q_out = min(u * G_max, m_dot * cp) * (T_r - T_fw)
    energy balance       C * dT_s/dt = Q - Q_out

The cap m_dot * cp keeps the supply (T_r - Q_out / (m_dot * cp)) from falling
below the facility water temperature, which no heat exchanger can do.

With no flow, nothing reaches the heat exchanger: Q_out = 0 and the rack heat
still warms the coolant (C * dT_s/dt = Q), and return equals supply. Real GPUs
would throttle or shut down; the model does not include that, so it is
pessimistic while the loop is isolated. Very low but non-zero flow is outside
the model's range (the return temperature grows without limit).

A leak drains the expansion tank at a fixed rate while coolant flows; the
pump's pressure drives it, so stopping the flow stops the leak. The leak sensor
turns wet a fixed delay after the leak starts. The lost coolant is not removed
from C (15 L of 1000 L at the low-low level).

Integrated with forward Euler: T_s(t + dt) = T_s(t) + dt * (Q - Q_out) / C.
"""

from dataclasses import dataclass

# Liquid water near 35 deg C (standard property values, e.g. NIST Chemistry WebBook).
WATER_CP_J_PER_KG_K = 4178.0
WATER_DENSITY_KG_PER_M3 = 994.0


@dataclass(frozen=True)
class CoolantLoopParams:
    # ASHRAE TC 9.9 liquid cooling class W32: facility water supply up to 32 deg C.
    facility_water_c: float = 32.0
    # Inside the 30-37 deg C "medium" secondary supply band of the OCP OAI
    # System Liquid Cooling Guidelines (2023).
    initial_supply_c: float = 35.0
    # Synthetic values chosen for the simulation:
    design_load_w: float = 400_000.0           # one CDU, 4 racks x 100 kW
    design_delta_t_k: float = 10.0             # temperature rise across the racks
    loop_volume_m3: float = 1.0                # 1000 L of coolant in the loop
    hx_conductance_max_w_per_k: float = 50_000.0  # full load needs about 60 % valve
    tank_volume_m3: float = 0.05               # expansion tank, 5 % of the loop
    normal_tank_level: float = 0.80            # fraction full; room for expansion
    leak_rate_kg_s: float = 0.1                # about 6 L/min while coolant flows
    leak_sensor_delay_s: float = 3.0           # time for coolant to reach the drip tray
    cp_j_per_kg_k: float = WATER_CP_J_PER_KG_K
    density_kg_per_m3: float = WATER_DENSITY_KG_PER_M3

    @property
    def design_flow_kg_s(self) -> float:
        """Flow that carries the design load with the design temperature rise."""
        return self.design_load_w / (self.cp_j_per_kg_k * self.design_delta_t_k)

    @property
    def thermal_capacity_j_per_k(self) -> float:
        """C: energy needed to warm all the coolant in the loop by 1 K."""
        return self.loop_volume_m3 * self.density_kg_per_m3 * self.cp_j_per_kg_k


class CoolantLoop:
    """The plant: holds the state and moves it forward in time with step()."""

    def __init__(self, params: CoolantLoopParams | None = None) -> None:
        self.params = params or CoolantLoopParams()
        self.supply_c = self.params.initial_supply_c
        self.valve = 0.0
        self.pump_speed = 1.0
        self.isolated = False
        self.heat_load_w = 0.0
        self.tank_level = self.params.normal_tank_level
        self.leaking = False
        self.leak_age_s = 0.0

    # Inputs (what the vPLC writes, and what the workload profile sets)

    def set_valve(self, opening: float) -> None:
        """A real valve cannot open past fully open or close past shut."""
        self.valve = min(max(opening, 0.0), 1.0)

    def set_pump_speed(self, speed: float) -> None:
        if not 0.0 <= speed <= 1.0:
            raise ValueError(f"pump speed must be in [0, 1], got {speed}")
        self.pump_speed = speed

    def set_isolation(self, closed: bool) -> None:
        """Close or open the isolation valve on the rack side of the loop."""
        self.isolated = closed

    def set_heat_load(self, watts: float) -> None:
        if watts < 0.0:
            raise ValueError(f"heat load cannot be negative, got {watts}")
        self.heat_load_w = watts

    # Events (injected by a test schedule, not by the vPLC)

    def start_leak(self) -> None:
        self.leaking = True
        self.leak_age_s = 0.0

    def repair_leak(self) -> None:
        """Fix the leak, dry the sensor and top the tank up to its normal level."""
        self.leaking = False
        self.leak_age_s = 0.0
        self.tank_level = self.params.normal_tank_level

    # Outputs (what the sensors report), computed from the current state

    @property
    def flowing(self) -> bool:
        return self.pump_speed > 0.0 and not self.isolated

    @property
    def flow_kg_s(self) -> float:
        return self.pump_speed * self.params.design_flow_kg_s if self.flowing else 0.0

    @property
    def return_c(self) -> float:
        if not self.flowing:
            return self.supply_c
        return self.supply_c + self.heat_load_w / (self.flow_kg_s * self.params.cp_j_per_kg_k)

    @property
    def heat_removed_w(self) -> float:
        if not self.flowing:
            return 0.0
        p = self.params
        rate_w_per_k = min(self.valve * p.hx_conductance_max_w_per_k, self.flow_kg_s * p.cp_j_per_kg_k)
        return rate_w_per_k * (self.return_c - p.facility_water_c)

    @property
    def leak_sensor_wet(self) -> bool:
        return self.leaking and self.leak_age_s >= self.params.leak_sensor_delay_s

    @property
    def leak_flow_kg_s(self) -> float:
        return self.params.leak_rate_kg_s if self.leaking and self.flowing else 0.0

    # Time

    def step(self, dt: float) -> None:
        """Advance the simulation by dt seconds (forward Euler)."""
        if dt <= 0.0:
            raise ValueError(f"dt must be positive, got {dt}")
        p = self.params
        net_heat_w = self.heat_load_w - self.heat_removed_w
        self.supply_c += dt * net_heat_w / p.thermal_capacity_j_per_k
        lost_m3 = dt * self.leak_flow_kg_s / p.density_kg_per_m3
        self.tank_level = max(0.0, self.tank_level - lost_m3 / p.tank_volume_m3)
        if self.leaking:
            self.leak_age_s += dt


def operating_point(
    params: CoolantLoopParams, supply_c: float, heat_load_w: float
) -> tuple[float, float, float]:
    """Linearise the loop around a steady state, for controller tuning.

    Returns (valve, gain_k_per_valve, time_constant_s):
      valve  that holds supply_c steady at this load,
      gain   change in steady supply temperature per unit of valve opening,
      tau    time constant of the loop at that valve position.
    From steady state Q = u * G_max * (T_s + Q / (m_dot * cp) - T_fw).
    """
    rise = heat_load_w / (params.design_flow_kg_s * params.cp_j_per_kg_k)
    approach = supply_c + rise - params.facility_water_c
    if heat_load_w <= 0.0 or approach <= 0.0:
        raise ValueError("no steady state with heat removal at this point")
    valve = heat_load_w / (params.hx_conductance_max_w_per_k * approach)
    gain = -approach / valve
    tau = params.thermal_capacity_j_per_k / (valve * params.hx_conductance_max_w_per_k)
    return valve, gain, tau
