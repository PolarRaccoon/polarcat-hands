from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from x402.extensions.payment_identifier import append_payment_identifier_to_extensions
from x402.http import (
    decode_payment_required_header,
    encode_payment_signature_header,
)
from x402.schemas import (
    PaymentPayload,
    SettleResponse,
    SupportedKind,
    SupportedResponse,
    VerifyResponse,
)

from app.config import OFFER_ID, Settings
from app.main import create_app
from app.operator import _complete_order
from app.signing import verify_with_public_manifest


PAY_TO = "0x" + "1" * 40
PAYER = "0x" + "2" * 40
TRANSACTION = "0x" + "3" * 64


class FakeFacilitator:
    def __init__(self, *, fail_first_settlement: bool = False) -> None:
        self.verify_calls = 0
        self.settle_calls = 0
        self.fail_first_settlement = fail_first_settlement

    def get_supported(self) -> SupportedResponse:
        return SupportedResponse(
            kinds=[
                SupportedKind(
                    x402Version=2,
                    scheme="exact",
                    network="eip155:84532",
                )
            ],
            extensions=["bazaar", "payment-identifier"],
        )

    async def verify(self, payload: object, requirements: object) -> VerifyResponse:
        self.verify_calls += 1
        return VerifyResponse(isValid=True, payer=PAYER)

    async def settle(self, payload: object, requirements: object) -> SettleResponse:
        self.settle_calls += 1
        amount = getattr(requirements, "amount")
        if self.fail_first_settlement and self.settle_calls == 1:
            return SettleResponse(
                success=False,
                errorReason="simulated_failure",
                transaction="",
                network="eip155:84532",
                amount=amount,
            )
        return SettleResponse(
            success=True,
            payer=PAYER,
            transaction=TRANSACTION,
            network="eip155:84532",
            amount=amount,
        )


def make_settings(tmp_path: Path, *, enabled: bool) -> Settings:
    mode = "testnet" if enabled else "disabled"
    return Settings(
        public_base_url="https://hands.polarcat.org",
        payment_mode=mode,
        accepting_orders=enabled,
        pay_to=PAY_TO if enabled else None,
        facilitator_url="https://facilitator.invalid" if enabled else None,
        network="eip155:84532" if enabled else "eip155:8453",
        price_usd="1.00",
        token_secret=b"t" * 32 if enabled else None,
        data_dir=tmp_path,
        db_path=tmp_path / "orders.sqlite3",
        evidence_dir=tmp_path / "evidence",
        max_active_orders=1,
        pending_ttl_hours=24,
    )


def payment_header(
    required: object,
    payment_id: str | None,
    *,
    signature: str = "test-only",
) -> str:
    extensions = deepcopy(getattr(required, "extensions"))
    if payment_id is not None:
        extensions = append_payment_identifier_to_extensions(extensions, payment_id)
    payload = PaymentPayload(
        accepted=getattr(required, "accepts")[0],
        resource=getattr(required, "resource"),
        payload={"signature": signature, "authorization": {}},
        extensions=extensions,
    )
    return encode_payment_signature_header(payload)


def get_payment_required(client: TestClient) -> tuple[object, object]:
    response = client.post("/v1/orders", json={"offer_id": OFFER_ID})
    assert response.status_code == 402
    required = decode_payment_required_header(response.headers["payment-required"])
    return response, required


def test_disabled_mode_preserves_discovery(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path, enabled=False))
    with TestClient(app) as client:
        health = client.get("/healthz")
        assert health.status_code == 200
        assert health.json()["version"] == "0.5.0"
        assert health.json()["ordering_enabled"] is False

        offers = client.get("/v1/offers").json()
        assert offers["ordering_enabled"] is False
        assert offers["offers"][0]["offer_id"] == OFFER_ID

        order = client.post("/v1/orders", json={"offer_id": OFFER_ID})
        assert order.status_code == 503
        assert order.json()["error"] == "ordering_paused"

        openapi_paths = client.get("/openapi.json").json()["paths"]
        assert "/v1/proofs" in openapi_paths
        assert "/v1/proofs/{order_id}" in openapi_paths
        assert "/v1/proofs/{order_id}/evidence" in openapi_paths
        assert "/v1/docs" in openapi_paths
        assert "/guide/{slug}" in openapi_paths


