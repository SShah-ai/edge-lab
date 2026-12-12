"""Rack inlet air temperature grid: racks x sensors per rack, with hot spots.

Each cell is one air temperature sensor on a rack's front door, position 0 at
the top. A reading at time t is the sum of:

    room supply air + room drift(t)      same for every cell
    height gradient                      warmer towards the top
    sensor offset                        fixed per cell (calibration spread)
    hot spot excess(t)                   only in and around the hot spot
    noise                                new for every sample

A hot spot rises linearly from 0 to its full excess and then holds until it is
cleared. Its direct neighbours (above and below in the same rack, and the same
height in the racks on either side) get a fixed fraction of the excess.
All random values come from one generator seeded at creation, so a run with
the same seed and the same calls gives the same readings.
"""

import math
import random
from dataclasses import dataclass


@dataclass(frozen=True)
class InletGridParams:
    # Synthetic values chosen for the simulation. The room supply air is inside
    # the 18-27 deg C recommended range of the ASHRAE TC 9.9 thermal guidelines.
    racks: int = 4
    positions: int = 8                       # sensors per rack, 0 = top
    room_supply_c: float = 22.0
    gradient_k_per_position: float = 0.3     # top sensor 2.1 K above the bottom one
    sensor_offset_k: float = 0.3             # fixed offset per cell, uniform in +/- this
    noise_sigma_k: float = 0.15              # Gaussian noise per sample
    drift_amplitude_k: float = 1.0           # whole room, sine wave
    drift_period_s: float = 1200.0
    hotspot_excess_k: float = 4.0            # at the centre cell, once fully risen
    hotspot_rise_s: float = 30.0
    neighbour_fraction: float = 0.5

    @property
    def cells(self) -> int:
        return self.racks * self.positions


@dataclass(frozen=True)
class HotSpot:
    rack: int
    position: int
    start_s: float


class InletGrid:
    def __init__(self, params: InletGridParams | None = None, seed: int = 0) -> None:
        self.params = params or InletGridParams()
        self._rng = random.Random(seed)
        p = self.params
        self.offsets_k = [self._rng.uniform(-p.sensor_offset_k, p.sensor_offset_k) for _ in range(p.cells)]
        self.hotspot: HotSpot | None = None

    def cell(self, rack: int, position: int) -> int:
        """Cell index 0..cells-1; Modbus and printed cell numbers are this plus 1."""
        if not (0 <= rack < self.params.racks and 0 <= position < self.params.positions):
            raise ValueError(f"no cell at rack {rack}, position {position}")
        return rack * self.params.positions + position

    def drift_k(self, t: float) -> float:
        p = self.params
        return p.drift_amplitude_k * math.sin(2.0 * math.pi * t / p.drift_period_s)

    def baseline_c(self, t: float) -> list[float]:
        """Every cell's temperature without hot spot and noise."""
        p = self.params
        room = p.room_supply_c + self.drift_k(t)
        return [
            room + p.gradient_k_per_position * (p.positions - 1 - position) + self.offsets_k[self.cell(rack, position)]
            for rack in range(p.racks)
            for position in range(p.positions)
        ]

    def start_hotspot(self, rack: int, position: int, t: float) -> None:
        self.cell(rack, position)  # validates the location
        self.hotspot = HotSpot(rack, position, t)

    def clear_hotspot(self) -> None:
        self.hotspot = None

    def hotspot_cells(self) -> dict[int, float]:
        """Cells affected by the current hot spot, with their share of the excess."""
        h = self.hotspot
        if h is None:
            return {}
        p = self.params
        shares = {self.cell(h.rack, h.position): 1.0}
        for rack, position in ((h.rack, h.position - 1), (h.rack, h.position + 1),
                               (h.rack - 1, h.position), (h.rack + 1, h.position)):
            if 0 <= rack < p.racks and 0 <= position < p.positions:
                shares[self.cell(rack, position)] = p.neighbour_fraction
        return shares

    def centre_excess_k(self, t: float) -> float:
        """The hot spot's excess at its centre cell at time t (0 without a hot spot)."""
        h = self.hotspot
        if h is None:
            return 0.0
        p = self.params
        risen = min(max((t - h.start_s) / p.hotspot_rise_s, 0.0), 1.0)
        return risen * p.hotspot_excess_k

    def true_c(self, t: float) -> list[float]:
        """Every cell's temperature without noise: baseline plus hot spot."""
        values = self.baseline_c(t)
        excess = self.centre_excess_k(t)
        for cell, share in self.hotspot_cells().items():
            values[cell] += share * excess
        return values

    def sample(self, t: float) -> list[float]:
        """One reading of every cell at time t, with fresh noise."""
        sigma = self.params.noise_sigma_k
        return [value + self._rng.gauss(0.0, sigma) for value in self.true_c(t)]
