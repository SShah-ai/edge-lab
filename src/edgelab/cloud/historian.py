"""`edgelab historian`: store the vibration features that reach the cloud broker.

Subscribes to every sensor's features topic at QoS 1 with a persistent session
(the broker queues messages while the historian is away) and writes one row
per message into an SQLite file. SQLite is part of Python, keeps everything in
one file and needs no server.

The MQTT callbacks run in paho's network thread; an sqlite3 connection belongs
to the thread that opened it. So the callback only puts messages on a queue,
and the main thread writes them to the database once per second, in one
transaction.

QoS 1 means "at least once": after a reconnect a message can arrive twice. The
historian stores every delivery; duplicates share sensor, seq and t.
"""

import argparse
import json
import queue
import sqlite3
import sys
import time
from pathlib import Path

from edgelab import mqtt_util

FEATURES_PATTERN = "edgelab/site1/vib/+/features"
CLOUD_PORT = 1884

SCHEMA = """
CREATE TABLE IF NOT EXISTS vib_features (
    sensor   TEXT    NOT NULL,
    seq      INTEGER NOT NULL,
    t        REAL    NOT NULL,  -- block start, seconds on the sensor device's clock
    received REAL    NOT NULL,  -- Unix time when the historian received the message
    rms REAL, x1 REAL, x2 REAL,
    band0 REAL, band1 REAL, band2 REAL, band3 REAL,
    peaks    TEXT               -- JSON list of [frequency Hz, amplitude m/s^2]
);
CREATE INDEX IF NOT EXISTS vib_features_by_time ON vib_features (sensor, received);
"""

INSERT = "INSERT INTO vib_features VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"


def open_db(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    # Write-ahead logging: readers (for example the sqlite3 shell) do not block the writer.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def row_from_message(payload: bytes, received: float) -> tuple:
    m = json.loads(payload)
    b = m["band_rms"]
    return (m["sensor"], m["seq"], m["t"], received, m["rms"], m["x1"], m["x2"],
            b[0], b[1], b[2], b[3], json.dumps(m["peaks"]))


def store(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    with conn:  # one transaction: committed on success, rolled back on error
        conn.executemany(INSERT, rows)


def cmd_historian(args: argparse.Namespace) -> int:
    inbox: queue.Queue = queue.Queue()

    def on_connect(client, userdata, flags, reason_code, properties):
        client.subscribe(FEATURES_PATTERN, qos=1)

    def on_message(client, userdata, msg):
        inbox.put((msg.payload, time.time()))

    conn = open_db(args.db)
    try:
        client = mqtt_util.connect(args.host, args.port, "edgelab-historian", on_connect, on_message,
                                   clean_session=False)
    except ConnectionError as exc:
        print(f"historian stopped: {exc}", file=sys.stderr)
        return 1
    print(f"historian on {args.host}:{args.port}: {FEATURES_PATTERN} -> {args.db} (Ctrl+C to stop)", flush=True)
    stored = rejected = 0
    end = None if args.duration is None else time.monotonic() + args.duration
    next_status = time.monotonic() + 30.0

    def flush() -> None:
        nonlocal stored, rejected
        rows = []
        while True:
            try:
                payload, received = inbox.get_nowait()
            except queue.Empty:
                break
            try:
                rows.append(row_from_message(payload, received))
            except (ValueError, KeyError, IndexError, TypeError):
                rejected += 1
        if rows:
            store(conn, rows)
            stored += len(rows)

    try:
        while end is None or time.monotonic() < end:
            time.sleep(1.0)
            flush()
            if time.monotonic() >= next_status:
                next_status += 30.0
                print(f"stored {stored} rows, rejected {rejected}", flush=True)
    except KeyboardInterrupt:
        print("historian stopped")
    finally:
        mqtt_util.close(client)
        flush()
        conn.close()
    print(f"historian stored {stored} rows in {args.db}, rejected {rejected}")
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("historian", help="Store vibration features from the cloud broker in SQLite")
    parser.add_argument("--host", default="127.0.0.1", help="MQTT broker address (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=CLOUD_PORT, help=f"MQTT broker port (default {CLOUD_PORT})")
    parser.add_argument("--db", default="historian.db", help="SQLite database file (default historian.db)")
    parser.add_argument("--duration", type=float, help="stop after this many seconds (default: run until Ctrl+C)")
    parser.set_defaults(func=cmd_historian)
