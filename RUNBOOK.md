# Runbook

All of these run on `scalping`, from `/root/scalper`, unless noted. The sandbox cannot reach the server.

## Follow the execution plan (start here on a new session)

The roadmap for each book is data, not memory:

```bash
python3 tools/execution_plan.py gold                # next phase + exit gate + hard rules
python3 tools/execution_plan.py bitcoin --status    # same, plus the published paper book
python3 tools/execution_plan.py gold --list         # every phase and its status
python3 tools/execution_plan.py --validate          # both plans; exit 1 = the plan rotted
python3 tools/execution_plan.py bitcoin --json      # resolved plan for tooling
```

The files are `plans/gold.json` and `plans/btc.json`; read `AGENTS.md` before
editing either. Editing a plan is safe for the books — `plans/` is inert for
all four units, so no service restarts — but a plan that cites a missing file
or points `next` at a blocked phase fails `--validate` and the smoke gate.

The same roadmap in prose: `/readiness` on `:8088` (gold) and `:8089` (bitcoin).

## Health

```bash
journalctl -u scalper-bot -n 40 --no-pager
journalctl -u scalper-btc-bot -n 40 --no-pager
cat logs/connection_status.json logs/live_status.json
cat btc/logs/live_status.json
```

A missing `spread_gate` field in `live_status.json` means the running process predates the gate banner. That is a deploy-skew signal, not a strategy signal.

### "Is it actually running?" — from anywhere

`logs/heartbeat.json` is the published answer: it carries the **age** of each
engine's `live_status.json`, so a checkout can tell "healthy and idle" from
"died on Friday night". Autosync rewrites it hourly (or immediately when a
verdict flips), so `as_of_utc` may be up to an hour old — it says so itself.

```bash
python3 tools/heartbeat.py --check     # print it; exit 1 unless both books are ok
cat logs/heartbeat.json                # same thing as published
```

`verdict: stale` means a `live_status.json` is older than
`HEARTBEAT_STALE_MINUTES` (10) — the engine is not looping. `unknown` means
there is no such file at all (never started, or the log dir is wrong).
Neither one is ever reported as `ok`. On the box, confirm with
`systemctl is-active` and `python3 btc/server_check.py`.

### "Is the dashboard answering?" — `/health`

Each dashboard answers `/health` without rendering a page: no template, no
market feed, no MT5. Use it for a probe instead of `/`, which renders the whole
overview and so cannot be polled cheaply or frequently.

```bash
curl -s localhost:8088/health | python3 -m json.tool      # gold  (scalper-dashboard)
curl -s localhost:8089/health | python3 -m json.tool      # btc   (scalper-btc-dashboard)
```

Use `-sS` if you are scripting it: bare `-s` swallows the connection error and
a closed port then looks like an empty response rather than a failure.

It reports **liveness**, not readiness, and that distinction is deliberate:

- it answers **200** whenever the process is serving, even with
  `"status": "stale"` in the body — a stale `live_status.json` is the normal
  weekend state, and a liveness probe that fails on it pages somebody for a
  quiet market;
- `sources.live_status.state` is `fresh` / `stale` / `unknown` / `unreadable`,
  with `age_minutes` when a timestamp could be read;
- a broken source is named by exception **class** only — never its message,
  traceback or a path.

`"status": "ok"` means the dashboard is up *and* its data is fresh. Readiness
(both books, Phase gates, go-live) stays on `/readiness`.

## LIVE position protection

LIVE only (`docs/live_protection_2026-10-23.md`). Inert in `FORWARD_TEST`.

```bash
cat logs/live_positions.json                          # tickets the guard protects
grep LIVE-GUARD logs/system.jsonl | tail -20
journalctl -u scalper-bot -n 50 --no-pager | grep -E 'LIVE-GUARD|stop verified'
```

Every fill is followed by a read-back that proves a stop is attached 2×ATR from
the **actual** fill price; between fills, a lost stop is restored and the BE
ratchet fires once at `BE_TRIGGER_R` (1.5R). Lines to act on:

- `stop NOT verified: <status>` — the stop is not proven; check that ticket in MT5.
- `EMERGENCY-CLOSED` — a naked position was closed (`LIVE_NAKED_POSITION_ACTION=close`).
- `UNPROTECTED POSITION - act manually` — repair failed; close it by hand.
- `never confirmed` / `unconfirmed` — repair accepted but the broker could not be
  re-read; it was **not** closed. Verify in MT5.

Disable without touching the engine: `LIVE_PROTECT_ENABLED = False` in
`config.py` (stops being managed, nothing is undone).

## Risk controls (weekend flat, equity floor)

Both live in `risk_guard.py`; the measurements are in
`docs/risk_controls_2026-10-23.md`.

```bash
python3 risk_guard.py                 # floor status: start, peak, floor, halted_at
python3 risk_guard.py --reset         # clear a latched floor (deliberate action)
cat logs/equity_floor.json

# BTC has its OWN floor state (btc/logs/equity_floor.json). The plain command
# above only ever touches gold's.
python3 btc/tool.py risk_guard.py
python3 btc/tool.py risk_guard.py --reset
grep -E 'RISK|weekend flat|closed at market' logs/system.jsonl | tail -20
```

- **Weekend flat** — **gold only** (BTC trades through the weekend, decided
  2026-10-24). Gold's open positions are closed at market from Friday 20:00 UTC
  and there are no entries until Monday 00:00 UTC. A `[LIVE-GUARD] ... closed
  at market (WEEKEND)` or a paper `SIM_EXIT reason=WEEKEND` line is this rule
  working. `WEEKEND_FLAT_ENABLED` is set exactly once in each config file; a
  second assignment silently overrides the first (that was the 2026-10-23/24
  bug).
