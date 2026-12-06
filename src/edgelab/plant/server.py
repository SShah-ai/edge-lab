"""The coolant loop plant as a Modbus TCP server, running in real time.

`edgelab plant` steps the plant model on the wall clock and answers Modbus
requests: sensors in input registers, commands in holding registers
(see edgelab.modbus_map). A watchdog opens the valve fully (fail-safe) when the
vPLC heartbeat stops changing.
"""

import argparse
import asyncio

from edgelab import modbus_map as mm
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.load_profile import LoadProfile

FAILSAFE_VALVE = 1.0  # fail open: full cooling; safe with 32 deg C facility water
MIN_PUMP_SPEED = 0.1  # the model needs some flow


class CoolantPlantDevice:
    """Plant model, register image and watchdog; no networking in here."""

    def __init__(self, loop: CoolantLoop, profile: LoadProfile, watchdog_s: float = 2.0) -> None:
        self.loop = loop
        self.profile = profile
        self.watchdog_s = watchdog_s
        self.holding = [0, mm.PERCENT_SCALE, 0]  # valve_cmd, pump_cmd, heartbeat
        self.t = 0.0
        self.tick = 0
        self._seen_heartbeat = 0  # power-on value; only a change counts as alive
        self._heartbeat_t: float | None = None
        self.failsafe = True  # no controller yet
        self.loop.set_valve(FAILSAFE_VALVE)

    def write_holding(self, address: int, values: list[int]) -> None:
        """Called when a client writes holding registers."""
        for offset, value in enumerate(values):
            if 0 <= address + offset < mm.HOLDING_COUNT:
                self.holding[address + offset] = value

    def step(self, dt: float) -> None:
        heartbeat = self.holding[mm.HR_VPLC_HEARTBEAT]
        if heartbeat != self._seen_heartbeat:
            self._seen_heartbeat = heartbeat
            self._heartbeat_t = self.t
        self.failsafe = self._heartbeat_t is None or self.t - self._heartbeat_t > self.watchdog_s

        if self.failsafe:
            self.loop.set_valve(FAILSAFE_VALVE)
        else:
            self.loop.set_valve(mm.decode(self.holding[mm.HR_VALVE_CMD], mm.PERCENT_SCALE))
        pump = mm.decode(self.holding[mm.HR_PUMP_CMD], mm.PERCENT_SCALE)
        self.loop.set_pump_speed(min(max(pump, MIN_PUMP_SPEED), 1.0))
        # The scenario repeats, so the plant can run as a long-lived service.
        self.loop.set_heat_load(self.profile.load_w(self.t % self.profile.duration_s))

        self.loop.step(dt)
        self.t += dt
        self.tick = (self.tick + 1) % 0x10000

    def input_registers(self) -> list[int]:
        loop = self.loop
        duty_kw = loop.flow_kg_s * loop.params.cp_j_per_kg_k * (loop.return_c - loop.supply_c) / 1000
        return [
            mm.encode(loop.supply_c, mm.TEMP_SCALE),
            mm.encode(loop.return_c, mm.TEMP_SCALE),
            mm.encode(loop.flow_kg_s, mm.FLOW_SCALE),
            mm.encode(duty_kw, mm.DUTY_SCALE_PER_KW),
            mm.encode(loop.valve, mm.PERCENT_SCALE),
            self.tick,
        ]


async def serve(
    device: CoolantPlantDevice,
    host: str = "127.0.0.1",
    port: int = mm.DEFAULT_PORT,
    step_s: float = 0.1,
    duration_s: float | None = None,
    status_every_s: float | None = None,
) -> None:
    """Serve Modbus TCP and step the plant every step_s seconds of wall time."""
    from pymodbus.server import ModbusTcpServer
    from pymodbus.simulator import DataType, SimData, SimDevice

    async def on_request(function_code, start_address, address, count, current_registers, set_values):
        if function_code == 4:
            current_registers[: mm.INPUT_COUNT] = device.input_registers()
        elif set_values is not None:
            device.write_holding(address, list(set_values))
        return None

    sim = SimDevice(
        id=mm.UNIT_ID,
        simdata=(
            [SimData(0, values=[False], datatype=DataType.BITS)],  # coils (unused)
            [SimData(0, values=[False], datatype=DataType.BITS)],  # discrete inputs (unused)
            [SimData(0, values=list(device.holding), datatype=DataType.REGISTERS)],
            [SimData(0, values=device.input_registers(), datatype=DataType.REGISTERS)],
        ),
        action=on_request,
    )
    server = ModbusTcpServer(sim, address=(host, port))
    server_task = asyncio.create_task(server.serve_forever())

    clock = asyncio.get_running_loop()
    start = clock.time()
    steps = 0
    status_steps = round(status_every_s / step_s) if status_every_s else 0
    try:
        while duration_s is None or steps * step_s < duration_s:
            steps += 1
            await asyncio.sleep(max(0.0, start + steps * step_s - clock.time()))
            device.step(step_s)
            if status_steps and steps % status_steps == 0:
                print_status(device)
    finally:
        await server.shutdown()
        server_task.cancel()


def print_status(device: CoolantPlantDevice) -> None:
    loop = device.loop
    mode = "FAILSAFE" if device.failsafe else "vPLC"
    print(
        f"t {device.t:7.1f} s  load {loop.heat_load_w / 1000:5.0f} kW  "
        f"supply {loop.supply_c:6.2f} C  return {loop.return_c:6.2f} C  "
        f"valve {loop.valve * 100:5.1f} %  control {mode}",
        flush=True,
    )


def cmd_plant(args: argparse.Namespace) -> int:
    loop = CoolantLoop()
    device = CoolantPlantDevice(loop, LoadProfile(loop.params.design_load_w, seed=args.seed), args.watchdog)
    print(f"plant serving Modbus TCP on {args.host}:{args.port} (Ctrl+C to stop)", flush=True)
    try:
        asyncio.run(serve(device, args.host, args.port, duration_s=args.duration, status_every_s=5.0))
    except KeyboardInterrupt:
        print("plant stopped")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("plant", help="Run the coolant loop plant as a Modbus TCP server")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1; 0.0.0.0 for all interfaces)")
    parser.add_argument("--port", type=int, default=mm.DEFAULT_PORT,
                        help=f"TCP port (default {mm.DEFAULT_PORT})")
    parser.add_argument("--seed", type=int, default=0, help="load profile seed (default 0)")
    parser.add_argument("--watchdog", type=float, default=2.0,
                        help="seconds without a vPLC heartbeat before fail-safe (default 2)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.set_defaults(func=cmd_plant)
