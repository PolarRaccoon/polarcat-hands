from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import OFFER_ID
from app.main import create_app
from app.ha_mqtt import MqttSettings, discovery_messages
from app.store import OrderStore
from test_app import FakeFacilitator, make_settings, payment_header, get_payment_required


def mqtt_settings() -> MqttSettings:
    return MqttSettings(
        host="10.0.0.3",
        port=1883,
        username="test",
        password="test",
        ha_prefix="homeassistant",
        topic_prefix="polarcat/hands",
        poll_interval=10,
        use_tls=False,
    )


def test_discovery_activity_is_private_and_deduplicated(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, enabled=False))
    with TestClient(app) as client:
        headers = {"User-Agent": "friend-agent/1.0"}
        assert client.get("/v1/offers", headers=headers).status_code == 200
        assert client.get("/llms.txt", headers=headers).status_code == 200
        assert client.get("/healthz", headers=headers).status_code == 200

    store = app.state.order_store
    events = store.pending_telemetry_events()
    assert [event.event_type for event in events] == ["discovery_hit"]
    payload = events[0].payload()
    assert payload["path"] == "/v1/offers"
    assert "client_address" not in payload
    assert "visitor_fingerprint" not in payload

    summary = store.telemetry_summary(
        accepting_orders=False,
        payment_mode="disabled",
    )
    assert summary["discovery_hits_today"] == 2
    assert summary["unique_agents_today"] == 1


def test_challenge_settlement_and_lifecycle_create_outbox_events(
    tmp_path: Path,
) -> None:
    facilitator = FakeFacilitator()
    settings = make_settings(tmp_path, enabled=True)
    app = create_app(settings, facilitator_client=facilitator)
    with TestClient(app) as client:
        _, required = get_payment_required(client)
        signature = payment_header(required, "order_test_telemetry_0001")
        paid = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": signature},
        )
        assert paid.status_code == 200
        order_id = paid.json()["order_id"]

    store: OrderStore = app.state.order_store
    store.start_order(order_id)
    order = store.get_order(order_id)
    assert order is not None
    store.complete_order(
        order_id,
        evidence={"sha256": "a" * 64},
        receipt={"signature": "test"},
        evidence_path=tmp_path / "evidence.jpg",
    )
    store.publish_proof(order_id)
    published_summary = store.telemetry_summary(
        accepting_orders=True,
        payment_mode="testnet",
    )
    assert published_summary["published_proofs"] == 1
    store.unpublish_proof(order_id)

    events = store.pending_telemetry_events()
    event_types = [event.event_type for event in events]
    assert event_types == [
        "payment_challenge",
        "order_queued",
        "order_started",
        "order_completed",
        "proof_published",
        "proof_withdrawn",
    ]
    queued = next(event.payload() for event in events if event.event_type == "order_queued")
    assert queued["order_id"] == order_id
    assert "access_token" not in json.dumps(queued)
    assert "payer" not in queued
    published = next(
        event.payload() for event in events if event.event_type == "proof_published"
    )
    assert published["photo_public"] is False
    assert "access_token" not in json.dumps(published)
    assert "payer" not in published
    withdrawn_summary = store.telemetry_summary(
        accepting_orders=True,
        payment_mode="testnet",
    )
    assert withdrawn_summary["published_proofs"] == 0

    first = events[0]
    store.mark_telemetry_failed(first.event_id, "broker offline")
    assert store.pending_telemetry_events()[0].attempts == 1
    store.mark_telemetry_published(first.event_id)
    assert first.event_id not in {
        event.event_id for event in store.pending_telemetry_events()
    }


def test_home_assistant_discovery_defines_one_device_and_event_entity(
    tmp_path: Path,
) -> None:
    application = make_settings(tmp_path, enabled=True)
    messages = discovery_messages(application, mqtt_settings())
    topics = {topic for topic, _payload in messages}
    assert "homeassistant/event/polarcat_hands_activity/config" in topics
    assert "homeassistant/binary_sensor/polarcat_hands_accepting_orders/config" in topics
    assert len(messages) == 15
    for _topic, payload in messages:
        assert payload["device"]["identifiers"] == ["polarcat_hands"]
        assert payload["availability_topic"] == "polarcat/hands/availability"
    active_orders = next(
        payload
        for topic, payload in messages
        if topic == "homeassistant/sensor/polarcat_hands_active_orders/config"
    )
    assert active_orders["value_template"] == (
        "{{ value_json.active_orders if value_json.active_orders is not none else '' }}"
    )
    published_proofs = next(
        payload
        for topic, payload in messages
        if topic == "homeassistant/sensor/polarcat_hands_published_proofs/config"
    )
    assert published_proofs["value_template"] == (
        "{{ value_json.published_proofs if value_json.published_proofs is not none else '' }}"
    )
