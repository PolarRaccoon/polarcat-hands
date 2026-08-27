from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from .config import SERVICE_VERSION, Settings


EVENT_TYPES = [
    "discovery_hit",
    "payment_challenge",
    "payment_failed",
    "order_queued",
    "order_started",
    "order_completed",
    "proof_published",
    "proof_withdrawn",
]


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


@dataclass(frozen=True, slots=True)
class MqttSettings:
    host: str
    port: int
    username: str
    password: str
    ha_prefix: str
    topic_prefix: str
    poll_interval: int
    use_tls: bool

    @classmethod
    def from_env(cls) -> "MqttSettings":
        host = os.environ["MQTT_HOST"].strip()
        username = os.environ["MQTT_USERNAME"].strip()
        password = os.environ["MQTT_PASSWORD"]
        if not host or not username or not password:
            raise ValueError("MQTT_HOST, MQTT_USERNAME, and MQTT_PASSWORD are required")
        port = int(os.getenv("MQTT_PORT", "1883"))
        if not 1 <= port <= 65535:
            raise ValueError("MQTT_PORT must be between 1 and 65535")
        poll_interval = int(os.getenv("POLARCAT_MQTT_POLL_INTERVAL", "10"))
        if not 2 <= poll_interval <= 300:
            raise ValueError("POLARCAT_MQTT_POLL_INTERVAL must be between 2 and 300")
        ha_prefix = os.getenv("HA_PREFIX", "homeassistant").strip().strip("/")
        topic_prefix = (
            os.getenv("POLARCAT_MQTT_TOPIC_PREFIX", "polarcat/hands")
            .strip()
            .strip("/")
        )
        if not ha_prefix or not topic_prefix:
            raise ValueError("MQTT topic prefixes cannot be empty")
        return cls(
            host=host,
            port=port,
            username=username,
            password=password,
            ha_prefix=ha_prefix,
            topic_prefix=topic_prefix,
            poll_interval=poll_interval,
            use_tls=_env_bool("MQTT_TLS", default=False),
        )

    @property
    def availability_topic(self) -> str:
        return f"{self.topic_prefix}/availability"

    @property
    def state_topic(self) -> str:
        return f"{self.topic_prefix}/state"

    @property
    def event_topic(self) -> str:
        return f"{self.topic_prefix}/events"


def _device(settings: Settings) -> dict[str, Any]:
    return {
        "identifiers": ["polarcat_hands"],
        "name": "PolarCat Hands",
        "manufacturer": "polarcat.org",
        "model": "x402 human task endpoint",
        "sw_version": SERVICE_VERSION,
        "configuration_url": settings.public_base_url,
    }


def discovery_messages(
    application: Settings,
    broker: MqttSettings,
) -> list[tuple[str, dict[str, Any]]]:
    device = _device(application)
    common = {
        "device": device,
        "availability_topic": broker.availability_topic,
        "payload_available": "online",
        "payload_not_available": "offline",
        "qos": 1,
    }
    messages: list[tuple[str, dict[str, Any]]] = []

    def add(component: str, object_id: str, config: dict[str, Any]) -> None:
        messages.append(
            (
                f"{broker.ha_prefix}/{component}/polarcat_hands_{object_id}/config",
                {**common, **config},
            )
        )

    add(
        "binary_sensor",
        "accepting_orders",
        {
            "name": "Accepting orders",
            "unique_id": "polarcat_hands_accepting_orders",
            "state_topic": broker.state_topic,
            "value_template": "{{ 'ON' if value_json.accepting_orders else 'OFF' }}",
            "payload_on": "ON",
            "payload_off": "OFF",
            "icon": "mdi:hand-coin",
        },
    )

    sensor_definitions = [
        ("active_orders", "Active orders", "mdi:clipboard-list", None),
        ("queued_orders", "Queued orders", "mdi:tray-full", None),
        ("in_progress_orders", "In-progress orders", "mdi:progress-wrench", None),
        ("completed_orders", "Completed orders", "mdi:check-decagram", None),
        ("published_proofs", "Published proofs", "mdi:certificate-outline", None),
        ("discovery_hits_today", "Discovery hits today", "mdi:radar", None),
        ("unique_agents_today", "Unique probable agents today", "mdi:robot", None),
        ("last_agent_activity", "Last agent activity", "mdi:clock-outline", "timestamp"),
        ("last_event_type", "Last event", "mdi:message-badge-outline", None),
        ("last_order_id", "Last order ID", "mdi:identifier", None),
        ("last_order_status", "Last order status", "mdi:list-status", None),
        ("last_order_update", "Last order update", "mdi:clock-check-outline", "timestamp"),
        ("payment_mode", "Payment mode", "mdi:currency-usd", None),
    ]
    for key, name, icon, device_class in sensor_definitions:
        config: dict[str, Any] = {
            "name": name,
            "unique_id": f"polarcat_hands_{key}",
            "state_topic": broker.state_topic,
            "value_template": (
                f"{{{{ value_json.{key} if value_json.{key} is not none else '' }}}}"
            ),
            "icon": icon,
        }
        if device_class is not None:
            config["device_class"] = device_class
        if key == "payment_mode":
            config["entity_category"] = "diagnostic"
        add("sensor", key, config)

    add(
        "event",
        "activity",
        {
            "name": "Activity",
            "unique_id": "polarcat_hands_activity",
            "state_topic": broker.event_topic,
            "event_types": EVENT_TYPES,
            "icon": "mdi:timeline-alert-outline",
        },
    )
    return messages
