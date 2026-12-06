# Expert-scalper charter — autonomy, deployment path, and the go-live decision

Date: 2026-12-06. Trigger: the user asked the agent to act as expert scalper
(and other setups in this repo), proceed with self-improvement, and update the
repo so autosync consolidates the changes — with the **only** decision left to
the user being *go live when we are ready*.

**Answer: yes, that operating model works — with one boundary that protects
the money.** This charter is that boundary, written down so future sessions
cannot drift across it. It changes no strategy parameter, no
`TRADING_MODE`, no service unit, and no risk limit. Current verdict for both
books remains **NO-GO** (`plans/gold.json`, `plans/btc.json`,
`python3 tools/go_live_gate.py`).

## 1. Who decides what

| Decision / action | Owner |
|---|---|
| Monitoring, audits, data-integrity checks, heartbeat review | Agent (autonomous) |
| Running the smoke gate + plan validation before any deploy | Agent (autonomous, mandatory) |
| Research execution **inside a pre-registered plan phase** (e.g. BREAKOUT-B collection after 2027-02-01, BTC recon on the box) | Agent (autonomous, plan-gated) |
| Drafting a *new* hypothesis for pre-registration (rule + window + gate, written before touching unseen data) | Agent drafts; parameters stay frozen until cold OOS passes |
| Code fixes, tests, docs, plans, `STATUS.md` rows, PRs from the Arena branch | Agent (autonomous) |
| Merging a paper-safe PR to `main` so autosync deploys it to the paper books | One click by the user (or their standing merge policy) — see §2 |
| **Go live**: flipping `TRADING_MODE` to `LIVE`, funding a live account, choosing live size/limits | **User only**, and only after `tools/go_live_gate.py` prints READY |
| Changing `MAX_SPREAD_POINTS`, daily-loss/trade caps, service units, or any strategy parameter | User only (AGENTS.md hard rules) |

The agent never flips `TRADING_MODE`, never edits strategy parameters to make
a result look better, never re-tunes on inspected data, and never weakens
`tests/` or `tools/smoke_test.py` (`AGENTS.md` → "Hard rules"). If a step
needs the MT5 box (`scalping`), the agent hands back the exact command from
`RUNBOOK.md` instead of guessing.

## 2. How a change reaches the running books (autosync path)

1. Agent works on the Arena branch (`arena/17da81bb-scalper`) and opens a PR.
2. User merges to `main`. **Merge = deploy to paper only.** Both books stay
   `FORWARD_TEST`; a merge can never send a real order.
3. On `scalping`, `scalper-autosync.timer` (15 min) pulls `main`, runs
   `tools/smoke_test.py`, rolls back on failure, and restarts only the units
   whose runtime paths changed (`docs/`, `tests/`, `tools/`, `plans/` are
   inert — they restart nothing). It then publishes fresh `logs/` data back
   as `data collection N` commits.
4. **Going live is deliberately NOT part of this path.** It is a separate,
   signed config decision (§3), never bundled into an autosync tick with
   unreviewed code.

So the user's recurring decision is just "merge this paper-safe PR or not";
the go-live decision happens once, when the gate says ready.

## 3. "Ready" means this — and only the user signs it

`python3 tools/go_live_gate.py [--book gold|btc]` is the single fail-closed
checklist (numbers from `docs/live_readiness_review_2026-10-23.md` §6 and
`plans/*.json` — cited there, not invented by the tool):

1. Plan verdict is not NO-GO; `TRADING_MODE` still `FORWARD_TEST`.
2. Ledger balance chain intact for the current book (`data_integrity`).
3. Engine heartbeat fresh + `ok` (`engine_liveness`).
4. Forward cohort with power: n ≥ 300 **and** bootstrap 95% mean-R CI above
   zero **and** PF ≥ 1.25 — raw trade count alone never passes.
5. Cold-OOS evidence on file (`docs/go_live_evidence/<book>.json`, template:
   `TEMPLATE.json` in the same folder): n ≥ 100, CI low > 0, ≥ 4/4
   walk-forward folds positive, report in repo.
6. Demo execution drill evidence: ≥ 20 trades at 0.01 lots incl. kill-switch
   drill, report in repo.
7. Separate live account (isolated mode or evidence) — never first-live on
   the shared XM account — and equity floor enabled.

Output is `READY FOR USER DECISION` or `NOT READY — failing: …`. The tool
never prints approval and never writes anything. When it says READY, the
user's signed go-live row in `STATUS.md` is the final step — that row, and
nothing else, promotes a book (AGENTS.md).

## 4. The expert loop each session

1. **Observe**: `go_live_gate.py`, `tools/check_data.py`,
   `tools/execution_plan.py <book> --status`, published heartbeat/ledgers.
2. **Work only the plan's next phase** ("follow execution plan gold/bitcoin"
   semantics in `AGENTS.md`). Today: Gold BREAKOUT-B is sealed until
   2027-02-01; BTC's next parallel phase is broker recon (needs the box).
3. **Hypothesise on paper only**: anything learned from inspected ledgers is
   labelled exploratory and becomes, at most, a pre-registration draft for
   unseen data — never a parameter edit.
4. **Ship safely**: smoke gate + plan validation green, one `STATUS.md`
   changelog row, PR to `main` for autosync. Definition of done:
   `AGENTS.md` → "Definition of done for any change".

## 5. Where the truth lives

Decisions/state: `STATUS.md`. Layout: `ARCHITECTURE.md`. Box commands:
`RUNBOOK.md`. Plan as data: `plans/gold.json`, `plans/btc.json`. Evidence
gate: `tools/go_live_gate.py`. Latest expert audit:
`docs/expert_audit_2026-12-06.md`.
