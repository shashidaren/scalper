# Automated paper-book reports — 2026-12-06

## Decision and scope

The user chose **scheduled research/status reports published to Git**, not automatic
strategy changes. Gold and Bitcoin both remain in `FORWARD_TEST`; this change
keeps both trading configurations and execution paths untouched.

`tools/learning_report.py` is a deterministic, standard-library-only, read-only
review. It reads:

- `logs/paper_account.json` and `btc/logs/paper_account.json`;
- the compact `logs/ledger.jsonl` and `btc/logs/ledger.jsonl`;
- `logs/heartbeat.json`;
- `plans/gold.json` and `plans/btc.json`.

It reports, per book, the plan verdict/next phase, the published engine-health
snapshot, paper-account state, current-book results, last-20/last-50 windows,
UTC-day performance and basic account/ledger consistency. The report separates
positive, negative and flat exits; a breakeven is not silently counted as a
negative-P&L exit in its displayed metrics. Current-book selection uses the
paper account's `closed` count to exclude pre-reset ledger history, matching the
existing data-integrity convention.

If account/ledger records disagree, the report marks the book `review` and
suppresses performance metrics rather than choosing the more favorable number.
Missing health is `unknown`, never inferred to be healthy. If the published
heartbeat says `stale`, the report says to verify on the MT5 host; it does not
restart services or infer a cause.

## Explicit non-goals / safety boundary

The tool does **not**:

- import `config`, `btc/config.py`, strategy or engine code;
- fetch candles, connect to MT5, inspect raw `trades.jsonl`, or use a market feed;
- run sweeps, rank candidates, change strategy parameters or advance a plan;
- place, modify or close orders; change `TRADING_MODE`; promote either book;
- treat recent profit, sample size or a generated report as a research/live gate.

This is monitoring and retrospective analysis, not a self-modifying trading
system. The existing preregistration and cold-OOS rules still govern strategy
research; a human decision is still required before any strategy adoption or
LIVE decision. The report's `automation_policy` is serialized in JSON, and the
Markdown report states the same boundary.

## Schedule and Git publication

No new scheduler is added. `tools/autosync.sh` already runs every 15 minutes on
the server. When this change reaches `main`, each enabled data-publish run will:

1. export the compact trade ledgers;
2. refresh the existing hourly/verdict-flip heartbeat;
3. run `tools/learning_report.py --write`;
4. stage `logs/learning_report.json` and `logs/learning_report.md` alongside the
   existing paper state in the ordinary `data collection N` commit.

The report contains source timestamps and the UTC report date; identical input
files do not cause report-only commit churn. It changes when paper records,
heartbeat, plans, or the UTC day change. Any generation error is a warning and
does not block publishing trade data or deploying code. `AUTOSYNC_LEARNING_REPORT=0`
opts out of report refresh; `AUTOSYNC_PUBLISH_DATA=0` disables the whole data
publication phase, including reports. The reports are Git-published with the
paper data, not sent to Telegram or another notification service.

`tools/learning_report.py` alone is under `tools/`, which the deploy policy
classifies as inert for trading services. This change must not stop/restart
Gold or BTC. The only new persisted files are under `logs/`, and `.gitignore`
permits only the two named report artifacts in addition to the existing published
state.

## Commands

Run on the server (`/root/scalper`) after the code is on that host:

```bash
python3 tools/learning_report.py                  # fresh Markdown to stdout; no writes
python3 tools/learning_report.py --json           # fresh JSON to stdout; no writes
cat logs/learning_report.md                       # last autosync-published snapshot
python3 tools/heartbeat.py --check                # confirm current engine liveness separately
python3 tools/execution_plan.py bitcoin --status  # plan + published BTC state
python3 tools/execution_plan.py gold --status     # plan + published Gold state
```

`--write` is intended for autosync (or a deliberate local refresh); it only
atomically replaces the two report files, and only when their content differs.
The report should be cross-checked with the current execution plan and heartbeat
before acting on any operational warning.

## Verification and rollout status

Hermetic checks cover reset-aware current-book metrics, windows, malformed or
inconsistent state, missing/stale heartbeat, position-count discrepancy,
read-only output and stable/atomic artifact writing. The autosync integration
suite verifies that both report formats are included in the data commit, reflect
a newly closed trade, remain unchanged when inputs are unchanged, and respect
the opt-out. Both suites are included in `tools/smoke_test.py`.

This change is on the active Arena branch. It has **not** been merged/deployed
from this checkout, and no production timer was modified or triggered here. The
last published heartbeat available during implementation was timestamped
`2026-12-06T15:00:12Z`; it reported Gold `ok` and BTC `stale` (about 712 minutes
since BTC's last engine-status write). The sandbox has no machine-local
`live_status.json` or MT5 bridge, so verify BTC on the server using
`python3 btc/server_check.py` and `systemctl status scalper-btc-bot` before
relying on its paper observations.
