from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)


def _base64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _base64url_decode(value: str) -> bytes:
    padding = "=" * ((4 - len(value) % 4) % 4)
    return base64.urlsafe_b64decode(value + padding)


def canonical_json(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


class ReceiptSigner:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._private_key = private_key
        self._public_key = private_key.public_key()
        raw_public_key = self._public_key.public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.public_key_base64url = _base64url(raw_public_key)
        self.key_id = f"ed25519:{hashlib.sha256(raw_public_key).hexdigest()[:24]}"

    @classmethod
    def load_or_create(cls, data_dir: Path) -> "ReceiptSigner":
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(data_dir, 0o700)
        key_path = data_dir / "receipt-signing-key.pem"

        if key_path.exists():
            private_key = serialization.load_pem_private_key(
                key_path.read_bytes(), password=None
            )
            if not isinstance(private_key, Ed25519PrivateKey):
                raise ValueError("receipt signing key is not an Ed25519 private key")
            os.chmod(key_path, 0o600)
            return cls(private_key)

        private_key = Ed25519PrivateKey.generate()
        pem = private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        descriptor = os.open(key_path, flags, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(pem)
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            key_path.unlink(missing_ok=True)
            raise
        return cls(private_key)

    def public_manifest(self, public_base_url: str) -> dict[str, Any]:
        return {
            "key_id": self.key_id,
            "algorithm": "Ed25519",
            "public_key_encoding": "raw-base64url",
            "public_key": self.public_key_base64url,
            "purpose": "PolarCat physical-task completion receipts",
            "receipt_schema": "polarcat-completion-receipt/1",
            "url": f"{public_base_url}/v1/receipt-key",
        }

    def sign(self, payload: dict[str, Any]) -> dict[str, Any]:
        signature = self._private_key.sign(canonical_json(payload))
        return {
            "schema_version": "polarcat-completion-receipt/1",
            "payload": payload,
            "signature": {
                "algorithm": "Ed25519",
                "key_id": self.key_id,
                "value": _base64url(signature),
            },
        }

    def verify(self, receipt: dict[str, Any]) -> bool:
        try:
            signature = receipt["signature"]
            if signature["algorithm"] != "Ed25519":
                return False
            if signature["key_id"] != self.key_id:
                return False
            self._public_key.verify(
                _base64url_decode(signature["value"]),
                canonical_json(receipt["payload"]),
            )
            return True
        except (InvalidSignature, KeyError, TypeError, ValueError):
            return False


def verify_with_public_manifest(
    receipt: dict[str, Any], public_manifest: dict[str, Any]
) -> bool:
    try:
        raw_public_key = _base64url_decode(public_manifest["public_key"])
        public_key = Ed25519PublicKey.from_public_bytes(raw_public_key)
        signature = receipt["signature"]
        if signature["algorithm"] != "Ed25519":
            return False
        if signature["key_id"] != public_manifest["key_id"]:
            return False
        public_key.verify(
            _base64url_decode(signature["value"]),
            canonical_json(receipt["payload"]),
        )
        return True
    except (InvalidSignature, KeyError, TypeError, ValueError):
        return False
