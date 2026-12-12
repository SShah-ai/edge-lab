"""Thermal anomaly detector for the rack inlet grid.

Two steps per sample:

1. Each cell against its own normal value. During a warm-up the detector
   learns each cell's mean; afterwards it works with residuals (reading minus
   that mean). This removes the height gradient and the sensor offsets.
2. Every cell against all the others. The median residual of all cells is
   subtracted, which removes changes that move the whole room together. The
   result is divided by a robust spread, 1.4826 x the median absolute
   deviation (MAD): for normally distributed noise that estimates the standard
   deviation, and a few hot cells cannot inflate it. A floor keeps the score
   finite when the spread is tiny.

A cell alarms when its score stays above the threshold for a number of
consecutive samples (one noisy sample is not enough), or at once when its
reading is above an absolute backstop temperature. Only warm deviations count.
"""

import statistics
from dataclasses import dataclass

MAD_TO_SIGMA = 1.4826  # for a normal distribution, sigma = 1.4826 x MAD


@dataclass(frozen=True)
class DetectorParams:
    # Tuning values chosen for the simulation; see docs/detector.md.
    warmup_samples: int = 60
    score_threshold: float = 4.0
    confirm_samples: int = 3
    spread_floor_k: float = 0.1
    backstop_c: float = 27.0


@dataclass(frozen=True)
class Detection:
    """Result of one sample. cell is 0-based, None when there is no alarm."""

    cell: int | None
    reason: str  # "learning", "score", "backstop" or "none"
    max_score: float
    spread_k: float


class ThermalDetector:
    def __init__(self, cells: int, params: DetectorParams | None = None) -> None:
        self.cells = cells
        self.params = params or DetectorParams()
        self._sums = [0.0] * cells
        self._count = 0
        self.baseline_c: list[float] | None = None
        self._streak = [0] * cells

    @property
    def learning(self) -> bool:
        return self.baseline_c is None

    def update(self, readings: list[float]) -> Detection:
        if len(readings) != self.cells:
            raise ValueError(f"expected {self.cells} readings, got {len(readings)}")
        p = self.params
        if self.learning:
            self._sums = [s + r for s, r in zip(self._sums, readings)]
            self._count += 1
            if self._count >= p.warmup_samples:
                self.baseline_c = [s / self._count for s in self._sums]
            return Detection(None, "learning", 0.0, 0.0)

        residuals = [r - b for r, b in zip(readings, self.baseline_c)]
        centre = statistics.median(residuals)
        deviations = [r - centre for r in residuals]
        mad = statistics.median(abs(d) for d in deviations)
        spread = max(MAD_TO_SIGMA * mad, p.spread_floor_k)
        scores = [d / spread for d in deviations]

        for i, score in enumerate(scores):
            self._streak[i] = self._streak[i] + 1 if score > p.score_threshold else 0
        max_score = max(scores)

        hot = [i for i, r in enumerate(readings) if r > p.backstop_c]
        if hot:
            return Detection(max(hot, key=lambda i: readings[i]), "backstop", max_score, spread)
        confirmed = [i for i in range(self.cells) if self._streak[i] >= p.confirm_samples]
        if confirmed:
            return Detection(max(confirmed, key=lambda i: scores[i]), "score", max_score, spread)
        return Detection(None, "none", max_score, spread)
