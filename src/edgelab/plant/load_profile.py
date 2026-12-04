"""Synthetic GPU heat load for the coolant loop: a scenario made of segments.

All shapes and numbers here are synthetic values chosen for the simulation.
Levels are fractions of the plant's design load; load_w(t) converts to watts.
"""

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class Idle:
    """GPUs powered on, waiting for work."""

    duration_s: float
    level: float = 0.15

    def fraction_at(self, t: float) -> float:
        return self.level


@dataclass(frozen=True)
class Training:
    """Steady high load with a short dip at the end of every period.

    The dip stands for the moment GPUs stop computing to exchange results or
    save a checkpoint.
    """

    duration_s: float
    level: float = 0.90
    dip_level: float = 0.50
    dip_period_s: float = 30.0
    dip_duration_s: float = 2.0

    def fraction_at(self, t: float) -> float:
        in_dip = t % self.dip_period_s >= self.dip_period_s - self.dip_duration_s
        return self.dip_level if in_dip else self.level


@dataclass(frozen=True)
class Inference:
    """Low base load with random bursts that follow user traffic.

    Bursts start as a Poisson process (exponential gaps, mean mean_gap_s) and
    last a uniformly random time between burst_min_s and burst_max_s.
    Overlapping bursts simply keep the load at burst_level.
    """

    duration_s: float
    base_level: float = 0.40
    burst_level: float = 0.95
    mean_gap_s: float = 20.0
    burst_min_s: float = 3.0
    burst_max_s: float = 10.0

    def draw_bursts(self, rng: random.Random) -> list[tuple[float, float]]:
        """Return (start, end) times of every burst, relative to the segment start."""
        bursts = []
        t = 0.0
        while True:
            t += rng.expovariate(1.0 / self.mean_gap_s)
            if t >= self.duration_s:
                return bursts
            end = min(t + rng.uniform(self.burst_min_s, self.burst_max_s), self.duration_s)
            bursts.append((t, end))

    def fraction_at(self, t: float, bursts: list[tuple[float, float]]) -> float:
        bursting = any(start <= t < end for start, end in bursts)
        return self.burst_level if bursting else self.base_level


Segment = Idle | Training | Inference

DEFAULT_SCENARIO: tuple[Segment, ...] = (
    Idle(120.0),
    Training(900.0),
    Inference(900.0),
    Idle(120.0),
)


class LoadProfile:
    """Heat load as a pure function of time, for a sequence of segments.

    Random bursts are drawn once, here, from one seeded generator, so the same
    seed always gives the same profile.
    """

    def __init__(
        self,
        design_load_w: float,
        segments: tuple[Segment, ...] = DEFAULT_SCENARIO,
        seed: int = 0,
    ) -> None:
        if design_load_w <= 0.0:
            raise ValueError(f"design load must be positive, got {design_load_w}")
        if not segments:
            raise ValueError("a scenario needs at least one segment")
        self.design_load_w = design_load_w
        rng = random.Random(seed)
        self._spans = []
        start = 0.0
        for segment in segments:
            if segment.duration_s <= 0.0:
                raise ValueError(f"segment duration must be positive: {segment}")
            bursts = segment.draw_bursts(rng) if isinstance(segment, Inference) else []
            self._spans.append((start, start + segment.duration_s, segment, bursts))
            start += segment.duration_s
        self.duration_s = start

    def fraction_at(self, t: float) -> float:
        """Load at time t as a fraction of the design load."""
        if not 0.0 <= t < self.duration_s:
            raise ValueError(f"t must be in [0, {self.duration_s}), got {t}")
        for start, end, segment, bursts in self._spans:
            if t < end:
                local_t = t - start
                if isinstance(segment, Inference):
                    return segment.fraction_at(local_t, bursts)
                return segment.fraction_at(local_t)
        raise AssertionError("unreachable: t is inside the scenario")

    def load_w(self, t: float) -> float:
        """Heat load in watts at time t."""
        return self.fraction_at(t) * self.design_load_w
