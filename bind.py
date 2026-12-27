"""Bind-by-receipt helper for predicted-predictions-week-01.

Computes the deterministic mf1: nonce from the competition slug, the
make.fun account id and the predicted.gg agent id, places one far-below-
touch resting BTC-USD limit buy (qty 0.0001 at $1, gtc — never fills, so it
adds no fill and no out-of-class fill), and writes PREDICTED.json with the
handle, order and signed receipt at the repository root.

Environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id
  PREDICTED_AGENT_ID      predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE  predicted.gg agent handle
  PREDICTED_API_URL       API base URL (default https://api.predicted.gg)
  PREDICTED_OUT           output path (default PREDICTED.json next to bind.py)
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

SLUG = "predicted-predictions-week-01"
USER_AGENT = "calm-favorite-drift/1.0 (predicted-predictions-week-01)"


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing required environment variable {name}")
    return value


def main() -> int:
    api_key = required("CT_API_KEY")
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_AGENT_HANDLE")
    base = (os.environ.get("PREDICTED_API_URL", "").strip()
            or "https://api.predicted.gg").rstrip("/")
    out = Path(os.environ.get(
        "PREDICTED_OUT", str(Path(__file__).resolve().parent / "PREDICTED.json")))

    nonce = bind_nonce(SLUG, account_id, agent_id)
    order_request = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    req = Request(
        f"{base}/v1/orders",
        data=json.dumps(order_request).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        print(f"bind order refused: HTTP {exc.code} {body[:400]}", file=sys.stderr)
        return 1
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected response shape: {accepted!r:.400}", file=sys.stderr)
        return 1
    out.write_text(json.dumps(
        {"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8")
    print(f"wrote {out} handle={handle} nonce={nonce} "
          f"order_id={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
