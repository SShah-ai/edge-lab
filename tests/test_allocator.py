"""The CPU allocator: percentiles from histogram windows, the AIMD rule and the cpu.max file."""

import csv
import math
import threading
import time

import pytest
from prometheus_client import generate_latest

from edgelab.allocator.runtime import Aimd, Snapshot, parse_histogram, run, window_quantile, write_cpu_max
from edgelab.cli import main
from edgelab.metrics import ScanMetrics
from edgelab.vplc.timing import ScanTiming

BOUNDS = (0.001, 0.002, math.inf)


def test_quantile_interpolates_inside_the_bucket_that_holds_it():
    new = Snapshot(5.0, BOUNDS, (90.0, 100.0, 100.0))
    p95, scans = window_quantile(None, new, 0.95)
    assert scans == 100
    assert p95 == pytest.approx(0.0015)  # 5 of the 10 scans between 1 and 2 ms


def test_quantile_uses_only_the_scans_since_the_old_snapshot():
    old = Snapshot(0.0, BOUNDS, (90.0, 100.0, 100.0))
    new = Snapshot(5.0, BOUNDS, (90.0, 140.0, 150.0))  # 50 new scans: 40 below 2 ms, 10 above
    p95, scans = window_quantile(old, new, 0.95)
    assert scans == 50
    assert p95 == 0.002  # in the +Inf bucket: the largest finite bound


def test_quantile_of_an_empty_window_is_none():
    snap = Snapshot(0.0, BOUNDS, (5.0, 5.0, 5.0))
    assert window_quantile(snap, Snapshot(1.0, BOUNDS, (5.0, 5.0, 5.0)), 0.95) == (None, 0)


def test_parse_reads_the_histogram_that_scan_metrics_serves():
    metrics = ScanMetrics("vplc", 0)
    try:
        for end in (0.0008, 0.0012, 0.003):
            metrics.observe(ScanTiming(scan=0, slot=0, due_s=0.0, start_s=0.0, end_s=end))
        text = generate_latest(metrics.registry).decode()
    finally:
        metrics.close()
    bounds, counts = parse_histogram(text)
    assert bounds[0] == 0.0005 and math.isinf(bounds[-1])
    assert counts[bounds.index(0.001)] == 1
    assert counts[bounds.index(0.00125)] == 2
    assert counts[-1] == 3


def test_aimd_halves_above_80_percent_and_adds_below_60_percent():
    rule = Aimd(target_s=0.002, cpu=8.0)
    assert rule.step([0.0017, 0.0005]) == "decrease" and rule.cpu == 4.0   # worst task decides
    assert rule.step([0.0014]) == "hold" and rule.cpu == 4.0               # 70 % of the target
    assert rule.step([0.0011]) == "increase" and rule.cpu == pytest.approx(4.1)
    assert rule.step([None]) == "hold" and rule.cpu == pytest.approx(4.1)  # no new scans


def test_aimd_stays_within_its_limits():
    rule = Aimd(target_s=0.002, cpu=0.8, min_cpu=0.5, max_cpu=1.0)
    rule.step([0.005])
    assert rule.cpu == 0.5
    rule.step([0.005])
    assert rule.cpu == 0.5
    for _ in range(10):
        rule.step([0.0001])
    assert rule.cpu == 1.0


def test_cpu_max_is_a_quota_per_100_ms_period(tmp_path):
    write_cpu_max(tmp_path, 1.5)
    assert (tmp_path / "cpu.max").read_text() == "150000 100000\n"


def test_loop_lowers_the_limit_while_a_task_is_slow(tmp_path):
    metrics = ScanMetrics("vplc", 0)
    stop = threading.Event()

    def slow_scans():
        while not stop.is_set():
            metrics.observe(ScanTiming(scan=0, slot=0, due_s=0.0, start_s=0.001, end_s=0.004))  # 4 ms each
            time.sleep(0.01)

    feeder = threading.Thread(target=slow_scans, daemon=True)
    feeder.start()
    rows = []
    try:
        run({"vplc": f"http://127.0.0.1:{metrics.port}/metrics"}, Aimd(target_s=0.002, cpu=8.0), tmp_path,
            interval_s=0.2, window_s=0.4, duration_s=1.4, log=rows.append)
    finally:
        stop.set()
        feeder.join(timeout=2)
        metrics.close()
    assert rows[0]["action"] == "hold"  # no window yet
    assert [r["action"] for r in rows[1:]].count("decrease") >= 3
    assert rows[-1]["cpu"] == 0.5
    assert (tmp_path / "cpu.max").read_text() == "50000 100000\n"
    assert rows[-1]["vplc_p95_ms"] == 3.95  # all scans in the 3 to 4 ms bucket: 95 % of the way up


def test_a_task_that_cannot_be_read_holds_the_limit(tmp_path):
    rows = []

    def unreachable(url):
        raise OSError("connection refused")

    run({"vplc": "http://127.0.0.1:1/metrics"}, Aimd(target_s=0.002, cpu=3.0), tmp_path,
        interval_s=0.05, duration_s=0.2, log=rows.append, read=unreachable)
    assert {r["action"] for r in rows} == {"hold"}
    assert (tmp_path / "cpu.max").read_text() == "300000 100000\n"


def test_allocate_command_dry_run_logs_and_writes_nothing(tmp_path, capsys):
    metrics = ScanMetrics("vplc", 0)
    log = tmp_path / "allocator.csv"
    try:
        assert main(["allocate", "--task", f"vplc=http://127.0.0.1:{metrics.port}/metrics", "--dry-run",
                     "--interval", "0.2", "--duration", "0.6", "--log", str(log)]) == 0
    finally:
        metrics.close()
    rows = list(csv.DictReader(log.open()))
    assert len(rows) == 4
    assert set(rows[0]) == {"t_s", "vplc_p95_ms", "vplc_scans", "action", "cpu"}
    assert "dry run, nothing written" in capsys.readouterr().out
    assert not (tmp_path / "cpu.max").exists()


def test_allocate_command_needs_a_cgroup_with_cpu_max(tmp_path, capsys):
    assert main(["allocate", "--task", "vplc=http://127.0.0.1:1/metrics"]) == 2
    assert main(["allocate", "--task", "vplc=http://127.0.0.1:1/metrics", "--cgroup", str(tmp_path)]) == 2
    assert "cpu.max does not exist" in capsys.readouterr().out
