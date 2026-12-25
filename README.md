# GOLD (XAUUSD) read-only live trade guide

A read-only guide for gold that reads your **already-logged-in MT5 terminal**. It
shows a closed-bar guide: D1 bias, an H1 breakout check, a split-entry plan,
staged take-profit levels with a HOLD % state machine, and M1/M5 micro context.
There are two views of the same guide: a terminal screen and a dark-mode browser
dashboard.

It is **read-only**. It never places, modifies, or closes orders. It is a
reference tool, not financial advice. Read the plan levels as guidance only.

## Browser dashboard

```bash
python3 -m gold_bot --web        # http://127.0.0.1:8080/ (GOLD_WEB_HOST/PORT)
```

One HTML page (`gold_bot/templates/index.html`, inline CSS) polls `/api/state`
every 2-5 seconds and repaints in place: no meta refresh, no page reload, so the
chart keeps its zoom and scroll. TradingView Lightweight Charts 4.2.3 is vendored
at `gold_bot/static/lightweight-charts.standalone.production.js` and served from
the same origin; there is no CDN dependency. If the local library cannot
initialize, the page uses its built-in canvas chart.

What the page shows:

| Section | Contents |
|---|---|
| Header | `GOLD TRADE GUIDE`, `READ-ONLY` badge, live mid plus bid/ask, spread in points **and** dollars (amber near the limit, red over it), MYT clock, countdown to the next H1 close, `LIVE`/`STALE` tick-age dot (stale over `GOLD_STALE_FEED_SECONDS`) |
| Entry window | Traffic light: `READY TO CHECK` (green, first `GOLD_ENTRY_WINDOW_SECONDS` after an H1 close), `WAIT (mid-candle)` (amber), `AVOID` (red: high spread, stale feed, news lock, market closed). Session pill (`ASIAN`, `LONDON`, `LONDON-NY OVERLAP`, `NY LATE / ROLLOVER`, `MARKET CLOSED`) and an optional `NEWS LOCK` badge |
| What to do now | `NO ACTIVE PLAN — Wait for H1 close`, or `HOLD 75% (TP1 Hit) · Next TP2: <price> ($<dist> away) · SL: <price>` |
| Price chart | Last `GOLD_CHART_BARS` closed candles (`start_pos=1`) on `GOLD_CHART_TF` (default `H1`) plus the forming candle (`start_pos=0`), the H1 baseline and band lines forward-filled onto those candles, plan price lines (`E1/E2/E3`, `SL / Invalidation`, `TP1-TP3` with the remaining HOLD %), and markers built from closed bars: `BUY`/`SELL`, `TP`, `TRIM`, `SL`/`EXIT` |
| Macro & signal | D1 bias and H1 signal pills, a lower-band/baseline/upper-band bar showing where the last closed H1 close sits, and Close/Baseline/ATR/RSI |
| Trade plan | HOLD % bar (100 → 75 → 56 → 42 → 0), aligned E1/E2/E3, invalidation, TP1-TP3 rows with hit state, and the last exit reason |
| Micro context | M1 and M5 trend pills with EMA/ATR, plus a warning when the micro trend opposes the D1 bias |
| Footer | Status line in MYT (including the "older setup ignored" note) and the read-only disclaimer |

### High-impact news windows

The guide cannot read an economic calendar by itself, so you keep a local list.
Copy `news_windows.example.json` to `news_windows.json` (git-ignored) and list
releases in UTC, or set `GOLD_NEWS_WINDOWS_UTC=2026-12-25T13:30Z,...`. A red lock
(within `GOLD_NEWS_RED_MINUTES`, default 15, before or after an event) turns the
entry window to `AVOID`; an amber warning starts `GOLD_NEWS_AMBER_BEFORE_MINUTES`
(default 60) before it. A malformed list is reported in the footer and never
stops the guide.

### Telegram BUY/SELL range alerts (optional, read-only)

Set in `.env` (never commit the token): `TELEGRAM_BOT_TOKEN` (from
`@BotFather`), `TELEGRAM_CHAT_ID`, `TELEGRAM_TIMEZONE` (default
`Asia/Kuala_Lumpur`) and `GOLD_TELEGRAM_ALERTS=1`, then restart the guide
(`python3 -m gold_bot --web`). The dashboard's background reader watches
each fresh snapshot and messages the chat **only when the confirmed ranges
change** — the Asian range locking with its BUY/SELL references (trigger,
SL ref, BE, TP1–TP3, D1 alignment), a London break or runner state, or the
active H1 plan ladder — deduplicated across the 2–5 s polls, and never on a
dead feed. These are notifications only: nothing here can place an order.
One-off messages (token + chat id set; works with alerts off):

```bash
python3 -m gold_bot.telegram_notify --test      # connection test
python3 -m gold_bot.telegram_notify --current   # send the ranges as they are now
python3 -m gold_bot.telegram_notify --test --dry-run   # print the message, send nothing
```

`/health` reports `telegram_alerts_enabled` / `telegram_configured`
(booleans only — never the token) so a server install can be checked with
`curl http://127.0.0.1:8080/health`.

