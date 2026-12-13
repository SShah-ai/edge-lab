import json
import sqlite3
import threading
import time

import pytest

from edgelab.cli import main
from edgelab.cloud.historian import open_db, row_from_message, store
from edgelab.cloud.meter import Meter

FEATURES = {"sensor": "pump1", "seq": 3, "t": 3.0, "rms": 0.75, "x1": 0.42, "x2": 0.2,
            "band_rms": [0.39, 0.57, 0.09, 0.27], "peaks": [[206.0, 0.68], [30.0, 0.42], [59.0, 0.2]]}


def test_row_from_message():
    row = row_from_message(json.dumps(FEATURES).encode(), received=1000.5)
    assert row[:4] == ("pump1", 3, 3.0, 1000.5)
    assert row[7:11] == (0.39, 0.57, 0.09, 0.27)
    assert json.loads(row[11]) == FEATURES["peaks"]


def test_store_and_read_back(tmp_path):
    conn = open_db(tmp_path / "h.db")
    store(conn, [row_from_message(json.dumps({**FEATURES, "seq": n}).encode(), 1000.0 + n) for n in range(5)])
    assert conn.execute("SELECT COUNT(*), MAX(seq) FROM vib_features").fetchone() == (5, 4)
    assert conn.execute("PRAGMA journal_mode").fetchone() == ("wal",)


def test_bad_message_raises():
    with pytest.raises(KeyError):
        row_from_message(b'{"sensor": "pump1"}', 0.0)


def test_meter_window_rates_and_payloads():
    m = Meter()
    m.on_data("edgelab/site1/vib/pump1/raw", 100)  # before the first counter sample: not counted
    m.on_counter(10.0, 5000)
    m.on_data("edgelab/site1/vib/pump1/raw", 20018)
    m.on_data("edgelab/site1/vib/pump1/features", 165)
    m.on_data("edgelab/site1/other", 7)  # not a known kind
    m.on_counter(15.0, 25300)
    w = m.close_window()
    assert (w.span_s, w.broker_bytes) == (5.0, 20300)
    assert w.payload == {"raw": 20018, "features": 165}
    assert w.messages == {"raw": 1, "features": 1}


def test_meter_counts_payloads_in_the_counter_interval_they_arrived_in():
    m = Meter()
    m.on_counter(0.0, 0)
    m.on_data("edgelab/site1/vib/fan1/raw", 20018)
    m.on_counter(5.0, 20051)
    m.on_data("edgelab/site1/vib/fan1/raw", 20018)  # after the last counter: belongs to the next window
    w = m.close_window()
    assert w.payload["raw"] == 20018
    m.on_counter(10.0, 40102)
    assert m.close_window().payload["raw"] == 20018


def test_meter_windows_join_at_counter_samples():
    m = Meter()
    m.on_counter(0.0, 0)
    m.on_counter(5.0, 1000)
    first = m.close_window()
    m.on_counter(10.0, 3000)
    second = m.close_window()
    assert (first.start_s, first.end_s) == (0.0, 5.0)
    assert (second.start_s, second.end_s, second.broker_bytes) == (5.0, 10.0, 2000)
    total = m.total()
    assert (total.span_s, total.broker_bytes) == (10.0, 3000)


def test_meter_window_needs_two_counter_samples():
    m = Meter()
    assert m.close_window() is None
    m.on_counter(0.0, 0)
    assert m.close_window() is None


def test_historian_stores_messages_from_the_broker(broker, tmp_path):
    import paho.mqtt.client as mqtt

    db = tmp_path / "h.db"
    historian = threading.Thread(target=main,
                                 args=(["historian", "--port", str(broker), "--db", str(db), "--duration", "3"],))
    historian.start()
    time.sleep(0.5)
    publisher = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-publisher")
    publisher.connect("127.0.0.1", broker)
    publisher.loop_start()
    for n in range(4):
        publisher.publish("edgelab/site1/vib/fan1/features", json.dumps({**FEATURES, "sensor": "fan1", "seq": n}),
                          qos=1).wait_for_publish(2)
    publisher.publish("edgelab/site1/vib/fan1/features", b"not json", qos=1).wait_for_publish(2)
    publisher.loop_stop()
    publisher.disconnect()
    historian.join(timeout=10)
    rows = sqlite3.connect(db).execute("SELECT sensor, seq FROM vib_features ORDER BY seq").fetchall()
    assert rows == [("fan1", 0), ("fan1", 1), ("fan1", 2), ("fan1", 3)]
