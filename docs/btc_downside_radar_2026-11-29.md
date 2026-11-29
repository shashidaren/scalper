# Early Downside Radar — detecting BTC weakness before the break (2026-11-29)

Follow-up to `docs/dashboard_btc_price_2026-11-29.md`. The question that
started it: *someone in a forum called a BTC drop and the drop happened almost
immediately — how do we detect that earlier?*

This note records what was built, what it can and cannot do, and why it was
built as a **read-only radar** rather than as a change to the books.

## 1. The honest starting point

A public post that front-runs a move is not tradable information:

- by the time a human reads it, the edge is in the price; the post's timing
  cannot be verified after the fact (forum callers delete the misses), so
  "he said it and it happened" is a **sample of one**, not a signal;
- chasing the *announcement* would mean trading a lagging source — worse than
  the 5m closed-bar lag the engine already has;
- any rule that tries to reproduce it has to be pre-registered and pass a cold
  OOS on XM bars (`AGENTS.md`), which cannot be done on the inspected BTC
  windows.

What *is* actionable is the tape that precedes a break. That already exists
in the public 5m candles — it is simply not what the shipped view was showing.
Before this change, the `/btc` tab only turned bearish through
`STAND ASIDE — BEARISH`, which requires the 5m close **already** under EMA20 in
a bearish 15m/1h stack: a confirmation, not a warning.

## 2. What was built

`btc_view.compute_downside_radar()` → published as `radar_5m` in `/api/btc`,
rendered as the **Early Downside Radar** panel on `/btc`, and embedded in
`manual_5m["radar"]`.

Six factors, weights fixed in source (`RADAR_WEIGHTS`, summing to 1.0):

| factor | weight | what it reads | why it leads |
|---|---|---|---|
| `distribution` | 0.20 | price stretched vs EMA20 (%ATR), position in the 20-bar range, stalled bars on the highs, where bars close in their ranges | when most sellers are already long, a drop needs no new news |
| `failed_push` | 0.20 | a poke ≥ 0.15×ATR above the prior 20-bar high that closes back under it, plus weak close location | a break that cannot hold is the first place a downtrend shows |
| `supply` | 0.20 | down-bar volume vs up-bar volume over 20 bars, close position in range | sellers hitting into strength is visible before price gives way |
| `momentum` | 0.20 | RSI(14) vs its 2h peak (divergence), RSI still falling, price still high | price making highs while momentum stalls is the classic pre-break tell |
| `squeeze` | 0.10 | ATR vs its 3h median, relative volume of the last 5 bars | thin books fall faster once a level gives |
| `structure` | 0.10 | 6-bar low vs prior 6-bar low, close vs EMA20 | **late** — it only fires after the move started, which is why it is 10 % |

Score = weighted mean → 0..100, mapped to five fixed levels
(`RADAR_WATCH_AT` 34, `RADAR_ELEVATED_AT` 55, `RADAR_HIGH_AT` 75,
`RADAR_CRITICAL_AT` 90).

Two explicit overrides on top of the weighted score:

- **break in progress** (price under the 12-bar swing low *and* under EMA20, or
  a 3-bar drop ≥ 1.5×ATR) floors the reading at HIGH, and at CRITICAL when the
  drop is ≥ 2.5×ATR or price is more than 1.5×ATR under EMA20. A slow bleed
  should not read "CALM" just because the *leading* factors were already
  consumed;
- **slow bleed** (price under EMA20, 6-bar structure broken, supply ≥ 0.60)
  floors a CALM/WATCH reading at ELEVATED for the same reason.

It also publishes the levels a break would need — **break trigger**
(12-bar swing low / 20-bar high), **downside target** (nearest heavier shelf
below, *not* a forecast) and **invalidation** (EMA20 + 0.75×ATR or the 12-bar
high), each with its distance from spot.

## 3. The history read (and what it is not)

`_radar_history()` walks the loaded bars forward and scores each one with the
**same** `_radar_read()` used for the live read (no second implementation to
drift), then asks whether the next 12 bars traded ≥ max(0.4 %, 0.8×ATR) below
that bar's close. It reports events / resolved / hits / hit-rate and the median
wait, and labels it a **coincidence rate on one window** — *not* a backtest,
*not* evidence of edge, and not a ranking against anything. Reads that are
already `breaking` are never counted as warnings (that would make the rate
trivially 100 %).

## 4. Latency, honestly

The page polls `/api/btc` every 60s (Alerts ON) or on **Check Now**; the
engine's 15s loop does not drive this view. So the fastest a human sees a level
change is ~15–60s after a 5m bar updates — seconds, not the minutes a moving
average needs. That is the honest limit and the panel says so.

## 5. Sound alert

New trigger chip **`Radar ↓ HIGH`** (on by default, independent of BUY READY /
BEARISH / levels): an urgent descending minor triad (G5 → E♭5 → C5 with a low
sub-pulse), a red flash on the alert bar, and an optional desktop notification
the moment the level reaches **HIGH or CRITICAL**. Deduplicated per
`(last_bar_time, level)`, so one 5m candle chimes once.

## 6. Boundaries (unchanged and deliberate)

- **Display-only.** No engine module imports the radar, no order, size, stop or
  strategy parameter is derived from it. `TRADING_MODE`, `BTC_STRATEGY`,
  `MAX_SPREAD_POINTS`, service units and `btc/config.py` are untouched.
- **Read-only.** Public BTC-USD 5m candles only; never `data/BTCUSD_*.csv`,
  never `logs/` or `btc/logs/`, never MT5. Stdlib-only, like the rest of
  `btc_view.py`.
- **Viewer-only deploy path**, so a deploy restarts both dashboards and
  neither book.
- **Fails closed.** < 60 × 5m bars or zero ATR → `level="UNAVAILABLE"` with a
  reason; no invented reading.
- **A HIGH reading is a risk prompt** (trim / tighten / stand aside), not a
  short signal. Turning it into one needs a new pre-registered hypothesis with
  cold OOS on XM bars — see `AGENTS.md` and `plans/btc.json`.

## 7. Verification

- `tests/test_btc_view.py` — 67 checks: thresholds/weights fixed and summing to
  1.0, fail-closed cases, healthy uptrend stays CALM/WATCH, a distribution tape
  reads ELEVATED+ **before** the break prints, a break in progress reads
  CRITICAL, `structure` alone can never carry the read, history bounds and the
  coincidence labels, no look-ahead (bar *i* scores identically with or without
  later bars), the guide embedding the radar, and zero writes while reading.
- `tests/test_btc_route.py` — panel, alert chip, `radar_5m` JSON contract on
  `/api/btc`, offline fail-closed, and `< 60` bars failing closed with an empty
  `LOG_DIR`.
- `python3 tools/smoke_test.py` 25/25 PASS, `python3 tools/execution_plan.py
  --validate` OK.
