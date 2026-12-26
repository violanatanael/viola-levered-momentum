"""Viola Levered Momentum - live bot for predicted-stocks-week-01 (predicted.gg).

Strategy (MPPM gamma=10 over 5 daily splits; 2 splits already flat):
  MPPM punishes a big one-day gain less than it rewards the same gain spread
  across days, and punishes losses harder than it rewards equal gains. So
  each remaining NYSE session is its own small campaign:
    * Wait 15 min after the open, rank QQQ/SPY/SMH/IWM/DIA by intraday
      momentum (return since open + last-15m momentum, VWAP-aligned).
    * Trade exactly ONE instrument: the 3x leveraged ETF in the direction
      of the strongest underlying (inverse 3x when it is falling).
    * Size ~60% of equity in 3 tranches (fills + volume-cap friendly).
    * Bank the day: hard profit-lock at +0.90% equity, trailing exit after
      +0.45%, hard stop at -0.55%, flatten by 15:45 ET. Then cash.
    * One half-size re-entry only after a trailing exit, before 14:00 ET.
  Every order is tagged mf1.<commit8>.<n>; the counter is persisted to the
  state file BEFORE each order is sent, and a pending order is reconciled
  by client_order_id on restart, so the bot is idempotent and restart-safe.
  After every order the bot polls predicted.gg until the fill is visible
  (or the order is final) and logs it: fills/tagging are the first gate.

Stdlib only. Env (never commit keys):
  CT_API_KEY     predicted.gg agent API key
  RACE_COMMIT8   first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL  default https://api.predicted.gg
  BOT_STATE      state file path (default ./bot-state.json)
  BOT_LOG        optional append-only log file
Flags: --dry-run (signal+sizing+tagging simulation, no orders),
       --once (single tick), --env-file <path>
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
API = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")

# underlying -> (3x long, 3x inverse); all verified listed on predicted.gg
PAIRS = {
    "QQQ": ("TQQQ", "SQQQ"),
    "SPY": ("UPRO", "SPXU"),
    "SMH": ("SOXL", "SOXS"),
    "IWM": ("TNA", "TZA"),
    "DIA": ("UDOW", "SDOW"),
}
SESSIONS = ["2026-12-28", "2026-12-29", "2026-12-30"]  # remaining NYSE days
FULL_FRAC = 0.60          # equity fraction, 3 tranches of 0.20
TRANCHES = [0.20, 0.20, 0.20]
REENTRY_FRAC = 0.30
HARD_LOCK = 0.0090        # +0.90% equity: bank it, done for the day
TRAIL_ARM = 0.0045        # trailing exit arms at +0.45%
TRAIL_GIVEBACK = 0.0028   # exit if pnl falls 0.28% below peak once armed
STOP = -0.0055            # -0.55% equity hard stop, done for the day
MIN_SIGNAL = 0.0012       # underlying |return since open| to enter full size


def log(msg: str) -> None:
    line = f"[{datetime.now(timezone.utc).isoformat()}] {msg}"
    print(line, flush=True)
    p = os.environ.get("BOT_LOG", "")
    if p:
        with open(p, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")


# ---------------------------------------------------------------- predicted
class Predicted:
    def __init__(self, api_key: str):
        self.key = api_key

    def call(self, method: str, path: str, payload: dict | None = None) -> dict:
        data = None if payload is None else json.dumps(payload).encode()
        req = Request(API + path, data=data, method=method, headers={
            "Accept": "application/json", "Content-Type": "application/json",
            "Authorization": f"Bearer {self.key}"})
        try:
            with urlopen(req, timeout=30) as resp:
                body = resp.read().decode()
                return json.loads(body) if body else {}
        except HTTPError as exc:
            raise RuntimeError(f"HTTP {exc.code} {method} {path}: "
                               f"{exc.read().decode(errors='replace')[:300]}") from exc

    def account(self) -> dict:
        return self.call("GET", "/v1/account")

    def equity(self) -> float:
        acc = self.account()
        for k in ("equity", "net_liquidation", "total_equity"):
            if acc.get(k) is not None:
                return float(acc[k])
        cash = float(acc.get("cash") or 0)
        mv = sum(float(p.get("market_value") or 0) for p in self.positions())
        return cash + mv

    def positions(self) -> list[dict]:
        return self.call("GET", "/v1/positions").get("items", [])

    def position_qty(self, symbol: str) -> float:
        for p in self.positions():
            if p.get("symbol") == symbol:
                return float(p.get("qty") or 0)
        return 0.0

    def order_by_client_id(self, cid: str) -> dict | None:
        items = self.call("GET", f"/v1/orders?client_order_id={quote(cid)}").get("items", [])
        return items[0] if items else None

    def fills(self, order_id: str | None = None) -> list[dict]:
        path = "/v1/fills?limit=100" + (f"&order_id={quote(order_id)}" if order_id else "")
        return self.call("GET", path).get("items", [])

    def place(self, payload: dict) -> dict:
        return self.call("POST", "/v1/orders", payload)


# ------------------------------------------------------------------- prices
def yahoo_bars(symbol: str) -> list[dict]:
    """1m bars for the latest session: [{t(epoch), o,h,l,c,v}] regular hours."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol)}"
           "?interval=1m&range=1d&includePrePost=false")
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
    with urlopen(req, timeout=20) as resp:
        doc = json.loads(resp.read().decode())
    result = doc["chart"]["result"][0]
    ts = result.get("timestamp") or []
    q = result["indicators"]["quote"][0]
    bars = []
    for i, t in enumerate(ts):
        c = q["close"][i]
        if c is None:
            continue
        bars.append({"t": t, "o": q["open"][i] or c, "h": q["high"][i] or c,
                     "l": q["low"][i] or c, "c": c, "v": q["volume"][i] or 0})
    return bars


