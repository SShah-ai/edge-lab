"""`edgelab vplc`: the vPLC as its own program, controlling the plant over Modbus."""

import argparse
import sys

from edgelab import modbus_map as mm
from edgelab.plant.coolant import CoolantLoopParams, operating_point
from edgelab.sim import DEFAULT_LAMBDA_S, SETPOINT_C
from edgelab.vplc.interlock import LeakInterlock, ProtectedCoolantControl, describe_reason
from edgelab.vplc.pid import PID, lambda_tuning
from edgelab.vplc.scan import CoolantControl, ScanCycle
from edgelab.vplc.timing import TimingRecorder


def cmd_vplc(args: argparse.Namespace) -> int:
    from edgelab.vplc.modbus_io import ModbusCoolantIO

    params = CoolantLoopParams()
    _, gain, tau = operating_point(params, SETPOINT_C, params.design_load_w)
    pid = PID(*lambda_tuning(gain, tau, args.lambda_s))
    io = ModbusCoolantIO(args.host, args.port)
    recorder = TimingRecorder(args.scan_ms / 1000)

    was_tripped = False

    def on_scan(n: int, tags: dict[str, float]) -> None:
        nonlocal was_tripped
        tripped = bool(tags["tripped"])
        if tripped and not was_tripped:
            print(f"ALARM scan {n}: leak interlock tripped by {describe_reason(int(tags['trip_reason']))}; "
                  f"pump stopped, isolation valve closed", flush=True)
        elif was_tripped and not tripped:
            print(f"scan {n}: interlock reset by operator; pump restarted", flush=True)
        was_tripped = tripped
        if n % status_scans == 0:
            print(f"scan {n:6d}  supply {tags['supply_temp_c']:6.2f} C  "
                  f"valve cmd {tags['valve_cmd'] * 100:5.1f} %  "
                  f"pos {tags['valve_pos'] * 100:5.1f} %  tank {tags['tank_level'] * 100:5.1f} %  "
                  f"plant tick {tags['plant_tick']:5.0f}{'  TRIPPED' if tripped else ''}",
                  flush=True)

    try:
        io.connect()
        first = io.read_inputs()
        # Bumpless: the first command equals the valve position read back now.
        pid.reset(first["valve_pos"], first["supply_temp_c"] - SETPOINT_C)
        program = ProtectedCoolantControl(CoolantControl(SETPOINT_C, pid), LeakInterlock(), first["valve_pos"])
        cycle = ScanCycle(io, program, args.scan_ms / 1000)
        status_scans = max(1, round(5.0 / cycle.period_s))
        print(f"vPLC connected to {args.host}:{args.port}, scan {args.scan_ms:g} ms, "
              f"lambda {args.lambda_s:g} s (Ctrl+C to stop)", flush=True)
        scans = cycle.run(duration_s=args.duration, on_scan=on_scan, on_timing=recorder.add)
        print(f"vPLC finished after {scans} scans")
    except ConnectionError as exc:
        # A non-zero exit code tells a supervisor (systemd, Kubernetes) that the vPLC failed.
        print(f"vPLC stopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("vPLC stopped")
    finally:
        io.close()
        if recorder.timings:
            print(recorder.format_summary())
            if args.timing:
                recorder.write_csv(args.timing)
                print(f"per-scan timing written to {args.timing}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("vplc", help="Run the vPLC against a plant over Modbus TCP")
    parser.add_argument("--host", default="127.0.0.1", help="plant address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=mm.DEFAULT_PORT,
                        help=f"plant TCP port (default {mm.DEFAULT_PORT})")
    parser.add_argument("--lambda", dest="lambda_s", type=float, default=DEFAULT_LAMBDA_S,
                        help=f"PI tuning closed-loop time constant, seconds (default {DEFAULT_LAMBDA_S:g})")
    parser.add_argument("--scan-ms", type=float, default=100.0, help="scan period in ms (default 100)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--timing", metavar="FILE", help="write one CSV row of timing per scan to FILE")
    parser.set_defaults(func=cmd_vplc)
