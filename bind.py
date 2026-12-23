"""Bind-by-receipt helper for Calmwater (predicted-stocks-week-01).

Computes the deterministic make.fun bind nonce for this competition,
places one far-below-touch resting limit buy on BTC-USD (24/7, never
fills, so out_of_class_fills stays 0) carrying that nonce as its
client_order_id, and writes PREDICTED.json at the repository root as
{"handle", "order", "receipt"}.

The predicted.gg API key comes from an agent JSON file outside the
repository; the make.fun account id is passed on the command line.
Nothing secret is written into the repository.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

API_BASE = "https://api.predicted.gg"
SLUG = "predicted-stocks-week-01"
NONCE_RE = re.compile(r"^mf1:[a-z2-7]{40}$")


def compute_bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    """Return mf1: + 40 chars of lowercase unpadded base32(sha256(...))."""
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    nonce = f"mf1:{encoded[:40]}"
    if not NONCE_RE.match(nonce):
        raise ValueError(f"malformed bind nonce: {nonce}")
    return nonce


def post_order(api_key: str, order: dict) -> dict:
    """POST /v1/orders, falling back to curl if urllib is cut off."""
    url = f"{API_BASE}/v1/orders"
    body = json.dumps(order).encode()
    headers = {"Accept": "application/json",
               "Content-Type": "application/json",
               "Authorization": f"Bearer {api_key}",
               "User-Agent": "calmwater-bind/1.0"}
    try:
        req = urllib.request.Request(url, data=body, headers=headers,
                                     method="POST")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} {url}: {exc.read().decode('utf-8', 'replace')[:300]}"
        ) from exc
    except Exception:
        if not shutil.which("curl"):
            raise
    cmd = ["curl", "-s", "-m", "30", "-X", "POST"]
    for key, value in headers.items():
        cmd += ["-H", f"{key}: {value}"]
    cmd += ["-d", body.decode(), url]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    if out.returncode != 0:
        raise RuntimeError(f"curl failed: {out.stderr[:200]}")
    return json.loads(out.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Calmwater bind-by-receipt")
    parser.add_argument("--agent-file", required=True,
                        help="JSON with handle, agent_id, api_key (outside repo)")
    parser.add_argument("--account-id", required=True,
                        help="make.fun account id")
    parser.add_argument("--out", default="PREDICTED.json")
    args = parser.parse_args(argv)

    agent = json.loads(Path(args.agent_file).read_text(encoding="utf-8"))
    nonce = compute_bind_nonce(SLUG, args.account_id, agent["agent_id"])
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
    accepted = post_order(agent["api_key"], order_request)
    order = accepted.get("order")
    receipt = accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print(f"unexpected response: {str(accepted)[:300]}", file=sys.stderr)
        return 1
    if order.get("client_order_id") != nonce:
        print("venue echoed a different client_order_id", file=sys.stderr)
        return 1
    out_path = Path(args.out)
    out_path.write_text(
        json.dumps({"handle": agent["handle"], "order": order,
                    "receipt": receipt}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {out_path} handle=@{agent['handle']} nonce={nonce} "
          f"order_id={receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
