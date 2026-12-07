# Gold (XAUUSD) scalping system — guide, entries, paper desk

Volume-first trade entries for gold, a visual playbook to learn them, and a
separate dummy-trading desk to practise on. **No MT5 anywhere**: prices come
from free normalised feeds (or any OHLCV CSV), and nothing here places a
live order.

| Piece | What it is | Run |
|---|---|---|
| **Guide** (`guide/`) | *The Gold Entry Playbook* — SVG diagrams of volume anatomy, the 5 setups, risk model, routine | open `guide/index.html` (or `python3 -m http.server 8081 --directory guide`) |
| **Entry engine** (`scalp_dash/entries.py`) | 5 volume-confirmed setups → entry / stop / 1.5R / 2.5R + confidence + reasons | library (used by the desk) |
| **Paper desk** (`paper_trading/`) | Separate dummy trading: bar-by-bar replay through a simulated broker, manual + auto entries, R-scored blotter, equity curve | `python3 -m paper_trading --port 8080` |
| **Data without MT5** (`scalp_dash/sources.py`) | Yahoo Finance (`GC=F`, `XAUUSD=X`) and Stooq (`xauusd`) → canonical CSV | `python3 -m scalp_dash.sources --source yahoo --interval 5m` |
| **Levels dashboard** (`scalp_dash/`) | Read-only M5 candles + session volume-profile levels (POC/VAH/VAL/HVN/LVN) | `python3 -m scalp_dash --port 8082` |

Needs Python 3.11+ only — standard library, nothing to install to run any of
it. Tests: `pip install -r requirements-dev.txt && python -m pytest -q`.

## Autosync (every 15 minutes)

`scripts/autosync.sh` performs one cycle: **fetch → merge incoming → commit
local work → push**, acting only when something actually changed (it skips
clean trees, stays quiet when up to date, aborts loudly on conflicts, and
locks so cycles never overlap). A background loop runs it every 15 minutes
and appends to `out/autosync.log`; run a cycle by hand any time:

```bash
bash scripts/autosync.sh
```

## Connect to gold without MT5

```bash
# Yahoo Finance — no key: 5m for the last 5 days (15m/1h/1d further back)
python3 -m scalp_dash.sources --source yahoo --symbol GC=F --interval 5m

# Stooq — no key: m5/m15/h1/d1 history as CSV
python3 -m scalp_dash.sources --source stooq --symbol xauusd --interval m5

# anything else: drop an OHLCV CSV into data/ and point at it
python3 -m paper_trading --csv data/YOUR_FILE.csv
```

Both fetchers normalise into `time,open,high,low,close,tick_volume,spread`,
so every consumer (dashboard, engine, desk) reads one format. Keyed/streaming
feeds later (OANDA practice, Twelve Data, Alpha Vantage) slot into
`sources.py` behind the same normaliser. Fetch failures raise `FeedError`
with a plain message; local CSVs keep working regardless.

## The five entries (volume confirms, price decides)

All signals are decided at the **close** of a bar, with structural stops and
1.5R/2.5R targets (half off at T1, stop to breakeven, runner at T2):

1. **Value breakout / LVN drive** — close beyond VAH/VAL with rvol ≥ 1.25;
   bonus when a low-volume node sits beyond (fast travel).
2. **POC pullback** — trend pullback tags the POC inside value and closes
   back with rvol ≥ 1.0.
3. **VWAP reclaim** — close back over session VWAP after a dip, rvol ≥ 1.15.
4. **Volume climax reversal** — rvol ≥ 2.0 at a 20-bar extreme with an
   opposing close: fade the crowd.
5. **Value reversion** — >1 ATR beyond value on *fading* volume (rvol < 0.9):
   no conviction, fade back to the POC.

`position_size(balance, risk_pct, stop_distance)` sizes in ounces from the
stop: `oz = balance × risk% / stop$` (e.g. $10k × 1% ÷ $5 = 20 oz).

## Paper desk (dummy trading, separate place)

```bash
python3 -m paper_trading --port 8080 --balance 10000 --risk 1
```

Replays `data/GOLD_M5.csv` bar by bar through a pessimistic simulated
broker (spread/2 + 0.05 slippage on entries, 0.10 on stops, gap fills at the
open). You drive it: **Play/Step/speed**, manual **Buy/Sell** with
suggested 1.5×ATR stop, one-click **Add entry** from any signal card, or
arm **auto-entry** to take setups ≥ 70% confidence. Every fill is scored in
R; the blotter shows how each trade closed (`stop / t1 / t2 / manual`), and
the equity curve + stats (win rate, profit factor, expectancy, max DD) are
computed live. Reset restarts the replay.

Keyboard: `space` = play/pause, `→` = step.

## Layout

- `guide/build_guide.py` — regenerates `guide/index.html` (all SVG
  coordinates computed, no CDN assets).
- `scalp_dash/sources.py` — Yahoo/Stooq fetchers + CSV normaliser.
- `scalp_dash/entries.py` — the entry engine (`signals_at`, `evaluate_window`,
  `position_size`).
- `scalp_dash/levels.py` — sessions (RTH 09:30–16:00 ET, overnight
  18:00–09:30 ET), profiles, bias (shared by dashboard + engine).
- `scalp_dash/feed.py`, `scalp_dash/server.py`, `scalp_dash/static/` —
  read-only levels dashboard.
- `paper_trading/engine.py` — simulated broker; `paper_trading/server.py` +
  `static/` — desk API and UI.
- `data/GOLD_M5.csv`, `data/GOLD_M1.csv` — sample M5/M1 bars (tick volume).
- `tests/` — sources, entries, paper-engine tests.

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
