from __future__ import annotations

import json
from pathlib import Path

from PIL import Image
import pytest

from app.config import OFFER_ID, Settings
from app.operator import _complete_order
from app.signing import ReceiptSigner, verify_with_public_manifest
from app.store import InvalidTransition, OrderStore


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


def test_operator_sanitizes_photo_and_signs_receipt(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = OrderStore(settings.db_path, settings.evidence_dir)
    store.initialize()
    order, created = store.create_or_get_pending(
        payment_id="order_test_00000000000004",
        request_fingerprint="a" * 64,
        offer_id=OFFER_ID,
        payment_network=settings.network,
        payment_amount="1000000",
        payment_asset="0x" + "4" * 40,
        pay_to=settings.pay_to or "",
        max_active_orders=1,
    )
    assert created is True
    store.mark_settled(
        order.payment_id,
        {
            "success": True,
            "payer": "0x" + "2" * 40,
            "transaction": "0x" + "3" * 64,
            "network": settings.network,
            "amount": "1000000",
        },
    )

    source = tmp_path / "source.jpg"
    source_image = Image.new("RGB", (2400, 1200), "#dbeafe")
    exif = Image.Exif()
    exif[0x010E] = "private source metadata"
    source_image.save(source, exif=exif)

    completed = _complete_order(
        settings,
        store,
        order.order_id,
        source,
        "2026-08-27T12:00:00+02:00",
    )
    assert completed.status == "completed"
    assert completed.evidence_path is not None
    evidence_path = Path(completed.evidence_path)
    assert evidence_path.is_file()
    with Image.open(evidence_path) as sanitized:
        assert sanitized.width <= 2000
        assert sanitized.height <= 2000
        assert len(sanitized.getexif()) == 0

    receipt = json.loads(completed.receipt_json or "{}")
    evidence = json.loads(completed.evidence_json or "{}")
    assert evidence["marker_nonce"] == order.marker_nonce
    assert evidence["captured_at"] == "2026-08-27T10:00:00+00:00"

    signer = ReceiptSigner.load_or_create(settings.data_dir)
    manifest = signer.public_manifest(settings.public_base_url)
    assert signer.verify(receipt) is True
    assert verify_with_public_manifest(receipt, manifest) is True

    receipt["payload"]["order_id"] = "tampered"
    assert signer.verify(receipt) is False
    assert verify_with_public_manifest(receipt, manifest) is False


def test_incomplete_order_cannot_be_published(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    store = OrderStore(settings.db_path, settings.evidence_dir)
    store.initialize()
    order, _created = store.create_or_get_pending(
        payment_id="order_test_incomplete_proof_0001",
        request_fingerprint="b" * 64,
        offer_id=OFFER_ID,
        payment_network=settings.network,
        payment_amount="1000000",
        payment_asset="0x" + "4" * 40,
        pay_to=settings.pay_to or "",
        max_active_orders=1,
    )
    with pytest.raises(InvalidTransition, match="publishable proof"):
        store.publish_proof(order.order_id)