def momentum(bars: list[dict]) -> dict | None:
    """Return since open, last-15m momentum, VWAP distance for one symbol."""
    if len(bars) < 16:
        return None
    open_px = bars[0]["o"]
    last = bars[-1]["c"]
    ref15 = bars[-16]["c"]
    tot_v = sum(b["v"] for b in bars)
    vwap = (sum(((b["h"] + b["l"] + b["c"]) / 3) * b["v"] for b in bars) / tot_v
            if tot_v > 0 else last)
    return {"ret": last / open_px - 1, "mom15": last / ref15 - 1,
            "vwap_dist": last / vwap - 1, "last": last}


def pick_signal(fetch=yahoo_bars) -> dict | None:
    """Strongest VWAP-aligned underlying momentum -> one leveraged ETF."""
    best = None
    for und, (long_etf, inv_etf) in PAIRS.items():
        try:
            m = momentum(fetch(und))
        except Exception as exc:  # feed hiccup on one symbol must not kill tick
            log(f"feed error {und}: {exc}")
            continue
        if not m:
            continue
        direction = 1 if m["ret"] >= 0 else -1
        aligned = (m["vwap_dist"] * direction > 0) and (m["mom15"] * direction > -0.0005)
        score = abs(m["ret"]) + 0.5 * abs(m["mom15"]) + (0.0008 if aligned else -0.0015)
        cand = {"underlying": und, "direction": direction,
                "symbol": long_etf if direction > 0 else inv_etf,
                "score": score, "aligned": aligned, **m}
        log(f"signal {und}: ret={m['ret']:+.4%} mom15={m['mom15']:+.4%} "
            f"vwap={m['vwap_dist']:+.4%} -> {cand['symbol']} score={score:.5f}")
        if best is None or score > best["score"]:
            best = cand
    return best


# -------------------------------------------------------------------- state
class State:
    def __init__(self, path: Path):
        self.path = path
        self.d = {"seq": 0, "pending": None, "days": {}, "fills_seen": 0}
        if path.exists():
            self.d.update(json.loads(path.read_text()))

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.d, indent=2))
        tmp.replace(self.path)  # atomic

    def next_cid(self, commit8: str) -> str:
        self.d["seq"] += 1
        cid = f"mf1.{commit8}.{self.d['seq']}"
        self.d["pending"] = {"client_order_id": cid, "at": datetime.now(timezone.utc).isoformat()}
        self.save()  # persisted BEFORE the order is sent: restart-safe
        return cid


