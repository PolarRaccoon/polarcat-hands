from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.signing import verify_with_public_manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify a PolarCat completion receipt.")
    parser.add_argument("receipt", type=Path)
    parser.add_argument("public_key_manifest", type=Path)
    args = parser.parse_args()

    receipt_document = json.loads(args.receipt.read_text(encoding="utf-8"))
    receipt = receipt_document.get("completion_receipt", receipt_document)
    public_manifest = json.loads(
        args.public_key_manifest.read_text(encoding="utf-8")
    )
    valid = verify_with_public_manifest(receipt, public_manifest)
    print(json.dumps({"valid": valid}))
    raise SystemExit(0 if valid else 1)


if __name__ == "__main__":
    main()