- **Equity floor** — `[RISK] EQUITY FLOOR HIT` latches: new entries stop, open
  positions keep their stops, and the engine keeps managing them. It does not
  un-latch on a bounce; reset it deliberately once you know why it fired.
  **The state is per instance**, and both bots read the same shared MT5 equity,
  so one bad enough day latches both. Resetting gold does not reset BTC: you
  need both `--reset` commands above. Confirm with
  `grep "Equity floor" logs/system.jsonl btc/logs/system.jsonl | tail -2` —
  each line prints the reference it latched (`start`) and the resulting floor.
- **Hold cap** — `MAX_HOLD_MINUTES = 0` (off). Measured as noise; the weekend
  rule already bounds the worst hold at ~72h.

## Kill switch

Stops new entries only. Open positions keep their broker SL/TP. The LIVE guard
keeps protecting them (it is independent of the kill switch).

```bash
touch /root/scalper/logs/KILL_SWITCH
rm    /root/scalper/logs/KILL_SWITCH
```

## Autosync (the timer path)

`tools/autosync.sh` publishes the paper state and deploys merged code behind a
smoke gate. Full reference: [`docs/AUTOSYNC.md`](docs/AUTOSYNC.md).

```bash
tools/autosync.sh --status                       # trigger, last run age, last digest
systemctl list-timers scalper-autosync.timer     # NEXT / LAST
crontab -l | grep -E '(autosync|deploy)\.sh'     # must be empty while the timer runs
tail -60 logs/autosync.log                       # digests, one block per run
cat logs/learning_report.md                       # last Git-published Gold + BTC review
python3 tools/learning_report.py                  # rebuild/read current local inputs, stdout only
python3 tools/learning_report.py --json           # machine-readable status
python3 tools/learning_report.py --write          # refresh report artifacts locally
tail -20 logs/smoke.log                           # only when a deploy was rolled back
sudo -H /root/scalper/tools/autosync.sh          # force a run now
AUTOSYNC_PUBLISH_DATA=0 tools/autosync.sh        # deploy only, publish nothing
AUTO_DEPLOY=0 tools/autosync.sh                  # publish only, deploy nothing
```

What it does each run: export the compact ledgers and heartbeat, build the
report-only `logs/learning_report.{json,md}`, commit these with both paper
accounts as `data collection N` and push → merge `origin/main` if it advanced
(data conflicts = server wins) → `tools/smoke_test.py` → roll back on failure →
restart only the units that were active and whose runtime paths changed →
integrity, freshness and docs advisories.

The report is descriptive only: no candle research, parameter tuning, strategy
selection, paper/live mode change, order, or approval. It updates when the
source records change (or the UTC date rolls); unchanged inputs do not create
report churn. It is published by the existing autosync timer after this code is
merged to `main`, not by a new timer. To opt out on the host, use the service
drop-in setting `AUTOSYNC_LEARNING_REPORT=0`; do not edit the tracked unit file.

The deploy **time**, not the PR merge time, is the era cutover:

```bash
git log --grep 'autosync: merge upstream' --format='%H %cI' -1
```

`deploy.sh` is still here for a manual, deploy-only pull. Do not run both cron
lines; they share `logs/deploy.lock` and the loser logs a skip every tick.

## Deploy (manual)

```bash
cd /root/scalper && DEPLOY_BRANCH=main ./deploy.sh
```

Log lines that matter:

- `restarted scalper-bot at <sha>` — a runtime path changed
- `restart skipped` — docs, research, tests, or markdown only
- `DIRTY TREE` — a tracked file is modified; pull will not proceed
- `PULL FAILED` — fetch, checkout, or ff-only pull failed; nothing restarted
- `deploy already running` — overlapping cron tick, expected

`docs/`, `research/`, `tests/`, `*.md`, and `deploy.sh` are not runtime inputs. Anything else restarts.

## Gold research

```bash
mt5env/bin/python backtest.py
mt5env/bin/python research/parity_test.py
mt5env/bin/python research/strategy_sweep.py --verify
mt5env/bin/python research/strategy_sweep.py --candidates
mt5env/bin/python research/loss_analysis.py
```

`--verify` has to reproduce `backtest.py` before a sweep is evidence.

## Gold BREAKOUT-B: collect the reserved window, not the tracked CSV

On `scalping`, **after 2027-02-01 01:00 UTC** (the export must bracket both
boundaries), from `/root/scalper` run:

```bash
cd /root/scalper && test ! -e data/GOLD_M5_breakout_b_v2.csv && mt5env/bin/python fetch_data.py --symbol GOLD --timeframe M5 --bars 20000 --start-pos 1 --out data/GOLD_M5_breakout_b_v2.csv
python3 research/breakout_b_inventory.py data/GOLD_M5_breakout_b_v2.csv
```

Keep the unmodified ignored CSV on the box; do not replace `data/GOLD_M5.csv`.
The inventory prints metadata only. Check timestamp coverage against the XM
session calendar and confirm nobody inspected outcomes to choose the window.
Record hashes and provenance in `docs/research_plan_breakout_2026-10-24.md`
for review. If the export is short or the reservation compromised, stop; do
not substitute a different interval, run a sweep, or mark phase 1 done.

## BTC gate

Read-only. Do not edit `btc/config.py` from these.

Hypothesis D (`BTC-ORB-EU-H1`) is pre-registered but **not run**. The deciding
window is XM H1 `time < 2024-06-25 22:00 UTC` — the only era this repo has never
read. Freeze it in this order, before any sweep (phase 1 of `plans/btc.json`):

```bash
python3 btc/freeze.py --status        # PENDING / FROZEN / DRIFT. Start here.

mt5env/bin/python btc/recon.py --timeframe H1 --bars 44000 --out data/BTCUSD_H1_pre2024.csv
python3 btc/freeze.py --csv data/BTCUSD_H1_pre2024.csv --timeframe H1 \
    --cutoff "2024-06-25 22:00:00" \
    --out btc/manifests/btc_orb_eu_h1_2026-10-31.json
python3 btc/freeze.py --status        # after the freeze: FROZEN, no [DRIFT] lines
git add btc/manifests/ plans/btc.json && git commit \
    -m "freeze BTC-ORB-EU-H1 window"   # hash BEFORE any sweep
```

