from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    Response,
)
from pydantic import BaseModel

from x402.extensions.bazaar import OutputConfig, declare_discovery_extension
from x402.extensions.payment_identifier import (
    PAYMENT_IDENTIFIER,
    declare_payment_identifier_extension,
    extract_payment_identifier,
    is_valid_payment_id,
    payment_identifier_resource_server_extension,
)
from x402.http import (
    PAYMENT_RESPONSE_HEADER,
    FacilitatorConfig,
    HTTPFacilitatorClient,
    PaymentOption,
    PaywallConfig,
    RouteConfig,
    decode_payment_signature_header,
    encode_payment_response_header,
)
from x402.http.middleware.fastapi import payment_middleware
from x402.mechanisms.evm.exact import ExactEvmServerScheme
from x402.schemas import PaymentPayload, SettleResponse
from x402.server import x402ResourceServer

from .activity import DISCOVERY_PATHS, ActivityIdentity, agent_family
from .config import OFFER_ID, SERVICE_VERSION, Settings
from .documentation import (
    guide_index_document,
    guide_source,
    render_guide,
    render_guide_index,
)
from .signing import ReceiptSigner
from .store import (
    CapacityError,
    OrderRecord,
    OrderStore,
    PaymentIdConflict,
    ProofPublication,
    utc_now,
)


FIXED_TASK_DESCRIPTION = (
    "Place a printed marker showing the server-issued nonce at the operator's "
    "private test site in Schleswig and photograph it."
)
MANIFEST_UPDATED = "2026-08-27T00:00:00Z"

log = logging.getLogger("polarcat-hands")


class CanaryOrderRequest(BaseModel):
    offer_id: Literal["physical-presence-proof-v1"]

    model_config = {"extra": "forbid"}


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _request_fingerprint(payload: PaymentPayload, settings: Settings) -> str:
    normalized = {
        "method": "POST",
        "resource_path": "/v1/orders",
        "offer_id": OFFER_ID,
        "configured_network": settings.network,
        "configured_price_usd": settings.price_usd,
        # Bind cached capability recovery to the complete signed x402 payload,
        # not merely to the caller-provided payment identifier.
        "payment_payload": payload.model_dump(
            by_alias=True, exclude_none=True, mode="json"
        ),
    }
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def _access_token(order: OrderRecord, settings: Settings) -> str:
    if settings.token_secret is None:
        raise RuntimeError("order capability secret is not configured")
    message = f"polarcat-order-access-v1:{order.order_id}:{order.payment_id}".encode()
    return _base64url(hmac.new(settings.token_secret, message, hashlib.sha256).digest())


def _decode_json(value: str | None) -> dict[str, Any] | None:
    if not value:
        return None
    decoded = json.loads(value)
    return decoded if isinstance(decoded, dict) else None


def _order_document(
    order: OrderRecord,
    settings: Settings,
    *,
    include_access_token: bool,
) -> dict[str, Any]:
    evidence = _decode_json(order.evidence_json)
    receipt = _decode_json(order.receipt_json)
    payment_settled = order.transaction_id is not None
    document: dict[str, Any] = {
        "order_id": order.order_id,
        "offer_id": order.offer_id,
        "status": order.status,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "task": {
            "action": FIXED_TASK_DESCRIPTION,
            "marker_nonce": order.marker_nonce,
            "location": {
                "country_code": "DE",
                "region": "Schleswig-Holstein",
                "city": "Schleswig",
                "precision": "city",
            },
            "agent_supplied_instructions": False,
        },
        "payment": {
            "protocol": "x402",
            "scheme": "exact",
            "status": "settled" if payment_settled else "settling",
            "display_amount": settings.price_usd,
            "asset_symbol": "USDC",
            "amount_atomic": order.payment_amount,
            "asset": order.payment_asset,
            "network": order.payment_network,
            "transaction": order.transaction_id,
        },
        "status_url": f"{settings.public_base_url}/v1/orders/{order.order_id}",
        "poll_after_seconds": 60,
    }

    if include_access_token:
        document["access_token"] = _access_token(order, settings)
        document["authorization"] = "Send as: Authorization: Bearer <access_token>"

    if evidence is not None:
        document["evidence"] = {
            **evidence,
            "download_url": (
                f"{settings.public_base_url}/v1/orders/{order.order_id}/evidence"
            ),
        }
    if receipt is not None:
        document["completion_receipt"] = receipt

    return document


def _transaction_url(network: str, transaction: str | None) -> str | None:
    if not transaction:
        return None
    explorers = {
        "eip155:84532": "https://sepolia.basescan.org/tx",
        "eip155:8453": "https://basescan.org/tx",
    }
    base = explorers.get(network)
    return f"{base}/{transaction}" if base else None


def _network_environment(network: str) -> str:
    if network == "eip155:84532":
        return "testnet"
    if network == "eip155:8453":
        return "mainnet"
    return "unknown"


