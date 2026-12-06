"""Tests for the PID controller and lambda tuning."""

import pytest

from edgelab.vplc.pid import PID, lambda_tuning


def test_proportional_only():
    assert PID(kp=0.1).update(2.0, 0.1) == pytest.approx(0.2)


def test_integral_accumulates_error_over_time():
    pid = PID(kp=0.0, ki=0.5)
    for _ in range(10):
        out = pid.update(1.0, 0.1)
    assert out == pytest.approx(0.5)  # 0.5 * 1.0 * (10 * 0.1 s)


def test_output_is_clamped():
    assert PID(kp=10.0).update(5.0, 0.1) == 1.0
    assert PID(kp=10.0).update(-5.0, 0.1) == 0.0


def test_anti_windup_lets_output_leave_the_limit_at_once():
    pid = PID(kp=0.0, ki=1.0)
    for _ in range(100):  # without anti-windup the integral would reach 100
        pid.update(10.0, 0.1)
    assert pid.update(-1.0, 0.1) == pytest.approx(0.9)


def test_reset_gives_bumpless_start():
    pid = PID(kp=0.5, ki=0.1)
    pid.reset(0.4)
    assert pid.update(0.0, 0.1) == pytest.approx(0.4)
    

def test_reset_with_error_absorbs_proportional_kick():
    pid = PID(kp=0.5, ki=0.01)
    pid.reset(0.8, error=-0.2)
    # Without the error, the first output would jump by kp * error = -0.1.
    assert pid.update(-0.2, 0.1) == pytest.approx(0.8, abs=1e-3)


def test_derivative_reacts_to_change_in_error():
    pid = PID(kp=0.0, kd=1.0, out_max=10.0)
    pid.update(0.0, 0.5)
    assert pid.update(1.0, 0.5) == pytest.approx(2.0)  # (1 - 0) / 0.5 s


def test_invalid_settings_are_rejected():
    with pytest.raises(ValueError):
        PID(kp=-1.0)
    with pytest.raises(ValueError):
        PID(kp=1.0, out_min=1.0, out_max=0.0)
    with pytest.raises(ValueError):
        PID(kp=1.0).update(1.0, 0.0)


def test_lambda_tuning_formula():
    kp, ki = lambda_tuning(process_gain=-21.0, time_constant_s=135.0, lambda_s=60.0)
    assert kp == pytest.approx(135.0 / (21.0 * 60.0))
    assert ki == pytest.approx(kp / 135.0)


def test_smaller_lambda_gives_stronger_control():
    fast, _ = lambda_tuning(-21.0, 135.0, 30.0)
    slow, _ = lambda_tuning(-21.0, 135.0, 120.0)
    assert fast == pytest.approx(4 * slow)
