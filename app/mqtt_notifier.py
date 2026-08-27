from __future__ import annotations

import json
import logging
import signal
import sys
import threading
from typing import Any

import paho.mqtt.client as mqtt

from .config import Settings
from .ha_mqtt import MqttSettings, discovery_messages
from .store import OrderStore, TelemetryEvent


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("polarcat-hands-mqtt")

def publish_discovery(
    client: mqtt.Client,
    application: Settings,
    broker: MqttSettings,
) -> None:
    for topic, payload in discovery_messages(application, broker):
        info = client.publish(
            topic,
            json.dumps(payload, separators=(",", ":")),
            qos=1,
            retain=True,
        )
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(f"MQTT discovery publish failed with rc={info.rc}")


def publish_event(
    client: mqtt.Client,
    broker: MqttSettings,
    event: TelemetryEvent,
) -> None:
    payload = event.payload()
    info = client.publish(
        broker.event_topic,
        json.dumps(payload, separators=(",", ":")),
        qos=1,
        retain=False,
    )
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError(f"MQTT event publish failed with rc={info.rc}")
    info.wait_for_publish(timeout=10)
    if not info.is_published():
        raise TimeoutError("MQTT event was not acknowledged within 10 seconds")


def publish_state(
    client: mqtt.Client,
    broker: MqttSettings,
    state: dict[str, Any],
) -> None:
    info = client.publish(
        broker.state_topic,
        json.dumps(state, separators=(",", ":")),
        qos=1,
        retain=True,
    )
    if info.rc != mqtt.MQTT_ERR_SUCCESS:
        raise RuntimeError(f"MQTT state publish failed with rc={info.rc}")


def run() -> int:
    application = Settings.from_env()
    broker = MqttSettings.from_env()
    store = OrderStore(application.db_path, application.evidence_dir)
    store.initialize()

    connected = threading.Event()
    stopping = threading.Event()
    client = mqtt.Client(
        callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
        client_id="polarcat-hands-mqtt",
        clean_session=True,
        protocol=mqtt.MQTTv311,
    )
    client.username_pw_set(broker.username, broker.password)
    if broker.use_tls:
        client.tls_set()
    client.will_set(broker.availability_topic, "offline", qos=1, retain=True)

    def on_connect(
        active_client: mqtt.Client,
        userdata: Any,
        flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        if reason_code != 0:
            log.error("MQTT connection rejected: %s", reason_code)
            return
        active_client.publish(
            broker.availability_topic, "online", qos=1, retain=True
        )
        try:
            publish_discovery(active_client, application, broker)
        except Exception:
            log.exception("failed to publish Home Assistant discovery")
            return
        connected.set()
        log.info("Connected to MQTT and published Home Assistant discovery")

    def on_disconnect(
        active_client: mqtt.Client,
        userdata: Any,
        disconnect_flags: Any,
        reason_code: Any,
        properties: Any,
    ) -> None:
        connected.clear()
        if not stopping.is_set():
            log.warning("MQTT disconnected: %s", reason_code)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect

    def shutdown(signum: int, frame: Any) -> None:
        stopping.set()

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    client.connect(broker.host, broker.port, keepalive=60)
    client.loop_start()
    try:
        if not connected.wait(timeout=20):
            raise TimeoutError("MQTT did not connect within 20 seconds")

        while not stopping.is_set():
            if connected.is_set():
                for event in store.pending_telemetry_events(limit=100):
                    try:
                        publish_event(client, broker, event)
                    except Exception as error:
                        store.mark_telemetry_failed(event.event_id, str(error))
                        log.warning("Event %s publish failed: %s", event.event_id, error)
                        break
                    else:
                        store.mark_telemetry_published(event.event_id)
                        log.info("Published %s (%s)", event.event_type, event.event_id)

                state = store.telemetry_summary(
                    accepting_orders=application.ordering_enabled,
                    payment_mode=application.payment_mode,
                )
                publish_state(client, broker, state)
            stopping.wait(broker.poll_interval)
    finally:
        if connected.is_set():
            client.publish(
                broker.availability_topic, "offline", qos=1, retain=True
            ).wait_for_publish(timeout=3)
        client.disconnect()
        client.loop_stop()
    return 0


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    main()
