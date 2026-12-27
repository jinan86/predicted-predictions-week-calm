"""Sandbox entrypoint for predicted-predictions-week-01.

Copies PREDICTED.json from MAKEFUN_BOT_DIR (default /bot) to
MAKEFUN_OUTPUT_DIR (default /output) byte for byte. No network, no secrets.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sys

NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")


def validate(payload: bytes) -> None:
    """Fail loudly on a malformed bind file instead of copying garbage.

    The bytes themselves are copied unchanged; this only checks that the
    file parses and carries the handle, bind nonce and signed receipt the
    grader expects.
    """
    doc = json.loads(payload.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("PREDICTED.json must be a JSON object")
    if not str(doc.get("handle") or "").strip():
        raise ValueError("PREDICTED.json is missing handle")
    order = doc.get("order")
    receipt = doc.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise ValueError("PREDICTED.json needs order and receipt objects")
    nonce = str(order.get("client_order_id") or "")
    if not NONCE_RE.match(nonce):
        raise ValueError(f"bind nonce malformed: {nonce!r}")
    if not str(receipt.get("signature") or "").strip():
        raise ValueError("receipt is missing its signature")


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = bot_dir / "PREDICTED.json"
    if not source.is_file():
        # Local fallback: next to this file (useful when run from a checkout).
        local = Path(__file__).resolve().parent / "PREDICTED.json"
        if local.is_file():
            source = local
        else:
            print(f"PREDICTED.json not found in {bot_dir}", file=sys.stderr)
            return 1
    try:
        validate(source.read_bytes())
    except (ValueError, UnicodeDecodeError) as exc:
        print(f"invalid PREDICTED.json: {exc}", file=sys.stderr)
        return 1
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "PREDICTED.json"
    shutil.copyfile(source, destination)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