`--status` is read-only and reconciles the two records: the manifest on disk and
`pre_registration.freeze` in `plans/btc.json`. Exit 0 = they agree (pending or
frozen), 1 = drift or an unsafe manifest (rejected, already inspected, cutoff
inside the inspected era, sha256 mismatch), 2 = unreadable plan. Between the
freeze and the commit it deliberately reports `DRIFT` ("manifest exists but the
plan does not record it") — that is the cue to record `state: "frozen"` and the
sha256 in the same commit, not a fault.

`btc/freeze.py` refuses the burnt H1 sha256, a cutoff inside the inspected era,
duplicate/out-of-order timestamps, a pull too short for the pre-declared
minimums, and it will not overwrite an existing manifest. `--bars 20000` is
wrong here: 20k H1 bars start in 2024-06, i.e. inside the inspected era.

The screen that justified the hypothesis (proxy only — never evidence):

```bash
python3 btc/session_screen.py --self-test
python3 btc/session_screen.py --csv /tmp/proxy/BTC_1h.csv --family orb --entry-mode stop --eras
```

```bash
cd /root/scalper && bash docs/collect-2026-10-07/collect_phase1c.sh
# writes /root/ops/collect-2026-10-07/collection.md
```

Manual pieces, if the collect script is not what you want:

```bash
mt5env/bin/python btc/recon.py --timeframe H1 --bars 20000 --out data/BTCUSD_H1.csv
mt5env/bin/python btc/tool.py btc/edge_screen.py --family donchian --csv data/BTCUSD_H1.csv
mt5env/bin/python btc/tool.py btc/train_select.py --family donchian --csv data/BTCUSD_H1.csv
mt5env/bin/python btc/tool.py btc/strategy_btc_test.py
```

Fail the gate when net ≤ 0, PF < 1.2, n < 60, or g ≤ c. A pass is a document, then a question, not a config edit.

`BTC_STRATEGY=donchian` is refused unless `TRADING_MODE` is `FORWARD_TEST`. Bar-close exits are paper-only.

## Tests that do not need the bridge

```bash
mt5env/bin/python tools/smoke_test.py        # the deploy gate: everything below
python3 tests/test_spread_gate.py
python3 tests/test_risk_sizer.py
python3 tests/test_gold_view.py              # Gold analytics + mocked Yahoo/MT5 feeds; no live requests
python3 tests/test_gold_route.py              # routes + mocked read-only MT5 bridge; no live requests
python3 tests/test_gold_consensus.py         # Gold Consensus votes/states; stdlib, pinned clock, no I/O
python3 tests/test_gold_consensus_accuracy.py # accuracy replay's trade/TP1 arithmetic + no-look-ahead cut; stdlib, <1 s
python3 research/gold_consensus_accuracy.py  # OPTIONAL, ~40 s: the full accuracy report (spent history, not a gate)
python3 tests/test_gold_consensus_route.py  # /gold/consensus routes + mocked read-only MT5 bridge; no live requests
python3 tests/test_telegram_notify.py        # Telegram setup notifier: .env parsing, cards, fake Bot API, dedup rules; stdlib, no network
python3 tests/test_btc_consensus_telegram.py # Bitcoin setup notifier: 15m/90-min rules, own state file; stdlib, no network
python3 tests/test_xm_clock_evidence.py      # broker-clock evidence: bounded runs, unobserved band, trim, live edge; stdlib
python3 tests/test_xm_btc_source.py          # BTC_CLOCK_SOURCE=xm end to end (reader → view → consensus → card, incl. mid-bar live edge); stdlib
python3 tests/test_btc_source_route.py       # xm vs public at route level, no cross-fallback; needs fastapi
python3 tests/test_gold_source_route.py      # GOLD_CLOCK_SOURCE=xm vs default at route level; needs fastapi
python3 tests/test_engine_health_telegram.py # Gold/BTC stale/recovery alerts, fake sender; stdlib, no network
python3 tests/test_paper_guards.py
python3 tests/test_repair_phantom_ledger.py
python3 btc/preflight_test.py
python3 btc/edge_screen_test.py
python3 btc/strategy_btc_test.py
bash tests/test_deploy_services.sh
bash tests/test_autosync.sh
```

`tools/smoke_test.py` is what `autosync.sh` reads: exit 0 = deploy, non-zero =
roll back. It must stay hermetic and fast.

**A dirty tracked file is also a deploy freeze.** `SKIPPED - local code edits
detected on the server` is not about other people's code — it fires on any
modified tracked file, including data. `data/GOLD_M5.csv` is **tracked**, so a
routine `tools/pull_gold_m5.sh` blocks every deploy until you either commit the
pull or `git checkout -- data/GOLD_M5.csv`. The pull script now says so.

**A red gate is a deploy freeze, and it does not announce itself.** After any
`data/GOLD_M5.csv` pull, run the gate by hand before trusting the timer:

```bash
mt5env/bin/python tools/smoke_test.py        # must end "SMOKE TEST PASSED"
tail -40 logs/autosync.log                   # look for repeated rollbacks
git log -1 --format='%h %ci %s'              # vs origin/main: is the box current?
```

Two BTC suites pin golden numbers to the bar file they were measured on
(`btc/golden.py`). A `[SKIP] ... is not the pinned file` line is not a
failure — it means the data window rolled. Re-pin **only** after confirming the
new number is explained, and add a STATUS changelog row; re-pinning to clear a
red light hides the drift it exists to catch.

## `/gold` MT5 candle feed (active)

The active `/gold` and `/api/gold` route reads MT5 broker candles for
`config.SYMBOL` (currently `GOLD`) through the existing RPyC bridge. Native
M1/M5/M15/H1/D1 histories drive charts and analytics; 2m/3m/4m derive from M1,
and 4h derives from H1. No Yahoo/GC=F candle, public XAU quote, local fixture,
or alternate symbol is substituted if MT5 is unavailable. The route fails
closed and identifies the configured symbol/source.

The adapter uses `symbol_info()` and `copy_rates_from_pos()` only. It does not
call MT5 `initialize`, `symbol_select`, `shutdown`, account/position methods or
any order API; it only closes its own RPyC client socket. No trade settings or
`TRADING_MODE` are changed. Candle closes are historical OHLC values, not a
current executable bid/ask or guaranteed fill.

**Timestamps.** MT5 stamps every bar in the broker's **server time** (XM: GMT+2
winter / GMT+3 summer, US DST dates), not UTC. The adapter infers the offset
from the live 1m bar — accepted only while that bar is 0–2 min old in server
time — and converts every stamp to UTC before the clock checks run. The
basis is printed under **Timestamps:** on `/gold` and `/gold/consensus` and
exposed as `time_basis` / `server_offset_seconds` in the JSON. When the
offset cannot be inferred (market closed, delayed history, no last-known
value younger than 7 days) the stamps stay raw server time, the label says
`UTC offset NOT inferred (…)`, and the existing future-stamp/stale checks
fail closed — do not "fix" that by relaxing a check; fix the feed.

