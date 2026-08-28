from __future__ import annotations

import io
import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app.config import OFFER_ID, Settings
from app.operator_web import MUTATION_HEADER, MUTATION_VALUE, create_operator_app
from app.store import OrderRecord, OrderStore


PASSWORD = "test-operator-password-000000000000"
AUTH = ("operator", PASSWORD)


def make_settings(tmp_path: Path) -> Settings:
    return Settings(
        public_base_url="https://hands.polarcat.org",
        payment_mode="testnet",
        accepting_orders=True,
        pay_to="0x" + "1" * 40,
        facilitator_url="https://facilitator.invalid",
        network="eip155:84532",
        price_usd="1.00",
        token_secret=b"t" * 32,
        data_dir=tmp_path,
        db_path=tmp_path / "orders.sqlite3",
        evidence_dir=tmp_path / "evidence",
    )


def queued_order(settings: Settings) -> OrderRecord:
    store = OrderStore(settings.db_path, settings.evidence_dir)
    store.initialize()
    order, created = store.create_or_get_pending(
        payment_id="operator_web_payment_00000001",
        request_fingerprint="a" * 64,
        offer_id=OFFER_ID,
        payment_network=settings.network,
        payment_amount="1000000",
        payment_asset="0x" + "4" * 40,
        pay_to=settings.pay_to or "",
        max_active_orders=1,
    )
    assert created is True
    settled = store.mark_settled(
        order.payment_id,
        {
            "success": True,
            "payer": "0x" + "2" * 40,
            "transaction": "0x" + "3" * 64,
            "network": settings.network,
            "amount": "1000000",
        },
    )
    assert settled is not None
    return settled


def jpeg_bytes(*, with_exif: bool = False) -> bytes:
    output = io.BytesIO()
    image = Image.new("RGB", (1600, 900), "#dbeafe")
    if with_exif:
        exif = Image.Exif()
        exif[0x010E] = "private phone metadata"
        image.save(output, format="JPEG", exif=exif)
    else:
        image.save(output, format="JPEG")
    return output.getvalue()


def test_operator_web_requires_basic_auth_and_sets_private_headers(tmp_path: Path) -> None:
    app = create_operator_app(make_settings(tmp_path), password=PASSWORD)
    with TestClient(app) as client:
        denied = client.get("/")
        assert denied.status_code == 401
        assert denied.headers["www-authenticate"].startswith("Basic")

        wrong = client.get("/", auth=("operator", "incorrect-password-000000"))
        assert wrong.status_code == 401

        page = client.get("/", auth=AUTH)
        assert page.status_code == 200
        assert "Take photo" in page.text
        assert "Choose from gallery" in page.text
        assert page.headers["cache-control"] == "no-store"
        assert page.headers["x-frame-options"] == "DENY"
        assert "noindex" in page.headers["x-robots-tag"]


def test_operator_web_lists_only_safe_order_fields(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    order = queued_order(settings)
    app = create_operator_app(settings, password=PASSWORD)
    with TestClient(app) as client:
        response = client.get("/api/orders", auth=AUTH)
        assert response.status_code == 200
        document = response.json()["orders"][0]
        assert response.json()["max_upload_bytes"] == 15 * 1024 * 1024
        assert document["order_id"] == order.order_id
        assert document["marker_nonce"] == order.marker_nonce
        assert document["network_label"] == "Base Sepolia"
        serialized = json.dumps(document)
        assert "payer" not in document
        assert "pay_to" not in document
        assert "access_token" not in serialized
        assert "settlement_response" not in serialized


def test_operator_web_start_requires_mutation_header(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    order = queued_order(settings)
    app = create_operator_app(settings, password=PASSWORD)
    with TestClient(app) as client:
        blocked = client.post(f"/api/orders/{order.order_id}/start", auth=AUTH)
        assert blocked.status_code == 403

        started = client.post(
            f"/api/orders/{order.order_id}/start",
            auth=AUTH,
            headers={MUTATION_HEADER: MUTATION_VALUE},
        )
        assert started.status_code == 200
        assert started.json()["status"] == "in_progress"


def test_operator_web_upload_completes_and_removes_raw_photo(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    order = queued_order(settings)
    app = create_operator_app(settings, password=PASSWORD)
    with TestClient(app) as client:
        completed = client.post(
            f"/api/orders/{order.order_id}/complete",
            auth=AUTH,
            headers={
                MUTATION_HEADER: MUTATION_VALUE,
                "Content-Type": "image/jpeg",
            },
            content=jpeg_bytes(with_exif=True),
        )
        assert completed.status_code == 200
        assert completed.json()["status"] == "completed"

    stored = OrderStore(settings.db_path, settings.evidence_dir).get_order(order.order_id)
    assert stored is not None
    assert stored.evidence_path is not None
    with Image.open(stored.evidence_path) as sanitized:
        assert len(sanitized.getexif()) == 0
    incoming = settings.data_dir / "incoming"
    assert list(incoming.iterdir()) == []


def test_operator_web_rejects_non_image_and_oversized_upload(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    order = queued_order(settings)
    app = create_operator_app(settings, password=PASSWORD, max_upload_bytes=128)
    with TestClient(app) as client:
        non_image = client.post(
            f"/api/orders/{order.order_id}/complete",
            auth=AUTH,
            headers={MUTATION_HEADER: MUTATION_VALUE, "Content-Type": "text/plain"},
            content=b"not a photo",
        )
        assert non_image.status_code == 415

        oversized = client.post(
            f"/api/orders/{order.order_id}/complete",
            auth=AUTH,
            headers={MUTATION_HEADER: MUTATION_VALUE, "Content-Type": "image/jpeg"},
            content=jpeg_bytes(),
        )
        assert oversized.status_code == 413

    stored = OrderStore(settings.db_path, settings.evidence_dir).get_order(order.order_id)
    assert stored is not None
    assert stored.status == "queued"
    incoming = settings.data_dir / "incoming"
    assert not incoming.exists() or list(incoming.iterdir()) == []
