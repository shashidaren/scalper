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

## Run on the Linux server (MT5 under Wine)

The `MetaTrader5` package talks to the terminal through the same Wine prefix, so
run a **Windows** Python inside that prefix. The guide then reads MT5 directly.
No EA bridge or HTTP ingest is needed. Steps (run as the user that owns MT5):

1. Install Windows Python 3.11 into the MT5 Wine prefix, for example:
   `wine python-3.11.9-amd64.exe /quiet InstallAllUsers=1 PrependPath=1`
2. `wine python -m pip install MetaTrader5 pandas numpy`
3. Start MT5 under Wine, log in, and add the gold symbol to Market Watch.
4. In the repo folder, create `.env` (see `.env.example`). Keep
   `GOLD_WEB_HOST=127.0.0.1`.
5. Run: `wine python -m gold_bot --web --port 8080`
6. View it from your own computer through an SSH tunnel:
   `ssh -L 8080:127.0.0.1:8080 <user>@<server>`, then open http://127.0.0.1:8080/

Terminal view on the same server: `wine python -m gold_bot`.

Check the server is ready (read-only, places no orders):
`WINEPREFIX=/path/to/mt5/prefix bash scripts/check_wine_mt5.sh`

The sandbox used to write this code cannot run Wine, so these steps are untested
until they are run on the server.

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
