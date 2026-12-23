# Execution Plan — Pending Work & Follow-ups

Last updated: **2026-12-17** (baseline `main` at `0c28940`, PR #179).

This tracks what is already merged and what remains to verify, clean up, or
build next. Keep it short and check items off as they land.

---

## Completed & Merged

- [x] **PR #173** (`0b61add`) — 18 review fixes across backend, frontend, scripts, tests, and CI.
- [x] **PR #174** (`e6a1da8`) — `mt5/GoldReadOnlyBridge.mq5` (`1.02`) `JsonEscape` hex-code fix (`0 errors, 0 warnings` in MetaEditor; live bridge verified with `0` rejects).
- [x] **PR #175** (`efd1d1d`) — Option A 7-vote consensus Telegram alerts (`STRONG` `5/7` / `VERY STRONG` `6–7/7`, silent pullback/confirmation waits, `INVALID` + 15-min cooldown) and quieter live zone pushes (`TRIGGER,STOP,TARGET,INVALID` only on Telegram).
- [x] **PR #176** (`5e621dc`) — Browser liquidity beep (1 beep `WATCH`, 3 `HIGH`, 1 per new sweep).
- [x] **PR #177** (`5d1f26f`) — Hypothetical signal journal (`gold_bot/journal.py`, `gold_bot/journal_report.py`, `docs/signal-journal.md`). *(Replaces the standalone "Shadow Alert Journal" backlog item.)*
- [x] **PR #178** (`42e527b`) — Observational FVG holdout breakdown (`docs/fvg-evaluation.md`) and standalone `mt5/ExportHistoricalTicks.mq5` script (`docs/mt5-tick-export.md`).
- [x] **PR #179** (`0c28940`) — Prospective MT5 market-data capture (`gold_bot/research_capture.py`, `docs/prospective-market-data.md`).

---

## P0 — Immediate Live Verification (No Code Changes)

Run once Gold resumes active ticks and closed M5 bars after rollover:

- [ ] **Hard-refresh `/` and `/chart`** (`Ctrl+Shift+R`) so browsers load updated JS (`ui_helpers.js`, `CONSENSUS_*` labels, liquidity beep toggle).
- [ ] **Verify live alerts & feed freshness:**
  ```bash
  curl -s http://127.0.0.1:8080/api/live-alerts | python3 -m json.tool
  ```
  Confirm `telegram_enabled: true`, `feed_fresh: true`, `last_processed` advancing every 5 minutes, `zone_telegram_events: ["INVALID", "STOP", "TARGET", "TRIGGER"]`, and `consensus.enabled: true` (`min_votes: 5`).
- [ ] **Verify prospective market-data capture is writing:**
  ```bash
  curl -s http://127.0.0.1:8080/api/mt5/status | python3 -m json.tool
  ```
  Confirm the capture path, start time, latest bar, and no capture error.
- [ ] **Opt into the hypothetical signal journal (recommended):**
  Add `GOLD_JOURNAL=1` to `/etc/gold-scalper/mt5-bridge.env` (or private `.env`) and restart (`bash scripts/restart_engine.sh`) so live `CONSENSUS_READY` and zone `TRIGGER` calls log to `data/journal.jsonl` and report TP1/stop/timeout outcomes.
  *(Note: `GOLD_JOURNAL` defaults to off; see [`docs/signal-journal.md`](signal-journal.md).)*
- [ ] **Verify `python3 -m gold_bot.selfcheck --no-tests`** returns `RESULT: SANE` on the latest `origin/main` build.

---

## P1 — Server Hygiene (`root@192.168.0.148`, ~5 min)

- [ ] **Update autosync cron quoting:** re-run `bash scripts/install_autosync.sh` once inside `/root/scalper-app`.
- [ ] **Archive/remove unused MT5 scratch copies** so future MetaEditor sessions do not open a stale tab (like `1.05`):
  - `/root/mt5-regime-check/`
  - `/root/mt5-bridge-build/`
  - `/root/mt5-risk-check/`
  - `/root/mt5-bridge-backup-20261209-095510/`
  Keep `/root/scalper-app/mt5/GoldReadOnlyBridge.mq5` and MT5's live `MQL5/Experts/GoldReadOnlyBridge.mq5` (`1.02`).
- [ ] **Confirm `DATA_REFRESH` choice:** leave at the new default (`0`) to avoid 15-minute `data/GOLD_M5.csv` autosync commits; only add `DATA_REFRESH=1` to `/etc/gold-scalper/mt5-bridge.env` if legacy CSV updates are still wanted.
- [ ] **Back up local gitignored data periodically:** `data/journal.jsonl` and `data/research_capture/` live only on the service host and are excluded from Git.

---

## P2 — Data Collection & Evaluation (Weeks to Months)

- [ ] **Resume London–NY sweep research (2026-12-23):** PR #230 added the research-only `rule_eval.sweep`. The first server replay was underpowered and failed: 15 sweep trades, +0.010R, t +0.6; `peek` was not seen (35 trades, t +0.1; second half had one trade). On return, obtain a larger verified MT5 M5 export with observed spread, predeclare a holdout before reviewing results, and run `python3 -m gold_bot.rule_eval --csv VERIFIED_M5.csv --rules sweep,peek --split HOLDOUT_DATE`. Require a valid positive control and a passing sweep before any paper forward-test; do not place live orders.
- [ ] **Run `python3 -m gold_bot.journal_report`** after enough live unseen `CONSENSUS_READY` / `TRIGGER` signals accumulate (review TP1 rate, expectancy, and total R by side, source, and strength before tuning thresholds).
- [ ] **Review prospective capture coverage:** let `data/research_capture/` run steadily (target ≥ 120 days for the evaluator's 60-day train / 60-day holdout split), then export with:
  ```bash
  python3 -m gold_bot.research_capture
  ```
  and audit gaps/DST transitions before analyzing.
- [ ] **Optional historical tick export:** if XM provides historical Bid/Ask ticks for the desired range, run `mt5/ExportHistoricalTicks.mq5` (see [`docs/mt5-tick-export.md`](mt5-tick-export.md)) and build a validated conversion/replay step before passing data to `consensus_eval`. *(Remember: raw tick CSV is not directly accepted by `consensus_eval`.)*
- [ ] **Keep FVG analysis observational:** treat `python3 -m gold_bot.consensus_eval` FVG subgroup output (see [`docs/fvg-evaluation.md`](fvg-evaluation.md)) as research context only; any live filter requires a separate predeclared holdout and paper forward-test.

---

## P3 — Open / Conflicting PRs to Triage

All three pre-existing open PRs conflict with `main` and need an explicit disposition:

- [ ] **PR #166** — The descriptive current/previous break-sequence labels have been reimplemented on the current structure panel, without its proposed extra Telegram alerts. The newer CHoCH reversal state machine is separate. The original PR should not be merged as-is: its oscillation check does not catch an alternating two-state sequence. Decide whether the unported alert feature is still wanted before closing it.
- [ ] **PR #158** (**draft**) — Do not merge as-is. Its gate overlaps, but does not replace, today's independent zone, consensus, CHoCH and liquidity alert streams; suppressing the older zone sender alone would not establish a universal gate. Its name-only news filter can miss important events and conflicts with documentation claiming all USD events are blocked. Current consensus checks freshness and spread but has no equivalent calendar blackout, so the need for a news gate is not eliminated. Any revival needs an explicitly scoped, fail-closed design across the intended streams, conservative calendar handling, updated documentation, and broker/terminal validation.
- [ ] **PR #119** — The `tools/learning_report.py` producer and its published report are absent from current `main`; the old churn fix is not directly applicable. Do not restore the removed tool just to merge it. Confirm whether the report is still wanted before closing.

---

## P4 — Optional / Later Backlog

- [ ] **Tune consensus alert threshold** only after inspecting live `journal_report` data (e.g. set `GOLD_CONSENSUS_MIN_VOTES=6` if `5/7` proves too frequent, or `GOLD_CONSENSUS_SEND_WAIT=0` to mute silent pullback/confirmation waits).
- [ ] **Update `data/xauusd_annual.csv`** with the `2026-12-31` annual row once 2026 closes (currently ends at `2025-12-31`).
- [ ] **Optional broker-verified sizing:** only after validating signals over a meaningful sample, opt into `InpShareRiskSnapshot=true` in MT5 EA inputs (keep secrets and account numbers out of Git and chat).
- [ ] **Optional minor log cleanup:** suppress harmless pre-disconnect `BrokenPipeError` tracebacks on HTTP responses in `gold_bot/server.py` / `out/engine.log`.
- [ ] **Optional CI housekeeping:** bump `actions/checkout`, `actions/setup-node` (from `v4`), and `actions/setup-python` (from `v5`) when GitHub Actions migrates off Node.js 20.

---

## Guardrails

- Dashboard and alerts remain **read-only** analysis — never treat consensus, zone alerts, or journal statistics as trade approval or guaranteed edge.
- Never commit `.env`, bearer tokens, `.set` files, account snapshots, `data/journal.jsonl`, or `data/research_capture/`.
- Verify any future live strategy or filter rule with costs, fresh chronological holdout data, and paper forward-testing before risking real capital.
