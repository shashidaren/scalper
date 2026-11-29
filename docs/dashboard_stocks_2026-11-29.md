# Dashboard Stocks Direction Tab — 2026-11-29

Read-only directional analysis tab (`/stocks`, `/api/stocks`) on the shared dashboard (`:8088` Gold, `:8089` BTC) to help gauge stock and macro ETF trend direction as a manual-trading reference.

## 1. Boundaries & Safety

- **Read-only reference**: never opens an MT5/RPyC connection, never reads or writes engine state (`logs/`, `btc/logs/`), never imports `config.py`, and never influences `TRADING_MODE` or automated execution.
- **Fail-closed offline**: if outbound HTTP endpoints are blocked, rate-limited, or timeout, `/stocks` returns HTTP 200 with a clear feed notice and `available: false` — never fabricating prices or signals.
- **Restart isolation**: `stocks_view.py` is classified alongside `scalp_view.py` as a **viewer** module in `deploy.sh` and `tools/autosync.sh`. Deploying changes to `stocks_view.py`, `dashboard.py`, or `templates/stocks.html` restarts only `scalper-dashboard` and `scalper-btc-dashboard` — never `scalper-bot` or `scalper-btc-bot`.

## 2. Features (`stocks_view.py`, `templates/stocks.html`)

- **Preset Watchlists & Custom Symbols**:
  - `core`: `SPY, QQQ, DIA, IWM, NVDA, AAPL, MSFT, TSLA, AMD, META, COIN, MSTR, GLD, UUP`
  - `indices`: `SPY, QQQ, DIA, IWM, ^VIX, TLT, GLD, UUP`
  - `tech`: `NVDA, AAPL, MSFT, AMZN, GOOGL, META, TSLA, AMD, AVGO, NFLX`
  - `macro`: `GLD, SLV, UUP, TLT, USO, COIN, MSTR, IBIT, XLE, XLF`
  - Custom ticker entry (`symbols=...`, validated against `^[A-Za-z0-9.\-^=]{1,16}$`, capped at 24 symbols, deduplicated) supporting US stocks, indices (`^VIX`), FX/macro ETFs, and exchange suffixes (e.g. `1155.KL`).
- **Timeframes**: `5m`, `15m`, `1h`, and `1d` (default `1d`), plus a manual `?refresh=1` cache bypass.
- **Directional Indicators & Score (`-100` to `+100`)**:
  - ATR-normalized EMA(20) distance & 5-bar slope, medium trend EMA(20)/EMA(50), long-term regime EMA(200) when >= 200 bars exist, Wilder RSI(14) with `[46, 54]` chop deadband, and 20-bar range position + 5-bar push weighted by box width.
  - Labels: `STRONG UP` (>= +55), `UPTREND` (+20..+54), `NEUTRAL` (-19..+19), `DOWNTREND` (-54..-20), `STRONG DOWN` (<= -55).
  - ATR(14) and `1.5×ATR` volatility reference distance + relative volume vs 20-bar mean (`RVOL`).
- **Multi-Timeframe (MTF) & Breadth**:
  - Watchlist breadth regime (`Broad Risk-On`, `Bullish Lean`, `Mixed / Rotational`, `Bearish Lean`, `Broad Risk-Off`), strongest/weakest movers, and `15m / 1h / 1D` alignment for the focused ticker.
  - Pure SVG mini sparklines in the scanner table and large price + dashed EMA(20) SVG chart in the breakdown card (no external JS/CDN).
- **Data Sources & Caching**:
  - Optional local CSV override directory `data/stocks/<SYMBOL>_<TF>.csv` (e.g. `SPY_1d.csv`) for offline/box data.
  - Live fetch via Yahoo Finance v8 chart JSON (`requests` or stdlib `urllib`) with Stooq daily CSV fallback for `1d`, bounded 120s in-memory `BarCache` (max 256 entries) and bounded `ThreadPoolExecutor`.

## 3. Verification

- `python3 tests/test_stocks_view.py` — 29/29 stdlib-only unit checks (symbol sanitization, indicator math, uptrend/downtrend/sideways chop classification, Yahoo/Stooq parsers, local CSV override, TTL cache, breadth & MTF, fail-closed offline).
- `tests/test_stocks_route.py` — FastAPI `TestClient` route tests for `/stocks`, `/api/stocks`, nav link across tabs, Gold & BTC instances, offline fail-closed handling, and read-only guarantees on `LOG_DIR`.
- `tests/test_deploy_services.sh` — `stocks_view_restarts_both_dashboards` confirms `stocks_view.py` restarts only the two dashboard units.
