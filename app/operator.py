from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Settings
from .signing import ReceiptSigner
from .store import InvalidTransition, OrderRecord, OrderStore, utc_now


MAX_EVIDENCE_DIMENSION = 2000
MAX_SOURCE_PIXELS = 50_000_000


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False))


def _parse_timestamp(value: str | None) -> str:
    if value is None:
        return utc_now()
    normalized = value.strip().replace("Z", "+00:00")
    parsed = datetime.fromisoformat(normalized)
    if parsed.tzinfo is None:
        raise ValueError("--captured-at must include a timezone")
    return parsed.astimezone(timezone.utc).isoformat()


def _safe_order_summary(order: OrderRecord) -> dict[str, Any]:
    return {
        "order_id": order.order_id,
        "offer_id": order.offer_id,
        "status": order.status,
        "marker_nonce": order.marker_nonce,
        "created_at": order.created_at,
        "updated_at": order.updated_at,
        "payment": {
            "network": order.payment_network,
            "amount_atomic": order.payment_amount,
            "asset": order.payment_asset,
            "transaction": order.transaction_id,
        },
    }


def _prepare_evidence(source: Path, evidence_dir: Path, order_id: str) -> tuple[Path, dict[str, Any]]:
    source = source.expanduser().resolve()
    if not source.is_file():
        raise FileNotFoundError(f"photo not found: {source}")

    evidence_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(evidence_dir, 0o700)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{order_id}-", suffix=".jpg", dir=evidence_dir
    )
    os.close(descriptor)
    temporary_path = Path(temporary_name)

    try:
        with Image.open(source) as opened:
            if opened.width * opened.height > MAX_SOURCE_PIXELS:
                raise ValueError(
                    f"photo exceeds the {MAX_SOURCE_PIXELS:,}-pixel safety limit"
                )
            opened.load()
            image = ImageOps.exif_transpose(opened)
            image.thumbnail(
                (MAX_EVIDENCE_DIMENSION, MAX_EVIDENCE_DIMENSION),
                Image.Resampling.LANCZOS,
            )
            if image.mode in {"RGBA", "LA"}:
                rgba = image.convert("RGBA")
                background = Image.new("RGBA", rgba.size, "white")
                background.alpha_composite(rgba)
                rgb = background.convert("RGB")
            else:
                rgb = image.convert("RGB")
            rgb.save(
                temporary_path,
                format="JPEG",
                quality=90,
                optimize=True,
            )
            width, height = rgb.size

        os.chmod(temporary_path, 0o600)
        digest = hashlib.sha256(temporary_path.read_bytes()).hexdigest()
        final_path = evidence_dir / f"{order_id}-{digest[:16]}.jpg"
        os.replace(temporary_path, final_path)
        os.chmod(final_path, 0o600)
        evidence = {
            "content_type": "image/jpeg",
            "sha256": digest,
            "bytes": final_path.stat().st_size,
            "width": width,
            "height": height,
            "metadata_policy": "re-encoded; EXIF and source metadata omitted",
        }
        return final_path, evidence
    except Exception:
        temporary_path.unlink(missing_ok=True)
        raise


