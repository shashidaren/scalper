# Manual Guide (`/simple`)

One clean card for hands-on GOLD trading, for the owner who executes by hand
in MT5. It answers three questions and nothing else:

1. **Which window is the market in right now (MYT / GMT+8)?**
2. **Where are the four key horizontal levels, and how far is price from each?**
3. **Did the latest closed M5 bar sweep a key level — and if so, what are the
   read-only trade numbers?**
4. **Do the closed M15 / H1 / H4 candles agree, or is this a counter-trend
   fade?** (the multi-timeframe check below)

It reads **only** the live MT5 ingest (the authenticated closed-M5 bridge),
`gold_bot/sessions.py` and `gold_bot/risk_estimate.py`, plus the shared
closed-bucket trend read `consensus._timeframe_trend` for the
multi-timeframe directions (no 7-vote consensus is computed here). It never substitutes
replay/CSV data, never shows OB / FVG / 7-vote consensus / CHoCH /
volume-profile overlays, never sends Telegram, and never places, modifies or
closes orders.

## Session windows (DST-aware)

Windows are wall-clock and resolved through the tz database (`zoneinfo`),
never a fixed UTC offset, exactly like the rest of `sessions.py`
(`sessions.guide_window`):

| State | Window | Trades against |
|---|---|---|
| `ACTIVE — Asia Morning` | 08:00–11:00 MYT year-round (Malaysia has no DST) | overnight NY high/low |
| `ACTIVE — London–NY Overlap` | 08:00–12:00 New York (= 13:00–17:00 London): **21:00–01:00 MYT winter / 20:00–00:00 MYT summer** | completed Asian high/low |
| `OFF-SESSION · WAIT` | everything else, including 06:00–08:00 MYT | the next window's pair |

## The four key levels

Pulled from **completed** windows on the live closed bars via
`sessions.extremes` — a running session's extreme is never used as a level:

* `PDH` / `PDL` — previous trading day high/low (the day rolls at 18:00 New
  York, like everywhere else in the repo).
* `PRIOR_SESSION_HIGH` / `PRIOR_SESSION_LOW` — the completed Asian high/low
  during London–NY, the overnight NY high/low during Asia Morning.

Each level is shown with its **distance from the current price**. The
**no-trade middle zone** is the middle 50% of the active PRIOR_SESSION
high/low range.

## Trigger (latest closed M5 bar only)

* **Stale check first.** Same gate as the liquidity proxy:
  `liquidity.fresh_feed()` — active + connected + fresh quote + non-stale
  market data. Otherwise the answer is `STALE / WITHHELD`: the trigger and
  the numbers are withheld (the session clock and the completed-bar levels
  stay visible).
* **BUY GUIDE** — the bar wicked **below** a key low (PDL or
  PRIOR_SESSION_LOW) and **closed back above** it.
* **SELL GUIDE** — the bar wicked **above** a key high (PDH or
  PRIOR_SESSION_HIGH) and **closed back below** it.
* **WAIT** — anything else. Also WAIT when both sides were swept on the same
  bar (ambiguity), or when **price is sitting in the no-trade middle zone**
  (even if a sweep was reclaimed — the zone overrides, and says so).

## Multi-timeframe confirmation (M5 / M15 / H1 / H4)

Yes — check the higher candles before acting on a guide, top-down, on
**closed** candles only. That is exactly what the confirmation card on the
tab does from the same live M5 bars; a forming M15/H1/H4 candle never
counts, and M1 is never a trigger anywhere on this dashboard.

| Timeframe | Role | Read |
|---|---|---|
| H4 (240m) | regime / bias | `consensus._timeframe_trend`, needs `InpBarsToSend` = 4000 (see below) |
| H1 (60m) | trend | same shared read |
| M15 (15m) | structure | same shared read |
| M5 (5m) | **trigger** | latest closed bar: sweep wick + reclaim close, close position in its range |

The shared read needs **50 complete closed buckets** (close vs EMA20/EMA50;
incomplete or gapped buckets are dropped). M15 and H1 read the last 1,200
M5 bars, the same as the other tabs. H4 reads everything the bridge sends:
4,000 bars by default (5,000 at most), about 72 complete H4 buckets. The
market gives only 5 complete H4 buckets a day, not 6, because the 20:00 UTC
one always spans the daily break.

