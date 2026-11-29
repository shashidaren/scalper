# Dashboard Bitcoin-Only Price Movements Tab — 2026-11-29

Read-only Bitcoin-only (`BTC-USD`) price-movement tab (`/btc`, `/api/btc`; `/stocks` and `/bitcoin` redirect `307` -> `/btc`, and `/api/stocks` and `/api/bitcoin` serve the same Bitcoin-only JSON) on the shared dashboard (`:8088` Gold, `:8089` BTC), replacing the previous `/stocks` multi-ticker view.

## 1. Boundaries & Safety

- **Bitcoin-only reference**: tracks only `BTC-USD` price movements across timeframes, rolling windows, and UTC sessions — no equity indices, stocks, or macro ETFs.
- **Read-only**: never opens an MT5/RPyC connection, never reads or writes engine state (`logs/`, `btc/logs/`), never reads reserved XM research CSVs (`data/BTCUSD_*.csv`), never imports `config.py`, and never influences `TRADING_MODE`, `MAX_SPREAD_POINTS`, or automated execution. Public exchange quotes are not XM strategy-gate evidence.
- **Fail-closed offline**: if outbound endpoints are blocked, rate-limited, or timeout, `/btc` returns HTTP 200 with a clear feed notice and `available: false` — never fabricating prices or signals.
- **Restart isolation**: `btc_view.py` is classified alongside `scalp_view.py` as a **viewer** module in `deploy.sh` and `tools/autosync.sh`. Deploying changes to `btc_view.py`, `dashboard.py`, or `templates/btc_price.html` restarts only `scalper-dashboard` and `scalper-btc-dashboard` — never `scalper-bot` or `scalper-btc-bot`.

## 2. Features (`btc_view.py`, `templates/btc_price.html`)

- **Timeframes**: `5m`, `15m`, `1h` (default), `4h` (resampled from aligned `1h` UTC buckets or Kraken/Binance 4h), and `1D`, with 60s auto-refresh and manual `?refresh=1` cache bypass.
- **Rolling Price Movement Windows**: `1H`, `4H`, `24H`, `7D`, `30D`, and `90D` showing `%` change, `$` move, `Low – High` swing range, visual 24h range track bar, and current position inside the range.
- **UTC Trading Sessions (from `1h` bars)**: latest `Asia (00:00–08:00)`, `London/EU (08:00–13:00)`, `New York (13:00–21:00)`, and `Late/Roll (21:00–00:00)` price changes (`$` & `%`) and high–low ranges.
- **5-Minute Manual Trade Guide (`manual_5m` in `/btc` & `/api/btc`)**:
  - Strictly read-only manual reference built from public `BTC-USD` `5m` structure (`>= 20` bars required; fails closed otherwise) plus `15m` / `1h` confluence.
  - **Traffic-Light Readiness Status**: `BUY READY`, `WAIT FOR PULLBACK`, `WAIT FOR TRIGGER / RECLAIM`, `CAUTION — TIGHT ATR`, or `STAND ASIDE — BEARISH`.
  - **Dual 5m BUY Playbook**: computes both **Pullback Buy** (around `5m EMA(20)` support/reclaim, SL below 10-bar swing low `- 0.25×ATR` bounded to `1.5×–2.2× ATR(14)`) and **Breakout Buy** (above prior 20-bar high `+ 0.10×ATR`, SL below 5-bar/EMA20 structure bounded to `1.5×–2.0× ATR(14)`), with **`TP1` (`1.5R` + move SL to breakeven)**, **`TP2` (`2.5R`)**, `1R` milestone, and a visual `SL -> Entry -> TP1 -> TP2` price ladder.
  - **Bearish / Short Awareness**: when `5m` and higher timeframes (`15m`/`1h`) are bearish, surfaces a secondary **5m SELL (Short) Reference** (`tp2 < tp1 < be_trigger < entry < sl`) alongside the `STAND ASIDE — BEARISH` notice on longs.
  - **Confluence Gate, Spread Check & Client-Side Risk Preview**: 5-point `5m + 15m + 1h` checklist, `~$40` reference CFD spread vs `5m ATR(14)` drag check, and an interactive browser-side position size / spread / max-risk `$` calculator (default `0.01 BTC` lot, `$40` spread, `$5` max risk budget; zero server state).
  - **Browser Sound Alerts (Web Audio API, client-side)**:
    - Header toolbar inside the 5m Manual Trade Guide with `Alerts: OFF / ON` toggle, `Sound: ON / Muted` toggle, volume slider, `Test Sound` button (unlocks browser `AudioContext` on click), optional browser desktop `Notify` toggle (requests `Notification` permission only on user gesture), `Pin Levels` / `Clear Pin` controls, and `Check Now`.
    - Configurable triggers synthesized purely via Web Audio API oscillators (zero external audio files): upbeat two-tone chime (`A5 → E6`) on entering `BUY READY`, optional descending caution chime (`E5 → C5`) on entering `STAND ASIDE — BEARISH` (with active short reference), and optional `Entry / TP1 / SL` alerts (double ping on Primary Entry zone cross, ascending triad on watched `TP1` hit, low two-pulse warning on watched `SL` hit).
    - Persists preferences (`scalper_btc_manual_5m_alerts_v1`) and bounded deduplication history (`scalper_btc_manual_5m_alert_dedup_v1`) in `localStorage`, deduplicating fired alerts by `(last_bar_time, status, recommended_key)` (also exposed read-only via `manual_5m.alert.dedup_key` in `/api/btc`) so the same 5m candle never chimes repeatedly.
    - When `Alerts: ON`, pauses the 60s full-page refresh (the `<meta http-equiv="refresh">` tag is scoped inside `<noscript>` for JS-off fallback) and switches to a 60s background `/api/btc` poll that seamlessly updates the 5m Manual Trade Guide, spot price, and calculator in-place without revoking `AudioContext` autoplay permission.