def test_exact_payment_order_access_replay_and_capacity(tmp_path: Path) -> None:
    facilitator = FakeFacilitator()
    app = create_app(
        make_settings(tmp_path, enabled=True), facilitator_client=facilitator
    )
    with TestClient(app) as client:
        _, required = get_payment_required(client)
        accepted = required.accepts[0]
        assert accepted.network == "eip155:84532"
        assert accepted.amount == "1000000"
        assert accepted.pay_to == PAY_TO
        assert required.extensions["payment-identifier"]["info"]["required"] is True
        assert required.extensions["bazaar"]["info"]["input"]["method"] == "POST"

        signature = payment_header(required, "order_test_00000000000001")
        paid = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": signature},
        )
        assert paid.status_code == 200
        assert paid.headers["payment-response"]
        document = paid.json()
        assert document["status"] == "queued"
        assert document["payment"]["status"] == "settled"
        assert document["payment"]["transaction"] == TRANSACTION
        assert facilitator.verify_calls == 1
        assert facilitator.settle_calls == 1

        order_id = document["order_id"]
        token = document["access_token"]
        assert client.get(f"/v1/orders/{order_id}").status_code == 401
        status = client.get(
            f"/v1/orders/{order_id}",
            headers={"Authorization": f"Bearer {token}"},
        )
        assert status.status_code == 200
        assert status.json()["status"] == "queued"

        replay = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": signature},
        )
        assert replay.status_code == 200
        assert replay.json()["order_id"] == order_id
        assert replay.json()["access_token"] == token
        assert replay.headers["payment-response"]
        assert facilitator.verify_calls == 1
        assert facilitator.settle_calls == 1

        forged_replay = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={
                "PAYMENT-SIGNATURE": payment_header(
                    required,
                    "order_test_00000000000001",
                    signature="different-signed-payload",
                )
            },
        )
        assert forged_replay.status_code == 409
        assert "access_token" not in forged_replay.json()
        assert facilitator.verify_calls == 1
        assert facilitator.settle_calls == 1

        capacity = client.post("/v1/orders", json={"offer_id": OFFER_ID})
        assert capacity.status_code == 503
        assert capacity.json()["error"] == "canary_capacity_full"


def test_payment_identifier_is_mandatory_and_invalid_body_is_not_settled(
    tmp_path: Path,
) -> None:
    facilitator = FakeFacilitator()
    app = create_app(
        make_settings(tmp_path, enabled=True), facilitator_client=facilitator
    )
    with TestClient(app) as client:
        _, required = get_payment_required(client)
        missing_id = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": payment_header(required, None)},
        )
        assert missing_id.status_code == 400
        assert missing_id.json()["error"] == "payment_identifier_required"
        assert facilitator.verify_calls == 1
        assert facilitator.settle_calls == 0

        valid_signature = payment_header(required, "order_test_00000000000002")
        invalid_body = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID, "instructions": "arbitrary action"},
            headers={"PAYMENT-SIGNATURE": valid_signature},
        )
        assert invalid_body.status_code == 422
        assert facilitator.verify_calls == 2
        assert facilitator.settle_calls == 0
        assert app.state.order_store.active_count() == 0


def test_failed_settlement_can_be_retried_with_same_payment_id(tmp_path: Path) -> None:
    facilitator = FakeFacilitator(fail_first_settlement=True)
    app = create_app(
        make_settings(tmp_path, enabled=True), facilitator_client=facilitator
    )
    with TestClient(app) as client:
        _, required = get_payment_required(client)
        signature = payment_header(required, "order_test_00000000000003")

        failed = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": signature},
        )
        assert failed.status_code == 402
        assert app.state.order_store.active_count() == 1

        retried = client.post(
            "/v1/orders",
            json={"offer_id": OFFER_ID},
            headers={"PAYMENT-SIGNATURE": signature},
        )
        assert retried.status_code == 200
        assert retried.json()["status"] == "queued"
        assert retried.json()["payment"]["transaction"] == TRANSACTION
        assert facilitator.verify_calls == 2
        assert facilitator.settle_calls == 2


def _completed_test_order(app: object, settings: Settings, tmp_path: Path) -> object:
    store = getattr(getattr(app, "state"), "order_store")
    order, created = store.create_or_get_pending(
        payment_id="order_test_public_proof_0001",
        request_fingerprint="d" * 64,
        offer_id=OFFER_ID,
        payment_network=settings.network,
        payment_amount="1000000",
        payment_asset="0x" + "4" * 40,
        pay_to=settings.pay_to or PAY_TO,
        max_active_orders=1,
    )
    assert created is True
    store.mark_settled(
        order.payment_id,
        {
            "success": True,
            "payer": PAYER,
            "transaction": TRANSACTION,
            "network": settings.network,
            "amount": "1000000",
        },
    )
    source = tmp_path / "public-proof-source.jpg"
    Image.new("RGB", (800, 500), "#dbeafe").save(source)
    return _complete_order(
        settings,
        store,
        order.order_id,
        source,
        "2026-08-27T18:00:00+02:00",
    )


