"""Coolant loop of one CDU serving GPU racks: a one-temperature (lumped) model.

State:   coolant supply temperature T_s (deg C).
Inputs:  valve opening u in [0, 1] (facility water through the heat exchanger),
         pump speed s in (0, 1] (secondary loop flow = s * design flow),
         GPU heat load Q (W).

    return temperature   T_r   = T_s + Q / (m_dot * cp)
    heat removed         Q_out = min(u * G_max, m_dot * cp) * (T_r - T_fw)
    energy balance       C * dT_s/dt = Q - Q_out

The cap m_dot * cp keeps the supply (T_r - Q_out / (m_dot * cp)) from falling
below the facility water temperature, which no heat exchanger can do.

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
        self.heat_load_w = 0.0

    # Inputs (what the vPLC writes, and what the workload profile sets)

    def set_valve(self, opening: float) -> None:
        """A real valve cannot open past fully open or close past shut."""
        self.valve = min(max(opening, 0.0), 1.0)

    def set_pump_speed(self, speed: float) -> None:
        if not 0.0 < speed <= 1.0:
            raise ValueError(f"pump speed must be in (0, 1], got {speed}")
        self.pump_speed = speed

    def set_heat_load(self, watts: float) -> None:
        if watts < 0.0:
            raise ValueError(f"heat load cannot be negative, got {watts}")
        self.heat_load_w = watts

    # Outputs (what the sensors report), computed from the current state

    @property
    def flow_kg_s(self) -> float:
        return self.pump_speed * self.params.design_flow_kg_s

    @property
    def return_c(self) -> float:
        return self.supply_c + self.heat_load_w / (self.flow_kg_s * self.params.cp_j_per_kg_k)

    @property
    def heat_removed_w(self) -> float:
        p = self.params
        rate_w_per_k = min(self.valve * p.hx_conductance_max_w_per_k, self.flow_kg_s * p.cp_j_per_kg_k)
        return rate_w_per_k * (self.return_c - p.facility_water_c)

    # Time

    def step(self, dt: float) -> None:
        """Advance the simulation by dt seconds (forward Euler)."""
        if dt <= 0.0:
            raise ValueError(f"dt must be positive, got {dt}")
        net_heat_w = self.heat_load_w - self.heat_removed_w
        self.supply_c += dt * net_heat_w / self.params.thermal_capacity_j_per_k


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
