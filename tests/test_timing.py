import csv

import pytest

from edgelab.vplc.timing import ScanTiming, TimingRecorder, percentile


def test_percentile_nearest_rank():
    values = list(range(1, 101))  # 1..100
    assert percentile(values, 50) == 50
    assert percentile(values, 99) == 99
    assert percentile(values, 100) == 100
    assert percentile([3.0, 1.0, 2.0], 50) == 2.0


def test_percentile_rejects_bad_input():
    with pytest.raises(ValueError):
        percentile([], 50)
    with pytest.raises(ValueError):
        percentile([1.0], 0)


def test_scan_timing_derived_values():
    t = ScanTiming(scan=3, slot=3, due_s=0.3, start_s=0.3012, end_s=0.3027)
    assert t.lateness_s == pytest.approx(0.0012)
    assert t.scan_time_s == pytest.approx(0.0015)


def test_summary_counts_overruns_and_skipped_slots():
    rec = TimingRecorder(period_s=0.1)
    rec.add(ScanTiming(0, 0, 0.0, 0.000, 0.002))
    rec.add(ScanTiming(1, 1, 0.1, 0.101, 0.350))  # overrun: 249 ms scan
    rec.add(ScanTiming(2, 4, 0.4, 0.400, 0.402))  # slots 2 and 3 were skipped
    s = rec.summary()
    assert s["scans"] == 3
    assert s["overruns"] == 1
    assert s["skipped_slots"] == 2
    assert s["lateness_ms_max"] == pytest.approx(1.0)
    assert s["scan_ms_max"] == pytest.approx(249.0)
    assert "overruns (scan time > period): 1" in rec.format_summary()


def test_write_csv(tmp_path):
    rec = TimingRecorder(period_s=0.1)
    rec.add(ScanTiming(0, 0, 0.0, 0.0005, 0.0020))
    path = tmp_path / "timing.csv"
    rec.write_csv(path)
    rows = list(csv.DictReader(path.open()))
    assert rows == [{"scan": "0", "slot": "0", "due_ms": "0.000", "start_ms": "0.500",
                     "end_ms": "2.000", "lateness_ms": "0.500", "scan_ms": "1.500"}]
