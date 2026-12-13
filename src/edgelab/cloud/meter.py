"""`edgelab mqttmeter`: measure the traffic that reaches the cloud broker.

Two measurements per reporting window:

1. Broker bytes received, from the broker's own counter
   $SYS/broker/bytes/received (cumulative since the broker started, published
   every sys_interval seconds). It counts every MQTT packet the broker reads,
   headers and topics included. The bridge's publishes are by far the largest
   part; the historian's acknowledgements (4 bytes per QoS 1 message) and the
   clients' keepalives are also in it.
2. Payload bytes and message counts per kind (raw, features), by subscribing to
   every data topic and adding up payload sizes.

A window always starts and ends at a counter message. Payloads are collected
in a pending bucket and moved into the window when the next counter message
arrives, so bytes and payloads cover the same counter intervals. The rate is
the counter's increase divided by the time between the two counter messages
that bound the window, on this program's clock. The counter is read when the
broker publishes it, so a message that crosses at that moment can fall into
the neighbouring interval.
"""

import argparse
import csv
import sys
import time
from dataclasses import dataclass, field

from edgelab import mqtt_util

SYS_BYTES = "$SYS/broker/bytes/received"
DATA_PATTERN = "edgelab/#"
CLOUD_PORT = 1884
KINDS = ("raw", "features")


@dataclass
class Window:
    start_s: float  # time of the counter sample that opens the window
    start_bytes: int
    end_s: float | None = None
    end_bytes: int | None = None
    payload: dict = field(default_factory=lambda: {k: 0 for k in KINDS})
    messages: dict = field(default_factory=lambda: {k: 0 for k in KINDS})

    @property
    def span_s(self) -> float:
        return 0.0 if self.end_s is None else self.end_s - self.start_s

    @property
    def broker_bytes(self) -> int:
        return 0 if self.end_bytes is None else self.end_bytes - self.start_bytes


class Meter:
    """Accounting only; time and messages are passed in, so it is tested without a broker."""

    def __init__(self) -> None:
        self.current: Window | None = None
        self.windows: list[Window] = []
        self._pending_payload = {k: 0 for k in KINDS}  # since the last counter message
        self._pending_messages = {k: 0 for k in KINDS}

    def on_counter(self, now_s: float, total_bytes: int) -> None:
        if self.current is None:
            self.current = Window(now_s, total_bytes)  # payloads before the first counter are not measured
        else:
            self.current.end_s, self.current.end_bytes = now_s, total_bytes
            for k in KINDS:
                self.current.payload[k] += self._pending_payload[k]
                self.current.messages[k] += self._pending_messages[k]
        self._pending_payload = {k: 0 for k in KINDS}
        self._pending_messages = {k: 0 for k in KINDS}

    def on_data(self, topic: str, size: int) -> None:
        kind = topic.rsplit("/", 1)[-1]
        if self.current is not None and kind in KINDS:
            self._pending_payload[kind] += size
            self._pending_messages[kind] += 1

    def close_window(self) -> Window | None:
        """End the current window at its last counter sample and open the next one there."""
        w = self.current
        if w is None or w.end_s is None:
            return None
        self.windows.append(w)
        self.current = Window(w.end_s, w.end_bytes)
        return w

    def total(self) -> Window | None:
        if not self.windows:
            return None
        first, last = self.windows[0], self.windows[-1]
        t = Window(first.start_s, first.start_bytes, last.end_s, last.end_bytes)
        for w in self.windows:
            for k in KINDS:
                t.payload[k] += w.payload[k]
                t.messages[k] += w.messages[k]
        return t


def describe(w: Window) -> str:
    rate = w.broker_bytes / w.span_s if w.span_s else 0.0
    return (f"{w.span_s:6.1f} s  broker received {w.broker_bytes:10d} B ({rate:9.1f} B/s)  "
            f"raw {w.payload['raw']:10d} B in {w.messages['raw']:5d} msgs  "
            f"features {w.payload['features']:8d} B in {w.messages['features']:5d} msgs")


CSV_FIELDS = ["start_s", "span_s", "broker_bytes", "broker_bytes_per_s", "raw_payload_bytes", "raw_messages",
              "features_payload_bytes", "features_messages"]


def csv_row(w: Window, t0: float) -> list:
    rate = w.broker_bytes / w.span_s if w.span_s else 0.0
    return [f"{w.start_s - t0:.3f}", f"{w.span_s:.3f}", w.broker_bytes, f"{rate:.1f}", w.payload["raw"],
            w.messages["raw"], w.payload["features"], w.messages["features"]]


def cmd_mqttmeter(args: argparse.Namespace) -> int:
    meter = Meter()

    def on_connect(client, userdata, flags, reason_code, properties):
        client.subscribe([(SYS_BYTES, 0), (DATA_PATTERN, 0)])

    def on_message(client, userdata, msg):
        now = time.monotonic()
        if msg.topic == SYS_BYTES:
            meter.on_counter(now, int(msg.payload))
        else:
            meter.on_data(msg.topic, len(msg.payload))

    try:
        client = mqtt_util.connect(args.host, args.port, "edgelab-mqttmeter", on_connect, on_message)
    except ConnectionError as exc:
        print(f"mqttmeter stopped: {exc}", file=sys.stderr)
        return 1
    print(f"mqttmeter on {args.host}:{args.port}: reporting every {args.interval:g} s (Ctrl+C to stop)", flush=True)
    t0 = time.monotonic()
    end = None if args.duration is None else t0 + args.duration
    next_report = t0 + args.interval
    try:
        while end is None or time.monotonic() < end:
            time.sleep(0.5)
            if time.monotonic() >= next_report:
                next_report += args.interval
                w = meter.close_window()
                if w is not None:
                    print(describe(w), flush=True)
    except KeyboardInterrupt:
        print("mqttmeter stopped")
    finally:
        mqtt_util.close(client)
    total = meter.total()
    if total is None:
        print("no complete window: wait at least two counter updates (sys_interval) before stopping")
        return 0
    print("total  " + describe(total))
    if args.csv:
        with open(args.csv, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(CSV_FIELDS)
            for w in meter.windows:
                writer.writerow(csv_row(w, t0))
        print(f"{len(meter.windows)} windows written to {args.csv}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("mqttmeter", help="Measure the bytes that reach the cloud broker")
    parser.add_argument("--host", default="127.0.0.1", help="MQTT broker address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=CLOUD_PORT, help=f"MQTT broker port (default {CLOUD_PORT})")
    parser.add_argument("--interval", type=float, default=60.0, help="seconds per report (default 60)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.add_argument("--csv", metavar="FILE", help="write one CSV row per window to FILE")
    parser.set_defaults(func=cmd_mqttmeter)
