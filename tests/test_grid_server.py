import asyncio
import csv
import socket
import threading
import time

import pytest

from edgelab import modbus_map as mm
from edgelab.modbus_server import serve
from edgelab.plant.grid_server import GridDevice, HotSpotSchedule, write_grid_events_csv
from edgelab.plant.inlet_grid import InletGrid

SCHEDULE = HotSpotSchedule(period_s=20.0, window_s=5.0, duration_s=10.0)


class WallClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_device(schedule=SCHEDULE):
    clock = WallClock()
    return GridDevice(InletGrid(seed=4), schedule, seed=4, clock=clock), clock


def run_until(device, clock, t_end):
    """One sample per second of the fake wall clock."""
    while clock.now < t_end - 1e-9:
        clock.now = round(clock.now + 1.0, 9)
        device.step(1.0)


def alarm(device, cell, heartbeat=1):
    device.write_holding(mm.GHR_ALARM_CELL, [cell, heartbeat])


def test_schedule_rejects_hotspot_longer_than_period():
    with pytest.raises(ValueError):
        HotSpotSchedule(period_s=60.0, window_s=10.0, duration_s=55.0)


def test_registers_hold_temperatures_and_sample_counter():
    device, clock = make_device(schedule=None)
    run_until(device, clock, 3.0)
    regs = device.input_registers()
    assert len(regs) == mm.GRID_INPUT_COUNT
    assert regs[mm.GIR_SAMPLE] == 3
    assert all(1800 <= r <= 2700 for r in regs[: mm.GRID_CELLS])  # 18 to 27 deg C


def test_first_hotspot_starts_at_a_random_moment_in_the_window():
    device, clock = make_device()
    run_until(device, clock, 19.0)
    assert device.hotspots == []
    run_until(device, clock, 26.0)
    record = device.hotspots[0]
    assert 20.0 <= record.start_s < 25.0
    assert record.start_s != int(record.start_s)  # between samples
    assert device.grid.hotspot is not None


def test_hotspot_clears_after_duration_and_the_next_one_follows():
    device, clock = make_device()
    run_until(device, clock, 36.0)  # first hot spot started 20-25 s, lasts 10 s
    assert device.grid.hotspot is None
    assert device.finished == [device.hotspots[0]]
    run_until(device, clock, 46.0)
    assert len(device.hotspots) == 2
    assert 40.0 <= device.hotspots[1].start_s < 45.0


def test_alarm_in_hotspot_area_is_a_detection():
    device, clock = make_device()
    run_until(device, clock, 30.0)
    record = device.hotspots[0]
    clock.now = 30.25
    alarm(device, record.cell)
    assert record.alarm_s == pytest.approx(30.25)
    assert record.latency_ms == pytest.approx((30.25 - record.start_s) * 1000)
    assert record.alarm_cell == record.cell
    assert record.excess_k == pytest.approx(device.grid.centre_excess_k(30.25))
    assert device.false_alarms == []


def test_later_alarms_in_the_same_hotspot_change_nothing():
    device, clock = make_device()
    run_until(device, clock, 30.0)
    record = device.hotspots[0]
    alarm(device, record.cell)
    first = record.alarm_s
    clock.now = 31.0
    alarm(device, 0)
    alarm(device, record.cell)
    assert record.alarm_s == first
    assert device.false_alarms == []


def test_alarm_outside_the_hotspot_is_false():
    device, clock = make_device()
    run_until(device, clock, 30.0)
    area = {cell + 1 for cell in device.grid.hotspot_cells()}
    outside = next(c for c in range(1, 33) if c not in area)
    alarm(device, outside)
    assert device.hotspots[0].alarm_s is None
    assert [fa.cell for fa in device.false_alarms] == [outside]


def test_alarm_without_hotspot_is_false_and_counted_once():
    device, clock = make_device()
    run_until(device, clock, 5.0)
    alarm(device, 7)
    alarm(device, 7, heartbeat=2)  # the same alarm written again by the next poll
    assert len(device.false_alarms) == 1


def test_events_csv(tmp_path):
    device, clock = make_device()
    run_until(device, clock, 30.0)
    alarm(device, device.hotspots[0].cell)
    alarm(device, 0)
    run_until(device, clock, 36.0)
    alarm(device, 3)  # no hot spot now
    path = tmp_path / "grid.csv"
    write_grid_events_csv(device, path)
    rows = list(csv.DictReader(path.open()))
    assert [r["kind"] for r in rows] == ["hotspot", "false_alarm"]
    assert rows[0]["latency_ms"] != ""
    assert rows[1]["alarm_cell"] == "3"


def test_grid_registers_over_modbus():
    from pymodbus.client import ModbusTcpClient

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    device = GridDevice(InletGrid(seed=1))
    thread = threading.Thread(target=asyncio.run,
                              args=(serve(device, port=port, step_s=0.2, duration_s=1.5),), daemon=True)
    thread.start()
    time.sleep(0.5)
    client = ModbusTcpClient("127.0.0.1", port=port, timeout=1, retries=0)
    assert client.connect()
    reply = client.read_input_registers(0, count=mm.GRID_INPUT_COUNT, device_id=mm.UNIT_ID)
    client.write_registers(mm.GHR_ALARM_CELL, [5, 1], device_id=mm.UNIT_ID)
    client.close()
    thread.join(timeout=5)
    assert len(reply.registers) == mm.GRID_INPUT_COUNT
    assert reply.registers[mm.GIR_SAMPLE] >= 1
    assert device.holding == [5, 1]


def test_grid_command_rejects_impossible_schedule(capsys):
    from edgelab.cli import main

    assert main(["grid", "--hotspot-every", "30", "--duration", "1"]) == 2
    assert "cleared before the next period" in capsys.readouterr().err