**Verify a live response only on the MT5-connected box** (where the configured
RPyC bridge is reachable). This checkout has no live-terminal verification:

```bash
curl --fail --silent --show-error \
  'http://127.0.0.1:8088/api/gold?tf=5m&refresh=1' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("source:", d.get("source_mode"), d.get("source_label")); print("symbol:", d.get("symbol")); print("available:", d.get("available")); print("failed:", d.get("failed"))'
```

Expected source is `mt5`, expected symbol is the current configured Gold symbol,
`server_offset_seconds` is the broker's zone offset in seconds (e.g. `7200` for
XM winter, `10800` in summer, `0` for a UTC server) with `time_basis` starting
`UTC — broker server time … removed`, and `available` should be true when
sufficient broker history is loaded. If
not, inspect `failed[]` and the dashboard service/bridge reachability; do not
change the symbol, enable order behavior, or add a public-price fallback just
to populate the chart. In `/api/gold`, prefer `rows[].candle_close` and inspect
`rows[].price_basis` plus `rows[].source_description` for provenance. The
standalone default `gold_view.build()` is retained as an isolated Yahoo
`GC=F` diagnostic and is **not** the active dashboard route.

## `/gold/consensus` — Gold-only read-only consensus

`/gold/consensus` and `/api/gold/consensus` describe Gold price action from
the **same configured-symbol MT5 candles** as `/gold` (`config.SYMBOL`,
currently `GOLD`; same read-only adapter and 60 s candle cache). Three equally
weighted evidence families — trend, momentum, price structure — each cast at
most one vote per timeframe on **definitely closed** candles of 1m (fast
timing), 5m (main context), 15m and 1h. Two families must agree for
`BULLISH` / `BEARISH`; otherwise `MIXED / NO CONSENSUS` or `INSUFFICIENT DATA`.
Volatility/data quality add caution labels only. 15m/1h are reported as
agreeing or conflicting with the 5m context; 1m never overrides them. The page
is descriptive: it is not a signal, a probability, a strategy gate or an engine
input, and it never places or sizes an order.

The **Volume & Stop-Run Context** block (and `volume_context` /
`trade_setup.volume_timing` in the JSON) compares the last closed candle's
volume with its prior 50 closed candles (spike = mean + 2 stdev, rolling, not
time-of-day adjusted), locates it against the prior 20-bar channel
(0.25×ATR tolerance), labels upthrusts / springs / breakouts / breakdowns, and
localizes a 5m spike to the exact closed 1m bar. It is a label only: it adds no
vote, gate, setup state or order, and broker tick volume is an activity proxy,
not centralized futures volume. Treat a `Volume spike + upthrust` / `spring`
line as a reason to wait for a closed reclaim/rejection, never as a direction.
Details: `docs/dashboard_gold_volume_context_2026-12-02.md`.

The A+ card keeps the **structural** stop when the 10-candle swing is wider than
the `2.20×ATR` cap and stands aside instead of tightening it into the swing. A
`target_path` label warns when the 20-candle range high/low sits between entry
and a TP. `setup_id`, `levels_id` and `levels_as_of` identify the exact level
revision; the page and Telegram show them so a new 5m close cannot silently
change the geometry of a card already sent. Details:
`docs/dashboard_gold_aplus_refinements_2026-12-03.md`.

Fail-closed states to expect and **not** "fix" by changing the symbol, adding
a public feed or relaxing a check:

| Page label | Meaning | Action |
|---|---|---|
| `forming excluded` | newest candle still forming; excluded from every vote | none (normal live state) |
| `Stale` | newest closed candle older than 10 min (1m) / 6 candles (5m+) | market closed, delayed history or dead bridge — check the bridge |
| `1m feed verification failed: …` | the Gold Price tab's M1 check failed for this build | same as a failed `/gold` 1m–4m block |
| `dated in the future (-1xx.x min ahead)` + `Timestamps: … UTC offset NOT inferred` | broker server-time stamps could not be converted: the newest 1m bar was not the forming bar (market closed / delayed history) and no last-known offset (< 7 d) existed | during market hours, check the bridge/history delay; the next live build re-infers and clears it — never by relaxing the check |
| `unavailable` / `No vote taken — fail closed` | MT5 bridge/history unreachable | `failed[]` / per-timeframe `error` names the cause; nothing is invented |

**Verify only on the MT5-connected box** (no live request is made from a
checkout):

