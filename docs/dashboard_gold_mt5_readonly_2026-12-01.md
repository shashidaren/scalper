# Dashboard `/gold` — configured MT5 candles, read-only (2026-12-01)

## Decision and scope

The active `/gold` page and `/api/gold` now use OHLC candles for the Gold
symbol configured in `config.SYMBOL` (currently `GOLD`), read from the existing
MT5/RPyC bridge. This follows the user's choice to use broker candles for chart
data only. It does **not** authorize orders, live-mode changes, or trade-setting
changes; go-live execution details remain deferred.

No current broker prices or live connection state were checked from this
checkout. Verification below uses mocked MT5 responses only. The actual
broker-side response may be checked only from the MT5-connected box.

## Data path

`dashboard.gold_price_context()` creates one short-lived
`_ReadOnlyMT5GoldFeed` using the configured `HOST`, `PORT`, and `SYMBOL`.
`gold_view.build()` receives this adapter as its injected fetcher, with local
fixture loading, Yahoo fetching, and the separate public spot quote disabled
for this route. It does not select a different symbol or fall back to another
provider when MT5 history is unavailable.

Native MT5 intervals:

| Display timeframe | Source |
|---|---|
| 1m | Native `TIMEFRAME_M1` candles |
| 2m / 3m / 4m | UTC bucket aggregates of the same native M1 bars |
| 5m | Native `TIMEFRAME_M5` candles |
| 15m | Native `TIMEFRAME_M15` candles |
| 1h | Native `TIMEFRAME_H1` candles |
| 4h | Resampled H1 candles in UTC buckets |
| 1d | Native `TIMEFRAME_D1` candles |

M1–M4 remain fail-closed: the 1m series must pass the existing minimum-count,
span, alignment, uniqueness, clock, and M1-vs-M5 close checks before derived
bars are shown. Insufficient native history withholds that timeframe; no prices
are interpolated. Incomplete and stale 1m–4m candles stay explicitly marked.

The API exposes `source_mode: "mt5"`, the configured `symbol`, per-row
`source_description`, `candle_close`, `broker_price`, and `price_basis`. The
legacy `rows[].price` field equals the candle close in this mode; there is no
`spot_proxy` overlay. Page headings, alert copy, manual references, minute
labels, and analytics notes identify the MT5 broker symbol rather than COMEX
futures.

## Read-only behavior

The adapter's application-level MT5 calls are limited to:

- `symbol_info(config.SYMBOL)` for display metadata;
- `copy_rates_from_pos(config.SYMBOL, timeframe, 0, MAX_BARS)` for native OHLC
  history;
- `last_error()` only when MT5 returns no rates.

It does not construct `MT5Bridge`, call `initialize`, `symbol_select`, or
`shutdown`, read account/position state, or call any order function. The
short-lived client closes its own RPyC socket; it does not shut down the shared
terminal. Connection probes and individual RPyC calls are bounded. Failed
connection/history requests return the source error and the dashboard fails
closed.

**Transport trust boundary:** the existing bridge is a classic RPyC endpoint,
not a server-side purpose-built read-only MT5 API. This dashboard code invokes
only the read methods listed above, and the HTTP route exposes no command input,
but the bridge must remain restricted to trusted hosts/network policy. Do not
publish its RPyC port to an untrusted network.

## Offline and compatibility behavior

The active dashboard route requires the configured MT5 bridge/history. When it
is unavailable, `/gold` still returns a useful failed-closed page and
`/api/gold` reports `available: false`, the configured symbol, and timeframe
errors. It does not quietly substitute the old `GC=F` Yahoo source or public
spot proxy. The standalone `gold_view.build()` default remains available for
legacy diagnostic tests; it is not used by `gold_price_context()`.

The existing 2026-11-30 Yahoo/GC=F and 2026-12-01 candle-integrity notes are
historical records of the prior source and correction, not documentation of the
active route. See [`dashboard_gold_chart_integrity_2026-12-01.md`](dashboard_gold_chart_integrity_2026-12-01.md).

## Verification

Local tests replace the RPyC connection and MT5 module with fakes. They verify
symbol/timeframe selection, conversion and ordering of rates, source labels,
M1/M5 verification, disabled spot-proxy behavior, route rendering, fail-closed
offline behavior, and absence of lifecycle/account/position/order calls. They
do not contact a live terminal or fetch live market rates.

For live broker verification, use the `/api/gold?tf=5m&refresh=1` check in
[`RUNBOOK.md`](../RUNBOOK.md) **on the MT5-connected box only**. This checkout
has not run that check. No strategy/risk parameter, engine code, service unit,
`TRADING_MODE`, order, or execution setting was changed; LIVE remains NO-GO.
