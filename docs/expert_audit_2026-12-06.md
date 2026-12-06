# Expert audit — all setups, 2026-12-06

Scope: the deployed M5 scalp setup (both books), the Gold/BTC consensus
discretionary setups, and the pre-registered research tracks. Read-only
measurement of published ledgers + the checked-in backtest file. **No
parameter, mode, spread gate, or unit was changed.** Numbers below are
reproducible from `logs/ledger.jsonl`, `btc/logs/ledger.jsonl`,
`data/GOLD_M5.csv`, and `python3 tools/go_live_gate.py` (bootstrap: 2,000
resamples, seed 20261206) at the 2026-12-06 checkout.

**Verdict: NO-GO for LIVE on both books.** No setup in this repo currently
has a proven edge. The job now is evidence collection on frozen geometry —
not tuning.

## 1. Gold — M5 RSI-pullback scalp (deployed paper book)

Current book (post-2026-10-04 reset; last 162 exits,
2026-10-05 → 2026-12-04, `logs/paper_account.json` $340.01):

| metric | value |
|---|---|
| net / PF | **+$40.01 / 1.043** (gross +$970.68 / −$930.67) |
| mean R | +0.027, bootstrap 95% CI **[−0.201, +0.264]** — includes zero |
| exits | 42 TP (+$947.44) · 102 SL (−$929.53) · 16 BE ($0) · 2 WEEKEND (+$22.10) |
| by side | BUY 77 / −$198.11 · SELL 85 / +$238.12 |
| by month | Oct −$34.52 (83) · Nov −$38.22 (66) · Dec +$112.75 (13) |
| halves | first −$60.42 · second +$100.43 |

Backtest on checked-in `data/GOLD_M5.csv` (ends 2026-10-23, `backtest.py`
reproduced 2026-12-06): 257 trades / +$29.15 / **PF 1.02** / avg R 0.03 /
max DD $254.99. The old spent-file reference (255 / +$456.58 / PF 1.32) is
dead; the edge on fresh data is thinner than the noise around it.

Expert read: Dec's +$112 on 13 trades is a hot streak, not a regime proof.
The BUY/SELL asymmetry (−$198 vs +$238) is **exploratory only** — it is
measured on the inspected ledger, so turning it into a filter now would be
exactly the re-tuning `AGENTS.md` forbids (cf. the pre-registered
"re-examine at 40 BUY trades" rule in
`docs/live_readiness_review_2026-10-23.md` §5E, written when the same pattern
appeared at n=33). At σ≈1.5R, ~330 trades are needed to verify a 0.11R edge
at 80% power (readiness review §3); n=162 with a CI spanning zero cannot
answer the question either way. **Keep the frozen geometry, keep collecting.**

## 2. BTC — same engine, failed shapes underneath

Current book (all 344 exits, 2026-10-07 → 2026-12-06, $257.96):

| metric | value |
|---|---|
| net / PF | **−$42.04 / 0.912** (gross +$434.62 / −$476.66) |
| mean R | −0.092, bootstrap 95% CI **[−0.234, +0.058]** — includes zero, centred negative |
| exits | 75 TP (+$434.62) · 219 SL (−$476.66) · 50 BE ($0) |
| by side | BUY 165 / −$87.80 · SELL 179 / +$45.76 |
| by month | Oct −$45.40 (160) · Nov +$26.17 (158) · Dec −$22.81 (26) |
| weekend entries | Sat 46 / −$34.30 · Sun 65 / −$24.50 |

This book runs a shape that already failed its gates (Phase 1 cold OOS
PF 0.75; Phase 1c Donchian PF 0.96; BTC-ORB-EU-H1 failed TRAIN on real XM
spreads — `docs/btc_orb_result_2026-11-23.md`). It is an observation feed
with **zero qualifying trades**, not successor evidence. The weekend-entry
loss pattern was pre-registered 2026-12-06 as an opt-in veto
(`docs/btc_weekend_entry_prereg_2026-12-06.md`), implemented but **disabled**
pending an untouched cold window — that discipline is correct; do not
activate it on this ledger's say-so.

## 3. Other setups in the repo

| setup | status | evidence |
|---|---|---|
| Gold A+ consensus (`gold_consensus.py`, `/gold/consensus`, Telegram cards) | Display/alert only — **no measured edge** | Replay 2026-12-04: 5m direction 48.6% vs 49.6% always-long; A+ walk-forward expectancy −0.011R…−0.046R; TP2 hit ~23%, TP3 ~0% (`docs/gold_consensus_accuracy_2026-12-04.md`) |
| BTC consensus (`btc_consensus.py`, `/btc/consensus`) | Display read — explicitly "not a trade signal… not evidence of edge" | `docs/dashboard_btc_consensus_2026-12-03.md` |
| Gold BREAKOUT-B | Pre-registered, **sealed** until the prospective window closes 2027-02-01 UTC | `docs/research_plan_breakout_2026-10-24.md`, `plans/gold.json` phase 1 (blocked) |
| BTC weekend-entry veto | Pre-registered + implemented opt-in, **OFF** | `docs/btc_weekend_entry_prereg_2026-12-06.md` |
| BTC ORB-EU-H1 / Donchian / M5 pullback | **Closed FAIL** | `docs/btc_orb_result_2026-11-23.md`, `docs/btc_phase1_result_2026-10-03.md`, `docs/btc_phase1c_result_2026-10-07.md` |
| VOL-REGIME-A, TP 6.0, ATR floor candidates (Gold) | **Closed FAIL** on fresh OOS | `docs/effectiveness_plan_2026-10-24.md` |

## 4. Operations flag (needs the box — cannot be fixed from a checkout)

Published heartbeat `2026-12-06T16:00:03Z` reports **both books stale**:
Gold `live_status.json` ~28 min old, BTC ~772 min old (limit 10 min) —
"engine is not looping". `tools/check_data.py` is 0 fail / 0 warn, but that
certifies ledger shape, not liveness. (2026-12-06 is a Sunday, so Gold's
absence of trades since Fri 2026-12-04 is expected; a stale
`live_status.json` is not.) On `scalping` run, read-only first:

```bash
systemctl status scalper-bot scalper-btc-bot --no-pager
python3 btc/server_check.py
journalctl -u scalper-btc-bot -n 50 --no-pager
```

Then restore the loop before trusting new paper observations. The new
`tools/engine_health_telegram.py` alerts (15-min autosync cadence) will
surface repeats.

## 5. Priority queue (expert order of work)

1. **P0 — Liveness**: verify/restore both engines on `scalping` (§4).
2. **P1 — Protect the evidence pipeline**: frozen Gold geometry keeps
   collecting forward paper trades on the exact exit engine LIVE would run
   (`live_position.py` BE + weekend flat now mirror paper). No edits.
3. **P2 — BREAKOUT-B**: wait for 2027-02-01, then RUNBOOK collection +
   inventory + hashes before any sweep (`plans/gold.json` phase 1).
4. **P3 — BTC recon** (next parallel phase): symbol spec, swap, server
   offset via `btc/recon.py` on the box; decide blackouts in writing.
5. **P4 — BTC weekend veto**: evaluate only on a fresh untouched BTC window
   under its pre-registration; otherwise it stays OFF.
6. **Never**: tune on inspected ledgers/CSVs, flip `TRADING_MODE`, widen
   `MAX_SPREAD_POINTS`, or go live on the shared account. The single
   user decision — go live — is taken only when
   `python3 tools/go_live_gate.py` prints READY for that book
   (`docs/expert_scalper_charter_2026-12-06.md` §3).
