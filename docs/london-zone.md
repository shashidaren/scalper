# London XAUUSD zone setup — research-only approximation

> **Status: RESEARCH ONLY. No evidence of an edge. Dashboard-only.**
> This is a conservative, measurable approximation of the *style* of a
> London-session zone setup, defined in `gold_bot/london_zone.py`. It is
> **not** a reconstruction of any promoter's exact method (a screenshot
> cannot supply exact rules), it must never be described as a proven or
> reliable signal, and nothing in it places, modifies or closes an order.
> It is excluded from the 4-of-7 consensus majority, the entry-timing
> gate, the journal and the paper simulator, and it has **no Telegram
> path** — there is intentionally no notification code to switch on in
> this version. Enabling notifications would need a separate, explicit
> approval.

## The definition

Everything below is the whole rule set. If it is not written here or in
`london_zone.py`, the detector does not do it.

### Session (explicit and configurable)

- Timezone: `Europe/London` via `zoneinfo` — BST/GMT and both DST
  transitions are handled by the tz database, never a fixed UTC offset.
  (On 2026-03-29 the 08:00 London open is 07:00 UTC; on 2026-10-25 it is
  08:00 UTC again. Regression tests pin both.)
- Default window: **08:00–17:00 Europe/London**, matching the London
  session in `gold_bot/sessions.py`. This is a predeclared research
  choice, chosen for consistency with the rest of the dashboard — it was
  **not** read off a screenshot.
- Override with `GOLD_LONDON_SESSION_START=HH:MM` /
  `GOLD_LONDON_SESSION_END=HH:MM`. Overnight windows (start ≥ end) are
  rejected; a malformed value disables the block fail-closed.
- A bar is in the session when its closed-M5 open time is in
  `[start, end)` London-local time.

### Candidate demand zones

Candidates reuse the existing closed-bar structure logic
(`gold_bot/structure.py`): a bullish order-block candidate is the last
down-close candle within eight bars before a close-confirmed,
displacement-filtered up-break (BOS/CHoCH). The zone is that candle's
full high–low range. A candidate is eligible only if it is bullish, its
formation (break) bar is inside the London session, and ATR is available
at formation. Zones formed before the session are **not** carried in.
The zone is frozen at formation; later bars never move it.

### Lifecycle

`CANDIDATE → TAPPED → CONFIRMED`, with terminal exits `INVALIDATED`,
`EXPIRED`, `GAP_RESET` and `REJECTED_PLAN` (all on closed M5 bars):

| Event | Exact rule |
|---|---|
| Tap | First closed bar **after** formation overlapping the zone (`low ≤ zone.hi` and `high ≥ zone.lo`) while closing at/above the zone low. |
| Confirmation | A **later** closed bar that is bullish (`close > open`), closes **above the zone top**, closes **above the previous bar's high**, and still touches the zone (`low ≤ zone.hi`). The tap bar itself can never confirm. The first qualifying candle consumes the candidate — no second attempt. |
| Invalidation | Any closed bar after formation closing **below the zone low** (before or after confirmation). A wick below the zone that closes back at/above the low does not invalidate. |
| Expiry | London session end (same London date), no tap within 36 bars of formation, or no confirmation within 12 bars of the first tap. |
| Gap reset | Any non-5-minute spacing between consecutive bars while a candidate is live, inside the session. Confirmation across a hole is never inferred. |
| Stale feed | The whole block is withheld (`STALE`, no candidates shown) unless the live snapshot is connected, the quote is fresh, and the closed-bar feed is not stale. |

No plan exists before the confirmation close.

### Hypothetical plan (recorded at the confirmation close)

Long only, frozen at confirmation, reference only — not a claimed fill:

- **Entry** = confirmation close `+ assumed_spread/2 + entry_slippage`,
  where `assumed_spread = max(observed bar spread, $0.30)` (configurable
  floor) and slippage defaults to $0.05 (`GOLD_LONDON_ZONE_ENTRY_SLIPPAGE`).
- **Stop** = zone low `− max($0.10, 0.15 × ATR)` at confirmation
  (`GOLD_LONDON_ZONE_STOP_BUFFER_ATR`).
- **Target** = the next **confirmed structural resistance**: the nearest
  3-bar confirmed swing high (`confirmed_at` ≤ confirmation bar) strictly
  above the adjusted entry. If none exists, the candidate is rejected —
  **no target is ever invented** (no R-multiple fallback).
- **Rejection gates** (`REJECTED_PLAN`, no entry recorded): risk ≤ 0;
  risk < 0.5×ATR (noise) or > 3.5×ATR (undisciplined); reward ≤ 0;
  reward/risk < `GOLD_LONDON_ZONE_MIN_R` (default 1.2R).

Worked arithmetic (illustrative round numbers, not market data): zone
4000–4005, confirmation close 4010, ATR 8 → entry 4010.20, stop
4000 − 1.20 = 3998.80, risk 11.40; target only counts if a confirmed
swing high sits at ≥ 4010.20 + 1.2 × 11.40 = 4023.88.

### Configuration summary

| Env var | Default | Meaning |
|---|---|---|
| `GOLD_LONDON_ZONE` | `1` | Research-display kill switch (`0` disables, fail-closed) |
| `GOLD_LONDON_SESSION_START` / `_END` | `08:00` / `17:00` | London-local session window |
| `GOLD_LONDON_ZONE_MIN_R` | `1.2` | Minimum reward/risk gate |
| `GOLD_LONDON_ZONE_STOP_BUFFER_ATR` | `0.15` | Stop buffer in ATR (with $0.10 floor) |
| `GOLD_LONDON_ZONE_ENTRY_SLIPPAGE` | `0.05` | Adverse entry slippage in $ |

