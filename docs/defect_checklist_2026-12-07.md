# Defect checklist — scalper

Working record of the defects found in the 2026-12-07 review, what has been
merged, and what has been verified **on the box** (`scalping`). A row is only
`DONE` when it is merged *and* verified on the server — merged alone is `MERGED`.

Status: `DONE` = merged + verified on the box · `MERGED` = on main, box
verification pending · `IN PROGRESS` = branch open · `PENDING` = not started

| # | Defect | Fix (PR) | Merged | Verified on box | Status |
|---|---|---|---|---|---|
| 1 | `error_page` returned **200** with the traceback and the checkout path in the body — a crashed page looked healthy | #109 | `fcff016` | `dfe84a3` · `deployed dfe84a3 (code files: 3, smoke: ok)` · restarted both dashboards · 7/7 routes → 500 with `X-Error-Ref`, no leak | **DONE** |
| 2 | No `/health`; liveness could only be asked by rendering a whole page | #110 | `44c2318` | `68f71ab` · live `200` on `:8088` (gold) and `:8089` (btc), correct `book`, honest `stale` with a real age | **DONE** |
| — | Doc: the `/health` recipe shipped with #110 named ports `8000/8001`; the units use `8088/8089` | #111 | `177ec4d` | docs only, no tick needed | **DONE** |
| 3 | `heartbeat.json` btc `open_positions: 1` vs `paper_account.json` `position: null` — the reconciling alert was gated on the engine being **fresh**, so it was silent exactly when the data was stale | this PR | pending | pending | **IN PROGRESS** |
| 4 | Clock evidence expires **2026-12-18T21:59:30Z** (11.4 days from 2026-12-07); `MAX_EVIDENCE_AGE` 14 d; last observation 2026-12-04T21:59:30Z. Telegram unconfigured, so `run_once` returns `not_configured` **before it computes a band** — the 7/3/1/0-day warnings are unreachable and the log line carries a credential error with no date | this PR | pending | pending | **IN PROGRESS** |
| 5 | `tools/xm_clock_evidence.py` `--help` taught `--observed-from … e.g. 2026-12-06T16:00:00Z`, and `docs/xm_quote_feed.md` carried a paste-ready `<YYYY-MM-DDTHH:MM:SSZ>` step — the same trap #108 removed from the probe | this PR | pending | pending | **IN PROGRESS** |
| 6 | **Recorded wrong, then corrected.** `RUNBOOK.md:644` `sed` does match — does not reproduce. Real defects in the same recipe: a `sed` that matches nothing exits 0 while the switch stays off, and `install` in step 3 overwrites the file, silently reverting the *other* switch | this PR | pending | pending | **IN PROGRESS** |
| 7 | `/api/*` routes answer **200** with `{"error": …}`, so a failed API looks healthy to `curl -f` | — | — | — | PENDING |
| 8 | The `autosync` gate was intermittently red: the learned report embedded a wall-clock `age_hours` float **and** a fractional `days_left`, so it changed on every tick and "an unchanged report does not add a commit" was timing-dependent (1 run in 3). Both now quantised to whole hours/days; **0 failures in 8 runs** | this PR | pending | pending | **IN PROGRESS** |
| 9 | `/xm` and `/xm/btc` are the only HTML routes with **no `error_page`** — a failure there returns a bare 500 with no reference and no journal tag | — | — | — | PENDING |
| 10 | **The deploy gate was blind: `httpx` was undeclared, so 10 route suites skipped and `SKIP` was counted as a pass.** `SMOKE TEST PASSED (52 checks, 10 skipped)` was 42 real checks with both dashboards' routes untested. Fixed by declaring `httpx` and naming every unrun suite | #116 + this PR | — | — | **IN PROGRESS** |
| 11 | **The four route suites are not hermetic against the XM switches.** They import `dashboard` → `xm_quotes` → `load_env_vars()`, which reads the host's live `/etc/scalper/xm-clock.env`. With `GOLD_CLOCK_SOURCE=xm` on (the box's real config), `test_gold_route` fails 5, `test_gold_consensus_route` 7, `test_btc_consensus_route` 3, `test_btc_route` 3. Installing `httpx` on the box turned the deploy gate red. The gate now runs with the switches isolated; **the live `xm`-on configuration still has no test coverage — that is the remaining gap** | this PR (isolation) | — | — | **PARTIAL** |

## Evidence behind each row

**#1** — old body: `HTTP 200` + `Traceback (most recent call last)` + `/home/user/scalper/`.
Now: 500, `RR-<8 hex>` in `X-Error-Ref` and the body, traceback only in the journal.

**#2** — `curl -sS localhost:8088/health` → `{"status":"stale","book":"gold","age_minutes":1202.6}`;
`:8089` → `{"status":"stale","book":"btc","age_minutes":1946.6}`. Stale is the
designed answer: the dashboards are serving while their `live_status.json` is old.

**#3** — the alert exists but is gated on `health["verdict"] == "ok"`. Both books
have been `stale` since 2026-12-06 (btc 03:08Z, gold 15:32Z), so the one signal
that would flag the disagreement is suppressed by the very staleness that makes
the numbers disagree. The frozen btc `open_positions: 1` is a 32-hour-old snapshot.

**#8** — reproduced on a clean `origin/main` worktree (run 7 of a loop). The
learning report carries `age_hours: 1162.67 → 1162.68` between two runs, so it is
never byte-identical and commits again.

## Rules these fixes obey

No `TRADING_MODE`, service-unit or `MAX_SPREAD_POINTS` change; no strategy-parameter
edge; no existing test edited to pass (new files are added); `btc/golden.py` not
re-pinned; `tools/smoke_test.py` not weakened; `data/*.csv` and `logs/*.jsonl`
untouched; no readiness claim without a signed `STATUS.md` row.
