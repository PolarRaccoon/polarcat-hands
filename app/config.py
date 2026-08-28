from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse


SERVICE_VERSION = "0.5.0"
PRICE_USD = "1.00"
OFFER_ID = "physical-presence-proof-v1"

PaymentMode = Literal["disabled", "testnet", "mainnet"]

_EVM_ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
_TOKEN_SECRET_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false")


def _validate_url(name: str, value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"{name} must be an absolute HTTP(S) URL")
    return value.rstrip("/")


@dataclass(frozen=True, slots=True)
class Settings:
    public_base_url: str
    payment_mode: PaymentMode
    accepting_orders: bool
    pay_to: str | None
    facilitator_url: str | None
    network: str
    price_usd: str
    token_secret: bytes | None
    data_dir: Path
    db_path: Path
    evidence_dir: Path
    max_active_orders: int = 1
    pending_ttl_hours: int = 24

    @property
    def payment_configured(self) -> bool:
        return (
            self.payment_mode != "disabled"
            and self.pay_to is not None
            and self.facilitator_url is not None
            and self.token_secret is not None
        )

    @property
    def ordering_enabled(self) -> bool:
        return self.payment_configured and self.accepting_orders

    @property
    def is_testnet(self) -> bool:
        return self.payment_mode == "testnet"

    @classmethod
    def from_env(cls) -> "Settings":
        public_base_url = _validate_url(
            "POLARCAT_HANDS_PUBLIC_URL",
            os.getenv("POLARCAT_HANDS_PUBLIC_URL", "https://hands.polarcat.org"),
        )

        raw_mode = os.getenv("POLARCAT_X402_MODE", "disabled").strip().lower()
        if raw_mode not in {"disabled", "testnet", "mainnet"}:
            raise ValueError(
                "POLARCAT_X402_MODE must be disabled, testnet, or mainnet"
            )
        payment_mode: PaymentMode = raw_mode  # type: ignore[assignment]

        accepting_orders = _env_bool(
            "POLARCAT_HANDS_ACCEPTING_ORDERS", default=False
        )

        pay_to_raw = os.getenv("POLARCAT_PAY_TO", "").strip()
        pay_to = pay_to_raw or None
        if pay_to is not None and not _EVM_ADDRESS_RE.fullmatch(pay_to):
            raise ValueError("POLARCAT_PAY_TO must be a 0x-prefixed EVM address")

        secret_raw = os.getenv("POLARCAT_TOKEN_SECRET", "").strip()
        token_secret: bytes | None = None
        if secret_raw:
            if not _TOKEN_SECRET_RE.fullmatch(secret_raw):
                raise ValueError(
                    "POLARCAT_TOKEN_SECRET must contain exactly 64 hexadecimal characters"
                )
            token_secret = bytes.fromhex(secret_raw)

        if payment_mode == "testnet":
            network = "eip155:84532"
            default_facilitator = "https://x402.org/facilitator"
        else:
            network = "eip155:8453"
            default_facilitator = "https://facilitator.payai.network"

        facilitator_url: str | None = None
        if payment_mode != "disabled":
            facilitator_url = _validate_url(
                "POLARCAT_FACILITATOR_URL",
                os.getenv("POLARCAT_FACILITATOR_URL", default_facilitator),
            )
            if pay_to is None:
                raise ValueError(
                    "POLARCAT_PAY_TO is required when POLARCAT_X402_MODE is enabled"
                )
            if token_secret is None:
                raise ValueError(
                    "POLARCAT_TOKEN_SECRET is required when POLARCAT_X402_MODE is enabled"
                )

        if accepting_orders and payment_mode == "disabled":
            raise ValueError(
                "POLARCAT_HANDS_ACCEPTING_ORDERS cannot be true while x402 is disabled"
            )

        max_active_orders = int(os.getenv("POLARCAT_MAX_ACTIVE_ORDERS", "1"))
        if not 1 <= max_active_orders <= 10:
            raise ValueError("POLARCAT_MAX_ACTIVE_ORDERS must be between 1 and 10")

        pending_ttl_hours = int(os.getenv("POLARCAT_PENDING_TTL_HOURS", "24"))
        if not 1 <= pending_ttl_hours <= 168:
            raise ValueError("POLARCAT_PENDING_TTL_HOURS must be between 1 and 168")

        data_dir = Path(
            os.getenv("POLARCAT_DATA_DIR", "/var/lib/polarcat-hands")
        ).resolve()
        db_path = Path(
            os.getenv("POLARCAT_DB_PATH", str(data_dir / "orders.sqlite3"))
        ).resolve()
        evidence_dir = Path(
            os.getenv("POLARCAT_EVIDENCE_DIR", str(data_dir / "evidence"))
        ).resolve()

        return cls(
            public_base_url=public_base_url,
            payment_mode=payment_mode,
            accepting_orders=accepting_orders,
            pay_to=pay_to,
            facilitator_url=facilitator_url,
            network=network,
            price_usd=PRICE_USD,
            token_secret=token_secret,
            data_dir=data_dir,
            db_path=db_path,
            evidence_dir=evidence_dir,
            max_active_orders=max_active_orders,
            pending_ttl_hours=pending_ttl_hours,
        )
