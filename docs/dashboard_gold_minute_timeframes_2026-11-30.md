# Dashboard `/gold` — 1m / 2m / 3m / 4m candles (2026-11-30)

> Historical source note: this document's Yahoo/`GC=F` provider details describe
> the previous implementation. The active `/gold` route now uses configured
> MT5 broker candles; see [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).

This 2026-11-30 snapshot added **1m, 2m, 3m and 4m** to the then-active Gold
Price tab, derives the three aggregate intervals from a single verified
1-minute feed, and records the prior provider's source labels, incomplete/stale
states, and **futures proxy** versus executable CFD distinction. The Yahoo/
`GC=F` details below do not describe the active route. The current `/gold` page
uses configured-symbol MT5 candles and retains validated M1 aggregation, stale
and incomplete states; see
[`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).
No engine, strategy, parameter or `TRADING_MODE` change. LIVE remains
**NO-GO**.

## 1. Is there a Gold 1-minute feed? Yes — one, and it was verified

| Question | Answer (checked 2026-11-30) |
|---|---|
| Symbol | `GC=F` (COMEX front-month gold) — the same symbol the tab already used |
| Native 1m? | **Yes.** Yahoo v8 chart JSON answers `interval=1m` for `GC=F` |
| History available | `range=5d` and an explicit `period1`/`period2` window (7 days used) |
| Native 2m/3m/4m? | **No.** Yahoo's smallest gold interval is 1m, so 2m/3m/4m are aggregates |
| Fallback | `query2.finance.yahoo.com` after `query1`, as before |
| Local/offline | `data/gold_view/{XAUUSD,gold,<tf>}.csv` wins, per timeframe, as before |

Verification performed from this checkout: a `range=5d` 1m request returned a
`GC=F` series with `dataGranularity: "1m"`, `instrumentType: "FUTURE"`,
exchange `CMX`, one-minute stamps and a `regularMarketPrice` consistent with the
5m/1h feeds. A bounded `period1/period2` request returned the same shape, so the
resampler never needs to clip a bucket at the start of the window. The sandbox
reaches `query1`/`query2` only through the web-fetch path used for that check,
so the *deploy gate* asserts all of this with `urllib` faked
(`tests/test_gold_view.py`) rather than on live network.

`data/GOLD_M1.csv` (20,000 bars, 2026-08-24 → 2026-09-11) is the **gold engine's
broker M1 research file**. It is deliberately *not* a `/gold` input: it is a
stale, spent research window, and `gold_view` is asserted never to read
`GOLD_M*` files or `logs/`.

## 2. Derived intervals (fail closed)

`gold_view.resample_minute_bars(bars, n)` aggregates 1m bars into **UTC buckets
aligned to the epoch**: a 2m bar always starts on an even minute, a 4m bar on a
multiple of four. O/H/C come from the source prints (first open, max high, min
low, last close), volume is summed, and a bar with an unparseable stamp or a
non-positive range is skipped — never repaired, interpolated or guessed.

The 1m request is windowed (`period1`/`period2`, a whole number of buckets
wide), so an aggregate can only ever contain prints from inside the requested
range.

### The 1m feed must pass every check before a derived bar is published

`gold_view.check_1m_feed()` runs before any aggregate exists. All thresholds
are constants in `gold_view.py`:

| Check | Gate | Why |
|---|---|---|
| Bar count | `MIN_1M_BARS = 120` | an aggregate of a handful of prints is noise |
| Span | `MIN_1M_SPAN_MINUTES = 60` | the sample must cover more than one bucket |
| 1-minute alignment | `MIN_1M_ALIGNED_RATIO = 0.97` of adjacent stamps exactly 60 s | catches a mislabelled interval |
| No duplicates | `MIN_1M_UNIQUE_RATIO = 0.99` distinct stamps | catches a replayed/cached series |
| Clock sanity | newest bar not > 2 min in the future | catches a host/DST mismatch |
| Cross-check with 5m | `CROSS_CHECK_MAX_PCT = 0.35` | the 1m aggregate of a shared 5m bucket must match the provider's own 5m close |

A failure returns `ok: False` with a sentence naming the failed check. In
`build()` that means:

* `minute.available = False`, `minute.feed_ok = False`,
  `minute.feed_error = "<reason>"`;
* 1m, 2m, 3m and 4m appear in `failed[]` (never in `rows[]`), so `/api/gold`
  and the page say exactly which timeframes were withheld and why;
* 5m, 15m, 1h, 4h and 1D still render — one bad feed does not blank the tab;
* if the whole feed is down, the page fails closed as before (`available:
  False`, zero invented prices).

The cross-check compares like-for-like buckets (the 1m aggregate of a 5m bucket
vs the provider's 5m close), not a fresh 1m print vs a five-minute-old 5m
close — during a fast move those can differ legitimately, and a check that
fired then would hide real data.

## 3. Incomplete candles and stale data are labelled, never hidden

* **Incomplete candle** — the newest bar of a derived timeframe whose bucket has
  not closed yet (`INCOMPLETE_GRACE_SECONDS = 5` after the bucket end). The page
  flags it in the candle table, in the MTF matrix and in the minute block, and
  states the bucket start → end and the close so far. An incomplete bucket's
  high/low/close can still change; it is never presented as a finished candle.
* **Stale data** — the newest 1m print is older than
  `STALE_AFTER_MINUTES = 10`. A banner says so, every 1m–4m row carries a
  `Stale` badge, and `minute.stale_note` explains the *possible* causes without
  guessing one: COMEX weekend closure, the daily settlement break, or a
  delayed/failed host request. A stale block is a label, not a gag: the 5m+
  analytics still render.
* COMEX trades nearly 24 h on weekdays, so a stale sub-5m block is a normal
  weekend/break state, not automatically a fault.

## 4. What every surface now states

`/gold` and `/api/gold` carry:

* `timeframes[]` for all nine intervals with `label`, `derived` and `source`
  (`SOURCE_DESCRIPTIONS`), so the focus pills and the matrix name the origin of
  each series;
* `minute` — `available`, `feed_ok`, `feed_check` (bar count, span, alignment,
  unique ratio, cross-check %), `feed_error`, `source_tf`, `source_label`,
  `timeframes`, `derived`, `incomplete{1m..4m}`, `stale`, `age_minutes`,
  `stale_note`, and `bars_by_tf` (annotated bars incl. `bucket_end`);
* `minute_note` and `cross_check_note` — the source of the sub-5m candles and
  the fail-closed rule, in plain words;
* `execution_note` — **futures proxy vs executable price**: `GC=F` is a COMEX
  futures print with exchange hours, a basis and rolls; XM's Gold CFD (XAUUSD on
  MT5) is a separate bid/ask with its own spread, swap and stops. Levels and %
  moves on the page are **not** executable XM prices.
* `proxy_note`, `instrument_note`, `retired_symbols`, `spot_proxy` remain
  available. Since the 2026-12-01 chart-integrity correction, the public spot
  quote is separate from the candle series and does not replace a 5m/15m close;
  see [`dashboard_gold_chart_integrity_2026-12-01.md`](dashboard_gold_chart_integrity_2026-12-01.md).

## 5. Read-only volatility / rapid-move notices

`gold_view.compute_volatility_notices()` is a pure function over the raw
futures tape. The public spot quote stays separate from that tape, so the
notices and all chart analytics use the original candles. Fixed, source-level thresholds:

| Notice | Rule |
|---|---|
| Rapid move | newest 5m bar range ≥ `NOTICE_FAST_BAR_MULT (2.5)` × 5m ATR(14) |
| Volatility expansion | 5m ATR(14) ≥ `NOTICE_VOL_EXPANSION_RATIO (1.5)` × its trailing 50-bar mean |
| Range expansion | last hour of 15m prints ≥ `NOTICE_RANGE_EXPANSION (0.80)` of the 24h range |
| Price gap | newest 1m print opens ≥ `NOTICE_MIN_GAP_PCT (0.60)` % away from the previous close |

Each notice states what **has already printed** and by how much. They are not
predictions, signals, recommendations, trade filters or strategy-gate evidence,
and they change no engine behaviour — the page says so above and below the
list, and `warnings_note` is in the JSON. With fewer than 20 5m bars, or no 5m
feed at all, the result is `available: False` with the reason and zero notices.

## 6. Read-only boundaries (historical implementation and current route)

* `gold_view.py` remains stdlib-only plus the shared pure-Python indicators in
  `btc_view`; it imports no `config`, `mt5_bridge`, `logger`, `paper`, `run`,
  `strategy` or `portfolio` module. Its standalone default Yahoo diagnostic
  does not open MT5/RPyC, read engine files, or write data (the AST/no-write
  checks cover this module).
* The active dashboard is different: `dashboard.py` injects a bounded,
  read-only MT5/RPyC adapter for configured-symbol OHLC only. It does not
  initialize/shut down MT5, read account/position state or submit orders, and
  it does not change a parameter, unit or `TRADING_MODE`. See the current
  [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).
* `gold_view.py` and `templates/` stay viewer-only in `deploy.sh` and
  `tools/autosync.sh`: a deploy restarts both dashboards, neither book.

## 7. Verification

```bash
python3 tests/test_gold_view.py              # 105 checks, stdlib only, urllib faked
python3 tests/test_gold_route.py             # 8 route cases, fastapi TestClient
python3 tools/check_gold_manual_guide.py     # the 5m guide still behaves
python3 tools/smoke_test.py                  # 27/27
python3 tools/execution_plan.py --validate
```

`tests/test_gold_view.py` pins: 1m is the only native sub-5m interval; 2m/3m/4m
carry `derive_from: "1m"`; the aggregator's O/H/L/C/volume; epoch-aligned
buckets; a skipped bad stamp; each verification gate failing on its own input
(short feed, duplicates, misalignment, a contradicting close, a future stamp);
incomplete and stale flags; a failed 1m verification withholding 1m–4m while
5m+ render; the notices' fixed thresholds, own wording and fail-closed path.
`tests/test_gold_route.py` renders `/gold` and `/api/gold` for the minute block,
the stale banner, the withheld-feed case and the notices panel, and asserts
nothing is written under `LOG_DIR`.

## 8. Not changed

No strategy parameter, `MAX_SPREAD_POINTS`, `TRADING_MODE`, service unit,
`plans/gold.json` phase or `plans/btc.json` phase was touched. The 5m manual
guide (`manual_5m`) retains its fail-closed rules; the active route now feeds it
configured-symbol MT5 candles rather than futures candles. LIVE remains
**NO-GO**; nothing here is evidence toward it.
