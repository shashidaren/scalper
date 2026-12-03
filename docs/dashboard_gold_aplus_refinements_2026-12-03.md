# Gold A+ setup refinements (2026-12-03)

## Decision and scope

The Gold A+ card keeps its six gates, entry rules, session window and
`1.5R / 2.5R / 3.5R` target ladder. This change fixes three presentation /
execution-reference problems without claiming a new edge:

1. a wide structural stop is no longer silently tightened to the `2.20×ATR`
   cap;
2. fixed-R targets now carry a descriptive 20-candle range-path warning; and
3. a setup and its exact Entry/SL/TP revision are identifiable on the page and
   in Telegram, so a new 5m close cannot silently leave the phone showing
   different levels from the dashboard.

Still read-only: no order, account/position read, strategy parameter,
`TRADING_MODE`, service unit, `MAX_SPREAD_POINTS`, entry rule or R multiple
changed. `FORWARD_TEST` and **NO-GO** are unchanged.

## 1. Honest structural stop (gate 5)

Before: when the 10-candle swing stop plus its `0.25×ATR` buffer was wider than
`2.20×ATR`, `_build_side_plan()` replaced the structural distance with
`2.20×ATR`. That put the stop *inside* the structure it was meant to sit behind.

Now:

* the structural distance is preserved in `stop_loss`, `risk_distance`,
  `sl_atr_mult` and `sl_basis`;
* `stop_too_wide=true`, `stop_within_cap=false`, `geometry_valid=false` and a
  `stop_warning` explain the problem;
* gate 5 fails and the card becomes `WAIT FOR GOOD CONDITIONS` with the
  headline **“Structural Stop Is Wider Than the A+ Risk Cap”**;
* the plan's `active` flag is false for that geometry, and the conditional
  levels remain visible for inspection only.

The `1.50×ATR` volatility floor is unchanged. No stop is ever moved closer to
make a setup pass.

## 2. Target-path context (not a gate)

`primary.target_path` compares the fixed R targets with the 20-candle 5m range:

* BUY: warns when `entry < range_high_20 < TP` for TP1/TP2/TP3;
* SELL: warns when `TP < range_low_20 < entry`;
* `obstructed_targets` names the affected TPs and `warning` is rendered on the
  page and in the Telegram READY card.

This is deliberately a warning, not a seventh gate: a range extreme is not
proof of reversal, and a clear path is not evidence of continuation. It never
moves a target or changes a setup state.

## 3. Setup / level identity and revised Telegram cards

`trade_setup` now carries:

| Field | Meaning |
|---|---|
| `setup_id` | `SYMBOL|SIDE|anchor 5m close` |
| `levels_id` | 12-character SHA-256 fingerprint of side, order type, Entry, SL and TP1–TP3 |
| `levels_as_of` | the closed 5m candle that produced those levels |

The page shows them in the validity box. Telegram stores them in its state and
prints them on the card.

`telegram_notify.decide()` keeps the existing dedup rules, with one safety
exception: while a same-side READY card is still valid, a new `levels_id` is
sent as **REVISED LEVELS** when any of Entry/SL/TP1/TP2/TP3 moves by at least
`0.25 × 5m ATR(14)`, or the order type changes. Sub-threshold recalculation
stays deduplicated. `TELEGRAM_NOTIFY_REVISIONS=0` restores the previous
same-side silence; `TELEGRAM_SETUP_REPEAT=1` still re-sends every new anchor.

The revision rule is generic in `telegram_notify.py`, but only Gold currently
emits `levels_id`; Bitcoin payloads keep their existing behaviour until their
own card adopts the identity fields.

## Explicitly not done

* **Spread / news gate:** not fabricated. The card still says to verify live
  broker spread and the economic calendar independently. A real gate needs a
  verified read-only quote/calendar source and its own fail-closed semantics.
* **A+ forward validation:** not replaced by these presentation fixes. The
  engine's ledger does not prove this separate card has an edge. A future
  read-only setup journal should record unique setup/level ids and outcomes
  after costs, with a pre-registered evaluation.
* **Parameter tuning:** none. The changes are structural-consistency and
  alert-integrity fixes, not an optimisation on inspected history.

## Verification

* `python3 tests/test_gold_consensus.py` — includes wide BUY/SELL structural
  stops, gate-5 stand-aside, target-path obstruction and identity/fingerprint
  checks.
* `python3 tests/test_telegram_notify.py` — includes material revision,
  sub-threshold noise, order-type revision, opt-out and repeat interaction.
* `node tools/check_gold_consensus_alerts.js` — dynamic page rendering keeps
  the new warnings and identity fields in sync during 30-second polling.
* `python3 tests/test_gold_consensus_route.py` — 9/9 with the repo requirements
  installed.
* `python3 tools/smoke_test.py` — **33/33**, all suites runnable after
  installing `requirements.txt` plus `httpx`; no skips.
* `python3 tools/execution_plan.py --validate` and `git diff --check` — clean.