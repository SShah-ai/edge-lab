"""`edgelab vibanalytics`: edge vibration analytics over MQTT.

Subscribes to the raw blocks of every sensor on the edge broker, computes the
FFT features of each block (edgelab.detector.vibration), and publishes them as
compact JSON at QoS 1 on the sensor's features topic. The bridge forwards only
the features to the cloud. The running speed of each machine comes from its
configuration; a real installation would measure it.
"""

import argparse
import json
import sys
import time

from edgelab import mqtt_util

RAW_PATTERN = "edgelab/site1/vib/+/raw"  # + matches any one sensor name
DEFAULT_PORT = 1883  # the edge broker


def sensor_from_topic(topic: str) -> str:
    return topic.split("/")[-2]


def analyse(topic: str, payload: bytes) -> tuple[str, bytes]:
    """Turn one raw message into (features topic, features JSON)."""
    # numpy is imported here, not when the CLI starts.
    from edgelab.detector.vibration import features
    from edgelab.plant.vibration import MACHINES
    from edgelab.vibration_format import decode_block, features_topic

    sensor = sensor_from_topic(topic)
    machine = MACHINES[sensor]
    seq, t0, sample_rate, samples = decode_block(payload)
    f = features(samples, sample_rate, machine.speed_hz)
    message = {
        "sensor": sensor,
        "seq": seq,
        "t": t0,
        "rms": round(f["rms"], 4),
        "x1": round(f["x1"], 4),
        "x2": round(f["x2"], 4),
        "band_rms": [round(b, 4) for b in f["band_rms"]],
        "peaks": [[round(freq, 1), round(amp, 4)] for freq, amp in f["peaks"]],
    }
    return features_topic(sensor), json.dumps(message, separators=(",", ":")).encode()


def cmd_vibanalytics(args: argparse.Namespace) -> int:
    stats = {"blocks": 0, "bytes_in": 0, "bytes_out": 0, "busy_s": 0.0}

    def on_connect(client, userdata, flags, reason_code, properties):
        # Subscribing here means a reconnect subscribes again.
        client.subscribe(RAW_PATTERN, qos=0)

    def on_message(client, userdata, msg):
        started = time.perf_counter()
        try:
            topic, payload = analyse(msg.topic, msg.payload)
        except KeyError:
            print(f"ignoring unknown sensor on {msg.topic}", file=sys.stderr, flush=True)
            return
        client.publish(topic, payload, qos=1)
        stats["busy_s"] += time.perf_counter() - started
        stats["blocks"] += 1
        stats["bytes_in"] += len(msg.payload)
        stats["bytes_out"] += len(payload)
        if stats["blocks"] % 30 == 0:
            print(f"blocks {stats['blocks']:6d}  in {stats['bytes_in'] / 1e6:8.2f} MB  "
                  f"out {stats['bytes_out'] / 1e3:8.1f} kB  "
                  f"mean analysis {stats['busy_s'] / stats['blocks'] * 1000:6.2f} ms", flush=True)

    try:
        client = mqtt_util.connect(args.host, args.port, "edgelab-vibanalytics", on_connect, on_message)
    except ConnectionError as exc:
        print(f"vibanalytics stopped: {exc}", file=sys.stderr)
        return 1
    print(f"vibanalytics on {args.host}:{args.port}: {RAW_PATTERN} -> features (Ctrl+C to stop)", flush=True)
    end = None if args.duration is None else time.monotonic() + args.duration
    try:
        while end is None or time.monotonic() < end:
            time.sleep(0.2)
    except KeyboardInterrupt:
        print("vibanalytics stopped")
    finally:
        mqtt_util.close(client)
    if stats["blocks"]:
        print(f"analysed {stats['blocks']} blocks: {stats['bytes_in']} bytes in, {stats['bytes_out']} bytes out "
              f"({stats['bytes_in'] / stats['bytes_out']:.0f} : 1)")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("vibanalytics", help="Compute vibration features at the edge, over MQTT")
    parser.add_argument("--host", default="127.0.0.1", help="MQTT broker address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"MQTT broker port (default {DEFAULT_PORT})")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.set_defaults(func=cmd_vibanalytics)
