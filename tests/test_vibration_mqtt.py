import json
import shutil
import socket
import subprocess
import sys
import threading
import time

import pytest

from edgelab.cli import main
from edgelab.detector.vibration_runner import RAW_PATTERN, analyse, sensor_from_topic
from edgelab.plant.vibration import FAULTS
from edgelab.plant.vibration_device import FAULT_HELP, block_messages, make_sensors, parse_faults
from edgelab.vibration_format import TOPIC_ROOT, raw_topic


def test_cli_starts_without_numpy_or_paho():
    """Heavy libraries load inside the handlers, so `edgelab --help` stays fast."""
    code = "import sys, edgelab.cli; print('numpy' in sys.modules, 'paho' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.split() == ["False", "False"]


def test_fault_help_lists_every_fault():
    assert FAULT_HELP == ", ".join(FAULTS)


def test_raw_pattern_matches_the_topic_root():
    assert RAW_PATTERN == f"{TOPIC_ROOT}/+/raw"


def test_parse_faults():
    assert parse_faults(["pump1:imbalance", "fan2:bearing"]) == {"pump1": "imbalance", "fan2": "bearing"}
    with pytest.raises(ValueError):
        parse_faults(["pump9:imbalance"])
    with pytest.raises(ValueError):
        parse_faults(["pump1:wobble"])


def test_block_messages_one_per_sensor():
    messages = block_messages(make_sensors({}), k=4)
    assert [topic for topic, _ in messages] == [raw_topic(s) for s in ("pump1", "fan1", "fan2")]
    assert all(len(payload) == 20018 for _, payload in messages)


def test_analyse_turns_a_raw_block_into_compact_features():
    topic, payload = block_messages(make_sensors({"pump1": "imbalance"}), k=2)[0]
    out_topic, out = analyse(topic, payload)
    message = json.loads(out)
    assert out_topic == f"{TOPIC_ROOT}/pump1/features"
    assert (message["sensor"], message["seq"], message["t"]) == ("pump1", 2, 2.0)
    assert message["x1"] > 1.5  # imbalance: 1x at about 2 m/s^2
    assert len(out) < 400
    assert sensor_from_topic(topic) == "pump1"


@pytest.fixture
def broker():
    """A throw-away Mosquitto on a free port, without a config file (local-only mode)."""
    if shutil.which("mosquitto") is None:
        pytest.skip("mosquitto is not installed")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["mosquitto", "-p", str(port)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.1).close()
            break
        except OSError:
            time.sleep(0.05)
    yield port
    proc.terminate()
    proc.wait(timeout=5)


def test_device_and_analytics_over_mqtt(broker):
    import paho.mqtt.client as mqtt

    received = []
    listener = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="test-listener")
    listener.on_message = lambda client, userdata, msg: received.append(json.loads(msg.payload))
    listener.connect("127.0.0.1", broker)
    listener.subscribe(f"{TOPIC_ROOT}/+/features", qos=1)
    listener.loop_start()

    analytics = threading.Thread(target=main, args=(["vibanalytics", "--port", str(broker), "--duration", "5"],))
    analytics.start()
    time.sleep(0.5)
    assert main(["vibration", "--port", str(broker), "--duration", "3"]) == 0
    analytics.join(timeout=10)
    listener.loop_stop()
    listener.disconnect()

    sensors = {m["sensor"] for m in received}
    assert sensors == {"pump1", "fan1", "fan2"}
    pump = [m["seq"] for m in received if m["sensor"] == "pump1"]
    assert pump == [0, 1, 2]


def test_bad_fault_option_exits_with_usage_error(capsys):
    assert main(["vibration", "--fault", "pump1:wobble", "--duration", "1"]) == 2
    assert "bad fault" in capsys.readouterr().err
