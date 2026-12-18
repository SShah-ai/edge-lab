"""The coolant loop plant as a Modbus TCP server, running in real time.

`edgelab plant` steps the plant model on the wall clock and answers Modbus
requests: sensors in input registers, commands in holding registers
(see edgelab.modbus_map). A watchdog opens the valve fully (fail-safe) when the
vPLC heartbeat stops changing. With --leak-every, a simulated operator injects
leaks on a schedule and records the interlock's reaction time.
"""

import argparse
import asyncio
import csv
import sys
import time
from collections.abc import Callable

from edgelab import modbus_map as mm
from edgelab.modbus_server import serve
from edgelab.plant.coolant import CoolantLoop
from edgelab.plant.load_profile import LoadProfile
from edgelab.plant.operator import LeakSchedule, SimulatedOperator, describe, write_cycles_csv

FAILSAFE_VALVE = 1.0  # fail open: full cooling; safe with 32 deg C facility water
MIN_PUMP_SPEED = 0.1  # a running pump stays at or above this; pump_cmd 0 stops it


class CoolantPlantDevice:
    """Plant model, register image, watchdog and optional operator; no networking in here."""

    def __init__(
        self,
        loop: CoolantLoop,
        profile: LoadProfile,
        watchdog_s: float = 2.0,
        operator: SimulatedOperator | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.loop = loop
        self.profile = profile
        self.watchdog_s = watchdog_s
        self.operator = operator
        self._clock = clock
        self._start = clock()
        self.holding = [0, mm.PERCENT_SCALE, 0, 0]  # valve_cmd, pump_cmd, heartbeat, interlock
        self.t = 0.0
        self.tick = 0
        self._seen_heartbeat = 0  # power-on value; only a change counts as alive
        self._heartbeat_t: float | None = None
        self.failsafe = True  # no controller yet
        self.loop.set_valve(FAILSAFE_VALVE)

    def now_s(self) -> float:
        """Wall-clock seconds since the plant started, for event timestamps."""
        return self._clock() - self._start

    def write_holding(self, address: int, values: list[int]) -> None:
        """Called when a client writes holding registers."""
        for offset, value in enumerate(values):
            if 0 <= address + offset < mm.HOLDING_COUNT:
                self.holding[address + offset] = value
        if self.operator is not None:
            self.operator.on_interlock_command(
                self.now_s(),
                isolate=bool(self.holding[mm.HR_INTERLOCK] & mm.IL_ISOLATE),
                pump_stopped=self.holding[mm.HR_PUMP_CMD] == 0,
            )

    @property
    def alarm(self) -> bool:
        return bool(self.holding[mm.HR_INTERLOCK] & mm.IL_ALARM)

    def leak_sensor_wet(self) -> bool:
        if self.operator is not None:
            return self.operator.sensor_wet(self.now_s())
        return self.loop.leak_sensor_wet

    def step(self, dt: float) -> None:
        if self.operator is not None:
            self.operator.before_step(self.t, self.now_s(), self.loop)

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
        self.loop.set_pump_speed(0.0 if pump <= 0.0 else min(max(pump, MIN_PUMP_SPEED), 1.0))
        # Registers keep the last command, so without a vPLC the isolation valve
        # and the pump hold their last state; only the facility valve fails open.
        self.loop.set_isolation(bool(self.holding[mm.HR_INTERLOCK] & mm.IL_ISOLATE))
        # The scenario repeats, so the plant can run as a long-lived service.
        self.loop.set_heat_load(self.profile.load_w(self.t % self.profile.duration_s))

        self.loop.step(dt)
        # Rounded to 1 ns: a sum of 0.1 s steps drifts in floating point
        # (100 steps give 9.99999999999998), which would shift scheduled events.
        self.t = round(self.t + dt, 9)
        self.tick = (self.tick + 1) % 0x10000
        if self.operator is not None:
            self.operator.after_step(self.now_s(), self.loop)

    def input_registers(self) -> list[int]:
        loop = self.loop
        duty_kw = loop.flow_kg_s * loop.params.cp_j_per_kg_k * (loop.return_c - loop.supply_c) / 1000
        status = (
            (mm.ST_LEAK if self.leak_sensor_wet() else 0)
            | (mm.ST_ISOLATED if loop.isolated else 0)
            | (mm.ST_PUMP_RUNNING if loop.pump_speed > 0.0 else 0)
            | (mm.ST_RESET_BUTTON if self.operator is not None and self.operator.reset_pressed else 0)
        )
        return [
            mm.encode(loop.supply_c, mm.TEMP_SCALE),
            mm.encode(loop.return_c, mm.TEMP_SCALE),
            mm.encode(loop.flow_kg_s, mm.FLOW_SCALE),
            mm.encode(duty_kw, mm.DUTY_SCALE_PER_KW),
            mm.encode(loop.valve, mm.PERCENT_SCALE),
            self.tick,
            mm.encode(loop.tank_level, mm.PERCENT_SCALE),
            status,
        ]


def status_line(device: CoolantPlantDevice) -> str:
    loop = device.loop
    flags = [
        "FAILSAFE" if device.failsafe else "vPLC",
        *(["LEAK"] if device.leak_sensor_wet() else []),
        *(["ISOLATED"] if loop.isolated else []),
        *(["PUMP-OFF"] if loop.pump_speed == 0.0 else []),
        *(["ALARM"] if device.alarm else []),
    ]
    return (
        f"t {device.t:7.1f} s  load {loop.heat_load_w / 1000:5.0f} kW  "
        f"supply {loop.supply_c:6.2f} C  return {loop.return_c:6.2f} C  "
        f"valve {loop.valve * 100:5.1f} %  tank {loop.tank_level * 100:5.1f} %  {' '.join(flags)}"
    )


LOG_FIELDS = ["t_s", "load_kw", "supply_c", "return_c", "valve", "flow_kg_s", "tank_level",
              "failsafe", "isolated", "pump_on", "alarm"]


def log_row(device: CoolantPlantDevice) -> list:
    """One row of the plant log: the state after the latest step, for control error analysis."""
    loop = device.loop
    return [f"{device.t:.1f}", f"{loop.heat_load_w / 1000:.1f}", f"{loop.supply_c:.4f}", f"{loop.return_c:.4f}",
            f"{loop.valve:.4f}", f"{loop.flow_kg_s:.3f}", f"{loop.tank_level:.4f}", int(device.failsafe),
            int(loop.isolated), int(loop.pump_speed > 0.0), int(device.alarm)]


def cmd_plant(args: argparse.Namespace) -> int:
    loop = CoolantLoop()
    operator = None
    if args.leak_every is not None:
        schedule = LeakSchedule(args.leak_every, args.leak_repair, args.leak_reset)
        operator = SimulatedOperator(schedule, sensor_fault=args.leak_sensor_fault, seed=args.seed)
    profile = LoadProfile(loop.params.design_load_w, seed=args.seed)
    device = CoolantPlantDevice(loop, profile, args.watchdog, operator)
    status_steps = 50  # 5 s at the 100 ms plant step
    log_steps = 10  # one log row per second
    reported = 0
    log_file = open(args.log, "w", newline="") if args.log else None
    log = csv.writer(log_file) if log_file else None
    if log:
        log.writerow(LOG_FIELDS)

    def on_step(dev: CoolantPlantDevice) -> None:
        nonlocal reported
        if log and dev.tick % log_steps == 0:
            log.writerow(log_row(dev))
            log_file.flush()
        if dev.tick % status_steps == 0:
            print(status_line(dev), flush=True)
        if operator is not None:
            while reported < len(operator.cycles) - 1:  # every cycle but the current one is finished
                print(describe(operator.cycles[reported]), flush=True)
                reported += 1

    print(f"plant serving Modbus TCP on {args.host}:{args.port} (Ctrl+C to stop)", flush=True)
    try:
        asyncio.run(serve(device, args.host, args.port, duration_s=args.duration, on_step=on_step))
    except KeyboardInterrupt:
        print("plant stopped")
    except OSError as exc:
        print(f"plant: {exc}", file=sys.stderr)
        return 1
    finally:
        if log_file:
            log_file.close()
            print(f"plant log written to {args.log}")
        if operator is not None and operator.cycles:
            print(describe(operator.cycles[-1]))
            if args.events:
                write_cycles_csv(operator.cycles, args.events)
                print(f"{len(operator.cycles)} leak cycles written to {args.events}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("plant", help="Run the coolant loop plant as a Modbus TCP server")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1; 0.0.0.0 for all interfaces)")
    parser.add_argument("--port", type=int, default=mm.DEFAULT_PORT,
                        help=f"TCP port (default {mm.DEFAULT_PORT})")
    parser.add_argument("--seed", type=int, default=0,
                        help="seed for the load profile and the leak sensor timing (default 0)")
    parser.add_argument("--watchdog", type=float, default=2.0,
                        help="seconds without a vPLC heartbeat before fail-safe (default 2)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--leak-every", type=float, metavar="S",
                        help="inject a leak every S seconds, first one after S seconds (default: no leaks)")
    parser.add_argument("--leak-repair", type=float, default=20.0, metavar="S",
                        help="repair each leak S seconds after it starts (default 20)")
    parser.add_argument("--leak-reset", type=float, default=25.0, metavar="S",
                        help="press the reset button S seconds after each leak starts, for 1 s (default 25)")
    parser.add_argument("--leak-sensor-fault", action="store_true",
                        help="the leak sensor never reports wet, to test the tank level trip")
    parser.add_argument("--events", metavar="FILE", help="write one CSV row per leak cycle to FILE")
    parser.add_argument("--log", metavar="FILE", help="write the plant state once per second to FILE as CSV")
    parser.set_defaults(func=cmd_plant)
