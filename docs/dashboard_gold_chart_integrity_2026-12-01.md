# Dashboard `/gold` — keep spot quotes out of futures candles (historical snapshot, 2026-12-01)

> **Superseded for the active dashboard source:** a later 2026-12-01 follow-up
> switched `/gold` to read-only MT5 candles for configured `config.SYMBOL`
> (`GOLD`). This document records the preceding Yahoo/`GC=F` correction only.
> See [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).

## Finding

The dashboard's candle source is Yahoo Finance `GC=F` (COMEX front-month gold
futures), not the Gold scalper's XM `GOLD` / `XAUUSD` CFD feed. The timeframes
are produced as follows:

- `1m` is a Yahoo `GC=F` feed; `2m`/`3m`/`4m` are aggregated from those 1m
  candles, after the existing 1m validation gate;
- `5m`, `15m`, `1h`, and `1d` are native Yahoo `GC=F` candles;
- `4h` is resampled from Yahoo 1h candles.

The public quote from `api.gold-api.com` is an XAU spot reference and is not the
same instrument or price basis as COMEX futures or XM's executable bid/ask.
Previously, the dashboard applied that spot quote to the newest 5m close. That
changed the 5m candle used by the chart and indicators, while the other
timeframes stayed on the Yahoo futures feed. The result could make the 5m chart,
its moving averages, and rolling values disagree with the same provider's
unmodified candles and with neighboring timeframes.

## Correction

- `build()` now keeps the public spot quote separate and does not change any
  provider OHLC bars.
- All chart polylines, recent OHLC rows, indicators, and rolling windows are
  calculated from the original `GC=F` candles (including 5m).
- The page's selected-timeframe close and movement-matrix close use
  `futures_price`. `spot_proxy` is shown separately and remains explicitly
  identified as a public quote, not XM bid/ask.
- For backward compatibility, `rows[].price` can still carry the separate quote
  on the preferred available 5m/15m row. For non-local feeds, `futures_price`
  and `price_basis` identify the actual candle close; a local fixture instead
  reports its source in `price_basis` and leaves the close in `price`. Clients
  must check `price_basis` and prefer `futures_price` when it is present.
- `apply_spot_proxy()` remains an explicit opt-in helper for callers that
  deliberately need a synthetic labelled bar; `build()` does not call it.

This makes the dashboard internally consistent; it does **not** make the chart
an XM CFD chart. A price difference against the live Gold scalper can remain
because `GC=F`, XAU spot, and XM `GOLD`/`XAUUSD` are different feeds/instruments.

## Verification and limits

`tests/test_gold_view.py` passes its 105 hermetic checks. A direct mocked build
also confirms the chart's newest 5m OHLC close equals `futures_price` and is not
replaced by the public spot quote. The tests fake Yahoo and spot responses; this
checkout does not have the live dashboard/MT5 terminal, so it cannot verify a
current on-box quote or compare against XM's current candles.

This is viewer-only (`gold_view.py` and `templates/gold_price.html`). It does
not read or write engine state, research data, or logs; it changes no strategy
parameter, service, `TRADING_MODE`, spread gate, or execution-plan phase. LIVE
remains **NO-GO**.
