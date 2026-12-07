# Gold (XAUUSD) scalping bot — $200 dummy, one dashboard

A single autonomous bot: it replays gold M5 bars through a simulated broker,
scalps on its own, and records every trade's win/lose. **Dummy money only —
nothing here places a real order.**

```bash
python3 -m gold_bot --port 8080
# open http://localhost:8080
```

Needs Python 3.11+ only — standard library, nothing to install.
Tests: `pip install -r requirements-dev.txt && python -m pytest -q`.

## The bot

- **$200 dummy balance**, risking **1% ($2) per trade**, sized in ounces from
  the stop: `oz = balance × risk% / stop$` (capped at 2 oz).
- **Auto-scalp is ON by default**: the bot takes volume-confirmed setups
  rated ≥ 70% confidence, one position at a time, 2-bar cooldown after a
  close. You can switch it off and trade manually from the dashboard.
- **Exits**: half off at 1.5R, stop to breakeven, runner at 2.5R.
- **Weekend flat**: no entries from Friday 20:00 UTC, open positions closed
  at market — gold gaps over the weekend and a scalper never pays for it.
- **Daily loss limit**: after −3% on the day the bot stops for the day.
  Max 10 trades/day.
- **Pessimistic fills**: spread/2 + 0.05 slippage on entries, 0.10 on stops,
  gaps filled at the open.
- **Win/lose record**: every closed position is one trade (partial fills are
  legs of the same trade, so a T1-then-breakeven is one win, not a win plus
  a scratch). The dashboard shows W/L count, win rate, profit factor,
  expectancy and max drawdown live; trades persist to `data/trades.json`
  and export to CSV from the dashboard.

Press **⚡ Full backtest** to run the bot through the whole dataset at once,
or **▶ Play** to watch it scalp bar by bar. Keyboard: `space` = play/pause,
`→` = step.

## Autosync (server, every 15 minutes)

`scripts/autosync.sh` runs one cycle: **fetch → merge incoming → commit local
work → push (only if ahead) → restart the engine (only if the merge pulled
bot-relevant files)**. Everything is skipped when the tree is clean and in
sync, a lock keeps two cycles from overlapping, and merge conflicts abort
loudly instead of forcing anything.

```bash
bash scripts/autosync.sh   # run one cycle by hand any time
tail -f out/autosync.log   # or watch what it's doing (see out/)
```

The engine restart (`scripts/restart_engine.sh`) fires only when a merge
pulls `gold_bot/`, `data/*.csv`, or the restart helper itself; docs-only or
config-only syncs leave the running bot alone. Disable it with
`RESTART_ON_SYNC=0 bash scripts/autosync.sh`. Run the helper by hand any
time to bounce the bot; knobs are `GOLD_BOT_PORT` (default 8080) and
`GOLD_BOT_BALANCE` (default 200), logs in `out/engine.log`.

Two things to know:
- A restart flattens any open position and resets the in-memory ledger to
  $200 / 0W-0L. `data/trades.json` (gitignored) keeps appending, so the
  on-disk record survives; the dashboard restarts from scratch.
- Autosync pushes through whatever remote `origin` points at; use the SSH
  remote (`git remote set-url origin git@github.com:OWNER/REPO.git`) — plain
  HTTPS without a credential helper cannot push.

## The five entries (volume confirms, price decides)

All signals are decided at the **close** of a bar, with structural stops and
1.5R/2.5R targets:

1. **Value breakout / LVN drive** — close beyond VAH/VAL with rvol ≥ 1.25;
   bonus when a low-volume node sits beyond (fast travel).
2. **POC pullback** — trend pullback tags the POC inside value and closes
   back with rvol ≥ 1.0.
3. **VWAP reclaim** — close back over session VWAP after a dip, rvol ≥ 1.15.
4. **Volume climax reversal** — rvol ≥ 2.0 at a 20-bar extreme with an
   opposing close: fade the crowd.
5. **Value reversion** — >1 ATR beyond value on *fading* volume (rvol < 0.9):
   no conviction, fade back to the POC.

## Fresh data (no MT5)

```bash
# Yahoo Finance — no key: 5m for the last 5 days
python3 -m gold_bot.sources --source yahoo --symbol GC=F --interval 5m

# Stooq — no key: m5/m15/h1/d1 history as CSV
python3 -m gold_bot.sources --source stooq --symbol xauusd --interval m5

# anything else: drop an OHLCV CSV into data/ and point at it
python3 -m gold_bot --csv data/YOUR_FILE.csv
```

Both fetchers normalise into `time,open,high,low,close,tick_volume,spread`,
the one format the bot reads. Fetch failures raise `FeedError` with a plain
message; the local CSV keeps working regardless.

## Layout

- `gold_bot/engine.py` — the bot: simulated broker, risk rules, W/L record.
- `gold_bot/entries.py` — the 5 volume-confirmed setups + position sizing.
- `gold_bot/levels.py` — sessions (RTH 09:30–16:00 ET, overnight 18:00–09:30
  ET), volume profiles (POC/VAH/VAL/HVN/LVN), bias.
- `gold_bot/sources.py` — Yahoo/Stooq fetchers + CSV normaliser.
- `gold_bot/server.py` + `static/` — the one dashboard.
- `data/GOLD_M5.csv` — sample M5 bars (tick volume).
- `data/trades.json` — the recorded trades (written by the bot).

## Assumptions to confirm

- **Timezone:** CSV timestamps are treated as **UTC** (`SOURCE_TZ` in
  `levels.py`). If your broker/export clock differs (often UTC+2/+3),
  session boundaries shift — confirm before trusting session times.
- **Spread:** taken from the CSV `spread` column (points × 0.01); sources
  that don't provide it default to 0.30.
- **Volume:** tick volume is the proxy; profile price bin is 0.50 USD.

## Not yet

- Live prices on a schedule (run `sources.sync()` yourself for now).
- Any order placement. Live trading is much later, by explicit decision.
