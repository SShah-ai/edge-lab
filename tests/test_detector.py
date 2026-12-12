import asyncio
import dataclasses
import socket
import threading
import time

import pytest

from edgelab.cli import main
from edgelab.detector.runner import DetectorProgram, describe_cell
from edgelab.detector.thermal import DetectorParams, ThermalDetector
from edgelab.modbus_server import serve
from edgelab.plant.grid_server import GridDevice, HotSpotSchedule
from edgelab.plant.inlet_grid import InletGrid, InletGridParams


def learned(grid, detector, t0=0.0):
    t = t0
    while detector.learning:
        detector.update(grid.sample(t))
        t += 1.0
    return t


def test_no_alarm_while_learning_and_baseline_is_the_mean():
    detector = ThermalDetector(3, DetectorParams(warmup_samples=2))
    assert detector.update([20.0, 21.0, 30.0]).reason == "learning"
    assert detector.update([22.0, 23.0, 30.0]).reason == "learning"
    assert detector.baseline_c == [21.0, 22.0, 30.0]


def test_quiet_grid_with_room_drift_gives_no_alarms():
    grid = InletGrid(seed=3)  # noise, sensor offsets and +/-1 K room drift
    detector = ThermalDetector(32)
    t = learned(grid, detector)
    alarms = sum(detector.update(grid.sample(t + k)).cell is not None for k in range(3000))
    assert alarms == 0


def test_large_room_drift_moves_no_score():
    # Room air lowered to 20 deg C so the warmest cell stays below the 27 deg C backstop.
    params = InletGridParams(room_supply_c=20.0, drift_amplitude_k=3.0, drift_period_s=600.0)
    grid = InletGrid(params, seed=5)
    detector = ThermalDetector(32)
    t = learned(grid, detector)
    results = [detector.update(grid.sample(t + k)) for k in range(600)]  # a whole drift cycle
    assert all(r.cell is None for r in results)


def test_hotspot_is_found_in_its_area_while_still_small():
    grid = InletGrid(seed=7)
    detector = ThermalDetector(32)
    t = learned(grid, detector)
    grid.start_hotspot(2, 4, t + 0.5)
    for k in range(1, 31):
        result = detector.update(grid.sample(t + k))
        if result.cell is not None:
            break
    assert result.reason == "score"
    assert result.cell in grid.hotspot_cells()
    assert grid.centre_excess_k(t + k) < 2.0  # well before the full 4 K


def test_one_noisy_sample_is_not_an_alarm():
    detector = ThermalDetector(32, DetectorParams(warmup_samples=1))
    normal = [22.0 + 0.01 * i for i in range(32)]
    detector.update(normal)
    spike = list(normal)
    spike[10] += 3.0
    assert detector.update(spike).cell is None  # score far above 4, but only once
    assert detector.update(normal).cell is None


def test_three_samples_in_a_row_raise_the_alarm():
    detector = ThermalDetector(32, DetectorParams(warmup_samples=1))
    normal = [22.0 + 0.01 * i for i in range(32)]
    detector.update(normal)
    hot = list(normal)
    hot[10] += 3.0
    results = [detector.update(hot) for _ in range(3)]
    assert [r.cell for r in results] == [None, None, 10]


def test_backstop_alarms_at_once():
    detector = ThermalDetector(32, DetectorParams(warmup_samples=1))
    detector.update([22.0] * 32)
    warm_room = [27.5] * 32  # the whole room too warm: no score, but above 27 deg C
    warm_room[5] = 27.8
    result = detector.update(warm_room)
    assert (result.cell, result.reason) == (5, "backstop")


def test_alarm_clears_when_the_hotspot_is_gone():
    grid = InletGrid(seed=8)
    detector = ThermalDetector(32)
    t = learned(grid, detector)
    grid.start_hotspot(1, 2, t)
    results = [detector.update(grid.sample(t + k)) for k in range(1, 40)]
    assert results[-1].cell is not None
    grid.clear_hotspot()
    assert detector.update(grid.sample(t + 40)).cell is None


def test_program_runs_detector_once_per_new_sample():
    program = DetectorProgram(ThermalDetector(32, DetectorParams(warmup_samples=5)))
    tags = {f"cell_{i + 1}": 22.0 for i in range(32)}
    first = program.run({**tags, "sample": 1.0}, 0.2)
    again = program.run({**tags, "sample": 1.0}, 0.2)
    assert first["new_sample"] == 1.0
    assert again["new_sample"] == 0.0
    assert program.detector._count == 1


def test_describe_cell():
    assert describe_cell(1) == "cell 1 (rack 1, sensor 1 from the top)"
    assert describe_cell(12) == "cell 12 (rack 2, sensor 4 from the top)"


def test_detector_finds_hotspot_over_modbus(capsys):
    """End to end: grid device, detector command, alarm back to the grid."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    params = dataclasses.replace(InletGridParams(), hotspot_rise_s=1.0)  # fast rise for a short test
    schedule = HotSpotSchedule(period_s=4.0, window_s=0.5, duration_s=2.5)
    device = GridDevice(InletGrid(params, seed=2), schedule, seed=2)
    thread = threading.Thread(target=asyncio.run, args=(serve(device, port=port, step_s=0.2, duration_s=6.5),),
                              daemon=True)
    thread.start()
    time.sleep(0.1)
    assert main(["detector", "--port", str(port), "--duration", "6", "--poll-ms", "50", "--warmup", "10"]) == 0
    thread.join(timeout=5)
    record = device.hotspots[0]
    assert record.alarm_s is not None
    assert record.latency_ms < 2500.0
    assert device.false_alarms == []
    assert "ALARM sample" in capsys.readouterr().out