H4 shows `unknown`, and the tab tells you to read the H4 candle on your MT5
chart, in two cases:

* **Too few bars sent** (`N available`, under 50). An older EA sends 1,200
  bars, about 21 buckets, and waiting never helps. Update it once, see
  [Update an older EA](mt5-live-bridge.md#update-an-older-ea-for-the-h4-check).
* **08:00 to 12:00 MYT every day** (00:00–04:00 UTC), and from the week's
  open until Monday 12:00 MYT. The read needs the most recent H4 bucket to
  be complete, and that one spans the break. **This covers the whole Asia
  Morning window**, so there H4 always has to be checked in MT5.

The dashboard never invents a thinner H4 definition to fill the gap.

When a guide fires, the verdict says how the higher candles line up with
the guide side:

* `aligned` — every known higher timeframe agrees. Full confirmation.
* `mixed` — some agree, some oppose, or the rest are neutral.
* `counter_trend` — **no** higher timeframe agrees yet; the M5 reclaim is
  the only confirmation so far. The tab shows this in red letters; wait
  for M15 to turn, or stand aside.
* `unknown` — not enough closed higher-timeframe history at all.

**Opposition warns; it does not veto.** This differs from the momentum
gate in `consensus.entry_timing`, deliberately: this guide fades a swept
PDH/PDL-type extreme, and at such an extreme the EMA trend points the
other way *by construction* (price at PDL sits below its EMAs). A veto
would cancel most range fades outright. It matches the zone-calls tab,
where the H1 bias is a shown confluence check, not a gate on the call.
So: BUY GUIDE means "M5 swept a low and reclaimed it" — the MTF verdict
tells you whether that reclaim is with the higher trend or against it,
and when H4 is `unknown`, the H4 candle in MT5 fills that gap. Until M15 turns in your favour, treat a
`counter_trend` guide as the lowest-conviction kind, whatever the
numbers below say.

## Trade numbers (read-only arithmetic)

* **Entry** — close of the reclaim M5 candle.
* **SL** — sweep wick tip ± a small `0.15 x ATR(14)` buffer (the same
  structural buffer the consensus plan uses).
* **TP1** — fixed 1:2 risk-to-reward on that risk.
* **TP2** — the midpoint of the active high/low range or the opposite key
  level (the mirror of the swept one): the nearer reference beyond TP1 wins;
  if neither reference is beyond TP1 the farther one is shown with a note
  that TP1 is the realistic target; if no reference exists at all, a
  documented `3 x risk` fallback. The basis is always displayed.
* **Indicative lot** — the capped output of `risk_estimate.estimate`
  (its own 0.01-lot ceiling). Only the lot string leaves the server; equity,
  budget and currency stay private. It needs the opt-in account/broker
  snapshot from the updated MT5 bridge **and** explicit settings
  (`GOLD_RISK_BASIS=equity`, `GOLD_RISK_PERCENT`), and says why when they
  are missing.

## What this is not

Not a signal service, not an edge claim, not trade approval and not risk
verification. A research-only replay is available through
`python3 -m gold_bot.rule_eval --csv FILE --rules sweep`. On nine years of
broker bars the trigger lost money in both windows, the same as random entries
(see `docs/research-notes.md`). The numbers are planning arithmetic on closed bars;
actual fills, spread and slippage are yours to verify. If you are unsure or
trying to recover losses, stand aside.

## API

`GET /api/simple-guide` returns the model as JSON: `session`, `trigger`
(`status` ∈ `WAIT` / `BUY GUIDE` / `SELL GUIDE` / `STALE`, with the MTF
sentence appended to a fired guide's `reason`), `price`, `levels`
(with distances and the middle zone), `plan` (numbers + `indicative_lot`
+ `mtf_verdict`/`mtf_warnings`), `mtf` (the H4/H1/M15/M5 rows with
direction, status vs the guide side, bucket counts and detail, plus the
verdict), and `feed`/`build`. It is GET-only and read-only. The tab
auto-refreshes from it alongside the dashboard's existing polling cadence.
