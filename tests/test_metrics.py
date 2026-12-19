"""Scan timing served over HTTP for Prometheus, and the detector's per-poll timing file."""

import asyncio
import csv
import socket
import subprocess
import sys
import threading
import time
import urllib.request

import pytest
from prometheus_client.parser import text_string_to_metric_families

from edgelab.cli import main
from edgelab.metrics import METRIC, ScanMetrics
from edgelab.modbus_server import serve
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.grid_server import GridDevice, HotSpotSchedule
from edgelab.plant.inlet_grid import InletGrid, InletGridParams
from edgelab.plant.load_profile import Idle, LoadProfile
from edgelab.plant.server import CoolantPlantDevice
from edgelab.vplc.timing import ScanTiming


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def scrape(port: int) -> dict:
    text = urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=2).read().decode()
    samples = {}
    for family in text_string_to_metric_families(text):
        for s in family.samples:
            samples[(s.name, s.labels.get("le"))] = s.value
    return samples


def test_histogram_counts_completion_time_from_the_due_moment():
    metrics = ScanMetrics("test", 0)
    try:
        for end in (0.0008, 0.0016, 0.0035):
            metrics.observe(ScanTiming(scan=0, slot=0, due_s=1.0, start_s=1.0002, end_s=1.0 + end))
        samples = scrape(metrics.port)
    finally:
        metrics.close()
    assert samples[(f"{METRIC}_bucket", "0.001")] == 1
    assert samples[(f"{METRIC}_bucket", "0.002")] == 2
    assert samples[(f"{METRIC}_bucket", "0.004")] == 3
    assert samples[(f"{METRIC}_bucket", "+Inf")] == 3
    assert samples[(f"{METRIC}_count", None)] == 3
    assert samples[(f"{METRIC}_sum", None)] == pytest.approx(0.0059)


def test_cli_import_does_not_load_prometheus_client():
    code = "import sys, edgelab.cli; print('prometheus_client' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "False"


def test_vplc_serves_its_histogram_while_it_runs_and_stops_serving_after(capsys):
    port, metrics_port = free_port(), free_port()
    loop = CoolantLoop()
    device = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)))
    plant = threading.Thread(target=asyncio.run, args=(serve(device, port=port, duration_s=4.0),), daemon=True)
    plant.start()
    time.sleep(0.2)
    seen = {}

    def fetch():
        time.sleep(1.5)
        seen.update(scrape(metrics_port))

    fetcher = threading.Thread(target=fetch, daemon=True)
    fetcher.start()
    assert main(["vplc", "--port", str(port), "--duration", "2.5", "--metrics-port", str(metrics_port)]) == 0
    fetcher.join(timeout=5)
    plant.join(timeout=5)
    assert seen[(f"{METRIC}_count", None)] >= 10
    assert f"vPLC metrics on http://127.0.0.1:{metrics_port}/metrics" in capsys.readouterr().out
    with pytest.raises(OSError):
        scrape(metrics_port)


def test_detector_writes_per_poll_timing_and_serves_metrics(tmp_path, capsys):
    port = free_port()
    device = GridDevice(InletGrid(InletGridParams(), seed=2), HotSpotSchedule(), seed=2)
    grid = threading.Thread(target=asyncio.run, args=(serve(device, port=port, step_s=0.2, duration_s=2.5),),
                            daemon=True)
    grid.start()
    time.sleep(0.1)
    timing = tmp_path / "detector-timing.csv"
    assert main(["detector", "--port", str(port), "--duration", "1.5", "--poll-ms", "50",
                 "--timing", str(timing), "--metrics-port", "0"]) == 0
    grid.join(timeout=5)
    out = capsys.readouterr().out
    assert "detector metrics on http://127.0.0.1:" in out
    assert f"per-poll timing written to {timing}" in out
    rows = list(csv.DictReader(timing.open()))
    assert len(rows) >= 20
    assert set(rows[0]) == {"scan", "slot", "due_ms", "start_ms", "end_ms", "lateness_ms", "scan_ms"}
