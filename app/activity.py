from __future__ import annotations

import hashlib
import hmac
import os
from datetime import datetime, timezone
from pathlib import Path


DISCOVERY_PATHS = frozenset(
    {
        "/.well-known/x402",
        "/llms.txt",
        "/openapi.json",
        "/v1/proofs",
        "/v1/docs",
        "/v1/service",
        "/v1/offers",
    }
)


def agent_family(user_agent: str) -> str:
    normalized = user_agent.strip().lower()
    known = (
        ("openai", "OpenAI"),
        ("chatgpt", "ChatGPT"),
        ("anthropic", "Anthropic"),
        ("claude", "Claude"),
        ("gemini", "Gemini"),
        ("googlebot", "Googlebot"),
        ("bingbot", "Bingbot"),
        ("curl/", "curl"),
        ("python-httpx", "python-httpx"),
        ("python-requests", "python-requests"),
        ("aiohttp", "aiohttp"),
        ("wget/", "wget"),
        ("mozilla/", "browser"),
    )
    for needle, label in known:
        if needle in normalized:
            return label
    return "unknown"


class ActivityIdentity:
    """Creates daily rotating visitor fingerprints without storing raw addresses."""

    def __init__(self, secret: bytes) -> None:
        if len(secret) < 32:
            raise ValueError("activity secret must be at least 32 bytes")
        self.secret = secret

    @classmethod
    def load_or_create(cls, data_dir: Path) -> "ActivityIdentity":
        data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(data_dir, 0o700)
        path = data_dir / "activity-fingerprint-key.bin"
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass
        else:
            try:
                os.write(descriptor, os.urandom(32))
            finally:
                os.close(descriptor)
        os.chmod(path, 0o600)
        secret = path.read_bytes()
        return cls(secret)

    def fingerprint(self, client_address: str, user_agent: str) -> str:
        day = datetime.now(timezone.utc).date().isoformat()
        message = f"{day}\0{client_address}\0{user_agent}".encode(
            "utf-8", errors="replace"
        )
        return hmac.new(self.secret, message, hashlib.sha256).hexdigest()[:24]
