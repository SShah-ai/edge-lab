"""Plant server and vPLC I/O talking Modbus TCP over 127.0.0.1."""

import asyncio
import socket
import threading
import time

import pytest

from edgelab.cli import main
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.load_profile import Idle, LoadProfile
from edgelab.plant.server import CoolantPlantDevice, serve
from edgelab.vplc.modbus_io import ModbusCoolantIO


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def plant():
    """Run a plant server in a background thread for a few seconds."""
    loop = CoolantLoop()
    device = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)),
                                watchdog_s=0.3)
    port = free_port()
    thread = threading.Thread(
        target=asyncio.run, args=(serve(device, port=port, step_s=0.05, duration_s=3.0),), daemon=True
    )
    thread.start()
    io = ModbusCoolantIO("127.0.0.1", port, timeout_s=0.5)
    for _ in range(50):  # wait until the server is listening
        try:
            io.connect()
            break
        except ConnectionError:
            time.sleep(0.05)
    else:
        pytest.fail("plant server did not start")
    yield device, io
    io.close()
    thread.join(timeout=5)


def test_read_inputs_over_modbus(plant):
    device, io = plant
    tags = io.read_inputs()
    assert tags["supply_temp_c"] == pytest.approx(device.loop.supply_c, abs=0.02)
    assert tags["valve_pos"] == 1.0  # fail-safe until the first heartbeat


def test_vplc_commands_reach_plant_and_watchdog_trips(plant):
    device, io = plant
    for _ in range(5):
        io.write_outputs({"valve_cmd": 0.25})
        time.sleep(0.06)
    assert not device.failsafe
    assert io.read_inputs()["valve_pos"] == pytest.approx(0.25)

    time.sleep(0.6)  # heartbeat stops for twice the 0.3 s watchdog
    assert device.failsafe
    assert io.read_inputs()["valve_pos"] == 1.0


def test_vplc_without_plant_exits_with_error(capsys):
    assert main(["vplc", "--port", str(free_port())]) == 1
    assert "vPLC stopped: cannot connect to plant" in capsys.readouterr().err


def test_vplc_exits_with_error_when_plant_goes_away(capsys):
    loop = CoolantLoop()
    device = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)))
    port = free_port()
    thread = threading.Thread(target=asyncio.run, args=(serve(device, port=port, duration_s=1.0),), daemon=True)
    thread.start()
    time.sleep(0.2)  # let the server start listening
    assert main(["vplc", "--port", str(port), "--duration", "5"]) == 1
    assert "vPLC stopped:" in capsys.readouterr().err
    thread.join(timeout=5)


def test_leak_trips_interlock_and_reset_restarts(capsys):
    """Full cycle over Modbus: leak, trip, isolation, repair, reset, restart."""
    import dataclasses

    from edgelab.plant.coolant import CoolantLoopParams
    from edgelab.plant.operator import LeakSchedule, SimulatedOperator

    params = dataclasses.replace(CoolantLoopParams(), leak_sensor_delay_s=0.5)
    loop = CoolantLoop(params)
    schedule = LeakSchedule(period_s=2.0, repair_after_s=1.0, reset_after_s=1.5, reset_hold_s=0.3,
                            sensor_jitter_s=0.3)
    operator = SimulatedOperator(schedule)
    device = CoolantPlantDevice(loop, LoadProfile(params.design_load_w, segments=(Idle(60.0),)),
                                operator=operator)
    port = free_port()
    thread = threading.Thread(target=asyncio.run, args=(serve(device, port=port, duration_s=4.5),), daemon=True)
    thread.start()
    time.sleep(0.2)
    assert main(["vplc", "--port", str(port), "--duration", "3.8"]) == 0
    thread.join(timeout=5)

    cycle = operator.cycles[0]
    assert cycle.sensor_wet_s is not None
    assert 0.0 < cycle.reaction_ms < 250.0  # one 100 ms scan plus round trips, with margin
    assert cycle.pump_stopped
    assert cycle.reopened_s is not None
    out = capsys.readouterr().out
    assert "leak interlock tripped by leak sensor" in out
    assert "interlock reset by operator" in out


def test_vplc_reconnects_when_the_plant_comes_back(capsys):
    port = free_port()

    def plant_for(seconds):
        loop = CoolantLoop()
        device = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)))
        asyncio.run(serve(device, port=port, duration_s=seconds))

    def two_plants():
        plant_for(1.5)
        time.sleep(1.0)  # the outage
        plant_for(2.5)

    thread = threading.Thread(target=two_plants, daemon=True)
    thread.start()
    time.sleep(0.2)
    assert main(["vplc", "--port", str(port), "--duration", "4.5", "--reconnect", "0.2"]) == 0
    thread.join(timeout=10)
    out = capsys.readouterr().out
    assert "connection lost" in out
    assert "connection back" in out
    assert "1 outages" in out


def test_a_second_server_on_a_used_port_stops_instead_of_running_without_a_server():
    port = free_port()
    loop = CoolantLoop()
    first = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)))
    thread = threading.Thread(target=asyncio.run, args=(serve(first, port=port, duration_s=2.0),), daemon=True)
    thread.start()
    time.sleep(0.5)
    second = CoolantPlantDevice(CoolantLoop(), LoadProfile(loop.params.design_load_w, segments=(Idle(60.0),)))
    started = time.monotonic()
    with pytest.raises(OSError, match="cannot listen"):
        asyncio.run(serve(second, port=port, duration_s=5.0))
    assert time.monotonic() - started < 1.0  # it stopped at once, without simulating
    assert second.tick == 0
    thread.join(timeout=5)


def test_plant_command_exits_with_an_error_when_its_port_is_taken(capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert main(["plant", "--port", str(port), "--duration", "5"]) == 1
    assert "cannot listen" in capsys.readouterr().err
