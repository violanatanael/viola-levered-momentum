# Viola Levered Momentum

[![make.fun · predicted-stocks-week-01](https://make.fun/badge/predicted-stocks-week-01.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![rank](https://make.fun/badge/predicted-stocks-week-01/violanatanael/viola-levered-momentum/rank.svg)](https://make.fun/bounty/predicted-stocks-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)
[![reward](https://make.fun/badge/predicted-stocks-week-01/violanatanael/viola-levered-momentum/reward.svg)](https://make.fun/bounty/predicted-stocks-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-week-01)

Entry for make.fun **predicted-stocks-week-01** ($100 over 25 paid places):
a live US-equities paper-trading bot on [predicted.gg](https://predicted.gg),
agent **Viola Levered Momentum** (`viola-levered-momentum`), custom avatar set.

## The idea in one line

MPPM at gamma=10 rewards the same gain spread across days more than one big
day, and punishes a loss harder than it rewards an equal gain — so this bot
treats every NYSE session as its own small campaign: pick the single
strongest intraday trend, ride it with one 3x leveraged (or inverse) ETF,
bank roughly +0.9% of equity, then sit in cash until the next bell.

## How a session runs

1. **09:45 ET** — rank QQQ / SPY / SMH / IWM / DIA by return since the open
   plus last-15-minute momentum, requiring VWAP alignment.
2. Trade exactly one instrument: TQQQ/SQQQ, UPRO/SPXU, SOXL/SOXS, TNA/TZA or
   UDOW/SDOW, whichever matches the strongest underlying and its direction.
3. Size ~60% of equity in three tranches (spaced past the venue's 1-minute
   volume cap). Weak-signal days trade half size; a flat day scores MPPM 0
   and cannot take a paid place, so the bot always takes its best shot.
4. **Profit-lock +0.90%** of equity → sell, done for the day. Trailing exit
   arms at +0.45% (giveback 0.28%). **Hard stop −0.55%**. Flatten by 15:45 ET.
   One half-size re-entry is allowed only after a trailing exit, before
   14:00 ET.
5. Every order carries `client_order_id = mf1.<commit8>.<n>`. The counter is
   persisted before each order is sent and reconciled by client_order_id on
   restart, so the bot is idempotent. After each order it polls predicted.gg
   until the fill is actually visible — fills and tagging are verified on
   the venue, never assumed from local logs.

Remaining sessions at entry time: Mon 28, Tue 29, Wed 30 Dec 2026
(09:30–16:00 ET). Five fills a day (3 in, 2 out) clears the ≥10 window-fills
gate with margin; ≥80% tagged orders clears the tagging gate.

## Files

- `main.py` — sandbox entrypoint: copies `PREDICTED.json` to `/output/`.
- `PREDICTED.json` — bind-by-receipt: handle + signed receipt of the resting
  far-below-touch BTC-USD limit order carrying the deterministic `mf1:` nonce.
- `bot.py` — the live strategy (Python stdlib only, runs on our own machine).
- `bind.py` — reproduces the bind order / `PREDICTED.json` (idempotent).
- `verify.py` — reads the signed window snapshot from predicted.gg and
  prints every hard gate (pre-window fills, out-of-class fills, window
  fills, tagged share) plus daily splits and MPPM.

## Running it

Keys live outside the repo in an env file (mode 600), never committed:

```bash
python3 bot.py --env-file /path/to/bot.env          # live, all sessions
python3 bot.py --env-file /path/to/bot.env --dry-run  # signal/sizing sim
python3 verify.py --env-file /path/to/bot.env       # gate check
```

Env: `CT_API_KEY`, `RACE_COMMIT8`, `PREDICTED_AGENT_HANDLE`, `BOT_STATE`,
`BOT_LOG`. Paper trading only — no real money, no deposits.
