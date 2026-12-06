# BTC weekend-entry veto: preregistration (6 December 2026)

## Decision and status

This document registers one falsifiable BTC scalping hypothesis. It does **not** activate a strategy change, reset the paper book, establish a BTC edge, or approve LIVE. The implementation is opt-in and `btc/config.py` keeps it **disabled**. The hypothesis cannot be evaluated from this checkout: `data/` contains no BTC M5 source and the frozen ORB source `data/BTCUSD_H1_pre2024.csv` is also absent. BTC `btc-recon` remains the plan's next phase; execution-plan verdict remains **NO-GO**.

## Motivation — inspected evidence, not validation

At the 2026-12-06 published BTC paper-book snapshot, weekend entries had negative mean R in all three chronological thirds (-0.31, -0.25, -0.38; n=111; t=-2.5), and both BUY and SELL weekend quadrants were negative. Weekday SELL was the only positive side/day quadrant. These observations are from the already-inspected live paper ledger and are **hypothesis-generating only**; the same book may not be used as cold OOS. See the 6 December 2026 BTC forensic snapshot recorded in `STATUS.md` and the published ledger at `btc/logs/ledger.jsonl`.

Of the observed candidate patterns, the weekend effect was selected because it repeats across both sides and all three chronology buckets, while the apparent BUY weakness is confounded by a single strong BTC downtrend regime. This selection was made after inspecting the paper book, so the ledger is expressly excluded from validation.

## Frozen rule

- Instrument/strategy: BTCUSD M5, current scalp rules; no other rule or setting changes.
- **Entry rule:** veto new entries whose UTC weekday is Saturday (5) or Sunday (6).
- **Entry moment:** live UTC clock at signal evaluation. In bar replay, use the timestamp of the forming/entry bar, matching existing session-gate convention.
- **Scope:** entries only. No forced weekend close; open trades retain existing SL/TP/BE/time behavior. `WEEKEND_FLAT_ENABLED` remains untouched and false for BTC.
- **Comparator:** the identical existing strategy with this veto disabled, evaluated on the exact same untouched bars, spreads, and execution model.
- **No parameter search:** no alternative weekday subsets, hours, session windows, thresholds, RSI/ATR/SL/TP/BE or hold-time settings may be tried on the validation window.

## Cold-OOS protocol and pass/fail criteria

1. Complete BTC broker recon first. Select and record the broker, symbol specification, UTC offset, source file hash, bar range, spread-field semantics, and cutoff before opening the validation results. The validation data must not overlap the paper ledger or any already-inspected BTC strategy/research window. If no independently untouched broker-faithful window is available, collect future paper data under the unchanged baseline; do not call re-downloaded inspected history cold.
2. Freeze this protocol and the exact implementation revision before opening the OOS results. Run the repository's live/replay parity check on the same data before scoring. Do not change implementation after seeing OOS outcomes; any revision requires a new protocol and a new cold window.
3. Replay paired baseline and veto variants using identical entry fills, spread, stop/target, breakeven, intrabar tie handling and accounting. Report trade count, win rate excluding BE, win rate including BE as a separate sensitivity, mean/median net R, total net R, profit factor, and maximum drawdown. Count a vetoed would-be entry in a separate opportunity tally; do not silently count it as a trade or a win/loss.
4. Require at least 100 baseline weekend entries in the untouched evaluation window; otherwise report **inconclusive**, not pass. Primary endpoint: weekend win rate excluding BE improves by at least 5 percentage points under the paired replay. Safety endpoints: weekend mean net R and all-trade mean net R must both be no worse than baseline, and all-trade maximum drawdown must not worsen. Report paired bootstrap 95% confidence intervals for the win-rate difference and mean-net-R difference; a confidence interval spanning zero means evidence is not decisive.
5. A pass supports only a continued `FORWARD_TEST` paper trial, with a new post-change cohort clearly separated from the old book. It does not establish LIVE readiness. A fail/inconclusive result leaves the gate disabled; no threshold is adjusted on that same window.

## Implementation and gates

`strategy.py` has an opt-in weekend-entry predicate, `research/strategy_sweep.py` mirrors it, and `research/parity_test.py` supplies UTC weekdays to replay calls. The BTC config flag is **False**. Gold defaults and BTC `WEEKEND_FLAT_ENABLED` are unchanged. This registration does not modify `plans/btc.json`'s next phase (`btc-recon`) or its NO-GO verdict.

Required local checks: `.venv/bin/python tools/smoke_test.py`, `.venv/bin/python research/parity_test.py` against an appropriate available dataset (or record why unavailable), and `.venv/bin/python tools/execution_plan.py --validate`. The historical cold-OOS gate remains **blocked** until a qualified untouched BTC dataset and source-provenance record exist.