Wait windows (tap ≤ 36 bars, confirmation ≤ 12 bars), the spread floor
($0.30), risk bounds (0.5–3.5×ATR) and M5-only operation are code
constants in `LondonZoneConfig` — there is deliberately no M1/M3 support.
Restart the server after changing env vars.

## Dashboard

The "London zone · research-only approximation" card (guide page, below
the CHoCH card) shows, from the `/api/consensus` `london_zone` block:
the four-step lifecycle (candidate → tap → confirmation close → valid
plan), every confirmation check with pass/missing markers, the candidate
zone with formation and tap times, and — only after a confirmation close —
the hypothetical entry/stop/target with their basis strings, risk,
reward and R, plus exactly what is missing or why a plan was rejected.
The badge always carries `RESEARCH ONLY`. The block is computed purely
per request from the live snapshot (reusing the structure read); it is
never advanced by a poll, never sent anywhere, and an error in it falls
back to a disabled block without touching the rest of the dashboard.

## Backtest screen

`gold_bot/london_zone_eval.py` replays the **same** detector bar by bar
(no bespoke research detector) and reports chronological
**train / validation / out-of-sample** segments:

```bash
# Verdict run (predeclare both split starts BEFORE looking at results):
python3 -m gold_bot.london_zone_eval --csv data/GOLD_M5_real.csv \
  --provenance "broker, symbol, feed, date range, export date" \
  --validation-start 2026-01-01 --holdout-start 2026-04-01

# Descriptive only (always exits 1, never a verdict):
python3 -m gold_bot.london_zone_eval --csv data/GOLD_M5_real.csv \
  --provenance "broker, symbol, feed, date range, export date" --explore
```

Fills are deliberately more conservative than the dashboard reference:
entry at the **next bar's open** + half the observed spread + adverse
slippage, stop-first when one bar touches both levels, flattening at the
London session end / on gaps / at weekends / after 48 bars, one position
at a time per segment. A 2× cost stress is run on the out-of-sample
segment. Per segment it prints sample counts, win rate (with interval),
expectancy (with 95% CI), profit factor, maximum drawdown in R (and on a
normalized $100 / $1-per-R curve), split-sample halves, and the detector
funnel with plan-rejection reasons.

Verdict gates (all must pass; parameters are fixed in code and are never
tuned on any segment): ≥60 train days, ≥30 validation days, ≥60
out-of-sample days, observed spread on every bar, ≥15 validation trades
with positive expectancy, ≥30 OOS trades with both chronological halves
≥15, positive OOS expectancy CI, both OOS halves positive, and a
positive 2×-stress CI. Even a PASS would only justify paper
forward-testing — it would not prove an edge.

### Current evidence: none (bundled data cannot support a verdict)

- `data/GOLD_M5.csv` is 2,926 usable M5 bars over 2026-12-02 → 2026-12-16
  (~11 calendar days) — far below the 60/30/60-day gates.
- Its raw `spread` column is all zero, so no fill can be priced from
  observed costs (the generic loader's $0.30 fallback is **not** used as
  evidence), and one row (2026-12-07 20:21:11) is not aligned to a closed
  M5 bar, so the strict research loader refuses the file outright — the
  same refusal the CHoCH harness gives it.
- A descriptive replay of the detector over those bars (dashboard rules,
  no pricing) printed: **41 eligible candidates → 27 taps → 13
  confirmation candles → 0 valid plans** (14 invalidated, 14 expired).
  Every one of the 13 confirmation plans was rejected by the gates,
  each solely on reward/risk (nearest confirmed resistance too close
  versus the stop below the zone). There are therefore **zero trades to
  report** — no win rate, expectancy or drawdown exists for this setup,
  and none will be quoted.

That is the honest result: the approximation is implemented, measurable
and fail-closed, but it is **not validated**, the gates were not loosened
to manufacture trades, and the feature remains research-only. To test it
properly: capture a long broker M5/tick history with observed spreads
(see `docs/prospective-market-data.md`), predeclare split starts before
inspecting outcomes, run the verdict screen, and only then consider a
paper forward-test. If the funnel stays at ~0 valid plans, the correct
conclusion is that this definition does not produce tradeable plans —
not that the R gate should be lowered after the fact.

## Files

- `gold_bot/london_zone.py` — config, DST session helpers, candidate
  formation (via `structure.order_blocks`), lifecycle walker, plan
  builder, pure `evaluate()` for the dashboard, `collect_events()` for
  research replay.
- `gold_bot/london_zone_eval.py` — chronological train/validation/OOS
  screen with costed resolution and `--explore`.
- `gold_bot/server.py` — adds the read-only `london_zone` block to
  `/api/consensus` (fail-closed; reused structure read; no worker).
- `gold_bot/static/zone_visuals.js` (`londonZoneModel`),
  `gold_bot/static/consensus.js` (`renderLondonZone`),
  `gold_bot/static/consensus.html` (card).
- Tests: `tests/test_london_zone.py`, `tests/test_london_zone_eval.py`,
  London-zone cases in `tests/js/zone_visuals.test.js`.