def _public_proof_document(
    publication: ProofPublication,
    order: OrderRecord,
    settings: Settings,
) -> dict[str, Any]:
    evidence = _decode_json(order.evidence_json)
    receipt = _decode_json(order.receipt_json)
    if evidence is None or receipt is None or not order.transaction_id:
        raise RuntimeError("published proof is incomplete")

    proof_url = f"{settings.public_base_url}/v1/proofs/{order.order_id}"
    public_evidence_url = f"{proof_url}/evidence"
    evidence_document: dict[str, Any] = {
        key: evidence[key]
        for key in (
            "content_type",
            "sha256",
            "bytes",
            "width",
            "height",
            "captured_at",
            "metadata_policy",
        )
        if key in evidence
    }
    evidence_document["photo_public"] = publication.evidence_public
    if publication.evidence_public:
        evidence_document["public_url"] = public_evidence_url

    return {
        "proof_schema": "polarcat-public-proof/1",
        "proof_url": proof_url,
        "published_at": publication.published_at,
        "service": {
            "id": "polarcat-human-endpoint",
            "name": "PolarCat Hands",
            "version": SERVICE_VERSION,
            "receipt_key_url": f"{settings.public_base_url}/v1/receipt-key",
        },
        "order": {
            "order_id": order.order_id,
            "offer_id": order.offer_id,
            "status": "completed",
            "created_at": order.created_at,
            "completed_at": order.updated_at,
            "marker_nonce": order.marker_nonce,
        },
        "payment": {
            "protocol": "x402",
            "scheme": "exact",
            "environment": _network_environment(order.payment_network),
            "display_amount": settings.price_usd,
            "asset_symbol": "USDC",
            "amount_atomic": order.payment_amount,
            "asset": order.payment_asset,
            "network": order.payment_network,
            "transaction": order.transaction_id,
            "explorer_url": _transaction_url(
                order.payment_network, order.transaction_id
            ),
        },
        "evidence": evidence_document,
        "completion_receipt": receipt,
        "verification": {
            "signature_algorithm": "Ed25519",
            "receipt_key_url": f"{settings.public_base_url}/v1/receipt-key",
            "command": (
                "python scripts/verify_receipt.py proof.json receipt-key.json"
            ),
        },
        "privacy": {
            "buyer_capability_published": False,
            "payer_address_in_document": False,
            "transaction_is_public": True,
            "on_chain_sender_may_be_discoverable": True,
            "photo_public": publication.evidence_public,
            "location_precision": "city",
        },
    }


def _public_proof_summary(
    publication: ProofPublication,
    order: OrderRecord,
    settings: Settings,
) -> dict[str, Any]:
    proof = _public_proof_document(publication, order, settings)
    return {
        "order_id": order.order_id,
        "offer_id": order.offer_id,
        "status": "completed",
        "published_at": publication.published_at,
        "marker_nonce": order.marker_nonce,
        "payment": proof["payment"],
        "evidence_sha256": proof["evidence"].get("sha256"),
        "photo_public": publication.evidence_public,
        "proof_url": proof["proof_url"],
    }


def _payment_payload_from_request(request: Request) -> PaymentPayload | None:
    header = request.headers.get("payment-signature") or request.headers.get(
        "x-payment"
    )
    if not header:
        return None
    try:
        payload = decode_payment_signature_header(header)
    except Exception:
        return None
    return payload if isinstance(payload, PaymentPayload) else None


