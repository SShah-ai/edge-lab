"""`edgelab vibration`: the three vibration sensors as one device publishing over MQTT.

Every second each sensor publishes the block of samples it has just finished,
covering [k, k+1) seconds on the device's own clock, as one raw message at
QoS 0 (see edgelab.vibration_format). Faults are chosen at start with
--fault SENSOR:FAULT.
"""

import argparse
import sys
import time

from edgelab import mqtt_util

BLOCK_S = 1.0
DEFAULT_PORT = 1883  # the edge broker
# numpy is imported only by the functions below, not when the CLI starts.
FAULT_HELP = "imbalance, misalignment, bearing"


def parse_faults(specs: list[str]) -> dict[str, str]:
    from edgelab.plant.vibration import FAULTS, MACHINES

    faults = {}
    for spec in specs:
        sensor, _, fault = spec.partition(":")
        if sensor not in MACHINES or fault not in FAULTS:
            raise ValueError(f"bad fault {spec!r}: use SENSOR:FAULT with SENSOR in {', '.join(MACHINES)} "
                             f"and FAULT in {', '.join(FAULTS)}")
        faults[sensor] = fault
    return faults


def make_sensors(faults: dict[str, str], seed: int = 0) -> dict:
    from edgelab.plant.vibration import MACHINES, VibrationSensor

    return {name: VibrationSensor(machine, faults.get(name), seed=seed * 100 + i)
            for i, (name, machine) in enumerate(MACHINES.items())}


def block_messages(sensors: dict, k: int) -> list[tuple[str, bytes]]:
    """The raw messages for block k of every sensor."""
    from edgelab.vibration_format import encode_block, raw_topic

    t0 = k * BLOCK_S
    return [(raw_topic(name), encode_block(k, t0, s.sample_rate, s.block(t0))) for name, s in sensors.items()]


def cmd_vibration(args: argparse.Namespace) -> int:
    try:
        faults = parse_faults(args.fault)
    except ValueError as exc:
        print(f"edgelab vibration: {exc}", file=sys.stderr)
        return 2
    sensors = make_sensors(faults, args.seed)
    try:
        client = mqtt_util.connect(args.host, args.port, "edgelab-vibration")
    except ConnectionError as exc:
        print(f"vibration stopped: {exc}", file=sys.stderr)
        return 1
    described = ", ".join(f"{name} ({faults.get(name, 'healthy')})" for name in sensors)
    print(f"vibration publishing to {args.host}:{args.port}: {described} (Ctrl+C to stop)", flush=True)
    start = time.monotonic()
    k = 0
    sent_bytes = 0
    try:
        while args.duration is None or (k + 1) * BLOCK_S <= args.duration:
            # Block k covers [k, k+1) s; it is complete, and published, at k+1.
            time.sleep(max(0.0, start + (k + 1) * BLOCK_S - time.monotonic()))
            for topic, payload in block_messages(sensors, k):
                client.publish(topic, payload, qos=0)
                sent_bytes += len(payload)
            k += 1
            if k % 10 == 0:
                print(f"block {k:6d}  raw payload sent {sent_bytes / 1e6:8.2f} MB", flush=True)
    except KeyboardInterrupt:
        print("vibration stopped")
    finally:
        mqtt_util.close(client)
    print(f"published {k} blocks per sensor, {sent_bytes} bytes of raw payload")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("vibration", help="Run the vibration sensors, publishing raw blocks over MQTT")
    parser.add_argument("--host", default="127.0.0.1", help="MQTT broker address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"MQTT broker port (default {DEFAULT_PORT})")
    parser.add_argument("--seed", type=int, default=0, help="seed for the sensor signals (default 0)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--fault", action="append", default=[], metavar="SENSOR:FAULT",
                        help=f"inject a fault, for example pump1:imbalance; faults: {FAULT_HELP}; repeatable")
    parser.set_defaults(func=cmd_vibration)
