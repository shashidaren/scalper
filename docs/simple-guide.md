# Manual Guide (`/simple`)

One clean card for hands-on GOLD trading, for the owner who executes by hand
in MT5. It answers three questions and nothing else:

1. **Which window is the market in right now (MYT / GMT+8)?**
2. **Where are the four key horizontal levels, and how far is price from each?**
3. **Did the latest closed M5 bar sweep a key level — and if so, what are the
   read-only trade numbers?**

It reads **only** the live MT5 ingest (the authenticated closed-M5 bridge),
`gold_bot/sessions.py` and `gold_bot/risk_estimate.py`. It never substitutes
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
`python3 -m gold_bot.rule_eval --csv FILE --rules sweep`; the initial bundled
sample did not pass and is not evidence of an edge (see
`docs/research-notes.md`). The numbers are planning arithmetic on closed bars;
actual fills, spread and slippage are yours to verify. If you are unsure or
trying to recover losses, stand aside.

## API

`GET /api/simple-guide` returns the model as JSON: `session`, `trigger`
(`status` ∈ `WAIT` / `BUY GUIDE` / `SELL GUIDE` / `STALE`), `price`, `levels`
(with distances and the middle zone), `plan` (numbers + `indicative_lot`),
and `feed`/`build`. It is GET-only and read-only. The tab auto-refreshes from
it alongside the dashboard's existing polling cadence.
