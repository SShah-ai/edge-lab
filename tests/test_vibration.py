import math

import numpy as np
import pytest

from edgelab.detector.vibration import BANDS_HZ, features, spectrum
from edgelab.plant.vibration import MACHINES, VibrationSensor
from edgelab.vibration_format import HEADER, SCALE, decode_block, encode_block, features_topic, raw_topic

FS = 10_000
PUMP = MACHINES["pump1"]


def sine(freq, amp, n=FS):
    t = np.arange(n) / FS
    return amp * np.sin(2 * math.pi * freq * t)


def test_machine_frequencies():
    assert PUMP.vane_pass_hz == pytest.approx(206.5)
    assert PUMP.bpfo_hz == pytest.approx(94.4)  # 8/2 x 29.5 x (1 - 0.2)
    assert MACHINES["fan1"].vane_pass_hz == 250.0


def test_unknown_fault_is_rejected():
    with pytest.raises(ValueError):
        VibrationSensor(PUMP, fault="cavitation")


def test_block_format_round_trip_and_size():
    samples = sine(50.0, 2.0)
    payload = encode_block(7, 123.5, FS, samples)
    assert HEADER.size == 18
    assert len(payload) == 18 + 2 * FS
    seq, t0, rate, decoded = decode_block(payload)
    assert (seq, t0, rate) == (7, 123.5, FS)
    assert np.max(np.abs(decoded - samples)) <= SCALE / 2 + 1e-12


def test_block_format_clips_at_full_scale():
    _, _, _, decoded = decode_block(encode_block(0, 0.0, FS, np.array([80.0, -80.0])))
    assert decoded[0] == pytest.approx(50.0, rel=1e-3)
    assert decoded[1] == pytest.approx(-50.0, rel=1e-3)


def test_topics():
    assert raw_topic("pump1") == "edgelab/site1/vib/pump1/raw"
    assert features_topic("fan2") == "edgelab/site1/vib/fan2/features"


def test_pure_sine_on_a_bin():
    f = features(sine(50.0, 1.0), FS, speed_hz=50.0)
    assert f["peaks"][0] == pytest.approx([50.0, 1.0], rel=1e-3)
    assert f["rms"] == pytest.approx(1 / math.sqrt(2), rel=1e-3)
    assert f["band_rms"][0] == pytest.approx(1 / math.sqrt(2), rel=1e-3)
    assert f["x1"] == pytest.approx(1.0, rel=1e-3)


def test_band_powers_add_up_to_the_total():
    rng = np.random.default_rng(1)
    noise = rng.normal(0.0, 0.3, FS)
    f = features(noise, FS, speed_hz=50.0)
    total = math.sqrt(sum(b**2 for b in f["band_rms"]))
    assert total == pytest.approx(f["rms"], rel=0.02)  # Parseval, up to the window's estimate


def test_tone_between_bins_reads_at_most_15_percent_low():
    freqs, amplitude, _ = spectrum(sine(29.5, 1.0), FS)
    assert 0.84 < amplitude[(freqs > 28) & (freqs < 31)].max() < 1.0


def test_consecutive_blocks_join_without_a_jump():
    sensor = VibrationSensor(PUMP, fault="bearing")
    joined = np.concatenate([sensor.deterministic(0.0, FS), sensor.deterministic(1.0, FS)])
    assert np.allclose(joined, sensor.deterministic(0.0, 2 * FS))


def test_healthy_pump_shows_its_vane_pass_as_top_peak():
    f = features(VibrationSensor(PUMP, seed=2).block(0.0), FS, PUMP.speed_hz)
    assert abs(f["peaks"][0][0] - 206.5) <= 1.0
    assert f["x1"] == pytest.approx(0.5, rel=0.2)


def feature_ratio(fault, key, index=None):
    healthy = features(VibrationSensor(PUMP, seed=3).block(0.0), FS, PUMP.speed_hz)
    faulty = features(VibrationSensor(PUMP, fault=fault, seed=3).block(0.0), FS, PUMP.speed_hz)
    if index is None:
        return faulty[key] / healthy[key]
    return faulty[key][index] / healthy[key][index]


def test_imbalance_raises_1x():
    assert feature_ratio("imbalance", "x1") == pytest.approx(4.0, rel=0.1)
    assert feature_ratio("imbalance", "x2") == pytest.approx(1.0, rel=0.2)


def test_misalignment_raises_2x():
    assert feature_ratio("misalignment", "x2") == pytest.approx(5.0, rel=0.15)
    assert feature_ratio("misalignment", "x1") == pytest.approx(1.0, rel=0.1)


def test_bearing_defect_raises_high_frequency_band():
    high = len(BANDS_HZ) - 1
    assert feature_ratio("bearing", "band_rms", high) > 1.5  # about 2x with these values
    assert feature_ratio("bearing", "x1") == pytest.approx(1.0, rel=0.1)
    faulty = features(VibrationSensor(PUMP, fault="bearing", seed=3).block(0.0), FS, PUMP.speed_hz)
    assert any(2900 <= f <= 3100 for f, _ in faulty["peaks"])  # the ringing near 3 kHz


def test_same_seed_same_signal():
    a = VibrationSensor(PUMP, seed=5).block(0.0)
    b = VibrationSensor(PUMP, seed=5).block(0.0)
    assert np.array_equal(a, b)
