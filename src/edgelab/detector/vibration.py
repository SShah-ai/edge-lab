"""Vibration features from one block of samples, computed with an FFT.

The block is multiplied by a Hann window before the FFT, so a tone that does
not fall exactly on a frequency bin leaks into fewer neighbouring bins. The
window also lowers every amplitude by its average value (0.5 for Hann); the
amplitude spectrum divides that back out. Band RMS values come from the power
spectrum (Parseval's theorem), corrected for the window's power.

With a 1 s block the frequency resolution is 1 Hz. A tone between two bins
reads up to about 15 % low (the Hann window's scalloping loss); the features
report what the spectrum shows.
"""

import numpy as np

BANDS_HZ = ((0.0, 100.0), (100.0, 500.0), (500.0, 1000.0), (1000.0, 5000.0))
TOP_PEAKS = 3


def spectrum(samples: np.ndarray, sample_rate: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return (frequencies, amplitude of each bin as sine peak, power of each bin as mean square)."""
    n = len(samples)
    x = samples - samples.mean()
    window = np.hanning(n)
    spec = np.fft.rfft(x * window)
    freqs = np.fft.rfftfreq(n, 1.0 / sample_rate)
    amplitude = 2.0 * np.abs(spec) / window.sum()
    power = np.abs(spec) ** 2 / (n * np.sum(window**2))
    power[1:] *= 2.0  # one-sided spectrum: fold the negative frequencies in
    if n % 2 == 0:
        power[-1] /= 2.0  # the Nyquist bin has no negative twin
    return freqs, amplitude, power


def peak_near(freqs: np.ndarray, amplitude: np.ndarray, target_hz: float, width_hz: float = 1.0) -> float:
    near = np.abs(freqs - target_hz) <= width_hz
    return float(amplitude[near].max())


def features(samples: np.ndarray, sample_rate: float, speed_hz: float) -> dict:
    freqs, amplitude, power = spectrum(samples, sample_rate)
    x = samples - samples.mean()
    local_max = np.flatnonzero((amplitude[1:-1] > amplitude[:-2]) & (amplitude[1:-1] >= amplitude[2:])) + 1
    top = local_max[np.argsort(amplitude[local_max])[::-1][:TOP_PEAKS]]
    band_rms = []
    for i, (lo, hi) in enumerate(BANDS_HZ):
        last = i == len(BANDS_HZ) - 1
        in_band = (freqs >= lo) & ((freqs <= hi) if last else (freqs < hi))
        band_rms.append(float(np.sqrt(power[in_band].sum())))
    return {
        "rms": float(np.sqrt(np.mean(x**2))),
        "peaks": [[float(freqs[k]), float(amplitude[k])] for k in top],
        "band_rms": band_rms,
        "x1": peak_near(freqs, amplitude, speed_hz),
        "x2": peak_near(freqs, amplitude, 2 * speed_hz),
    }
