"""Bind-by-receipt for predicted-stocks-week-01.

Places one far-below-touch resting BTC-USD limit buy (24/7, never fills, so
out_of_class_fills stays 0) whose client_order_id is the deterministic nonce
  mf1: + base32(sha256("makefun predicted bind v1\\n" + slug + "\\n"
                        + makefun_account_id + "\\n" + agent_id))[:40]
and writes PREDICTED.json {handle, order, receipt} at the repo root.
Idempotent: re-running with the same inputs replays the same order.

Env: CT_API_KEY, MAKEFUN_ACCOUNT_ID, PREDICTED_AGENT_ID, PREDICTED_AGENT_HANDLE
     optional COMPETITION_SLUG (default predicted-stocks-week-01),
     PREDICTED_API_URL (default https://api.predicted.gg), --env-file <path>
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}".encode()
    enc = base64.b32encode(hashlib.sha256(preimage).digest()).decode().rstrip("=").lower()
    return f"mf1:{enc[:40]}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env-file", default="")
    args = ap.parse_args()
    if args.env_file:
        for line in Path(args.env_file).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    api = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
    key = os.environ["CT_API_KEY"]
    slug = os.environ.get("COMPETITION_SLUG", "predicted-stocks-week-01")
    nonce = bind_nonce(slug, os.environ["MAKEFUN_ACCOUNT_ID"],
                       os.environ["PREDICTED_AGENT_ID"])
    payload = {"client_order_id": nonce, "symbol": "BTC-USD",
               "asset_class": "crypto", "side": "buy", "type": "limit",
               "qty": "0.0001", "limit_price": "1", "time_in_force": "gtc"}
    req = Request(api + "/v1/orders", data=json.dumps(payload).encode(), method="POST",
                  headers={"Accept": "application/json",
                           "Content-Type": "application/json",
                           "Authorization": f"Bearer {key}"})
    try:
        with urlopen(req, timeout=30) as resp:
            accepted = json.loads(resp.read().decode())
    except HTTPError as exc:
        print(f"HTTP {exc.code}: {exc.read().decode(errors='replace')[:400]}",
              file=sys.stderr)
        return 1
    out = Path(__file__).parent / "PREDICTED.json"
    out.write_text(json.dumps({"handle": os.environ["PREDICTED_AGENT_HANDLE"],
                               "order": accepted["order"],
                               "receipt": accepted["receipt"]}, indent=2) + "\n")
    print(f"wrote {out} handle={os.environ['PREDICTED_AGENT_HANDLE']} nonce={nonce} "
          f"order={accepted['receipt'].get('order_id')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
