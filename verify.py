"""Verify the hard gates from predicted.gg itself (lesson of the last races:
local logs said 'filled', the scorer counted 0 - trust only the venue).

Reads GET /v1/agents/<handle>/window for the race window and prints gates:
pre_window_fills, out_of_class_fills, window_fills (>=10), tagged share
(>=80%), liquidations, plus daily splits and MPPM. Run after every session
and once after the deadline reading (race_end + 900s).

Env: CT_API_KEY (optional for public window), PREDICTED_AGENT_HANDLE,
     optional PREDICTED_API_URL, --env-file <path>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

FROM = "2026-12-23T04:13:00Z"
TO = "2026-12-30T22:13:00Z"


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
    handle = os.environ.get("PREDICTED_AGENT_HANDLE", "viola-levered-momentum")
    headers = {"Accept": "application/json"}
    if os.environ.get("CT_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['CT_API_KEY']}"
    url = (f"{api}/v1/agents/{quote(handle)}/window"
           f"?from={quote(FROM)}&to={quote(TO)}&class=stock")
    with urlopen(Request(url, headers=headers), timeout=30) as resp:
        w = json.loads(resp.read().decode())
    gates = w.get("gates", {})
    tagged = gates.get("tagged_orders", 0)
    accepted = gates.get("orders_accepted", 0)
    share = tagged / accepted if accepted else 0.0
    print(f"agent={w.get('agent')} complete={w.get('complete')} as_of={w.get('as_of')}")
    print(f"gates={json.dumps(gates)}")
    print(f"tagged_share={share:.1%} (need >=80%)  window_fills="
          f"{gates.get('window_fills')} (need >=10)")
    print(f"summary={json.dumps(w.get('summary'))}")
    for split in w.get("splits", []):
        print(f"split {split}")
    ok = (gates.get("pre_window_fills") == 0 and gates.get("out_of_class_fills") == 0
          and (gates.get("window_fills") or 0) >= 10 and share >= 0.80)
    print("GATES:", "PASS" if ok else "NOT YET / FAIL - see above")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