Full reference — architecture, the `/api/state` contract, the colour rules, the
chart refresh mechanics, troubleshooting and the follow-up backlog:
**`docs/dashboard.md`**.

Read-only guarantees for the browser view: `gold_bot/web.py` exposes only `GET`
routes (`/`, the fixed `/static/lightweight-charts.standalone.production.js`
asset, `/api/state`, `/health`, `/favicon.ico`), imports no order function,
and the tests grep the package and the template for `order_send`, `order_check`,
`order_modify`, `positions_close` and `trade_request`. Spread, session, news and
tick-age values are timing labels only: they never change the H1 signal, the D1
bias gate, or the closed-bar (`start_pos=1`) rule.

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

Missing settings or MT5 problems show a clear message on screen (and a red
banner on the dashboard). The app never substitutes replay or CSV data.

## Run on the Linux server (MT5 under Wine)

The `MetaTrader5` package talks to the terminal through the same Wine prefix, so
run a **Windows** Python inside that prefix. The guide then reads MT5 directly.
No EA bridge or HTTP ingest is needed. Steps (run as the user that owns MT5):

1. Install Windows Python 3.11 into the MT5 Wine prefix, for example:
   `wine python-3.11.9-amd64.exe /quiet InstallAllUsers=1 PrependPath=1`
2. `wine python -m pip install MetaTrader5 pandas numpy`
3. Start MT5 under Wine, log in, and add the gold symbol to Market Watch.
4. In the repo folder, create `.env` (see `.env.example`). The default local
   setup keeps `GOLD_WEB_HOST=127.0.0.1` and `GOLD_WEB_PORT=8080`.
5. For a manual local run: `wine python -m gold_bot --web`.
6. View it through an SSH tunnel:
   `ssh -L 8080:127.0.0.1:8080 <user>@<server>`, then open
   http://127.0.0.1:8080/.

**Known MT5 server:** the guide is started by the existing `start-guide.sh`
wrapper under the `gold-guide.service` systemd unit, with
`WINEPREFIX=/root/.mt5`. Its `.env` binds `GOLD_WEB_HOST=192.168.0.148` and
`GOLD_WEB_PORT=8081`, so the dashboard is
http://192.168.0.148:8081/. Inspect or restart the service with
`sudo systemctl status gold-guide.service` and
`sudo systemctl restart gold-guide.service`; see `docs/dashboard.md` §2 for the
full commands and the LAN security note. Never commit that server's `.env`.

Terminal view on the same server: `wine python -m gold_bot` (with the same
`WINEPREFIX`).

Check the server is ready (read-only, places no orders). On the known server:
`WINEPREFIX=/root/.mt5 bash scripts/check_wine_mt5.sh`; for another prefix, set
`WINEPREFIX` to that prefix instead. The check searches the entire Wine prefix
for Windows `python.exe`, skipping venv launcher stubs (for example the
`Lib\venv\scripts\nt\python.exe` template shipped in every install, which
fails with "No pyvenv.cfg file" when run directly) so it selects a real
Python install instead.

The sandbox used to write this code cannot run Wine, so the Wine/systemd steps
still need to be run on the server.

## Docs

| Doc | Contents |
|---|---|
| `docs/dashboard.md` | Browser dashboard reference, `/api/state` contract, follow-ups |
| `docs/mt5-live-bridge.md` | Previous HTTP bridge / EA notes (reference only) |
| `docs/mt5-tick-export.md` | Historical tick and M5 export scripts |

## Tests

```bash
python -m pytest -q
```

Tests use synthetic OHLC data and a fake MT5 module, so they run without MT5.
`tests/test_web_dashboard.py` covers the `/api/state` payload, the entry-window
traffic light, session and news labels, the HTTP routes and the read-only greps.

## Layout

| File | Role |
|---|---|
| `gold_bot/config.py` | Every setting and indicator parameter, loaded from `.env` / env |
| `gold_bot/mt5_feed.py` | Read-only MT5 access: connect, tick, spread, closed and live bars |
| `gold_bot/signals.py` | Pure pandas/numpy logic: indicators, 3-check filter, ladder, TP state machine |
| `gold_bot/dashboard.py` | Terminal screen and refresh loop (MYT times), shared snapshots |
| `gold_bot/timing.py` | Session, market-hours and entry-window labels (display only) |
| `gold_bot/news_windows.py` | Local high-impact news windows (JSON file or env list) |
| `gold_bot/web_state.py` | Builds the `/api/state` JSON payload from one snapshot |
| `gold_bot/web.py` | Read-only HTTP server: page, fixed static asset, `/api/state`, `/health` |
| `gold_bot/templates/index.html` | The dashboard page (inline CSS, vendored chart script, canvas fallback) |
| `gold_bot/static/lightweight-charts.standalone.production.js` | Local Lightweight Charts 4.2.3 asset (Apache-2.0 license beside it) |
| `gold_bot/__main__.py` | Entry point for `python3 -m gold_bot` |
| `mt5/` | MT5 source files kept from the earlier version |