```bash
curl --fail --silent --show-error 'http://127.0.0.1:8088/api/gold/consensus?refresh=1' \
  | python3 -c 'import json,sys; d=json.load(sys.stdin); print("source:", d.get("source_mode"), d.get("symbol")); print("server_offset_seconds:", d.get("server_offset_seconds")); print("time_basis:", d.get("time_basis")); print("picture:", (d.get("cross") or {}).get("picture")); print("5m volume:", ((d.get("volume_context") or {}).get("timeframes", {}).get("5m", {}) or {}).get("headline")); [print(r["tf"], r["status"], r["outcome"], r["votes"]) for r in d.get("results", [])]'
```

Expected: `source: mt5 GOLD`, `server_offset_seconds` = the broker's zone offset
(`7200` for XM winter) with `time_basis` starting `UTC — broker server time
+02:00 removed`, all four timeframes `status ok` with `forming 1` during market
hours, `available: True` while the broker serves history, and per-timeframe states
that match the Gold Price tab (a stale 1m
block there is a stale 1m here). If the tab says the 1m verification failed,
fix the feed (see `/gold` MT5 candle feed above); do not add a fallback. The
tab is Gold-only: on the BTC dashboard (`:8089`) the nav link is absent and the
route answers `available: false` with "Gold-only view".

### Telegram alerts for the A+ setup card (`scalper-gold-telegram.timer`)

Server-side, read-only, Gold-only: `tools/gold_consensus_telegram.py` runs
every minute at `:15s`, builds the **same** payload as `/gold/consensus`
(same read-only MT5 adapter, same candle cache) and posts a card to Telegram
when the setup changes state. It works with **no browser open**; the browser's
3-beep bar is independent. The only network write is Telegram's `sendMessage`.
No order, account/position read, MT5 lifecycle call or `TRADING_MODE` input.

`.env` (quotes are fine; leave empty to keep Telegram off):

```
TELEGRAM_BOT_TOKEN="123456789:AA..."      # from @BotFather
TELEGRAM_CHAT_ID="123456789"              # your chat / group id
# Optional (defaults shown). Keep comments on their own line — systemd keeps a
# trailing "# ..." inside an unquoted value (the tool tolerates it; keep it clean).
#TELEGRAM_TIMEZONE=Asia/Kuala_Lumpur      # adds a second clock to every time in the card
#TELEGRAM_NOTIFY_READY=1                  # the A+ SETUP READY card
#TELEGRAM_NOTIFY_STALKING=1               # WAIT FOR ENTRY heads-up
#TELEGRAM_NOTIFY_STAND_DOWN=1             # "no longer active" on expiry / invalidation
#TELEGRAM_NOTIFY_REVISIONS=1              # same-side READY card when Entry/SL/TP moves materially
#TELEGRAM_SETUP_REPEAT=0                  # 1 = re-send READY on every 5m close while it stays A+
```

One-time setup on the box:

```bash
cd /root/scalper
python3 tools/gold_consensus_telegram.py --status          # masked config + state; no MT5, no HTTP
python3 tools/gold_consensus_telegram.py --test            # getMe + a test card to the chat (exit 0 = delivered)
cp services/scalper-gold-telegram.service services/scalper-gold-telegram.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now scalper-gold-telegram.timer
systemctl list-timers scalper-gold-telegram.timer            # NEXT / LAST
```

What you get, and when:

| Card | When | Default |
|---|---|---|
| 🟢/🔴 **A+ BUY/SELL SETUP READY** — Entry, zone, Stop Loss (1R), TP1 (+1.5R → BE) / TP2 (+2.5R) / TP3 (+3.5R), **Valid until** (UTC, plus the configured clock), session, gates, trigger, invalidation | the 6-gate card turns `actionable` | on |
| 🟢/🔴 **A+ BUY/SELL SETUP READY — REVISED LEVELS** — the new Entry / SL / TP1–TP3 plus `setup_id` / `levels_id` | a same-side READY card's levels move ≥ `0.25 × 5m ATR`, or its order type changes, while the earlier card is still valid | on (`TELEGRAM_NOTIFY_REVISIONS=0` opts out) |
| 🟡 **WAIT FOR ENTRY ZONE** — zone / SL / TPs, the missing gates, next 5m close | consensus aligned but not all gates pass | on |
| ⚪ **SETUP NO LONGER ACTIVE** — the earlier levels, "do not enter on them", why | a sent READY/STALKING card goes back to wait | on |

A READY card is sent **once per setup**: not again while its 30-minute validity
lasts (even on new 5m closes), re-armed afterwards or on a side flip;
`TELEGRAM_SETUP_REPEAT=1` re-sends on every 5m close instead. A same-side
**REVISED LEVELS** card is the exception: when the new closed-candle geometry
moves Entry / SL / TP by at least `0.25 × 5m ATR` (or changes order type), the
new card is sent with fresh `setup_id` / `levels_id` so the phone never keeps
stale levels. Set `TELEGRAM_NOTIFY_REVISIONS=0` to restore the old
same-side silence. A STALKING heads-up re-arms after 30 min per side. A
dead/stale feed sends nothing (and never a false stand-down); a failed Telegram
POST is retried on the next tick and shows as a failed unit
(`systemctl status scalper-gold-telegram`).

Verify and troubleshoot:

```bash
mt5env/bin/python tools/gold_consensus_telegram.py --dry-run   # the card that WOULD be sent now; no HTTP, no state write
python3 tools/gold_consensus_telegram.py --status        # configured?, masked chat/bot, last card, last_error, LAST CHECK + its reason
journalctl -u scalper-gold-telegram -n 50 --no-pager     # one JSON line per sent/failed card; quiet otherwise
cat logs/telegram_setup_state.json                       # the dedup memory (gitignored, atomic write, flock'ed)
```

