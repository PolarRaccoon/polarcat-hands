from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN_PARTS = {".venv", ".pytest_cache", "__pycache__"}
FORBIDDEN_NAMES = {
    ".env",
    "polarcat-order.json",
    "proof.json",
    "receipt-key.json",
}
FORBIDDEN_SUFFIXES = {
    ".db",
    ".jpeg",
    ".jpg",
    ".key",
    ".p12",
    ".pem",
    ".pfx",
    ".png",
    ".sqlite",
    ".sqlite3",
    ".tgz",
    ".zip",
}
CONTENT_PATTERNS = {
    "private key block": re.compile(r"-----BEGIN (?:EC |RSA )?PRIVATE KEY-----"),
    "64-character capability secret": re.compile(
        r"POLARCAT_TOKEN_SECRET\s*=\s*[0-9a-fA-F]{64}(?:\s|$)"
    ),
    "non-placeholder MQTT password": re.compile(
        r"MQTT_PASSWORD\s*=\s*(?!REPLACE_WITH_)[^\s$][^\r\n]*"
    ),
}


def tracked_files() -> list[Path]:
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    if completed.returncode == 0 and completed.stdout:
        return [
            ROOT / value.decode("utf-8")
            for value in completed.stdout.split(b"\0")
            if value
        ]
    return [
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and not any(part in FORBIDDEN_PARTS for part in path.relative_to(ROOT).parts)
    ]


def main() -> int:
    errors: list[str] = []
    checked = 0
    for path in tracked_files():
        relative = path.relative_to(ROOT)
        if any(part in FORBIDDEN_PARTS for part in relative.parts):
            errors.append(f"forbidden generated path: {relative}")
            continue
        if path.name in FORBIDDEN_NAMES or path.suffix.lower() in FORBIDDEN_SUFFIXES:
            errors.append(f"forbidden runtime or sensitive file: {relative}")
            continue
        checked += 1
        try:
            content = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in CONTENT_PATTERNS.items():
            if pattern.search(content):
                errors.append(f"{label}: {relative}")

    if errors:
        for error in sorted(errors):
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"repository hygiene check passed ({checked} files checked)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
