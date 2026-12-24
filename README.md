# GOLD (XAUUSD) read-only live trade guide

A terminal dashboard that reads your **already-logged-in MT5 terminal** and shows
a closed-bar guide for gold: D1 bias, an H1 breakout check, a split-entry plan,
staged take-profit levels with a HOLD % state machine, and M1/M5 micro context.

It is **read-only**. It never places, modifies, or closes orders. It is a
reference tool, not financial advice. Read the plan levels as guidance only.

## Setup

1. Install Python 3.11+ and create a virtual environment.
2. `pip install -r requirements.txt`
3. On the Windows machine that runs MT5: `pip install MetaTrader5`
4. Copy `.env.example` to `.env` and set `GOLD_MT5_SYMBOL` to your broker's
   name for gold (for example `XAUUSD`). Set `MT5_SERVER_UTC_OFFSET_HOURS` to
   your broker's clock offset from UTC. Leave the login fields blank to use the
   terminal's current login.
5. Open MT5 and make sure the symbol is in Market Watch.

## Run

```bash
python3 -m gold_bot          # live screen, refreshes every GOLD_POLL_SECONDS
python3 -m gold_bot --once   # print one screen and exit
```

Missing settings or MT5 problems show a clear message on screen. The app
never substitutes replay or CSV data.

## Tests

```bash
python -m pytest -q
```

Tests use synthetic OHLC data and a fake MT5 module, so they run without MT5.

## Layout

| File | Role |
|---|---|
| `gold_bot/config.py` | Every setting and indicator parameter, loaded from `.env` / env |
| `gold_bot/mt5_feed.py` | Read-only MT5 access: connect, tick, spread, closed and live bars |
| `gold_bot/signals.py` | Pure pandas/numpy logic: indicators, 3-check filter, ladder, TP state machine |
| `gold_bot/dashboard.py` | Terminal screen and refresh loop (MYT times) |
| `gold_bot/__main__.py` | Entry point for `python3 -m gold_bot` |
| `mt5/` | MT5 source files kept from the earlier version |
