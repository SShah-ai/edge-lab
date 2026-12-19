"""`edgelab detector`: the thermal anomaly detector as its own program.

It polls the inlet grid over Modbus on a fixed grid (every 200 ms by default),
runs the detector once per new sample (the grid's sample counter tells), and
writes the alarm cell and a heartbeat back to the grid. Polling faster than
the 1 s sampling keeps the two from locking to a fixed phase: the wait for a
new sample to be seen is at most one poll period.
"""

import argparse
import sys
from collections.abc import Mapping

from edgelab import modbus_map as mm
from edgelab.detector.thermal import DetectorParams, ThermalDetector
from edgelab.plant.inlet_grid import InletGridParams
from edgelab.vplc.scan import Tags
from edgelab.vplc.supervise import run_supervised
from edgelab.vplc.timing import ScanTiming, TimingRecorder


class GridIO:
    """Read all cells and the sample counter in one request; write alarm and heartbeat in one."""

    def __init__(self, host: str, port: int = mm.GRID_DEFAULT_PORT, timeout_s: float = 0.5) -> None:
        from pymodbus.client import ModbusTcpClient

        self.client = ModbusTcpClient(host, port=port, timeout=timeout_s, retries=0)
        self.heartbeat = 0

    def connect(self) -> None:
        if not self.client.connect():
            params = self.client.comm_params
            raise ConnectionError(f"cannot connect to inlet grid at {params.host}:{params.port}")

    def close(self) -> None:
        self.client.close()

    def read_inputs(self) -> Tags:
        from pymodbus.exceptions import ModbusException

        try:
            reply = self.client.read_input_registers(0, count=mm.GRID_INPUT_COUNT, device_id=mm.UNIT_ID)
        except ModbusException as exc:
            raise ConnectionError(f"reading the grid failed: {exc}") from exc
        if reply.isError():
            raise ConnectionError(f"grid answered with an error: {reply}")
        r = reply.registers
        tags = {f"cell_{i + 1}": mm.decode(r[i], mm.TEMP_SCALE) for i in range(mm.GRID_CELLS)}
        tags["sample"] = float(r[mm.GIR_SAMPLE])
        return tags

    def write_outputs(self, outputs: Mapping[str, float]) -> None:
        from pymodbus.exceptions import ModbusException

        self.heartbeat = self.heartbeat % 0xFFFF + 1
        values = [int(outputs["alarm_cell"]), self.heartbeat]
        try:
            reply = self.client.write_registers(mm.GHR_ALARM_CELL, values, device_id=mm.UNIT_ID)
        except ModbusException as exc:
            raise ConnectionError(f"writing the alarm failed: {exc}") from exc
        if reply.isError():
            raise ConnectionError(f"grid answered with an error: {reply}")


class DetectorProgram:
    """Runs the detector once per new grid sample; between samples it repeats the last alarm."""

    def __init__(self, detector: ThermalDetector) -> None:
        self.detector = detector
        self._last_sample: float | None = None
        self._outputs: Tags = {"alarm_cell": 0.0, "new_sample": 0.0, "max_score": 0.0, "spread_k": 0.0,
                               "learning": 1.0, "backstop": 0.0}

    def run(self, inputs: Mapping[str, float], dt: float) -> Tags:
        if inputs["sample"] == self._last_sample:
            return {**self._outputs, "new_sample": 0.0}
        self._last_sample = inputs["sample"]
        readings = [inputs[f"cell_{i + 1}"] for i in range(self.detector.cells)]
        d = self.detector.update(readings)
        self._outputs = {
            "alarm_cell": 0.0 if d.cell is None else float(d.cell + 1),
            "new_sample": 1.0,
            "max_score": d.max_score,
            "spread_k": d.spread_k,
            "learning": 1.0 if d.reason == "learning" else 0.0,
            "backstop": 1.0 if d.reason == "backstop" else 0.0,
        }
        return self._outputs


def describe_cell(cell: int) -> str:
    rack, position = divmod(cell - 1, InletGridParams().positions)
    return f"cell {cell} (rack {rack + 1}, sensor {position + 1} from the top)"