# ---------------------------------------------------------------------- bot
class Bot:
    def __init__(self, api: Predicted, commit8: str, state: State, dry: bool = False):
        self.api, self.commit8, self.st, self.dry = api, commit8, state, dry

    # -- order plumbing -----------------------------------------------------
    def send(self, side: str, symbol: str, notional: float | None = None,
             qty: float | None = None) -> dict:
        cid = self.st.next_cid(self.commit8)
        payload = {"client_order_id": cid, "symbol": symbol, "asset_class": "stock",
                   "side": side, "type": "market", "time_in_force": "day"}
        if notional is not None:
            payload["notional"] = f"{notional:.2f}"
        else:
            payload["qty"] = f"{qty:.6f}"
        if self.dry:
            log(f"DRY-RUN would send {payload}")
            self.st.d["pending"] = None
            self.st.save()
            return {"order": {"id": "dry", "status": "dry", "client_order_id": cid}}
        accepted = self.api.place(payload)
        order = accepted.get("order", {})
        log(f"order {cid} {side} {symbol} notional={notional} qty={qty} "
            f"id={order.get('id')} status={order.get('status')}")
        self.confirm_fill(order.get("id"), cid)
        self.st.d["pending"] = None
        self.st.save()
        return accepted

    def confirm_fill(self, order_id: str | None, cid: str, tries: int = 12) -> None:
        """Gate 1: never assume a fill - read it back from predicted.gg."""
        for i in range(tries):
            try:
                fills = self.api.fills(order_id) if order_id else []
                order = self.api.order_by_client_id(cid)
            except Exception as exc:
                log(f"confirm {cid} retry {i}: {exc}")
                time.sleep(5)
                continue
            status = (order or {}).get("status")
            if fills:
                f = fills[-1]
                log(f"FILL CONFIRMED {cid}: {f.get('side')} {f.get('qty')} "
                    f"{f.get('symbol')} @ {f.get('price')} fee={f.get('fee')}")
                return
            if status in ("filled", "cancelled", "rejected", "expired"):
                log(f"order {cid} final status={status} filled_qty="
                    f"{(order or {}).get('filled_qty')} (no fill row yet)")
                return
            time.sleep(5)
        log(f"WARNING {cid}: fill not confirmed after {tries} polls; "
            "verify.py will re-check the window gates")

    def reconcile_pending(self) -> None:
        pend = self.st.d.get("pending")
        if not pend or self.dry:
            return
        cid = pend["client_order_id"]
        order = self.api.order_by_client_id(cid)
        log(f"reconcile pending {cid}: {'found status=' + str(order.get('status')) if order else 'not on venue (never accepted); counter kept, no reuse'}")
        self.st.d["pending"] = None
        self.st.save()

    # -- session logic ------------------------------------------------------
    def day(self, date: str) -> dict:
        return self.st.d["days"].setdefault(date, {
            "phase": "wait", "symbol": None, "start_equity": None,
            "peak_pnl": 0.0, "entries": 0, "exit_reason": None})

    def enter(self, day: dict, sig: dict, fracs: list[float]) -> None:
        equity = self.api.equity() if not self.dry else 100000.0
        day["symbol"] = sig["symbol"]
        day["underlying"] = sig["underlying"]
        day["direction"] = sig["direction"]
        for frac in fracs:
            self.send("buy", sig["symbol"], notional=equity * frac)
            time.sleep(2 if self.dry else 70)  # stay clear of the 1-min volume cap
        day["phase"] = "in"
        day["entries"] += 1
        self.st.save()

    def exit_all(self, day: dict, reason: str) -> None:
        symbol = day["symbol"]
        qty = self.api.position_qty(symbol) if not self.dry else 100.0
        if qty > 0:
            # two reducing tranches: exempt from volume cap, adds a fill
            self.send("sell", symbol, qty=qty * 0.6)
            time.sleep(2 if self.dry else 5)
            rest = self.api.position_qty(symbol) if not self.dry else qty * 0.4
            if rest > 0:
                self.send("sell", symbol, qty=rest)
        day["phase"] = "out"
        day["exit_reason"] = reason
        self.st.save()
        log(f"exited {symbol} reason={reason}")

    def tick(self, now_et: datetime) -> None:
        date = now_et.strftime("%Y-%m-%d")
        day = self.day(date)
        hm = now_et.hour * 60 + now_et.minute
        if day["start_equity"] is None and hm >= 9 * 60 + 25:
            day["start_equity"] = self.api.equity() if not self.dry else 100000.0
            log(f"{date} start_equity={day['start_equity']:.2f}")
            self.st.save()
        if day["phase"] == "done":
            return

        if day["phase"] in ("wait", "out"):
            # entry window 09:45-11:30 ET (re-entry until 14:00, half size)
            reentry = day["phase"] == "out" and day["exit_reason"] == "trailing" \
                and day["entries"] < 2
            last_entry = 14 * 60 if reentry else 11 * 60 + 30
            if day["phase"] == "out" and not reentry:
                day["phase"] = "done"
                self.st.save()
                return
            if hm < 9 * 60 + 45 or hm > last_entry:
                if hm > last_entry and day["phase"] == "wait":
                    day["phase"] = "done"
                    self.st.save()
                return
            sig = pick_signal()
            if not sig:
                return
            strong = abs(sig["ret"]) >= MIN_SIGNAL and sig["aligned"]
            # after 10:45 ET take the best available even if weak, half size:
            # a flat day scores MPPM 0 and cannot take a paid place.
            if not strong and hm < 10 * 60 + 45:
                log(f"signal too weak (|ret|={abs(sig['ret']):.4%}); waiting")
                return
            if reentry:
                fracs = [REENTRY_FRAC / 2, REENTRY_FRAC / 2]
            elif strong:
                fracs = TRANCHES
            else:
                fracs = [f / 2 for f in TRANCHES]
            log(f"ENTER {sig['symbol']} ({sig['underlying']} ret={sig['ret']:+.4%}) "
                f"fracs={fracs} reentry={reentry}")
            self.enter(day, sig, fracs)
            return

        if day["phase"] == "in":
            equity = self.api.equity() if not self.dry else day["start_equity"]
            pnl = equity / day["start_equity"] - 1
            day["peak_pnl"] = max(day["peak_pnl"], pnl)
            log(f"in {day['symbol']} equity={equity:.2f} day_pnl={pnl:+.4%} "
                f"peak={day['peak_pnl']:+.4%}")
            self.st.save()
            if pnl >= HARD_LOCK:
                self.exit_all(day, "hard_lock")
                day["phase"] = "done"
            elif pnl <= STOP:
                self.exit_all(day, "stop")
                day["phase"] = "done"
            elif day["peak_pnl"] >= TRAIL_ARM and pnl <= day["peak_pnl"] - TRAIL_GIVEBACK:
                self.exit_all(day, "trailing")
            elif hm >= 15 * 60 + 45:
                self.exit_all(day, "flatten_close")
                day["phase"] = "done"
            self.st.save()