def _authorize_order(
    request: Request, order: OrderRecord, settings: Settings
) -> None:
    if settings.token_secret is None:
        raise HTTPException(status_code=503, detail="order access is not configured")
    authorization = request.headers.get("authorization", "")
    scheme, _, supplied = authorization.partition(" ")
    if scheme.lower() != "bearer" or not supplied:
        raise HTTPException(
            status_code=401,
            detail="bearer capability token required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not hmac.compare_digest(supplied, _access_token(order, settings)):
        raise HTTPException(
            status_code=401,
            detail="invalid order capability token",
            headers={"WWW-Authenticate": "Bearer"},
        )


def create_app(
    settings: Settings | None = None,
    *,
    facilitator_client: Any | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    store = OrderStore(settings.db_path, settings.evidence_dir)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        store.initialize()
        store.cleanup_stale_pending(settings.pending_ttl_hours)
        application.state.activity_identity = ActivityIdentity.load_or_create(
            settings.data_dir
        )
        application.state.receipt_signer = ReceiptSigner.load_or_create(
            settings.data_dir
        )
        yield

    service_description = (
        "A human-operated service in Schleswig, Germany. The only transactional "
        "offer is a fixed, evidence-backed physical-presence canary."
    )
    app = FastAPI(
        title="PolarCat Human Endpoint",
        summary="Machine-readable human execution for bounded physical-world tasks.",
        description=service_description,
        version=SERVICE_VERSION,
        openapi_url="/openapi.json",
        docs_url="/docs",
        redoc_url=None,
        servers=[{"url": settings.public_base_url, "description": "Public endpoint"}],
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.order_store = store

    payment_guard = None
    if settings.payment_configured:
        facilitator = facilitator_client or HTTPFacilitatorClient(
            FacilitatorConfig(url=settings.facilitator_url)
        )
        resource_server = x402ResourceServer(facilitator)
        resource_server.register(settings.network, ExactEvmServerScheme())
        resource_server.register_extension(
            payment_identifier_resource_server_extension
        )

        async def after_settle(context: Any) -> None:
            payment_id = extract_payment_identifier(context.payment_payload)
            if not payment_id:
                return
            settlement = context.result.model_dump(
                by_alias=True, exclude_none=True, mode="json"
            )
            store.mark_settled(payment_id, settlement)

        async def verified_payment_canceled(context: Any) -> None:
            payment_id = extract_payment_identifier(context.payment_payload)
            if payment_id:
                store.discard_pending(payment_id)

        resource_server.on_after_settle(after_settle)
        resource_server.on_verified_payment_canceled(verified_payment_canceled)

        discovery_extension = declare_discovery_extension(
            input={"offer_id": OFFER_ID},
            input_schema={
                "properties": {
                    "offer_id": {
                        "type": "string",
                        "const": OFFER_ID,
                        "description": "The sole fixed canary offer.",
                    }
                },
                "required": ["offer_id"],
                "additionalProperties": False,
            },
            body_type="json",
            output=OutputConfig(
                example={
                    "order_id": "ord_<uuid>",
                    "status": "queued",
                    "task": {"marker_nonce": "PC-<nonce>"},
                    "status_url": (
                        f"{settings.public_base_url}/v1/orders/ord_<uuid>"
                    ),
                    "access_token": "<capability-token>",
                }
            ),
        )
        # x402 enriches this from the request at runtime. Including it here also
        # makes the declaration valid during the SDK's eager startup check.
        discovery_extension["bazaar"]["info"]["input"]["method"] = "POST"
        extensions = {
            **discovery_extension,
            PAYMENT_IDENTIFIER: declare_payment_identifier_extension(required=True),
        }
        protected_routes = {
            "POST /v1/orders": RouteConfig(
                accepts=[
                    PaymentOption(
                        scheme="exact",
                        pay_to=settings.pay_to,
                        price=f"${settings.price_usd}",
                        network=settings.network,
                    )
                ],
                resource=f"{settings.public_base_url}/v1/orders",
                description=(
                    "Buy one fixed physical-presence proof performed by a human "
                    "operator in Schleswig, Germany."
                ),
                mime_type="application/json",
                service_name="PolarCat Hands",
                tags=["human", "physical", "evidence", "canary"],
                extensions=extensions,
            )
        }
        payment_guard = payment_middleware(
            protected_routes,
            resource_server,
            paywall_config=PaywallConfig(
                app_name="PolarCat Hands",
                testnet=settings.is_testnet,
            ),
            sync_facilitator_on_start=True,
        )

    @app.middleware("http")
    async def order_payment_boundary(request: Request, call_next: Any) -> Response:
        is_order_creation = (
            request.method == "POST" and request.url.path == "/v1/orders"
        )
        if not is_order_creation:
            return await call_next(request)

        payload = _payment_payload_from_request(request)
        existing: OrderRecord | None = None
        payment_id: str | None = None
        if payload is not None:
            payment_id = extract_payment_identifier(payload)
            if payment_id:
                existing = store.get_by_payment_id(payment_id)

        if existing is not None and existing.status != "payment_pending":
            assert payload is not None
            fingerprint = _request_fingerprint(payload, settings)
            if existing.request_fingerprint != fingerprint:
                return JSONResponse(
                    status_code=409,
                    content={
                        "error": "payment_identifier_conflict",
                        "message": (
                            "This payment identifier is already bound to different terms."
                        ),
                    },
                )
            document = _order_document(
                existing, settings, include_access_token=True
            )
            headers = {"Cache-Control": "private, no-store"}
            if existing.settlement_response_json:
                settlement = SettleResponse.model_validate_json(
                    existing.settlement_response_json
                )
                headers[PAYMENT_RESPONSE_HEADER] = encode_payment_response_header(
                    settlement
                )
            return JSONResponse(content=document, headers=headers)

        if not settings.ordering_enabled or payment_guard is None:
            return JSONResponse(
                status_code=503,
                headers={"Retry-After": "3600"},
                content={
                    "error": "ordering_paused",
                    "message": "The paid canary is not accepting orders right now.",
                    "ordering_enabled": False,
                    "service_url": settings.public_base_url,
                },
            )

        if existing is None and store.active_count() >= settings.max_active_orders:
            return JSONResponse(
                status_code=503,
                headers={"Retry-After": "3600"},
                content={
                    "error": "canary_capacity_full",
                    "message": "The single-order canary queue is currently full.",
                    "max_active_orders": settings.max_active_orders,
                },
            )

        response = await payment_guard(request, call_next)
        if response.status_code < 400 and payment_id:
            settled_order = store.get_by_payment_id(payment_id)
            if settled_order is not None and settled_order.status != "payment_pending":
                headers = {
                    key: value
                    for key, value in response.headers.items()
                    if key.lower() not in {"content-length", "content-type"}
                }
                return JSONResponse(
                    content=_order_document(
                        settled_order, settings, include_access_token=True
                    ),
                    status_code=response.status_code,
                    headers=headers,
                )
        return response

    @app.middleware("http")
    async def activity_telemetry(request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        try:
            path = request.url.path
            user_agent = request.headers.get("user-agent", "")
            client_address = request.client.host if request.client else "unknown"
            identity: ActivityIdentity = request.app.state.activity_identity
            fingerprint = identity.fingerprint(client_address, user_agent)
            family = agent_family(user_agent)

            if (
                request.method == "GET"
                and path in DISCOVERY_PATHS
                and response.status_code < 400
            ):
                store.record_discovery(
                    visitor_fingerprint=fingerprint,
                    path=path,
                    agent_family=family,
                )
            elif (
                request.method == "POST"
                and path == "/v1/orders"
                and response.status_code == 402
            ):
                has_signed_payment = bool(
                    request.headers.get("payment-signature")
                    or request.headers.get("x-payment")
                )
                store.record_payment_activity(
                    event_type=(
                        "payment_failed" if has_signed_payment else "payment_challenge"
                    ),
                    visitor_fingerprint=fingerprint,
                    agent_family=family,
                    http_status=response.status_code,
                )
        except Exception:
            # Telemetry is deliberately best-effort at request time. Order and
            # payment behavior must never depend on analytics being available.
            log.exception("failed to record activity telemetry")
        return response

    def service_manifest() -> dict[str, Any]:
        if settings.ordering_enabled:
            operational_status = "paid_canary_available"
        elif settings.payment_configured:
            operational_status = "paid_canary_paused"
        else:
            operational_status = "payment_configuration_required"

        return {
            "schema_version": "2026-08-27",
            "service_id": "polarcat-human-endpoint",
            "name": "PolarCat Human Endpoint",
            "version": SERVICE_VERSION,
            "status": operational_status,
            "description": (
                "Hire a human operator in Schleswig, Germany for a fixed, safe, "
                "evidence-backed physical-presence canary."
            ),
            "operator_type": "human",
            "location": {
                "country_code": "DE",
                "region": "Schleswig-Holstein",
                "city": "Schleswig",
                "precision": "city",
            },
            "capabilities": [
                "fixed physical marker placement",
                "timestamped physical observation",
                "EXIF-stripped photographic evidence",
                "SHA-256 evidence digest",
                "Ed25519-signed completion receipt",
                "operator-approved public proof ledger",
            ],
            "ordering": {
                "enabled": settings.ordering_enabled,
                "status": operational_status,
                "orders_url": f"{settings.public_base_url}/v1/orders",
                "max_active_orders": settings.max_active_orders,
                "agent_supplied_instructions": False,
            },
            "payment": {
                "enabled": settings.ordering_enabled,
                "configured": settings.payment_configured,
                "mode": settings.payment_mode,
                "protocol": "x402",
                "version": 2,
                "scheme": "exact",
                "asset": "USDC",
                "display_amount": settings.price_usd,
                "network": settings.network,
                "pay_to": settings.pay_to,
            },
            "links": {
                "homepage": settings.public_base_url,
                "offers": f"{settings.public_base_url}/v1/offers",
                "orders": f"{settings.public_base_url}/v1/orders",
                "openapi": f"{settings.public_base_url}/openapi.json",
                "documentation": f"{settings.public_base_url}/docs",
                "guide": f"{settings.public_base_url}/guide",
                "documentation_index": f"{settings.public_base_url}/v1/docs",
                "llms": f"{settings.public_base_url}/llms.txt",
                "health": f"{settings.public_base_url}/healthz",
                "receipt_key": f"{settings.public_base_url}/v1/receipt-key",
                "proofs": f"{settings.public_base_url}/v1/proofs",
                "proof_ledger": f"{settings.public_base_url}/proofs",
                "x402_manifest": (
                    f"{settings.public_base_url}/.well-known/x402"
                ),
            },
        }

    def offers_document() -> dict[str, Any]:
        offer_status = "available" if settings.ordering_enabled else "paused"
        return {
            "ordering_enabled": settings.ordering_enabled,
            "status": offer_status,
            "offers": [
                {
                    "offer_id": OFFER_ID,
                    "status": offer_status,
                    "title": "Physical presence proof",
                    "description": FIXED_TASK_DESCRIPTION,
                    "location": {
                        "country_code": "DE",
                        "region": "Schleswig-Holstein",
                        "city": "Schleswig",
                        "precision": "city",
                    },
                    "price": {
                        "amount": settings.price_usd,
                        "asset": "USDC",
                        "network": settings.network,
                        "protocol": "x402",
                        "scheme": "exact",
                    },
                    "order": {
                        "method": "POST",
                        "url": f"{settings.public_base_url}/v1/orders",
                        "body": {"offer_id": OFFER_ID},
                        "payment_identifier_required": True,
                    },
                    "evidence": [
                        "EXIF-stripped JPEG",
                        "server-generated marker nonce",
                        "SHA-256 digest",
                        "Ed25519-signed completion receipt",
                    ],
                    "public_proof": {
                        "default": "private",
                        "operator_opt_in_required": True,
                        "photo_requires_separate_opt_in": True,
                        "ledger_url": f"{settings.public_base_url}/v1/proofs",
                    },
                    "constraints": [
                        "one fixed action only",
                        "no arbitrary instructions or uploads",
                        "no credentials or access-control bypass",
                        "no illegal, deceptive, unsafe, or privacy-invasive tasks",
                        "city-level location disclosure only",
                    ],
                    "ordering_enabled": settings.ordering_enabled,
                }
            ],
        }

    @app.get("/", include_in_schema=False)
    async def homepage(accept: Optional[str] = Header(default=None)) -> Response:
        manifest = service_manifest()
        if accept and "application/json" in accept.lower():
            return JSONResponse(manifest)

        escaped_base = html.escape(settings.public_base_url, quote=True)
        if settings.ordering_enabled:
            status_text = "Paid canary available: one fixed 1-USDC order at a time."
            status_color = "#15803d"
        else:
            status_text = "Paid canary is currently paused. Discovery remains available."
            status_color = "#d97706"
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="index,follow">
  <meta name="description" content="Agent-readable human physical-world task endpoint in Schleswig, Germany.">
  <link rel="service-desc" type="application/vnd.oai.openapi+json" href="{escaped_base}/openapi.json">
  <link rel="alternate" type="application/json" href="{escaped_base}/v1/service">
  <link rel="alternate" type="application/json" href="{escaped_base}/.well-known/x402">
  <link rel="alternate" type="text/markdown" href="{escaped_base}/llms.txt">
  <title>PolarCat Human Endpoint</title>
  <style>
    body {{ max-width: 56rem; margin: 3rem auto; padding: 0 1rem; font: 16px/1.55 system-ui, sans-serif; color: #202124; }}
    code {{ background: #f1f3f4; padding: .1rem .3rem; }}
    .status {{ border-left: .25rem solid {status_color}; padding-left: .75rem; }}
  </style>
</head>
<body>
  <main>
    <h1>PolarCat Human Endpoint</h1>
    <p>Machine-readable execution of one safe, bounded and evidence-backed physical-world task by a human operator in Schleswig, Germany.</p>
    <p class="status"><strong>Status:</strong> {html.escape(status_text)}</p>
    <h2>Agent entry points</h2>
    <ul>
      <li><a href="/v1/service"><code>GET /v1/service</code></a> — service manifest</li>
      <li><a href="/v1/offers"><code>GET /v1/offers</code></a> — price and exact order body</li>
      <li><a href="/.well-known/x402"><code>GET /.well-known/x402</code></a> — x402 capability manifest</li>
      <li><code>POST /v1/orders</code> — x402-gated canary purchase</li>
      <li><a href="/proofs"><code>GET /proofs</code></a> — operator-approved public proof ledger</li>
      <li><a href="/v1/proofs"><code>GET /v1/proofs</code></a> — machine-readable public proofs</li>
      <li><a href="/openapi.json"><code>GET /openapi.json</code></a> — OpenAPI schema</li>
      <li><a href="/guide"><code>GET /guide</code></a> — integration and verification guides</li>
      <li><a href="/llms.txt"><code>GET /llms.txt</code></a> — concise agent instructions</li>
      <li><a href="/docs"><code>GET /docs</code></a> — interactive API documentation</li>
      <li><a href="/healthz"><code>GET /healthz</code></a> — service health</li>
    </ul>
  </main>
</body>
</html>"""
        return HTMLResponse(page)

    @app.get("/healthz", tags=["service"])
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "service": "polarcat-human-endpoint",
            "version": SERVICE_VERSION,
            "ordering_enabled": settings.ordering_enabled,
            "payment_mode": settings.payment_mode,
            "time": utc_now(),
        }

    @app.get("/v1/service", tags=["discovery"])
    async def get_service() -> dict[str, Any]:
        return service_manifest()

    @app.get("/v1/offers", tags=["discovery"])
    async def get_offers() -> dict[str, Any]:
        return offers_document()

    @app.get("/v1/docs", tags=["discovery"])
    async def documentation_index(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "public, max-age=300"
        response.headers["Access-Control-Allow-Origin"] = "*"
        return guide_index_document(settings.public_base_url)

    @app.get("/guide", tags=["documentation"], response_class=HTMLResponse)
    async def documentation_home() -> HTMLResponse:
        return HTMLResponse(
            render_guide_index(settings.public_base_url),
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get(
        "/guide/{slug}/raw",
        tags=["documentation"],
        response_class=PlainTextResponse,
    )
    async def documentation_raw(slug: str) -> PlainTextResponse:
        try:
            _guide, source = guide_source(slug)
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="guide not found") from None
        return PlainTextResponse(
            source,
            media_type="text/markdown",
            headers={
                "Cache-Control": "public, max-age=300",
                "Access-Control-Allow-Origin": "*",
            },
        )

    @app.get("/guide/{slug}", tags=["documentation"], response_class=HTMLResponse)
    async def documentation_guide(slug: str) -> HTMLResponse:
        try:
            page = render_guide(slug, settings.public_base_url)
        except (KeyError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="guide not found") from None
        return HTMLResponse(
            page,
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/.well-known/x402", include_in_schema=False)
    async def x402_capability_manifest() -> JSONResponse:
        return JSONResponse(
            {
                "x402Version": 2,
                "kind": "resource-server",
                "name": "PolarCat Hands",
                "description": (
                    "A human-operated, evidence-backed physical-world task "
                    "resource server in Schleswig, Germany."
                ),
                "resources": [
                    {
                        "url": f"{settings.public_base_url}/v1/orders",
                        "method": "POST",
                        "description": (
                            "Purchase one fixed physical-presence proof through "
                            "x402 exact payment."
                        ),
                    }
                ],
                "attestation": {"type": "none"},
                "docs": f"{settings.public_base_url}/guide",
                "updated": MANIFEST_UPDATED,
            },
            headers={
                "Access-Control-Allow-Origin": "*",
                "Cache-Control": "public, max-age=3600",
            },
        )

    @app.get("/proofs", tags=["proofs"], response_class=HTMLResponse)
    async def public_proof_ledger() -> HTMLResponse:
        published = store.list_published_proofs()
        rows: list[str] = []
        for publication, order in published:
            proof_url = f"/v1/proofs/{order.order_id}"
            environment = _network_environment(order.payment_network)
            transaction_url = _transaction_url(
                order.payment_network, order.transaction_id
            )
            transaction_cell = "unavailable"
            if transaction_url and order.transaction_id:
                transaction_cell = (
                    f'<a href="{html.escape(transaction_url, quote=True)}">'
                    f"{html.escape(order.transaction_id[:12])}…</a>"
                )
            rows.append(
                "<tr>"
                f'<td><a href="{html.escape(proof_url, quote=True)}">'
                f"{html.escape(order.order_id)}</a></td>"
                f"<td>{html.escape(environment)}</td>"
                f"<td>{transaction_cell}</td>"
                f"<td>{html.escape(publication.published_at)}</td>"
                f"<td>{'yes' if publication.evidence_public else 'no'}</td>"
                "</tr>"
            )
        body = "".join(rows) or (
            '<tr><td colspan="5">No proofs have been published yet.</td></tr>'
        )
        page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="robots" content="index,follow">
  <meta name="description" content="Operator-approved PolarCat x402 completion proofs.">
  <link rel="alternate" type="application/json" href="{html.escape(settings.public_base_url, quote=True)}/v1/proofs">
  <title>PolarCat Public Proof Ledger</title>
  <style>
    body {{ max-width: 70rem; margin: 3rem auto; padding: 0 1rem; font: 16px/1.55 system-ui, sans-serif; color: #202124; }}
    table {{ width: 100%; border-collapse: collapse; }}
    th, td {{ padding: .65rem; border-bottom: 1px solid #d1d5db; text-align: left; }}
    code {{ background: #f1f3f4; padding: .1rem .3rem; }}
  </style>
</head>
<body>
  <main>
    <h1>PolarCat Public Proof Ledger</h1>
    <p>Only proofs explicitly published by the human operator appear here. Completion does not publish a proof, and photographs require a separate opt-in.</p>
    <p>Verify signed receipts with <a href="/v1/receipt-key"><code>/v1/receipt-key</code></a>. Machine-readable index: <a href="/v1/proofs"><code>/v1/proofs</code></a>.</p>
    <table>
      <thead><tr><th>Order</th><th>Network</th><th>Transaction</th><th>Published</th><th>Photo public</th></tr></thead>
      <tbody>{body}</tbody>
    </table>
  </main>
</body>
</html>"""
        return HTMLResponse(page, headers={"Cache-Control": "public, max-age=60"})

    @app.get("/v1/proofs", tags=["proofs"])
    async def public_proofs(response: Response) -> dict[str, Any]:
        proofs = [
            _public_proof_summary(publication, order, settings)
            for publication, order in store.list_published_proofs()
        ]
        response.headers["Cache-Control"] = "public, max-age=60"
        return {
            "proof_schema": "polarcat-public-proof-index/1",
            "count": len(proofs),
            "proofs": proofs,
        }

    @app.get("/v1/proofs/{order_id}", tags=["proofs"])
    async def public_proof(
        order_id: str, response: Response
    ) -> dict[str, Any]:
        publication = store.get_proof_publication(order_id)
        order = store.get_order(order_id)
        if publication is None or order is None:
            raise HTTPException(status_code=404, detail="published proof not found")
        response.headers["Cache-Control"] = "public, max-age=60"
        return _public_proof_document(publication, order, settings)

    @app.get("/v1/proofs/{order_id}/evidence", tags=["proofs"])
    async def public_proof_evidence(order_id: str) -> Response:
        publication = store.get_proof_publication(order_id)
        order = store.get_order(order_id)
        if (
            publication is None
            or order is None
            or not publication.evidence_public
        ):
            raise HTTPException(status_code=404, detail="public evidence not found")
        if order.status != "completed" or not order.evidence_path:
            raise HTTPException(status_code=404, detail="public evidence not found")

        evidence_path = Path(order.evidence_path).resolve()
        evidence_root = settings.evidence_dir.resolve()
        if not evidence_path.is_relative_to(evidence_root):
            raise HTTPException(status_code=500, detail="invalid stored evidence path")
        if not evidence_path.is_file():
            raise HTTPException(status_code=500, detail="stored evidence is missing")

        evidence = _decode_json(order.evidence_json) or {}
        return FileResponse(
            evidence_path,
            media_type="image/jpeg",
            filename=f"{order.order_id}-evidence.jpg",
            content_disposition_type="inline",
            headers={
                "Cache-Control": "public, max-age=300",
                "X-Content-SHA256": str(evidence.get("sha256", "")),
            },
        )

    @app.get("/v1/receipt-key", tags=["evidence"])
    async def receipt_key(request: Request) -> JSONResponse:
        signer: ReceiptSigner = request.app.state.receipt_signer
        return JSONResponse(
            signer.public_manifest(settings.public_base_url),
            headers={"Cache-Control": "public, max-age=3600"},
        )

    @app.post(
        "/v1/orders",
        tags=["orders"],
        summary="Purchase the fixed physical-presence canary",
        responses={
            200: {"description": "Payment settled and order queued"},
            400: {"description": "A valid x402 payment identifier is required"},
            402: {"description": "x402 payment required or settlement failed"},
            409: {"description": "Payment identifier conflict"},
            503: {"description": "Ordering paused or canary capacity full"},
        },
    )
    async def create_order(
        order_request: CanaryOrderRequest,
        request: Request,
    ) -> JSONResponse:
        if not settings.ordering_enabled:
            return JSONResponse(
                status_code=503,
                content={"error": "ordering_paused"},
            )

        payment_payload = getattr(request.state, "payment_payload", None)
        if not isinstance(payment_payload, PaymentPayload):
            return JSONResponse(
                status_code=500,
                content={"error": "verified_payment_context_missing"},
            )

        payment_id = extract_payment_identifier(payment_payload)
        if not payment_id or not is_valid_payment_id(payment_id):
            return JSONResponse(
                status_code=400,
                content={
                    "error": "payment_identifier_required",
                    "message": (
                        "Echo the advertised payment-identifier extension with a "
                        "unique 16-128 character id."
                    ),
                },
            )

        accepted = payment_payload.accepted
        fingerprint = _request_fingerprint(payment_payload, settings)
        try:
            order, _created = store.create_or_get_pending(
                payment_id=payment_id,
                request_fingerprint=fingerprint,
                offer_id=order_request.offer_id,
                payment_network=accepted.network,
                payment_amount=accepted.amount,
                payment_asset=accepted.asset,
                pay_to=accepted.pay_to,
                max_active_orders=settings.max_active_orders,
            )
        except CapacityError:
            return JSONResponse(
                status_code=503,
                content={
                    "error": "canary_capacity_full",
                    "message": "Another canary order became active before settlement.",
                },
            )
        except PaymentIdConflict:
            return JSONResponse(
                status_code=409,
                content={
                    "error": "payment_identifier_conflict",
                    "message": "The payment identifier is bound to different terms.",
                },
            )

        document = _order_document(order, settings, include_access_token=True)
        # The x402 middleware only releases this body after successful settlement;
        # its after-settle hook changes the persistent state to queued first.
        document["status"] = "queued"
        document["payment"]["status"] = "settled"
        return JSONResponse(
            content=document,
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/orders/{order_id}", tags=["orders"])
    async def get_order(order_id: str, request: Request) -> JSONResponse:
        order = store.get_order(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        _authorize_order(request, order, settings)
        return JSONResponse(
            _order_document(order, settings, include_access_token=False),
            headers={"Cache-Control": "private, no-store"},
        )

    @app.get("/v1/orders/{order_id}/evidence", tags=["evidence"])
    async def get_evidence(order_id: str, request: Request) -> Response:
        order = store.get_order(order_id)
        if order is None:
            raise HTTPException(status_code=404, detail="order not found")
        _authorize_order(request, order, settings)
        if order.status != "completed" or not order.evidence_path:
            raise HTTPException(status_code=409, detail="evidence is not ready")

        evidence_path = Path(order.evidence_path).resolve()
        evidence_root = settings.evidence_dir.resolve()
        if not evidence_path.is_relative_to(evidence_root):
            raise HTTPException(status_code=500, detail="invalid stored evidence path")
        if not evidence_path.is_file():
            raise HTTPException(status_code=500, detail="stored evidence is missing")

        evidence = _decode_json(order.evidence_json) or {}
        return FileResponse(
            evidence_path,
            media_type="image/jpeg",
            filename=f"{order.order_id}-evidence.jpg",
            content_disposition_type="inline",
            headers={
                "Cache-Control": "private, no-store",
                "X-Content-SHA256": str(evidence.get("sha256", "")),
            },
        )

    @app.get("/llms.txt", include_in_schema=False)
    async def llms() -> PlainTextResponse:
        availability = (
            "The paid canary is accepting one order at a time."
            if settings.ordering_enabled
            else "The paid canary is paused; discovery endpoints remain available."
        )
        content = f"""# PolarCat Human Endpoint

> Buy one fixed physical-presence proof from a human operator in Schleswig, Germany.

{availability}

## Agent flow

1. GET {settings.public_base_url}/v1/offers and confirm ordering_enabled is true.
2. POST {settings.public_base_url}/v1/orders with JSON: {{"offer_id":"{OFFER_ID}"}}.
3. Read the HTTP 402 PAYMENT-REQUIRED header.
4. Echo the required payment-identifier extension with one unique logical-payment id.
5. Authorize exactly {settings.price_usd} USDC on {settings.network} and retry with PAYMENT-SIGNATURE.
6. Save order_id and access_token from the successful response.
7. Poll status_url with Authorization: Bearer <access_token>.
8. When status is completed, verify completion_receipt against /v1/receipt-key and fetch the protected evidence URL.

## Public proof ledger

- Completed orders stay private unless the operator explicitly publishes them.
- GET {settings.public_base_url}/v1/proofs lists operator-approved proof summaries.
- GET {settings.public_base_url}/v1/proofs/ORDER_ID returns the full Ed25519-signed completion receipt.
- A proof's sanitized photograph is public only when evidence.photo_public is true.
- Public proof records never contain the buyer capability token or copy the payer address from settlement data; the public transaction can still reveal on-chain addresses.

## Constraints

- Only the published fixed task can be purchased.
- No arbitrary instructions, files, credentials, code, or private-location requests are accepted.
- A response body containing an order is released only after x402 settlement succeeds.
- Reuse the same payment-identifier only when retrying the same logical order.

## Interfaces

- Service manifest: {settings.public_base_url}/v1/service
- x402 well-known manifest: {settings.public_base_url}/.well-known/x402
- Offers: {settings.public_base_url}/v1/offers
- Documentation index: {settings.public_base_url}/v1/docs
- Agent integration guide: {settings.public_base_url}/guide/agent-integration
- Discovery guide: {settings.public_base_url}/guide/discovery
- Public proof guide: {settings.public_base_url}/guide/public-proof
- Public proofs: {settings.public_base_url}/v1/proofs
- Human-readable proof ledger: {settings.public_base_url}/proofs
- OpenAPI: {settings.public_base_url}/openapi.json
- API documentation: {settings.public_base_url}/docs
- Receipt verification key: {settings.public_base_url}/v1/receipt-key
- Health: {settings.public_base_url}/healthz
"""
        return PlainTextResponse(content)

    @app.get("/robots.txt", include_in_schema=False)
    async def robots() -> PlainTextResponse:
        return PlainTextResponse(
            f"User-agent: *\nAllow: /\nSitemap: {settings.public_base_url}/sitemap.xml\n"
        )

    @app.get("/sitemap.xml", include_in_schema=False)
    async def sitemap() -> Response:
        content = f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{settings.public_base_url}/</loc></url>
  <url><loc>{settings.public_base_url}/v1/service</loc></url>
  <url><loc>{settings.public_base_url}/v1/offers</loc></url>
  <url><loc>{settings.public_base_url}/guide</loc></url>
  <url><loc>{settings.public_base_url}/guide/agent-integration</loc></url>
  <url><loc>{settings.public_base_url}/guide/discovery</loc></url>
  <url><loc>{settings.public_base_url}/guide/public-proof</loc></url>
  <url><loc>{settings.public_base_url}/guide/friend-agent-test</loc></url>
  <url><loc>{settings.public_base_url}/proofs</loc></url>
  <url><loc>{settings.public_base_url}/v1/proofs</loc></url>
  <url><loc>{settings.public_base_url}/docs</loc></url>
</urlset>
"""
        return Response(content=content, media_type="application/xml")

    return app


app = create_app()