* **Interpreter.** `--status` and `--test` are stdlib-only and work with any
  `python3`. Anything that reads candles — `--dry-run` and a plain run —
  imports the dashboard (FastAPI) and must use the project's venv interpreter,
  the one the timer unit runs: `mt5env/bin/python tools/gold_consensus_telegram.py …`.
  With the system `python3` it stops with
  `{"action": "error", "error": "ModuleNotFoundError: No module named 'fastapi'"}`
  (the tool now prints a `hint` saying exactly that).
* **"No card for hours" is answered by `last_check`** in `--status` (and on the
  `/gold/consensus` Telegram line): the notifier's most recent evaluation and
  its reason — `wait` / `no active setup (…)`, `unavailable` (a stale or dead
  MT5 feed), `the BUY A+ card … was already sent (N min of its validity left)`,
  or a toggle that is off. A healthy notifier with a quiet setup is the normal
  state, not a fault: Gold only sends inside 07:00–20:00 UTC (15:00–04:00 MYT)
  and only when the 6-gate card is READY or at least STALKING.

* `--test` exit **2** → not configured (token/chat missing or still `""`);
  exit **1** → `getMe` rejected the token (401) or the chat id is wrong
  (`description` says which). Message the bot once first — Telegram refuses
  a bot-initiated DM to a user who never wrote to it.
* The page line `Telegram: armed · chat ••••4789 · last sent …` mirrors
  `--status`; `Telegram: not configured` means `.env` has no usable pair.
* The token never appears in the journal, the state file, `--status` or the
  page (masked as `123456789:AAH…xyz`). Rotate it in `.env` if it ever did.
* Gold only: on the BTC instance the tool exits 0 having read nothing.
  It restarts no service on deploy (`tools/` and `services/*` are inert).

### Telegram alerts for the Bitcoin A+ setup card (`scalper-btc-telegram.timer`)

The Bitcoin twin of the notifier above, added 2026-12-03: `tools/btc_consensus_telegram.py`
runs every five minutes at `:45s` (on the 5m grid — Bitcoin's fastest gate is
the 5m fast-timing check) and builds the **same** payload as `/btc/consensus`
(`btc_view.build(include_bars=True)` + `btc_consensus.build()`, same 60 s candle
cache), then posts a card on a state transition. Same bot token and chat as
Gold; **separate** dedup state (`logs/telegram_btc_setup_state.json`), so the two
books never read or suppress each other. Read-only, viewer-only, no MT5, no
Gold candle, no order, no account/position read.

One-time setup on the box (after the Gold pair above — same `.env`):

```bash
cd /root/scalper
python3 tools/btc_consensus_telegram.py --status          # masked config + state; no feed read, no HTTP
python3 tools/btc_consensus_telegram.py --test            # getMe + a test card to the chat (exit 0 = delivered)
cp services/scalper-btc-telegram.service services/scalper-btc-telegram.timer /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now scalper-btc-telegram.timer
systemctl list-timers scalper-btc-telegram.timer            # NEXT / LAST
```

`TELEGRAM_BTC_ENABLED=0` in `.env` silences this sender only (Gold keeps
sending). The card toggles `TELEGRAM_NOTIFY_READY` / `_STALKING` /
`_STAND_DOWN` / `TELEGRAM_SETUP_REPEAT` are shared with Gold.

What differs from the Gold card — everything else is the same:

| | Gold | Bitcoin |
|---|---|---|
| Anchor / validity | 5m close, 6 candles = **30 min** | 15m close, 6 candles = **90 min** |
| READY re-sent | after the sent card's 30 min, or every 5m close with repeat | after the sent card's 90 min, or every 15m close with repeat |
| STALKING heads-up re-arms | 30 min per side | 90 min per side (one validity window) |
| Session gate | 07:00–20:00 UTC, no weekend | none — 24/7, so cards can arrive overnight and at the weekend |
| State file | `logs/telegram_setup_state.json` | `logs/telegram_btc_setup_state.json` |

Verify and troubleshoot:

```bash
mt5env/bin/python tools/btc_consensus_telegram.py --dry-run   # the card that WOULD be sent now; no HTTP, no state write
python3 tools/btc_consensus_telegram.py --status        # configured?, enabled?, masked chat/bot, last card, last_error, LAST CHECK + reason
journalctl -u scalper-btc-telegram -n 50 --no-pager     # one JSON line per sent/failed card; quiet otherwise
cat logs/telegram_btc_setup_state.json                  # the dedup memory (gitignored, atomic write, flock'ed)
```

* Same interpreter rule as Gold: `--status` / `--test` run on any `python3`;
  `--dry-run` and a plain run need `mt5env/bin/python` (they import the
  dashboard). `--status` reports `last_check` — the latest evaluation and why
  it stayed quiet — and `/btc/consensus` shows the same line.

* `/btc/consensus` shows the same line as the Gold tab: `Telegram: armed · chat
  ••••4789 · last sent …`, `Telegram: off for Bitcoin` (`TELEGRAM_BTC_ENABLED=0`)
  or `Telegram: not configured`. The line is rendered on **both** dashboard
  instances because one box-level timer sends the cards.
* A dead public feed sends nothing and never a false stand-down; a failed
  Telegram POST is retried on the next tick and shows as a failed unit
  (`systemctl status scalper-btc-telegram`).
* It restarts no service on deploy (`tools/` and `services/*` are inert);
  `telegram_notify.py` is a dashboard input, so both dashboards restart.

### XM broker clock + native BTCUSD source (`BTC_CLOCK_SOURCE=xm`)

Read-only. This section never starts a bot or edits a service unit, and the
default is **off**: `/btc`, `/btc/consensus` and the Bitcoin Telegram card keep
the public BTC-USD path. Design and evidence:
`docs/xm_quote_feed.md`, `docs/xm_clock_and_btc_source_2026-12-06.md`.

Order matters — 1 and 2 must be clean before 3 changes an input.

