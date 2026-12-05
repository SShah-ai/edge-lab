"""Tests for the faster-than-real-time simulation runner."""

from edgelab import cli
from edgelab.sim import simulate


def test_runs_whole_default_scenario():
    result = simulate(lambda_s=60.0)
    assert len(result.rows) == 20_400  # 2040 s / 0.1 s
    assert result.max_abs_error_k < 5.0


def test_same_seed_same_result():
    assert simulate(seed=4).rms_error_k == simulate(seed=4).rms_error_k


def test_tuning_trade_off():
    fast = simulate(lambda_s=30.0)
    slow = simulate(lambda_s=120.0)
    assert fast.max_abs_error_k < slow.max_abs_error_k  # tighter temperature
    assert fast.valve_travel > slow.valve_travel  # but the valve works harder


def test_cli_sim_prints_summary(capsys, tmp_path):
    out_file = tmp_path / "run.csv"
    assert cli.main(["sim", "--lambda", "60", "--csv", str(out_file)]) == 0
    out = capsys.readouterr().out
    assert "max |error|" in out
    assert out_file.read_text().startswith("t_s,load_w,supply_temp_c")


def test_default_tuning_meets_requirement():
    # Requirement from the tuning runs: max |error| under 1 K, for every seed.
    for seed in range(5):
        assert simulate(seed=seed).max_abs_error_k < 1.0
