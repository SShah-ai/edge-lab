"""Run plant, load profile and vPLC together, faster than real time.

`edgelab sim` steps simulated time scan by scan with no waiting, so the
34-minute default scenario finishes in about a second. It is for choosing the
controller tuning; real-time timing is measured separately.
"""

import argparse
import csv
import math
from dataclasses import dataclass

from edgelab.plant.coolant import CoolantLoop, CoolantLoopParams, operating_point
from edgelab.plant.load_profile import LoadProfile
from edgelab.vplc.pid import PID, lambda_tuning
from edgelab.vplc.scan import CoolantControl, LocalCoolantIO, ScanCycle

SETPOINT_C = 35.0
BAND_K = 0.5

# Default PI tuning, chosen from `edgelab sim` runs (see docs/tuning.md).
# Requirement: max |error| under 1 K with the least valve travel. The worst case
# is the idle-to-training load step, identical for every seed. 25 s keeps a
# margin below 1 K for sensor noise and delay that the model does not include yet.
DEFAULT_LAMBDA_S = 25

@dataclass(frozen=True)
class SimResult:
    kp: float
    ki: float
    max_abs_error_k: float
    rms_error_k: float
    outside_band_pct: float
    valve_travel: float
    saturated_pct: float
    rows: list[dict[str, float]]


def simulate(
    lambda_s: float = DEFAULT_LAMBDA_S,
    seed: int = 0,
    scan_period_s: float = 0.1,
    setpoint_c: float = SETPOINT_C,
) -> SimResult:
    params = CoolantLoopParams(initial_supply_c=setpoint_c)
    loop = CoolantLoop(params)
    profile = LoadProfile(params.design_load_w, seed=seed)

    # Tune at the design operating point.
    _, gain, tau = operating_point(params, setpoint_c, params.design_load_w)
    kp, ki = lambda_tuning(gain, tau, lambda_s)
    pid = PID(kp, ki)

    # Start in steady state for the first load, so the run begins calm.
    start_valve, _, _ = operating_point(params, setpoint_c, profile.load_w(0.0))
    loop.set_valve(start_valve)
    pid.reset(start_valve)

    cycle = ScanCycle(LocalCoolantIO(loop), CoolantControl(setpoint_c, pid), scan_period_s)

    rows = []
    for k in range(int(profile.duration_s / scan_period_s)):
        t = k * scan_period_s
        load = profile.load_w(t)
        loop.set_heat_load(load)
        tags = cycle.scan()
        rows.append({"t_s": t, "load_w": load, **tags})
        loop.step(scan_period_s)

    errors = [r["supply_temp_c"] - setpoint_c for r in rows]
    valves = [r["valve_cmd"] for r in rows]
    return SimResult(
        kp=kp,
        ki=ki,
        max_abs_error_k=max(abs(e) for e in errors),
        rms_error_k=math.sqrt(sum(e * e for e in errors) / len(errors)),
        outside_band_pct=100.0 * sum(abs(e) > BAND_K for e in errors) / len(errors),
        valve_travel=sum(abs(b - a) for a, b in zip(valves, valves[1:])),
        saturated_pct=100.0 * sum(v in (0.0, 1.0) for v in valves) / len(valves),
        rows=rows,
    )


def write_csv(rows: list[dict[str, float]], path: str) -> None:
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def cmd_sim(args: argparse.Namespace) -> int:
    result = simulate(lambda_s=args.lambda_s, seed=args.seed, scan_period_s=args.scan_ms / 1000)
    print(f"lambda {args.lambda_s:g} s  ->  kp {result.kp:.4f} per K, ki {result.ki:.6f} per K*s")
    print(f"  max |error|        {result.max_abs_error_k:.3f} K")
    print(f"  rms error          {result.rms_error_k:.3f} K")
    print(f"  outside +/-{BAND_K} K    {result.outside_band_pct:.1f} % of the time")
    print(f"  valve travel       {result.valve_travel:.2f} full strokes")
    print(f"  valve saturated    {result.saturated_pct:.1f} % of the time")
    if args.csv:
        write_csv(result.rows, args.csv)
        print(f"  wrote {len(result.rows)} rows to {args.csv}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "sim", help="Run plant and vPLC together, faster than real time"
    )
    parser.add_argument("--lambda", dest="lambda_s", type=float, default=DEFAULT_LAMBDA_S,
                        help=f"closed-loop time constant for PI tuning, seconds (default {DEFAULT_LAMBDA_S:g})")
    parser.add_argument("--seed", type=int, default=0, help="load profile seed (default 0)")
    parser.add_argument("--scan-ms", type=float, default=100.0,
                        help="vPLC scan period in milliseconds (default 100)")
    parser.add_argument("--csv", metavar="FILE", help="also write every scan to a CSV file")
    parser.set_defaults(func=cmd_sim)
