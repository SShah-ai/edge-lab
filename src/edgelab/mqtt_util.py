"""Small helpers around paho-mqtt 2, shared by the MQTT commands.

paho-mqtt 2 asks every client to name the callback signatures it uses;
VERSION2 is the current one (for example on_connect receives a reason code
and MQTT 5 properties). loop_start() runs the network traffic in a background
thread, so callbacks such as on_message run in that thread.
"""

from collections.abc import Callable


def connect(host: str, port: int, client_id: str, on_connect: Callable | None = None,
            on_message: Callable | None = None, clean_session: bool = True):
    """clean_session=False asks the broker to keep this client's subscriptions and
    queue its QoS 1 messages while it is disconnected (MQTT 3.1.1 persistent session)."""
    import paho.mqtt.client as mqtt

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id, clean_session=clean_session)
    if on_connect is not None:
        client.on_connect = on_connect
    if on_message is not None:
        client.on_message = on_message
    try:
        client.connect(host, port, keepalive=30)
    except OSError as exc:
        raise ConnectionError(f"cannot connect to MQTT broker at {host}:{port}: {exc}") from exc
    client.loop_start()
    return client


def close(client) -> None:
    client.loop_stop()
    client.disconnect()
