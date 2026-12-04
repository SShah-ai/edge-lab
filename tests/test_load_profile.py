"""Tests for the synthetic GPU load profile."""

import math
import random

import pytest

from edgelab.plant.load_profile import Idle, Inference, LoadProfile, Training

DESIGN_W = 400_000.0


def test_default_scenario_lasts_2040_seconds():
    assert LoadProfile(DESIGN_W).duration_s == 2040.0


def test_load_is_fraction_times_design_load():
    profile = LoadProfile(DESIGN_W, (Idle(10.0),))
    assert profile.load_w(5.0) == pytest.approx(0.15 * DESIGN_W)


def test_segments_follow_each_other():
    profile = LoadProfile(DESIGN_W)
    assert profile.fraction_at(119.0) == 0.15  # last second of idle
    assert profile.fraction_at(121.0) == 0.90  # first seconds of training


def test_training_dips_at_end_of_each_period():
    profile = LoadProfile(DESIGN_W, (Training(60.0),))
    assert profile.fraction_at(10.0) == 0.90
    assert profile.fraction_at(28.5) == 0.50
    assert profile.fraction_at(30.0) == 0.90
    assert profile.fraction_at(58.5) == 0.50


def test_inference_is_only_base_or_burst_level():
    profile = LoadProfile(DESIGN_W, (Inference(900.0),), seed=1)
    levels = {profile.fraction_at(t / 2) for t in range(1800)}
    assert levels == {0.40, 0.95}


def test_same_seed_gives_same_profile():
    a = LoadProfile(DESIGN_W, seed=7)
    b = LoadProfile(DESIGN_W, seed=7)
    times = [t / 4 for t in range(int(a.duration_s * 4))]
    assert [a.load_w(t) for t in times] == [b.load_w(t) for t in times]


def test_different_seed_gives_different_bursts():
    a = LoadProfile(DESIGN_W, seed=7)
    b = LoadProfile(DESIGN_W, seed=8)
    times = [t / 4 for t in range(int(a.duration_s * 4))]
    assert [a.load_w(t) for t in times] != [b.load_w(t) for t in times]


def test_bursts_match_poisson_statistics_over_a_long_run():
    # 10 hours of inference: about 36000 / 20 = 1800 burst starts.
    segment = Inference(36_000.0)
    assert 1650 < len(segment.draw_bursts(random.Random(3))) < 1950
    # Share of time bursting for Poisson starts with mean length 6.5 s:
    # 1 - exp(-6.5 / 20), about 0.28.
    profile = LoadProfile(DESIGN_W, (segment,), seed=3)
    samples = [profile.fraction_at(t) for t in range(0, 36_000, 3)]
    bursting = samples.count(0.95) / len(samples)
    assert bursting == pytest.approx(1 - math.exp(-6.5 / 20.0), abs=0.03)


def test_time_outside_scenario_is_rejected():
    profile = LoadProfile(DESIGN_W)
    with pytest.raises(ValueError):
        profile.fraction_at(-1.0)
    with pytest.raises(ValueError):
        profile.fraction_at(profile.duration_s)


def test_bad_scenarios_are_rejected():
    with pytest.raises(ValueError):
        LoadProfile(DESIGN_W, ())
    with pytest.raises(ValueError):
        LoadProfile(DESIGN_W, (Idle(0.0),))
    with pytest.raises(ValueError):
        LoadProfile(0.0)