def cmd_detector(args: argparse.Namespace) -> int:
    params = DetectorParams(warmup_samples=args.warmup, score_threshold=args.threshold,
                            confirm_samples=args.confirm)
    program = DetectorProgram(ThermalDetector(mm.GRID_CELLS, params))
    io = GridIO(args.host, args.port)
    recorder = TimingRecorder(args.poll_ms / 1000)
    metrics = None
    if args.metrics_port is not None:
        from edgelab.metrics import ScanMetrics

        metrics = ScanMetrics("detector", args.metrics_port)
        print(f"detector metrics on http://127.0.0.1:{metrics.port}/metrics", flush=True)
    last_alarm = 0
    samples = 0
    was_learning = True

    def on_scan(n: int, tags: dict[str, float]) -> None:
        nonlocal last_alarm, samples, was_learning
        if not tags["new_sample"]:
            return
        samples += 1
        if was_learning and not tags["learning"]:
            print(f"baseline learned from {params.warmup_samples} samples; detecting", flush=True)
        was_learning = bool(tags["learning"])
        alarm = int(tags["alarm_cell"])
        if alarm and alarm != last_alarm:
            rule = "above the backstop temperature" if tags["backstop"] else f"score {tags['max_score']:.1f}"
            print(f"ALARM sample {int(tags['sample'])}: hot spot at {describe_cell(alarm)}, {rule}", flush=True)
        elif last_alarm and not alarm:
            print(f"sample {int(tags['sample'])}: alarm cleared", flush=True)
        last_alarm = alarm
        if samples % 10 == 0:
            state = "learning" if tags["learning"] else f"max score {tags['max_score']:5.2f}"
            print(f"sample {int(tags['sample']):5d}  {state}  spread {tags['spread_k']:.3f} K  "
                  f"alarm {describe_cell(alarm) if alarm else 'none'}", flush=True)

    def prepare(first: Tags, resumed: bool) -> DetectorProgram:
        # The detector keeps its baseline and streaks across an outage.
        if not resumed and samples == 0:
            print(f"detector polling {args.host}:{args.port} every {args.poll_ms:g} ms; learning the baseline "
                  f"for {args.warmup} samples (Ctrl+C to stop)", flush=True)
        return program

    def on_event(text: str) -> None:
        print(f"detector: {text}", flush=True)

    def on_timing(timing: ScanTiming) -> None:
        recorder.add(timing)
        if metrics is not None:
            metrics.observe(timing)

    try:
        run = run_supervised(io, prepare, args.poll_ms / 1000, args.duration, args.reconnect, on_scan,
                             on_timing, on_event)
        print(f"detector finished after {samples} samples, {len(run.outages)} outages")
        for lost, back in run.outages:
            print(f"  connection lost at {lost:.1f} s, back at {back:.1f} s ({back - lost:.1f} s)")
    except ConnectionError as exc:
        print(f"detector stopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("detector stopped")
    finally:
        io.close()
        if metrics is not None:
            metrics.close()
        if recorder.timings:
            print(recorder.format_summary())
            if args.timing:
                recorder.write_csv(args.timing)
                print(f"per-poll timing written to {args.timing}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("detector", help="Run the thermal anomaly detector against the inlet grid")
    parser.add_argument("--host", default="127.0.0.1", help="inlet grid address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=mm.GRID_DEFAULT_PORT,
                        help=f"inlet grid TCP port (default {mm.GRID_DEFAULT_PORT})")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--poll-ms", type=float, default=200.0, help="poll period in ms (default 200)")
    parser.add_argument("--warmup", type=int, default=60, help="samples used to learn the baseline (default 60)")
    parser.add_argument("--threshold", type=float, default=4.0, help="alarm score threshold (default 4)")
    parser.add_argument("--confirm", type=int, default=3,
                        help="consecutive samples above the threshold before an alarm (default 3)")
    parser.add_argument("--reconnect", type=float, metavar="S",
                        help="after a lost connection, retry every S seconds instead of exiting")
    parser.add_argument("--timing", metavar="FILE", help="write one CSV row of timing per poll to FILE")
    parser.add_argument("--metrics-port", type=int, metavar="PORT",
                        help="serve poll timing for Prometheus on http://127.0.0.1:PORT/metrics")
    parser.set_defaults(func=cmd_detector)