```bash
cd /root/scalper

# 1. Probe the broker snapshot (publishers running in their own shells first).
mt5env/bin/python tools/xm_btc_probe.py --now --convert --json /tmp/xm-probe.json
#    → one line per timeframe: newest broker label → UTC, age, forming?, and
#      "converted <first>..<last>", plus an `identity:` line.
#      A 4h/1d series older than the proven clock window says
#      "(N kept, M dropped before the proven clock window)" — the documented
#      trim, not a failure.
#      If it says "the publisher writing this file predates the identity stamp",
#      the publisher process is older than the code — restart it.
#      If it says "identity: UNKNOWN (publisher down)", the publisher is simply
#      NOT RUNNING (the message gives the snapshot's age in seconds). Start it.
#      A publisher started in a foreground shell dies with that shell, so run it
#      under nohup/screen/tmux; then `pgrep -af mt5_xm_btc_history.py` shows one.
#      Exit 0 = every timeframe current; exit 1 = a stale/missing timeframe (read
#      the PROBLEMS lines first — that is the normal message when a publisher is
#      not running); exit 2 = the clock evidence or claims were refused.

# 2. Record which server this terminal is (one time; mode 0600, no credential).
#    --from-snapshot takes the name from the publisher's own MT5 stamp, so the
#    claim cannot disagree with the terminal. `hostname` (SCALPING) is NOT a
#    server name — the server is broker-side ("XMGlobal-MT5 17"), not the host.
#    Omit --observed-from: the probe defaults it to the oldest candle in the
#    snapshot (the widest provable window). A value only a day or two old makes
#    the pages withhold the 1D frame, so it refuses that; pass an explicit
#    earlier UTC date only when you deliberately want a narrower window. Never
#    paste a date from an example: a hard-coded value ages into the refusal
#    within days — that is exactly how the 1D frame was stranded on 2026-12-07.
mt5env/bin/python tools/xm_btc_probe.py --write-clock --from-snapshot

# 3. Switch on, then restart ONLY the dashboards.
#    Install ONCE. `install` overwrites the file wholesale, so re-running it
#    silently reverts the OTHER switch (GOLD_CLOCK_SOURCE) back to commented.
[ -f /etc/scalper/xm-clock.env ] || \
  install -o root -g root -m 0600 services/scalper-xm-clock.env.example /etc/scalper/xm-clock.env
#    The `#\?` makes this work whether the line is commented or already set, and
#    the grep proves it took: a sed that matches nothing still exits 0.
sed -i -E 's/^#? *BTC_CLOCK_SOURCE=.*/BTC_CLOCK_SOURCE=xm/' /etc/scalper/xm-clock.env
grep -qx 'BTC_CLOCK_SOURCE=xm' /etc/scalper/xm-clock.env \
  || echo "FAILED: BTC_CLOCK_SOURCE was not set - check the file"
systemctl restart scalper-dashboard scalper-btc-dashboard
curl -s localhost:8089/api/btc | head -c 400      # symbol BTCUSD, clock_source xm

# Rollback = delete that line and restart the two dashboards.
```

### XM broker clock + native GOLD source (`GOLD_CLOCK_SOURCE=xm`)

Same terminal, same evidence, same claims file — GOLD only. Read-only; the
default is **off** and `/gold`, `/gold/consensus` keep the read-only bridge
(or `Unavailable`). The history publisher writes GOLD M1/M5/M15/H1/D1 into
`/var/lib/scalper-mt5/xm-gold-history.json` on every loop.

```bash
cd /root/scalper

# 1. after the publisher is re-installed and restarted (re-install both files,
#    then `systemctl restart scalper-xm-btc-history`):
cat /var/lib/scalper-mt5/xm-gold-history.json | head -c 400
mt5env/bin/python tools/xm_btc_probe.py --gold --now --convert \
  --json /tmp/xm-gold-probe.json

# 2. the claims file is shared with the BTCUSD feed (xm-btc-clock.json); if
#    step 2 of the BTCUSD section already ran, nothing to do here.

# 3. Switch on, then restart ONLY the dashboards. (No install here: the file is
#    already in place from the BTCUSD section, and re-installing would wipe it.)
sed -i -E 's/^#? *GOLD_CLOCK_SOURCE=.*/GOLD_CLOCK_SOURCE=xm/' /etc/scalper/xm-clock.env
grep -qx 'GOLD_CLOCK_SOURCE=xm' /etc/scalper/xm-clock.env \
  || echo "FAILED: GOLD_CLOCK_SOURCE was not set - check the file"
systemctl restart scalper-dashboard scalper-btc-dashboard
curl -s localhost:8089/api/gold | head -c 400      # clock_source xm, available true

# Rollback = delete that line and restart the two dashboards.
```

What to expect, and what must not be claimed:

* Step 1 prints an `identity:` line. **MISMATCH means stop**: the claim and the
  terminal disagree, and nothing converts on a mismatch (the view refuses with
  "claim/terminal mismatch"). A snapshot published before this change carries
  no `location`, so restart the publishers first — an unstamped snapshot is
  flagged (`clock_location_unstamped`), never silently trusted.
* The page says **BTCUSD / XM CFD**, the volume is **broker tick count**, H4/D1
  keep the **broker's day boundary**, and the timestamp basis names the recorded
  offset (+02:00 winter / +03:00 summer).
* A missing snapshot, a stale publisher, an off-grid candle, a rule switch the
  evidence predates, or a missing claims file → visible reason and **no vote**.
  There is no fallback to the public feed in this mode.
* The Telegram card follows the same payload: title `Bitcoin (XM CFD)` and the
  CFD disclaimer. A stand-down quotes the source of the card it retires.
* The A+ geometry is unchanged. Do not read the card as evidence of edge; the
  engine's `MAX_SPREAD_POINTS` and `TRADING_MODE` are untouched.

Refresh `docs/xm_clock_evidence_2026-12-06.json` after each DST switch:

```bash
python3 tools/xm_clock_evidence.py record --csv-dir <fresh copies of quotes-*.csv> \
  --out docs/xm_clock_evidence_YYYY-MM-DD.json