def _complete_order(
    settings: Settings,
    store: OrderStore,
    order_id: str,
    photo: Path,
    captured_at: str | None,
) -> OrderRecord:
    order = store.get_order(order_id)
    if order is None:
        raise KeyError(order_id)
    if order.status not in {"queued", "in_progress"}:
        raise InvalidTransition(
            f"order {order_id} is {order.status}, expected queued or in_progress"
        )
    if not order.transaction_id:
        raise InvalidTransition(f"order {order_id} has no settled transaction")

    captured_at_utc = _parse_timestamp(captured_at)
    completed_at = utc_now()
    evidence_path, evidence = _prepare_evidence(
        photo, settings.evidence_dir, order.order_id
    )
    try:
        evidence.update(
            {
                "captured_at": captured_at_utc,
                "marker_nonce": order.marker_nonce,
            }
        )

        signer = ReceiptSigner.load_or_create(settings.data_dir)
        payload = {
            "receipt_schema": "polarcat-completion-receipt/1",
            "service_id": "polarcat-human-endpoint",
            "order_id": order.order_id,
            "offer_id": order.offer_id,
            "marker_nonce": order.marker_nonce,
            "created_at": order.created_at,
            "completed_at": completed_at,
            "location": {
                "country_code": "DE",
                "region": "Schleswig-Holstein",
                "city": "Schleswig",
                "precision": "city",
            },
            "evidence": {
                **evidence,
                "download_url": (
                    f"{settings.public_base_url}/v1/orders/{order.order_id}/evidence"
                ),
            },
            "payment": {
                "protocol": "x402",
                "network": order.payment_network,
                "asset": order.payment_asset,
                "amount_atomic": order.payment_amount,
                "pay_to": order.pay_to,
                "transaction": order.transaction_id,
            },
        }
        receipt = signer.sign(payload)
        return store.complete_order(
            order.order_id,
            evidence=evidence,
            receipt=receipt,
            evidence_path=evidence_path,
        )
    except Exception:
        evidence_path.unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="polarcat-hands-operator",
        description="Local operator console for paid PolarCat canary orders.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    list_parser = subparsers.add_parser("list", help="list orders")
    list_parser.add_argument(
        "--status",
        choices=["payment_pending", "queued", "in_progress", "completed"],
    )

    show_parser = subparsers.add_parser("show", help="show one order")
    show_parser.add_argument("order_id")

    start_parser = subparsers.add_parser("start", help="mark a queued order in progress")
    start_parser.add_argument("order_id")

    complete_parser = subparsers.add_parser(
        "complete", help="sanitize evidence and sign a completion receipt"
    )
    complete_parser.add_argument("order_id")
    complete_parser.add_argument("--photo", required=True, type=Path)
    complete_parser.add_argument(
        "--captured-at",
        help="ISO 8601 timestamp with timezone; defaults to now",
    )

    publish_parser = subparsers.add_parser(
        "publish-proof",
        help="publish a completed proof; photographic evidence remains private by default",
    )
    publish_parser.add_argument("order_id")
    publish_parser.add_argument(
        "--publish-photo",
        action="store_true",
        help="also make the sanitized evidence JPEG public",
    )

    unpublish_parser = subparsers.add_parser(
        "unpublish-proof",
        help="withdraw a proof and any public photograph",
    )
    unpublish_parser.add_argument("order_id")
    return parser


def run(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings.from_env()
    store = OrderStore(settings.db_path, settings.evidence_dir)
    store.initialize()

    try:
        if args.command == "list":
            _print_json([_safe_order_summary(order) for order in store.list_orders(args.status)])
            return 0
        if args.command == "show":
            order = store.get_order(args.order_id)
            if order is None:
                raise KeyError(args.order_id)
            _print_json(_safe_order_summary(order))
            return 0
        if args.command == "start":
            _print_json(_safe_order_summary(store.start_order(args.order_id)))
            return 0
        if args.command == "complete":
            completed = _complete_order(
                settings,
                store,
                args.order_id,
                args.photo,
                args.captured_at,
            )
            _print_json(_safe_order_summary(completed))
            return 0
        if args.command == "publish-proof":
            publication = store.publish_proof(
                args.order_id,
                evidence_public=args.publish_photo,
            )
            _print_json(
                {
                    "order_id": publication.order_id,
                    "published": True,
                    "published_at": publication.published_at,
                    "photo_public": publication.evidence_public,
                    "proof_url": (
                        f"{settings.public_base_url}/v1/proofs/"
                        f"{publication.order_id}"
                    ),
                    "ledger_url": f"{settings.public_base_url}/proofs",
                }
            )
            return 0
        if args.command == "unpublish-proof":
            withdrawn = store.unpublish_proof(args.order_id)
            _print_json(
                {
                    "order_id": args.order_id,
                    "published": False,
                    "withdrawn": withdrawn,
                }
            )
            return 0
    except (FileNotFoundError, InvalidTransition, KeyError, UnidentifiedImageError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2

    return 2


def main() -> None:
    raise SystemExit(run())


if __name__ == "__main__":
    main()