def test_public_proof_is_opt_in_photo_is_separate_and_withdrawable(
    tmp_path: Path,
) -> None:
    settings = make_settings(tmp_path, enabled=True)
    app = create_app(settings, facilitator_client=FakeFacilitator())
    with TestClient(app) as client:
        completed = _completed_test_order(app, settings, tmp_path)
        store = app.state.order_store
        proof_path = f"/v1/proofs/{completed.order_id}"

        assert client.get("/v1/proofs").json()["count"] == 0
        assert client.get(proof_path).status_code == 404
        assert client.get(f"{proof_path}/evidence").status_code == 404

        publication = store.publish_proof(completed.order_id)
        assert publication.evidence_public is False
        proof_response = client.get(proof_path)
        assert proof_response.status_code == 200
        assert proof_response.headers["cache-control"] == "public, max-age=60"
        proof = proof_response.json()
        assert proof["proof_schema"] == "polarcat-public-proof/1"
        assert proof["payment"]["environment"] == "testnet"
        assert proof["payment"]["transaction"] == TRANSACTION
        assert proof["payment"]["explorer_url"] == (
            f"https://sepolia.basescan.org/tx/{TRANSACTION}"
        )
        assert proof["evidence"]["photo_public"] is False
        assert "public_url" not in proof["evidence"]
        serialized = json.dumps(proof).lower()
        assert "access_token" not in serialized
        assert PAYER.lower() not in serialized
        assert verify_with_public_manifest(
            proof["completion_receipt"], client.get("/v1/receipt-key").json()
        ) is True
        assert client.get(f"{proof_path}/evidence").status_code == 404

        index = client.get("/v1/proofs").json()
        assert index["count"] == 1
        assert index["proofs"][0]["order_id"] == completed.order_id
        assert "completion_receipt" not in index["proofs"][0]
        ledger = client.get("/proofs")
        assert ledger.status_code == 200
        assert completed.order_id in ledger.text

        republished = store.publish_proof(
            completed.order_id, evidence_public=True
        )
        assert republished.evidence_public is True
        proof = client.get(proof_path).json()
        assert proof["evidence"]["photo_public"] is True
        photo = client.get(f"{proof_path}/evidence")
        assert photo.status_code == 200
        assert photo.headers["x-content-sha256"] == proof["evidence"]["sha256"]
        assert len(photo.content) == proof["evidence"]["bytes"]

        assert store.unpublish_proof(completed.order_id) is True
        assert client.get(proof_path).status_code == 404
        assert client.get(f"{proof_path}/evidence").status_code == 404
        assert store.unpublish_proof(completed.order_id) is False


def test_well_known_x402_manifest_is_pinned_public_and_cacheable(
    tmp_path: Path,
) -> None:
    app = create_app(make_settings(tmp_path, enabled=False))
    with TestClient(app) as client:
        response = client.get(
            "/.well-known/x402", headers={"Host": "attacker.invalid"}
        )
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        assert response.headers["access-control-allow-origin"] == "*"
        assert response.headers["cache-control"] == "public, max-age=3600"
        manifest = response.json()
        assert manifest["x402Version"] == 2
        assert manifest["kind"] == "resource-server"
        assert manifest["attestation"] == {"type": "none"}
        assert manifest["docs"] == "https://hands.polarcat.org/guide"
        assert manifest["resources"] == [
            {
                "url": "https://hands.polarcat.org/v1/orders",
                "method": "POST",
                "description": (
                    "Purchase one fixed physical-presence proof through x402 "
                    "exact payment."
                ),
            }
        ]
        assert manifest["updated"].endswith("Z")
        assert "attacker.invalid" not in response.text


def test_public_documentation_is_rendered_raw_and_host_pinned(
    tmp_path: Path,
) -> None:
    app = create_app(make_settings(tmp_path, enabled=False))
    with TestClient(app) as client:
        index_response = client.get(
            "/v1/docs", headers={"Host": "attacker.invalid"}
        )
        assert index_response.status_code == 200
        assert index_response.headers["cache-control"] == "public, max-age=300"
        assert index_response.headers["access-control-allow-origin"] == "*"
        index = index_response.json()
        assert index["schema_version"] == "polarcat-documentation-index/1"
        assert index["documentation_url"] == "https://hands.polarcat.org/guide"
        assert len(index["guides"]) == 4
        assert {guide["slug"] for guide in index["guides"]} == {
            "agent-integration",
            "discovery",
            "public-proof",
            "friend-agent-test",
        }
        assert "attacker.invalid" not in index_response.text

        guide_home = client.get("/guide")
        assert guide_home.status_code == 200
        assert "PolarCat Hands documentation" in guide_home.text
        assert "Agent integration" in guide_home.text

        rendered = client.get("/guide/agent-integration")
        assert rendered.status_code == 200
        assert rendered.headers["cache-control"] == "public, max-age=300"
        assert "<h1>Agent integration guide</h1>" in rendered.text
        assert "<table>" in rendered.text
        assert "PAYMENT-SIGNATURE" in rendered.text

        raw = client.get("/guide/agent-integration/raw")
        assert raw.status_code == 200
        assert raw.headers["content-type"].startswith("text/markdown")
        assert raw.headers["access-control-allow-origin"] == "*"
        assert raw.text.startswith("# Agent integration guide")

        assert client.get("/guide/not-a-guide").status_code == 404
        assert client.get("/guide/not-a-guide/raw").status_code == 404