python3 tools/xm_clock_evidence.py --self-test
python3 tests/test_xm_clock_evidence.py
```

The builder refuses evidence older than 14 days or last seen before a rule
switch, so a forgotten refresh fails closed instead of reusing an offset.

**You do not have to remember that date.** `tools/xm_clock_deadline_telegram.py`
runs inside every autosync tick (15 min), asks the same builder which instant it
will refuse on, and sends ONE Telegram message per warning band (7, 3, 1 days
left, then once when it has actually expired) — no daily nagging, and a
re-recorded file starts a fresh band set. Autosync's `services/*` and `tools/*`
paths are inert, so shipping this changed nothing that was running.

```bash
python3 tools/xm_clock_deadline_telegram.py --status     # deadline, days left, no HTTP
python3 tools/xm_clock_deadline_telegram.py --dry-run    # the exact message, no send
python3 tools/xm_clock_deadline_telegram.py --test       # send one test to yourself
```

`TELEGRAM_XM_CLOCK_ALERTS=0` silences it. It reads only the evidence JSON.

If the box REBOOTS, the feed chain comes back only if the four units in
`docs/xm_quote_feed.md` ("The reboot chain") are installed and enabled:
display :88 → Wine terminal → both publishers. Without them the boards go dark
with a stale-snapshot reason, not silent bad data. x11vnc is deliberately not a
unit; after a reboot nobody can SEE the terminal until VNC is started by hand.

At the time of writing the deadline is **2026-12-18 21:59Z** (last observation
2026-12-04 + 14 days); the March switch becomes the binding limit once a fresh
file is recorded.

### Telegram engine-health alerts (Gold + Bitcoin)

The existing `scalper-autosync.timer` (every 15 minutes) now checks for an
engine heartbeat failure and sends a Telegram notification using the **same**
`TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` pair as the Gold/BTC setup cards. It
uses `tools/engine_health_telegram.py`; no new timer or service unit is needed.
The check reads only the local `live_status.json` file mtimes—no candle, account,
position, strategy or order data—and never starts, stops or restarts a service.

The default boundary is the same as `tools/heartbeat.py`:
`HEARTBEAT_STALE_MINUTES=10`. A missing status file is `unknown`; a status file
older than the boundary is `stale`. Each book sends one alert on the first
stale/unknown transition, then stays quiet until the state changes. When the
file becomes fresh, one recovery notice is sent. Failed deliveries are retried
on the next autosync tick. With the current 15-minute cadence, the first alert
may arrive up to about 25 minutes after the last status write; this is not an
instant process-exit alarm.

```bash
# Uses the bot/chat already configured in .env; no secrets are printed.
python3 tools/engine_health_telegram.py --status   # masked config + current local health; no HTTP/state writes
python3 tools/engine_health_telegram.py --dry-run  # preview state transitions; no HTTP/state writes
python3 tools/engine_health_telegram.py --test      # explicitly send a delivery test
journalctl -u scalper-autosync -n 80 --no-pager    # autosync run and alert-delivery results
cat logs/engine_health_telegram_state.json          # gitignored dedup state
```

`TELEGRAM_ENGINE_ALERTS=0` in `.env` or the process environment silences only
the engine-health messages; setup-card notifications are unaffected. Missing
Telegram credentials also keep the health notifier quiet. The test message is
sent only when you explicitly run `--test`.

### Historical Yahoo behavior (not the active `/gold` source)

The pre-2026-12-01 dashboard used Yahoo Finance `GC=F` plus an optional public
spot reference. That path remains only as `gold_view.build()`'s default
diagnostic/test transport; running it with live fetching enabled does **not**
check the active broker chart. The active route injects the configured MT5 feed
and will not fall back to Yahoo, spot or local fixtures. For the historical
feed fix and Yahoo-specific source semantics, see
[`docs/dashboard_gold_price_2026-11-30.md`](docs/dashboard_gold_price_2026-11-30.md)
and [`docs/dashboard_gold_chart_integrity_2026-12-01.md`](docs/dashboard_gold_chart_integrity_2026-12-01.md).

## Ledger integrity

```bash
mt5env/bin/python tools/check_data.py                 # read-only, 0 fail = healthy
mt5env/bin/python tools/ledger_export.py              # rebuild ledger.jsonl after a manual edit
mt5env/bin/python tools/repair_phantom_ledger.py      # dry run: what is suspect
mt5env/bin/python tools/repair_phantom_ledger.py --book gold --apply
```

`--apply` refuses while `scalper-bot` is active (stop it first), copies the
original ledger to `logs/quarantine/<timestamp>/`, then rewrites. Never run it
against a healthy book just to "clean up": the dry run is the default for a
reason.

`check_data.py` chains the balance **inside the current book only** (the last
`closed` exits, per `paper_account.json`). A `paper.py --reset` leaves a
permanent, legitimate break in the raw log; it is not a failure.

## One-time: stop tracking the raw event log

`logs/trades.jsonl` is SIGNAL/SKIP telemetry (~11.5k rows/day) and should not be
in git. After the first autosync run it is tracked once; untrack it by hand:

```bash
cd /root/scalper
mkdir -p /root/scalper-eventlog
cp logs/trades.jsonl /root/scalper-eventlog/gold-$(date -u +%F).jsonl
cp btc/logs/trades.jsonl /root/scalper-eventlog/btc-$(date -u +%F).jsonl
git rm --cached logs/trades.jsonl btc/logs/trades.jsonl
git commit -m "Stop publishing the raw event log; publish ledger.jsonl instead"
git push origin main
```

`--cached` keeps both files on disk. The bot recreates `trades.jsonl` empty on
its next write; `ledger.jsonl` already holds every closed trade.