- **Focused Timeframe Structure & Candle Anatomy**:
  - Pure-SVG trajectory chart (last 60 bars) with dashed yellow `EMA(20)` and dashed blue `EMA(50)` overlays.
  - `EMA(20/50/200)`, Wilder `RSI(14)` with `[46, 54]` chop deadband, `ATR(14)` (`$` and `%`) + `1.5×ATR` / `2.0×ATR` distances + trailing-50-bar volatility regime (`Expanding` / `Normal` / `Compressed`), `RVOL` vs 20-bar mean, ATR-normalized `-100..+100` score, latest candle anatomy (body/wick proportions & bias), transparent factor checklist, and newest-first table of the last 12 candles with `vs ATR` (`×ATR`) and candle type tags (`Impulse ↑`, `Impulse ↓`, `Bullish`, `Bearish`, `Doji`).
- **Multi-Timeframe Movement Matrix**: side-by-side comparison across `5m / 15m / 1h / 4h / 1D` with sparklines and overall alignment summary.
- **Data Sources & Caching**:
  - Optional local viewer CSV override directory `data/btc_view/` (`BTC-USD_<tf>.csv` or `<tf>.csv`).
  - Live public `BTC-USD` fetch via Yahoo Finance v8 chart JSON with Coinbase Exchange candles, Kraken public OHLC, and Binance public market-data (`data-api.binance.vision`) fallbacks, bounded 60s in-memory `BarCache` and bounded `ThreadPoolExecutor`.

## 3. Verification

- `python3 tests/test_btc_view.py` — stdlib-only unit checks (formatting, EMA/RSI/ATR math, candle anatomy, `1h->4h` resampling, Yahoo/Coinbase/Kraken parsers, rolling windows, UTC sessions, local CSV override, TTL cache, fail-closed offline).
- `tests/test_btc_route.py` — FastAPI `TestClient` route tests for `/btc`, `/api/btc`, `/stocks` redirect, `/api/stocks` compat JSON, nav link across tabs, Gold & BTC instances, offline fail-closed handling, and read-only guarantees on `LOG_DIR`.
- `tests/test_deploy_services.sh` — `btc_view_restarts_both_dashboards` confirms `btc_view.py` restarts only the two dashboard units.
