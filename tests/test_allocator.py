"""The CPU allocator: percentiles from histogram windows, the AIMD rule and the cpu.max file."""

import csv
import math
import threading
import time

import pytest
from prometheus_client import generate_latest

from edgelab.allocator.runtime import Aimd, Snapshot, parse_histogram, run, window_quantile, write_cpu_max
from edgelab.cli import main
from edgelab.metrics import METRIC, ScanMetrics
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
    assert counts[bounds.index(0.0012)] == 2
    assert counts[-1] == 3


def test_aimd_halves_above_80_percent_and_adds_otherwise():
    rule = Aimd(target_s=0.002, cpu=8.0)
    assert rule.step([0.0017, 0.0005]) == "decrease" and rule.cpu == 4.0   # worst task decides
    assert rule.step([0.0015]) == "increase" and rule.cpu == 4.1           # 75 % of the target
    assert rule.step([0.0015, None]) == "hold" and rule.cpu == 4.1         # a task without new scans


def test_aimd_stays_within_its_limits():
    rule = Aimd(target_s=0.002, cpu=0.8, min_cpu=0.5, max_cpu=1.0)
    assert rule.step([0.005]) == "decrease" and rule.cpu == 0.5
    assert rule.step([0.005]) == "hold" and rule.cpu == 0.5
    for _ in range(10):
        rule.step([0.0001])
    assert rule.cpu == 1.0
    assert rule.step([0.0001]) == "hold"


def test_cpu_max_is_a_quota_per_97_ms_period(tmp_path):
    write_cpu_max(tmp_path, 1.5)
    assert (tmp_path / "cpu.max").read_text() == "145500 97000\n"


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
            interval_s=0.1, window_s=0.2, duration_s=1.4, log=rows.append)
    finally:
        stop.set()
        feeder.join(timeout=2)
        metrics.close()
    assert rows[0]["action"] == "wait"  # no window yet
    assert [r["action"] for r in rows].count("decrease") == 4
    assert rows[-1]["cpu"] == 0.5
    assert (tmp_path / "cpu.max").read_text() == "48500 97000\n"
    assert rows[-1]["vplc_p95_ms"] == 3.95  # all scans in the 3 to 4 ms bucket: 95 % of the way up


class CongestedAbove:
    """Fake clock and metrics page: 10 scans a second, slow while the limit is above knee CPUs."""

    def __init__(self, rule, knee):
        self.rule, self.knee = rule, knee
        self.now, self.fast, self.slow = 0.0, 0, 0

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        if self.rule.cpu > self.knee:
            self.slow += 10
        else:
            self.fast += 10

    def page(self, url):
        total = self.fast + self.slow
        counts = {"0.001": 0, "0.0015": self.fast, "0.003": self.fast, "0.004": total, "+Inf": total}
        lines = [f'{METRIC}_bucket{{le="{le}"}} {n}' for le, n in counts.items()]
        return "\n".join([f"# TYPE {METRIC} histogram", *lines, f"{METRIC}_count {total}", f"{METRIC}_sum 0"]) + "\n"


def simulate(knee, start_cpu, duration_s):
    rule = Aimd(target_s=0.002, cpu=start_cpu)
    fake = CongestedAbove(rule, knee)
    rows = []
    run({"vplc": "fake"}, rule, None, duration_s=duration_s, log=rows.append,
        read=fake.page, clock=fake.clock, sleep=fake.sleep)
    return rows


def test_one_slow_period_causes_one_decrease_not_one_per_step():
    rows = simulate(knee=5.0, start_cpu=8.0, duration_s=12)
    assert [r["action"] for r in rows[:5]] == ["wait"] * 5
    assert rows[5]["action"] == "decrease" and rows[5]["cpu"] == 4.0
    assert [r["action"] for r in rows[6:10]] == ["wait"] * 4  # old slow scans no longer count
    assert rows[10]["action"] == "increase" and rows[10]["cpu"] == 4.1


def test_limit_recovers_from_the_floor_and_keeps_probing_around_the_knee():
    # A fast p95 here is 1.475 ms, 74 % of the target: the old 60 % rule never gave CPU back.
    rows = simulate(knee=5.0, start_cpu=0.5, duration_s=600)
    settled = [r["cpu"] for r in rows if r["t_s"] > 100]
    assert max(settled) <= 5.2
    assert min(settled) >= 2.5
    assert sum(settled) / len(settled) > 3.5


def test_a_task_that_cannot_be_read_holds_the_limit(tmp_path):
    rows = []

    def unreachable(url):
        raise OSError("connection refused")

    run({"vplc": "http://127.0.0.1:1/metrics"}, Aimd(target_s=0.002, cpu=3.0), tmp_path,
        interval_s=0.05, duration_s=0.2, log=rows.append, read=unreachable)
    assert {r["action"] for r in rows} == {"hold"}
    assert (tmp_path / "cpu.max").read_text() == "291000 97000\n"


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
