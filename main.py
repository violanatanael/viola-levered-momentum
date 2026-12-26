"""Viola Levered Momentum sandbox entrypoint.

The live bot trades on our own machine; this offline program only hands
the signed predicted.gg bind receipt to the grader, exactly as the
predicted-stocks-week-01 rules ask. It validates the receipt shape
before copying so a truncated bind file fails loudly here instead of
scoring as a mystery invalid at the deadline reading.
"""

import json
import os
import sys
from pathlib import Path


def load_bind(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    handle = payload.get("handle")
    order = payload.get("order") or {}
    receipt = payload.get("receipt") or {}
    nonce = order.get("client_order_id") or ""
    if not handle or not nonce.startswith("mf1:"):
        raise ValueError("bind file lacks a handle or mf1: nonce")
    if not receipt:
        raise ValueError("bind file lacks the signed receipt")
    return payload


def main():
    root = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    out = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    source = root / "PREDICTED.json"
    try:
        payload = load_bind(source)
    except (OSError, ValueError) as exc:
        print(f"viola-levered-momentum: bad bind receipt: {exc}", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    target = out / "PREDICTED.json"
    target.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    nonce = payload["order"]["client_order_id"]
    print(f"viola-levered-momentum: {payload['handle']} bind {nonce[:12]}... copied")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
