"""Vibration sensors on the CDU pump and two rack fan walls: a signal model.

Each sensor is an accelerometer (m/s^2). A healthy machine's signal is a sum
of sines at its running speed (1x) and the 2x and 3x harmonics, at its vane or
blade pass frequency (running speed x number of vanes), plus Gaussian noise.
The sine phases are random but fixed, so consecutive blocks join without a
jump. Injectable faults follow the usual textbook signatures:

    imbalance       the 1x amplitude rises
    misalignment    the 2x amplitude rises, and 3x somewhat
    bearing         an impact each time a rolling element passes an outer-race
                    defect, at BPFO = (n/2) x f_r x (1 - (d/D) cos(phi)); each
                    impact rings a structural resonance that decays quickly,
                    which raises the high-frequency energy

All amplitudes, speeds and the bearing geometry are synthetic values chosen
for the simulation.
"""

import math
from dataclasses import dataclass

import numpy as np

FAULTS = ("imbalance", "misalignment", "bearing")


@dataclass(frozen=True)
class MachineParams:
    name: str
    speed_hz: float  # running speed, 1x
    vanes: int  # impeller vanes or fan blades
    vane_pass_amp: float  # m/s^2 peak
    x1_amp: float = 0.5
    x2_amp: float = 0.2
    x3_amp: float = 0.1
    noise_sigma: float = 0.3
    balls: int = 8  # bearing rolling elements
    ball_ratio: float = 0.2  # ball diameter / pitch diameter, d/D
    contact_angle_rad: float = 0.0

    @property
    def vane_pass_hz(self) -> float:
        return self.speed_hz * self.vanes

    @property
    def bpfo_hz(self) -> float:
        """Ball pass frequency, outer race."""
        return self.balls / 2 * self.speed_hz * (1 - self.ball_ratio * math.cos(self.contact_angle_rad))


# Synthetic machines. 1770 rpm (29.5 Hz) is a 4-pole induction motor on 60 Hz
# mains, just under its synchronous 1800 rpm because of slip.
MACHINES = {
    "pump1": MachineParams("pump1", speed_hz=29.5, vanes=7, vane_pass_amp=0.8),
    "fan1": MachineParams("fan1", speed_hz=50.0, vanes=5, vane_pass_amp=0.5),
    "fan2": MachineParams("fan2", speed_hz=45.0, vanes=5, vane_pass_amp=0.5),
}

# Synthetic fault sizes
IMBALANCE_X1_FACTOR = 4.0
MISALIGNMENT_X2_FACTOR = 5.0
MISALIGNMENT_X3_FACTOR = 2.0
BEARING_IMPACT_AMP = 3.0  # m/s^2 at the start of each ringing
BEARING_RESONANCE_HZ = 3000.0
BEARING_DECAY_S = 0.001  # time constant of the ringing


class VibrationSensor:
    def __init__(self, machine: MachineParams, fault: str | None = None, sample_rate: int = 10_000,
                 seed: int = 0) -> None:
        if fault is not None and fault not in FAULTS:
            raise ValueError(f"unknown fault {fault!r}; choose from {', '.join(FAULTS)}")
        self.machine = machine
        self.fault = fault
        self.sample_rate = sample_rate
        self._rng = np.random.default_rng(seed)
        self._phases = self._rng.uniform(0.0, 2 * math.pi, size=4)  # 1x, 2x, 3x, vane pass

    def tones(self) -> list[tuple[float, float]]:
        """(frequency Hz, amplitude m/s^2) of each sine in the signal, with the fault applied."""
        m = self.machine
        x1, x2, x3 = m.x1_amp, m.x2_amp, m.x3_amp
        if self.fault == "imbalance":
            x1 *= IMBALANCE_X1_FACTOR
        elif self.fault == "misalignment":
            x2 *= MISALIGNMENT_X2_FACTOR
            x3 *= MISALIGNMENT_X3_FACTOR
        return [(m.speed_hz, x1), (2 * m.speed_hz, x2), (3 * m.speed_hz, x3), (m.vane_pass_hz, m.vane_pass_amp)]

    def deterministic(self, t0: float, n: int) -> np.ndarray:
        """The signal without noise for n samples starting at time t0."""
        t = t0 + np.arange(n) / self.sample_rate
        signal = np.zeros(n)
        for (freq, amp), phase in zip(self.tones(), self._phases):
            signal += amp * np.sin(2 * math.pi * freq * t + phase)
        if self.fault == "bearing":
            signal += self._bearing_impacts(t)
        return signal

    def _bearing_impacts(self, t: np.ndarray) -> np.ndarray:
        """Decaying 3 kHz ringing after each impact, impacts at k / BPFO for whole k."""
        period = 1.0 / self.machine.bpfo_hz
        reach = 10 * BEARING_DECAY_S  # after ten time constants the ringing is below 0.005 %
        out = np.zeros_like(t)
        first = math.floor((t[0] - reach) / period)
        last = math.floor(t[-1] / period)
        for k in range(first, last + 1):
            since = t - k * period
            ringing = (since >= 0.0) & (since < reach)
            s = since[ringing]
            out[ringing] += (BEARING_IMPACT_AMP * np.exp(-s / BEARING_DECAY_S)
                             * np.sin(2 * math.pi * BEARING_RESONANCE_HZ * s))
        return out

    def block(self, t0: float, n: int | None = None) -> np.ndarray:
        """n samples (default: one second) starting at t0, with fresh noise."""
        n = self.sample_rate if n is None else n
        noise = self._rng.normal(0.0, self.machine.noise_sigma, size=n)
        return self.deterministic(t0, n) + noise