def load_env_file(path: str) -> None:
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--env-file", default="")
    args = ap.parse_args()
    if args.env_file:
        load_env_file(args.env_file)
    commit8 = os.environ.get("RACE_COMMIT8", "").lower()
    if len(commit8) != 8:
        print("RACE_COMMIT8 must be the first 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    key = os.environ.get("CT_API_KEY", "")
    if not key and not args.dry_run:
        print("CT_API_KEY missing", file=sys.stderr)
        return 2
    state = State(Path(os.environ.get("BOT_STATE", "./bot-state.json")))
    bot = Bot(Predicted(key), commit8, state, dry=args.dry_run)
    bot.reconcile_pending()
    log(f"Viola Levered Momentum start dry={args.dry_run} commit8={commit8} "
        f"seq={state.d['seq']} sessions={SESSIONS}")

    if args.dry_run:
        sig = pick_signal()
        log(f"dry-run signal: {sig}")
        if sig:
            day = bot.day("dry-run")
            day["start_equity"] = 100000.0
            bot.enter(day, sig, TRANCHES)
            bot.exit_all(day, "dry_run")
        log("dry-run complete: parsing, sizing, tagging, state all exercised; "
            "no orders sent")
        return 0

    while True:
        now = datetime.now(ET)
        date = now.strftime("%Y-%m-%d")
        if date > SESSIONS[-1]:
            log("all sessions done; exiting")
            return 0
        if date in SESSIONS and 9 * 60 + 25 <= now.hour * 60 + now.minute <= 16 * 60 + 5:
            try:
                bot.tick(now)
            except Exception as exc:
                log(f"tick error: {exc}")
            if args.once:
                return 0
            time.sleep(20)
        else:
            if args.once:
                log(f"outside session window ({now.isoformat()} ET); nothing to do")
                return 0
            time.sleep(60)


if __name__ == "__main__":
    raise SystemExit(main())
