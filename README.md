# Python MT5 Gold Scalper & Backtester Framework

Current state: [`STATUS.md`](STATUS.md). Layout: [`ARCHITECTURE.md`](ARCHITECTURE.md). Server commands: [`RUNBOOK.md`](RUNBOOK.md). The long session handoffs are in `docs/archive/`.

An experimental algorithmic trading and backtesting framework for **GOLD / XAUUSD** using MetaTrader 5 inside a Docker container (Wine) bridged to a host Python environment via RPyC.

---

## Working on this repo

Start with [`AGENTS.md`](AGENTS.md), then:

```bash
python3 tools/execution_plan.py gold        # or: bitcoin
```

That prints the **next phase** of that book's execution plan, its exit gate, its
commands and the hard rules that must not be broken while executing it. The same
roadmap is on `/readiness` (`:8088` gold, `:8089` bitcoin) and the machine-readable
copy is `plans/gold.json` / `plans/btc.json`. "follow execution plan gold" means
exactly that command and nothing outside the phase it names.

## Automated paper review (report-only)

After the change is merged to `main`, the existing autosync timer will publish
`logs/learning_report.md` and `.json` with the latest Gold + Bitcoin paper
metrics, heartbeat status, data-integrity checks and execution-plan phase. The
report is descriptive; it does **not** tune or select strategy parameters,
change trading mode, place orders or promote a book. See
[`docs/automated_learning_reports_2026-12-06.md`](docs/automated_learning_reports_2026-12-06.md)
and [`docs/AUTOSYNC.md`](docs/AUTOSYNC.md).

```bash
python3 tools/learning_report.py        # current local snapshot, Markdown to stdout
python3 tools/learning_report.py --json # current local snapshot, JSON to stdout
cat logs/learning_report.md             # last autosync-published review
```

## Telegram engine-health alerts

The existing 15-minute autosync timer can send a Telegram message when either
Gold or Bitcoin's local `live_status.json` becomes stale (default: 10 minutes)
or missing, plus one recovery message when it becomes fresh again. It reuses
the setup-card bot/chat in `.env`, adds no timer, and never reads trades,
accounts, positions or strategies or changes a service. `TELEGRAM_ENGINE_ALERTS=0`
silences only these health messages. Detection is bounded by the autosync
cadence (up to about 25 minutes after the last status write at the defaults).

```bash
python3 tools/engine_health_telegram.py --status   # masked configuration + current local health
python3 tools/engine_health_telegram.py --dry-run  # preview transitions; no HTTP or state write
python3 tools/engine_health_telegram.py --test      # explicitly send a delivery test
```

Details and troubleshooting: [`RUNBOOK.md`](RUNBOOK.md) → *Telegram engine-health alerts*.

## Gold manual reference guide

The active `/gold` dashboard and `/api/gold` read OHLC candles from the
configured MT5 broker symbol (`config.SYMBOL`, currently `GOLD`) through a
read-only RPyC adapter. They do not fall back to Yahoo, the public XAU quote, or
another symbol. Native M1/M5/M15/H1/D1 rates feed the charts; 2m/3m/4m are
aggregated from broker M1 candles, and 4h is resampled from H1. If the bridge or
history is unavailable, the route fails closed without inventing prices.

`manual_5m` contains hypothetical BUY and SELL reference scenarios based on the
same unmodified broker 5m close and ATR(14). It is not the Gold engine strategy,
a quote, or a trade signal. Stale/insufficient data and zero ATR make the guide
unavailable; the newest candle may still be forming. The dashboard makes candle
history requests only: it does not initialize/shut down MT5, read positions or
account state, submit orders, or change `TRADING_MODE` or execution settings.
Verify bid/ask, spread, contract specifications and risk independently. Check
the guide with `python3 tools/check_gold_manual_guide.py`.

The Gold tab's blank-by-default manual broker-input risk preview does not import
chart values or assume a contract size or spread. The 5m pattern playbook and
browser alerts remain unvalidated display-only heuristics; they are not broker
execution signals. For source details and limits, see
[`docs/dashboard_gold_mt5_readonly_2026-12-01.md`](docs/dashboard_gold_mt5_readonly_2026-12-01.md).

## Gold Consensus tab (`/gold/consensus`)

A second Gold-only, read-only tab next to Gold Price. It evaluates the **same
configured-symbol MT5 candles** (`config.SYMBOL`, currently `GOLD`; same
read-only adapter and 60 s candle cache — no second feed path, no Yahoo, public
spot quote, fixture or other symbol) and describes price action as three
evidence families — **trend, momentum, price structure** — on 1m (fast timing),
5m (main context), 15m and 1h (higher-timeframe context):

* **Closed candles only.** A forming candle is shown and excluded; stale,
  invalid, future-dated or insufficient data is labelled as such and gets no
  vote. The 1m vote exists only when the Gold Price tab's M1 verification
  passed in the same build (the check is reused, not relaxed).
* **One vote per family per timeframe**, equal weights. Two independent
  families must agree for a directional outcome (`BULLISH` / `BEARISH`);
  otherwise `MIXED / NO CONSENSUS`, or `INSUFFICIENT DATA` when fewer than two
  families could evaluate. Volatility and data-quality observations add
  **caution labels only**, never a vote.
* **Timeframes are compared, not counted.** 15m/1h are reported as agreeing or
  conflicting with the 5m context; 1m is fast timing and never overrides a
  higher timeframe. Any "n of m" figure is a descriptive count, not a
  probability or proof of edge.
* **Volume / stop-run context.** The last closed candle's volume is compared
  with its prior 50 closed candles (spike = mean + 2 stdev, rolling and not
  time-of-day adjusted) and located against the prior 20-bar channel
  (0.25×ATR tolerance). Upthrusts, springs, breakouts/breakdowns and an M5→M1
  localization of the spike bar are **labels only** — they never add a vote, a
  quality gate or an order. Broker tick volume is an activity proxy, not
  centralized futures volume.

**Broker server time is converted to UTC, never assumed.** MT5 stamps bars
in the broker's *server* time (XM: GMT+2 winter / GMT+3 summer), not UTC. The
shared read-only adapter infers the offset from the live 1m bar (the one still
forming), accepts it only when that bar is 0–2 min old in server time, and
shifts every stamp to UTC before the existing clock checks run. Both `/gold`
and `/gold/consensus` print the basis under **Timestamps:** (also
`time_basis` / `server_offset_seconds` in the JSON). When it cannot be inferred
(market closed, delayed history, nothing remembered) the stamps stay raw, are
labelled as such, and the existing future-stamp/stale checks fail closed — the
checks themselves are unchanged.

The page also leads at the very top with an **A+ Consensus Trade Setup** card
(`trade_setup` in `/api/gold/consensus`) built strictly from definitely closed
MT5 candles: **Entry & value zone** (5m EMA(20) pullback / reclaim so stretched
impulses are never chased), **Stop Loss (1R)** (beyond the 10-candle 5m swing ±
`0.25×ATR(14)`, with a `1.50×ATR` floor; a structure wider than the `2.20×ATR`
A+ cap is shown honestly and stands aside instead of being tightened), **TP1
(+1.5R, lock SL to breakeven) / TP2 (+2.5R, primary) / TP3 (+3.5R, runner)**,
a **6-gate "wait for good conditions" checklist** (MTF `ALIGNED`, ≥2/3 5m
families, `07:00–20:00 UTC` London/NY session with Friday `20:00 UTC` weekend
cutoff, non-compressed 5m ATR, unstretched EMA(20) zone + acceptable structural
stop, and non-conflicting verified 1m timing), and an explicit **setup validity
window** (**6 closed 5m candles = 30 minutes** from the anchor 5m close with
live countdown and invalidation rules). A descriptive **target-path** warning
flags a 20-candle range extreme between entry and a TP; `setup_id` /
`levels_id` identify the setup and its exact level revision.

**Telegram too.** The same card can reach your phone with no browser open:
`tools/gold_consensus_telegram.py` (started every minute by
`services/scalper-gold-telegram.timer`) rebuilds the identical `/gold/consensus`
payload and posts a card to the chat configured in `.env`
(`TELEGRAM_BOT_TOKEN="…"` / `TELEGRAM_CHAT_ID="…"`, quotes fine): the full
**A+ SETUP READY** card (Entry / SL / TP1–TP3 / valid-until), an optional
**WAIT FOR ENTRY** heads-up, and a **stand-down** when a card expires or the
setup invalidates. One card per setup (deduplicated for its 30-minute validity;
`TELEGRAM_SETUP_REPEAT=1` re-sends on every 5m close). A same-side card whose
Entry/SL/TP moves materially sends a **REVISED LEVELS** card so the phone never
keeps stale geometry (`TELEGRAM_NOTIFY_REVISIONS=0` opts out). Secrets are
masked on the page and in every log line. Setup and checks: `RUNBOOK.md` →
*Telegram alerts*.
The Bitcoin Consensus tab has the same server-side sender
(`tools/btc_consensus_telegram.py`, `services/scalper-btc-telegram.timer`
every five minutes on the 5m grid, 15m-anchored 90-minute validity, its own dedup state file,
`TELEGRAM_BTC_ENABLED=0` to silence it) — see
[`docs/dashboard_btc_consensus_telegram_2026-12-03.md`](docs/dashboard_btc_consensus_telegram_2026-12-03.md).

The page explains the rules, each family's indicators and every individual
vote with its reason; `/api/gold/consensus` returns the same payload. It is
offered only on the Gold instance (hidden and fail-closed on the BTC
dashboard). It is **not** a trade signal, strategy gate or engine input: no
order, sizing, account/position read, `TRADING_MODE` or execution setting is
touched, and both books stay `FORWARD_TEST`. Design notes:
[`docs/dashboard_gold_consensus_2026-12-01.md`](docs/dashboard_gold_consensus_2026-12-01.md)
and
[`docs/dashboard_gold_volume_context_2026-12-02.md`](docs/dashboard_gold_volume_context_2026-12-02.md).
Checks: `python3 tests/test_gold_consensus.py` (stdlib, pinned clock),
`python3 tests/test_gold_consensus_route.py` (needs `fastapi`/`httpx`/`rpyc`)
and `python3 tests/test_telegram_notify.py` (stdlib, fake Bot API).

## Changelog

### 2026-12-06 – XM broker clock verified, native BTCUSD source gated

XM's MT5 server clock is now evidenced rather than assumed, and `/btc`,
`/btc/consensus` and the Bitcoin Telegram card can run on the broker's own
BTCUSD candles — **off by default, with no fallback in either direction**.

* **Clock.** 36,195 valid rows from the published Gold-repo quote logs
  (2026-10-13 → 2026-12-04) all equal the London (EET/EEST) rule's offset; one
  plate change is recorded (`+03:00` last valid `2026-10-23 20:59:30Z` → `+02:00`
  first valid `2026-10-25 22:00:30Z`). The switch instant itself is **not
  observed**, so candles inside that band are refused, not guessed. Nothing
  before 2026-10-13 is covered; long 4h/D1 series are trimmed to the proven
  window and the trim is shown.
* **Freshness.** Checked on the candle tape per timeframe after the offset is
  removed — future-dated, delayed, off-grid and disconnected candles refuse; a
  forming newest candle is labelled.
* **Switch.** `BTC_CLOCK_SOURCE=xm` in `/etc/scalper/xm-clock.env` (template
  `services/scalper-xm-clock.env.example`; **no service unit is edited**) selects the
  broker path. Pages then say XM BTCUSD CFD, broker tick count and broker day
  boundary; the public BTC-USD path stays the default and the rollback.
* **Gold.** The same terminal and the same recorded clock now also publish the
  broker's GOLD candles (`xm-gold-history.json`, M1/M5/M15/H1/D1);
  `GOLD_CLOCK_SOURCE=xm` switches `/gold` and `/gold/consensus` to them. Same
  fail-closed contract, same claims file, no RPyC bridge, no public feed; the
  unset default keeps the pre-existing Gold behaviour.
* **Unverified, and said so on the page:** this terminal's server/account
  identity (a one-time `tools/xm_btc_probe.py --write-clock` claim is required
  before anything converts) and the real XM BTCUSD spread.

Evidence and reproduction: `docs/xm_clock_and_btc_source_2026-12-06.md`;
operating rules and host steps: `docs/xm_quote_feed.md`, `RUNBOOK.md`.

### 2026-12-04 – Gold Consensus accuracy measured (no rule changed)

- Added `research/gold_consensus_accuracy.py`: a read-only replay that calls the
  **unmodified** `gold_consensus` families, votes, cross-timeframe comparison and
  A+ level builder over `data/GOLD_M5.csv`. 15m/1h are resampled and cut on their
  **close**, so no forming higher-timeframe bucket can leak in.
- Answer to "can accuracy be improved": the tab is working as designed, but on
  this feed it has **no measurable directional edge**. 5m read 48.6 % at the next
  bar (48.3–48.5 % when ALIGNED) against a 49.6 % always-long drift; the A+
  card's walk-forward expectancy is −0.01 to −0.05 R before costs.
- Notable: **3-of-3 family agreement scores worse than 2-of-3** (a directional
  consensus already sits ~1.3–1.9 × ATR from the 5m EMA(20), so more agreement
  selects more extension); **TP2 (+2.5R) is reached on ~23 % of signals and TP3
  (+3.5R) on ~0 %**; and gate 1 ("needs an extended trend") is in direct tension
  with gate 5 ("needs a pullback to the EMA") — 4.8 % of ALIGNED bars satisfy
  both, 18.9 % are rejected on the 2.2×ATR stop cap.
- **No threshold, template, Telegram card, `TRADING_MODE`, unit or order path
  changed.** `tests/test_gold_consensus_accuracy.py` pins the replay's arithmetic
  and look-ahead safety and runs in the smoke gate. Spent history, not cold OOS.
  Details: `docs/gold_consensus_accuracy_2026-12-04.md`.

### 2026-12-03 – Gold A+ structural-stop, target-path and revision refinements

- The Gold A+ card no longer tightens a stop to the `2.20×ATR` cap when the
  10-candle structure is wider: the honest structural stop stays visible and
  gate 5 stands aside. Added descriptive target-path warnings, explicit
  `setup_id` / `levels_id` / `levels_as_of`, and same-side **REVISED LEVELS**
  Telegram cards when Entry/SL/TP moves by at least `0.25 × 5m ATR` (or the
  order type changes; `TELEGRAM_NOTIFY_REVISIONS=0` opts out). No entry rule,
  R multiple, strategy parameter, `TRADING_MODE`, service unit or order path
  changed. Details: `docs/dashboard_gold_aplus_refinements_2026-12-03.md`.

### 2026-12-03 – Telegram alerts for the A+ Bitcoin Consensus Trade Setup

- The Bitcoin Consensus tab (`/btc/consensus`) had **no server-side Telegram
  sender** — only the browser's 3-beep alert existed, so no Bitcoin card could
  reach a phone. Added the Gold pattern's twin: `tools/btc_consensus_telegram.py`
  + `services/scalper-btc-telegram.{service,timer}` (oneshot, every five minutes
  at `:45s` on the 5m grid, hand-installed per `RUNBOOK.md`).
- `telegram_notify.py` gained a per-book **profile** (label, anchor timeframe,
  validity keys, re-arm window, state/lock file, timer unit); every function
  still defaults to Gold, whose cards, rules, state file and 183 pinned checks
  are unchanged (Gold output was diffed byte-for-byte against the previous
  module). Bitcoin: `Bitcoin (BTC-USD)`, 15m anchor, **90-minute** validity,
  STALKING re-arms after 90 min, 24/7 market label, and its own
  `logs/telegram_btc_setup_state.json` so the two books never suppress each
  other. Same bot token/chat and card toggles as Gold;
  `TELEGRAM_BTC_ENABLED=0` silences Bitcoin only.
- `/btc/consensus` and `/api/btc/consensus` now show the masked notifier status
  (`Telegram: armed / off for Bitcoin / not configured`); the browser still
  never sends anything. Read-only, viewer-only: no order, account/position read,
  MT5 call, strategy gate or `TRADING_MODE` input; the only network write is
  Telegram's `sendMessage`.
- Deploy: `telegram_notify.py` / `dashboard.py` / `templates/*` are viewer
  inputs (both dashboards restart, neither book); `tools/*`, `services/*`,
  `tests/*`, `docs/*`, `*.md` are inert. `.env.example` was **not** edited — it
  is in no inert list, so a change there would fail safe and restart both
  books; the switch is documented in `RUNBOOK.md`.
- Checks: `tests/test_btc_consensus_telegram.py` 176/176 (new; stdlib, fake Bot
  API, pinned clock, a real `btc_consensus.from_bars()` payload),
  `tests/test_telegram_notify.py` 186/186, `tests/test_gold_consensus_route.py`
  9/9, `tests/test_btc_consensus_route.py` 6/6, `tests/test_deploy_services.sh`
  68/68, `node tools/check_{btc,gold}_consensus_alerts.js` pass. No live feed
  read and no Telegram send from the sandbox.

### 2026-12-03 – Why the Gold Telegram cards are quiet (diagnosis + `last_check`)

- Box diagnostics for `scalper-gold-telegram` showed a **healthy** sender: 17
  sent / 0 failed / 2063 skipped, `last_ok: true`, `last_error: null`, `--test`
  delivered (`HTTP 200`, `message_id 10119`, `Systematic_trade_bot`), and the
  timer firing every minute at `:15s`. The last card was a `stand_down BUY` at
  `2026-12-02T15:05:16Z`; nothing since is the rules working (cards only go out
  on a READY / STALKING / stand-down transition, inside Gold's 07:00–20:00 UTC
  session gate), not a transport fault. The one failing command, `--dry-run`
  under the system `python3`, failed with
  `ModuleNotFoundError: No module named 'fastapi'` — a candle read imports the
  dashboard, so it needs the project's venv interpreter
  (`mt5env/bin/python tools/gold_consensus_telegram.py --dry-run --verbose`).
- So the repo now **says why it is quiet** instead of leaving it to be guessed:
  `--status` reports `last_check` (the notifier's most recent evaluation —
  `at`, `status_code`, `side`, `anchor`, `action`, `kind`, `reason`), and both
  consensus pages show a read-only `Last check … — reason` line under the
  Telegram status. A wrong-interpreter run now prints a `hint` naming the
  interpreter to use, and `RUNBOOK.md` states the rule. The notifier already
  stored `last_check` in its state file; only the surfacing was missing.
- Checks: `tests/test_telegram_notify.py` 186/186,
  `tests/test_btc_consensus_telegram.py` 176/176,
  `tests/test_gold_consensus_route.py` 9/9, `tests/test_btc_consensus_route.py`
  6/6, `node tools/check_{gold,btc}_consensus_alerts.js` pass (they now render
  the Telegram line itself). Viewer-only change: dashboards restart, neither
  book; no service unit, `.env.example`, strategy or `TRADING_MODE` change.
  Details: `docs/dashboard_gold_telegram_quiet_2026-12-03.md`.

### 2026-12-01 – Telegram alerts for the A+ Gold Consensus Trade Setup

- Added **server-side Telegram notification** (`telegram_notify.py`,
  `tools/gold_consensus_telegram.py`, `services/scalper-gold-telegram.{service,timer}`):
  every minute the notifier rebuilds the identical `/gold/consensus` payload
  through the same read-only MT5 path and posts, to the `.env`-configured chat,
  the **A+ SETUP READY** card (Entry / Stop Loss / TP1–TP3 / valid-until /
  trigger / invalidation), an optional **WAIT FOR ENTRY** heads-up and a
  **stand-down** when a sent card expires or the setup invalidates. One card per
  setup (de-duplicated across its 30-min validity, re-armed afterwards or on a
  side flip; `TELEGRAM_SETUP_REPEAT=1` for every 5m close); a feed outage never
  sends a false stand-down; a failed POST is retried next minute. Config:
  `TELEGRAM_BOT_TOKEN="…"` / `TELEGRAM_CHAT_ID="…"` (quotes stripped), optional
  `TELEGRAM_TIMEZONE` (second clock in the message) and `TELEGRAM_NOTIFY_*`
  toggles. The token is masked everywhere (page, `--status`, journal, state
  file). `/gold/consensus` shows a read-only **Telegram: armed · last sent …**
  line. Viewer-only: no engine/strategy/`TRADING_MODE`/MT5 call-set change;
  `telegram_notify.py` is a dashboard input (dashboards restart, neither book),
  the tool and `services/*` restart nothing (`deploy.sh`/`autosync.sh` now
  classify repo-side unit templates as inert — nothing installs them).
  Tests: `tests/test_telegram_notify.py` 186/186, `tests/test_gold_consensus_route.py` 9/9,
  `tests/test_deploy_services.sh` 62/62, `tests/test_autosync.sh` 115/115.

### 2026-12-01 – Top-of-page A+ Gold Consensus Trade Setup (`/gold/consensus`)

- Added a read-only **A+ Gold Consensus Trade Setup** panel at the top of
  `/gold/consensus` (`templates/gold_consensus.html`) and `trade_setup` on
  `/api/gold/consensus` (`gold_consensus.py`), computed strictly from
  definitely closed configured-symbol MT5 candles (no I/O, no public feed).
- Exposes **Entry & 5m EMA(20) value zone**, **Stop Loss (1R)** (`10-candle 5m
  swing ± 0.25×ATR(14)`, `1.50–2.20×ATR` bounds), **TP1 (+1.5R, breakeven
  ratchet) / TP2 (+2.5R) / TP3 (+3.5R)**, a **6-gate readiness checklist** that
  defaults to **WAIT FOR GOOD CONDITIONS** / **WAIT FOR ENTRY / PULLBACK**
  whenever MTF alignment, London/NY session (`07:00–20:00 UTC`, Friday `20:00
  UTC` cutoff), ATR regime, value-zone location, or 1m fast timing is not ready,
  and a **30-minute (6 × 5m closed candles) validity window** with live
  countdown and invalidation rules.
- Added an opt-in **3-beep away-from-desk notification bar**
  (`templates/_gold_consensus_alerts.js.html` inside `#consensus-trade-setup`):
  plays **3 crisp Web Audio beeps** (ascending for BUY, descending for SELL)
  when an **A+ SETUP READY** (or optional **STALKING**) setup aligns, with a
  **Test 3 Beeps** button to unlock browser speaker audio, volume slider
  (default 85%), optional desktop notifications, per-5m-candle deduplication
  (plus optional 5m repeat), and background 30s polling of `/api/gold/consensus`
  that pauses full-page reload while Alerts are ON so `AudioContext` stays
  unlocked away from the desk.
- Viewer-only: no engine, strategy, `TRADING_MODE`, config or MT5 call-set
  change. Tests: `tests/test_gold_consensus.py` 65/65,
  `tests/test_gold_consensus_route.py` 8/8,
  `node tools/check_gold_consensus_alerts.js`, `tools/smoke_test.py` 29/29.

### 2026-12-01 – Broker server time → UTC on the `/gold` candle path

- Live finding on the MT5 box: `/gold/consensus` (and `/gold`) reported *"the
  newest 1m bar is dated in the future (-119.1 min ahead)"*. Cause: MT5
  `copy_rates_from_pos()` stamps bars in the **broker's server time** (XM:
  GMT+2 winter / GMT+3 summer), which the read-only adapter formatted as UTC.
  The shared M1 clock check was right to refuse.
- Fix in `dashboard._ReadOnlyMT5GoldFeed` (single conversion point for both
  tabs): `infer_server_offset_seconds()` derives the offset from the live 1m
  bar (`newest − now`, rounded to the 15-min zone quantum) and accepts it
  only when the bar is the forming one (0–2 min old in server time, ±30 s
  drift); higher intervals reuse the instance's or the process's last-known
  value (max age 7 days). A failed inference never erases the last-known
  value; with nothing known the stamps stay raw and the existing checks
  fail closed exactly as before. No new MT5 call (`symbol_info` +
  `copy_rates_from_pos` only), no config/strategy/engine change.
- `gold_view.build()` passes through `time_basis` / `server_offset_seconds`
  (derived 2m–4m and the 1h→4h resample inherit them); `gold_consensus`
  reports them; both templates print **Timestamps:**.
- Mocked checks: `tests/test_gold_route.py` 17/17 (new: inference unit
  cases incl. GMT+2/+3/0/−05:30, 10-min-late and weekend-old rejections;
  real adapter → `/gold` 1m block verifies on server-time stamps; last-known
  fallback; fail-closed without it), `tests/test_gold_consensus_route.py`
  8/8 (new: real adapter → `/gold/consensus` votes on all four timeframes
  for GMT+2/+3/0; late history fails closed; last-known survives), plus the
  full gate below. No live MT5 request from the sandbox; verify on the box
  (RUNBOOK).

### 2026-12-01 – Gold Consensus tab (`/gold/consensus`), Gold-only and read-only

- Added `gold_consensus.py` (pure, stdlib-only analytics), the
  `/gold/consensus` page (`templates/gold_consensus.html`, nav link on the Gold
  instance only) and `/api/gold/consensus`. Three equally weighted evidence
  families — trend (EMA 20/50 structure and slope), momentum (RSI(14) + 5-candle
  push in ATR) and price structure (20-candle range position + 5-candle swing)
  — each cast at most one vote per timeframe on **definitely closed** candles
  of 1m / 5m / 15m / 1h. Two independent families must agree for a direction;
  otherwise MIXED / NO CONSENSUS, or INSUFFICIENT DATA. Volatility/data quality
  add caution labels only. Cross-timeframe agreement/conflict is stated against
  the 5m context; timeframes are never majority-counted and 1m never overrides
  5m/15m/1h.
- Data path reused: the same `_ReadOnlyMT5GoldFeed` + shared candle cache as
  `/gold`, with a new opt-in `gold_view.build(include_bars=True)` that returns
  the already-rendered series (default off; `/api/gold` unchanged). The 1m vote
  requires the existing M1 verification and inherits its stale flag; forming,
  stale, invalid, future-dated or insufficient data is labelled and gets no
  vote; a non-MT5 view is rejected and nothing is ever fetched by the module.
- Viewer-only: no order/strategy/account/position call, no MT5 lifecycle call,
  no `TRADING_MODE` or execution change; `gold_consensus.py` is inert for both
  books in `deploy.sh`/`autosync.sh` (dashboards restart only). Tests:
  `tests/test_gold_consensus.py` 57/57, `tests/test_gold_consensus_route.py`
  5/5, `tools/smoke_test.py` 29/29. No live MT5 request was made. Details:
  [`docs/dashboard_gold_consensus_2026-12-01.md`](docs/dashboard_gold_consensus_2026-12-01.md).

### 2026-12-01 – `/gold` uses configured-symbol MT5 candles (read-only)

- The active dashboard context now reads native M1/M5/M15/H1/D1 OHLC history
  for `config.SYMBOL` (currently `GOLD`) through the existing RPyC bridge.
  Derived 2m/3m/4m/4h bars keep the same broker candle source; source labels,
  analytics, chart closes and manual references identify that symbol.
- The MT5 route disables the unrelated public spot quote and never substitutes
  Yahoo/GC=F or another instrument. Missing bridge/history fails closed. The
  adapter calls `symbol_info` and `copy_rates_from_pos` (using `last_error`
  only to explain an empty history response), closes its own RPyC socket, and
  does not initialize/select/shut down MT5 or call account, position or order APIs.
- Viewer-only. No order logic, strategy/risk settings, `TRADING_MODE` or live
  execution details were changed. All broker responses are mocked in local
  tests; no connected box or live rates were checked. Details:
  [`docs/dashboard_gold_mt5_readonly_2026-12-01.md`](docs/dashboard_gold_mt5_readonly_2026-12-01.md).

### 2026-12-01 – `/gold` chart values remain on the futures candle feed (historical)

- Found that the public spot quote had been replacing the newest 5m candle
  close. This mixed XAU spot with COMEX `GC=F` bars and could skew the 5m chart,
  indicators and rolling values. The quote is now shown separately; chart
  polylines, OHLC tables, indicators and rolling windows use unmodified `GC=F`
  candles across every timeframe.
- The selected close and matrix use `futures_price` when available. `/api/gold`
  retains the legacy `rows[].price` field (which can carry the separate quote
  on the preferred intraday row) and exposes `price_basis`; local fixtures use
  `price` for their candle close. The public quote is not XM's live `GOLD` /
  `XAUUSD` CFD feed; this change does not
  connect the viewer to MT5.
- Viewer-only; no engine settings or trading behavior changed. Details and
  offline verification limits: [`docs/dashboard_gold_chart_integrity_2026-12-01.md`](docs/dashboard_gold_chart_integrity_2026-12-01.md).

### 2026-11-30 – `/gold` minute candles (historical Yahoo source, 1m/2m/3m/4m)

- The Gold Price tab now shows **1m, 2m, 3m, 4m** alongside 5m / 15m / 1h / 4h /
  1D. `GC=F` serves **1m natively** (verified: `interval=1m`, `dataGranularity:
  "1m"`, `instrumentType: "FUTURE"`); Yahoo has no 2m/3m/4m interval, so
  `gold_view.resample_minute_bars()` aggregates the 1m feed into **UTC-aligned
  buckets**. The 1m request is windowed with `period1`/`period2` so a bucket
  never straddles the range.
- **Fail closed:** `gold_view.check_1m_feed()` gates every derived bar on bar
  count, one-minute alignment, no duplicates, a sane clock and close agreement
  with the provider's own 5m feed. A failure withholds **1m–4m only** with the
  reason in `minute.feed_error` and `failed[]`; 5m+ keep rendering and a fully
  dead feed still reports `available: False`.
- **Labelled states:** an unclosed bucket is flagged **Incomplete candle** (with
  bucket start → end and its close so far); a newest 1m print older than 10
  minutes raises a **Stale data** banner and badge plus a cause-neutral
  explanation (weekend/settlement break vs delayed feed).
- **Source and instrument:** every timeframe row names its source
  (`SOURCE_DESCRIPTIONS`), and `execution_note` states the **futures proxy vs
  executable XM Gold CFD** distinction on the page and in `/api/gold`.
- **Read-only notices:** `volatility_notices` reports a rapid move, volatility
  expansion, range expansion or a price gap that has *already printed*, against
  fixed source-level thresholds. They are called out as **not predictions,
  signals, filters or gate evidence** and change no engine behaviour.
- Viewer-only: `gold_view.py` + `templates/gold_price.html` restart both
  dashboards and neither book. Tests: `tests/test_gold_view.py` 60 → **105**
  checks, `tests/test_gold_route.py` 4 → **8** cases, `tools/smoke_test.py`
  **27/27**, plans validate. Write-up:
  `docs/dashboard_gold_minute_timeframes_2026-11-30.md`. No strategy parameter,
  `MAX_SPREAD_POINTS`, unit or `TRADING_MODE` touched; LIVE remains **NO-GO**.

### 2026-11-30 – `/gold` Yahoo feed repair (historical `GC=F` source)

- The Gold Price tab failed closed with a Yahoo **HTTP 404** because the view
  asked for `XAUUSD=X`, which Yahoo no longer charts. It now reads **`GC=F`**
  (COMEX front-month gold) on `query1.finance.yahoo.com` with
  `query2.finance.yahoo.com` as the host fallback (`gold_view.chart_url()`,
  `gold_view.YAHOO_HOSTS`). `XAUUSD=X` is retired and is never requested again.
- A public, keyless spot quote (`api.gold-api.com`) labels only the newest
  5m/15m bar close, once per render, and is labelled on the page and in
  `/api/gold` as a **public price proxy — never XM's bid/ask**. If the quote is
  unavailable the page says so (`spot_proxy_error`) and shows no number.
- The page no longer claims "XAUUSD spot proxy" (it was never spot) and no
  longer inherits the BTC view's "Bitcoin USD" names: `btc_view` gained
  optional `symbol` / `name` / `instrument` keyword arguments whose defaults
  are unchanged.
- `gold_view.py` is now classified viewer-only in `deploy.sh` and
  `tools/autosync.sh`: a Gold view deploy restarts both dashboards and neither
  trading book. Read-only, stdlib-only, fails closed offline; nothing writes to
  `logs/` and no strategy parameter, unit or `TRADING_MODE` changed.
- Tests: `tests/test_gold_view.py` (60 checks, network faked) and
  `tests/test_gold_route.py` (4 route cases) joined `tools/smoke_test.py`
  (27/27). Write-up: `docs/dashboard_gold_price_2026-11-30.md`.

### 2026-10-28 – Execution plans are executable (`plans/`, `tools/execution_plan.py`)

- "Follow execution plan gold" / "… bitcoin" is now a deterministic instruction:
  `python3 tools/execution_plan.py <book>` prints the **next** phase, its steps,
  its exit gate, its commands, the files it cites and that book's hard rules.
- The gate documents moved from prose into `plans/gold.json` (5 phases) and
  `plans/btc.json` (7 phases): status, blockers, exit gate, sources, evidence
  per phase, plus a `never` list (no `TRADING_MODE` change, no strategy-parameter
  edits, no re-pinning the gate, no LIVE on the shared account).
- `--validate` fails closed: duplicate ids/orders, dangling or self blockers,
  unknown statuses, missing source files, or a `next` that points at a blocked
  or done phase all exit 1. That suite runs in `tools/smoke_test.py`.
- `plans/` is inert for all four systemd units, so editing the roadmap restarts
  nothing; a deploy only restarts a unit when a runtime input changed.
- `AGENTS.md` is the entry contract (trigger phrases, hard rules, definition of
  done). Write-up: `docs/execution_plan_2026-10-28.md`.

### 2026-10-28 – Readiness tab now covers BTC too (`/readiness`)

- `/readiness` used to be a Gold-only view: the nav hid the tab on the BTC
  board and the route printed "applies to Gold only". It is now instance-aware
  — `dashboard.book_kind()` picks the document, `templates/_readiness_gold.html`
  (2026-10-27 text, unchanged) or `templates/_readiness_btc.html` (new).
- BTC's page carries BTC's own gates: both failed hypotheses (Phase 1 PF 0.75,
  Phase 1c PF 0.96), the parameters still marked PLACEHOLDER in
  `btc/config.py`, the outstanding `btc/recon.py` work (symbol spec, swap,
  server offset — `ENTRY_BLACKOUTS_ENABLED` stays off until then), the
  never-run demo execution drill, the shared-account brake, and a forward
  cohort that counts from zero after a strategy is frozen.
- Gold's 300-trade forward reference is **not** applied to BTC: the running BTC
  book trades the shape that already failed, so counting it toward a launch
  number would imply an approval path that does not exist. Its card says
  "0 qualifying trades" and why.
- Read-only, and viewer-only paths (`dashboard.py`, `templates/*`), so a deploy
  restarts both dashboards and neither book. `TRADING_MODE` unchanged on both.
  `tests/test_readiness.py` (3 → 7 cases) now runs in the deploy gate.
  Write-up: `docs/dashboard_readiness_btc_2026-10-28.md`.

### 2026-10-26 – Dashboard SCALP tab (`/scalp`)

- The dashboard is now two views of one app. **Overview** (`/`) is unchanged.
  **Scalp** (`/scalp`, same port, same unit) shows the open trade — entry,
  mark, stop, target, distance to each in points, unrealized USD and R, the
  reward:risk actually being run, and how far price has moved through its own
  stop→target band — and, below it, the **winning and losing trade record**:
  one row per trade with outcome, exit reason, hold time, R multiple, P&L, plus
  win rate, profit factor, streaks, drawdown and a cumulative-P&L curve.
- It is read-only. `scalp_view.py` pairs the lifecycle events already written by
  the engine (`logs/ledger.jsonl`, a fresh tail of `logs/trades.jsonl`) with the
  open position in `logs/paper_account.json` and the quote in
  `logs/live_status.json`. No new state file, no new service, no MT5 access.
- Wins are `profit > 0`, losses `profit <= 0`, TIME exits excluded — the book's
  own convention in `paper.py`, so `/scalp` cannot disagree with
  `paper_account.json`. The record covers the current book only, so a
  `paper.py --reset` starts a new one.
- `GET /api/scalp` (filters: `?result=wins|losses|breakeven`, `?limit=N`).
  `tests/test_scalp_view.py` runs inside `tools/smoke_test.py`. Write-up:
  `docs/dashboard_scalp_2026-10-26.md`.

### 2026-10-01 – Trade-frequency tuning (RSI 40/60, session 07–20 UTC)

- User feedback: the bot was taking very few trades (174 over ~101 days of
  backtest, ~2.5/day in a 10h session). Re-swept RSI thresholds and the
  session window with `research/strategy_sweep.py`; **RSI 40/60 combined with
  widening the session end from 17:00 to 20:00 UTC** (still before the daily
  21:00–22:00 UTC rollover break) gives **255 trades (+47%), net +$456.58
  (was +$52.80), PF 1.32 (was 1.06), bootstrap P(net>0)=0.96 (was 0.60,
  i.e. the old config's CI spanned zero)** — more trades *and* a better
  backtested edge, profitable in every calendar month and both halves of the
  data. Full analysis: `docs/strategy_iteration_2026-10-01.md`.
- Note: RSI 40/60 alone was tested and rejected on 2026-09-30 (flagged
  "non-monotone") under the *old* session window; the 2026-10-01 fine-grained
  re-scan (36/64 … 44/56) shows a smooth, non-fragile hump around 40/60 once
  combined with the wider session, not a one-off fluke.
- Fixed a floating-point precision bug in `research/strategy_sweep.py`'s fast
  replay engine (`_rolling_mean` now uses `pandas.Series.rolling` instead of
  a cumsum, which could disagree with the live `strategy.py` path by ~1e-11
  at a bar whose RSI exactly ties a threshold). `backtest.py`/live were never
  affected; `research/parity_test.py` now passes with 0 mismatches.
- Still in `TRADING_MODE="FORWARD_TEST"` — this is a backtested frequency/
  quality improvement, not a validated live edge; the launch criteria in
  `HANDOFF.md` §5 are unchanged.

### 2026-09-30 – Strategy iteration + honest backtest measurement

- **Breakeven ratchet moved from +0.75R to +1.5R** (`BE_TRIGGER_R`): with a 5R
  target the 0.75R ratchet scratched ~half of all trades at entry (each paying a
  full spread) and almost no winner reached target. Monotone across the ladder
  0.5R → off; 1.5R is the conservative end of the plateau
- **Indicator window pinned to `INDICATOR_WINDOW_BARS = 1000`**, shared by the
  strategy guard, the bridge fetch and the backtester. Previously the live path
  fetched 250 bars and the backtester used 202, and because
  `ewm(adjust=False)` keeps `(1-α)^(n-1)` weight on its seed the "EMA200" was
  silently a much shorter average — and a *different* one in each path
- **Backtester now prices the real spread** from the data's `spread` column
  (mean $0.47) instead of a flat $0.30, and prints the spread source, the window
  size and the TP/BE/SL exit split
- Added `research/strategy_sweep.py`: fast one-variable-at-a-time parameter
  sweeps, verified to reproduce `backtest.py` exactly
- Rejected after testing: session 08–16 UTC, H1 trend confirmation, RSI 40/60,
  wider/narrower ATR multiples (details in `docs/strategy_iteration_2026-09-30.md`)

### 2026-09-15 – Forward-Test (Paper) Trading Mode

- Ported the `FORWARD_TEST` approach from `shashidaren/gold-trading-bot`:
  real MT5 ticks, fully simulated balance/positions — **no orders are sent**
- `paper.py`: crash-safe simulated account ($300 start, was $200 until 2026-10-04), SL/TP exit logic,
  breakeven ratchet at +0.75R (same as the gold bot)
- Simulated closes update the daily stats, so all risk gates apply in paper mode
- Dashboard shows a `(PAPER)` badge and the simulated balance
- Inspect/reset the sim account: `python paper.py` / `python paper.py --reset`
- Go real by flipping `TRADING_MODE = "LIVE"` in `config.py`

### 2026-09-15 – MT5 Container via docker-compose + .env Secrets

- `docker-compose.yml` runs the MT5 container (RPyC bridge) with ports 18812/5901/8080
- Credentials live in `.env` (gitignored) — see `.env.example`; never committed

### 2026-09-15 – MT5 Engine Hardening

- Actionable connection errors: refused vs timeout vs MT5 init vs symbol failures
- Exponential reconnect backoff (10s → 60s cap) instead of hammering every 10s
- Bounded RPyC request timeout (`RPC_TIMEOUT_SECONDS`) so a frozen MT5 terminal can't hang the engine
- Stale-tick detection: warns when the feed stops moving, forces a reconnect if it stays frozen
- `wait_for_mt5.py` readiness gate used as `ExecStartPre` so the service waits for the MT5 Docker container after boot
- Logs are always written to `<repo>/logs` regardless of the working directory

### 2026-09-15 – Dashboard Fix + Systemd Services

- Fixed FastAPI/Starlette `TemplateResponse` compatibility issue
- Added systemd service files so bot + dashboard survive reboots
- Services located in `services/` folder

### 2026-09-15 – Web Dashboard Added

- FastAPI dashboard with live account, price, positions, logs
- Auto-refresh every 15s + JSON API

### 2026-09-15 – Safety Layer + Live Fixes

- Daily loss limit, max trades/day, structured logging, auto-reconnect
- Fixed critical signal unpacking bug + dynamic ATR SL/TP in live path

---

## Quick Start (Manual)

```bash
cd ~/scalper
source mt5env/bin/activate

# Terminal 1
python run.py

# Terminal 2
uvicorn dashboard:app --host 0.0.0.0 --port 8088
```

Dashboard: http://YOUR_SERVER_IP:8088              (overview)
           http://YOUR_SERVER_IP:8088/scalp        (current trade + win/loss record)
           http://YOUR_SERVER_IP:8088/readiness    (gates + planning roadmap)
           http://YOUR_SERVER_IP:8089/readiness    (same tab, BTC's own gates)

---

## Run as System Services (Recommended)

```bash
cd ~/scalper
git pull origin main

# Copy service files
cp services/scalper-bot.service /etc/systemd/system/
cp services/scalper-dashboard.service /etc/systemd/system/

# Reload and enable
systemctl daemon-reload
systemctl enable scalper-bot scalper-dashboard
systemctl start scalper-bot scalper-dashboard

# Check status
systemctl status scalper-bot
systemctl status scalper-dashboard

# View logs
journalctl -u scalper-bot -f
journalctl -u scalper-dashboard -f
```

Both services will now start automatically after reboot.

---

## MT5 Container & Secrets (.env)

The MT5 terminal runs in Docker (`lprett/mt5linux` image) and exposes the RPyC
bridge the bot connects to on port 18812. Its credentials live in `.env`,
which is **gitignored — never commit it**.

```bash
cd ~/scalper
cp .env.example .env
nano .env                     # fill in MT5_LOGIN / MT5_PASSWORD / MT5_SERVER / VNC_PASSWORD
docker compose up -d          # (re)creates the mt5 container with those secrets
```

Notes:

- `docker-compose.yml` contains no secrets and is safe to commit.
- The image uses the credentials only for its first-run auto-login. Once the
  Wine prefix exists, the login is stored inside it — manage it via the noVNC
  UI at `http://<server-ip>:8080` (`:8081` for BTC when isolated).
- If you rotate the MT5 password, change it in MT5 (noVNC), then keep `.env`
  in sync for the record.
- Requires the Docker Compose plugin (`docker compose version`); if missing:
  `apt-get install docker-compose-plugin`.

### Hybrid mode — one `.env`, shared vs isolated (2026-10-04)

`ACCOUNT_MODE` in `.env` picks the topology without code change (see `.env.example`):

- `ACCOUNT_MODE=shared` (default, what you run today) — one XM login → one container `mt5-gold` on `:18812`, one equity pool. Both bots share the MT5 terminal and the RPyC bridge; `portfolio.py` enforces a **combined** gate `PORTFOLIO_MAX_DAILY_LOSS=38 / TRADES=25` (per-bot `30/8` stay as defense-in-depth). No `mt5.shutdown()` on shared bridge.
- `ACCOUNT_MODE=isolated` — two logins → `mt5-gold :18812` + `mt5-btc :18813`, two Wine prefixes, two pools. Each bot has its own bridge; per-account gates are authoritative, portfolio gate is advisory.

Switching is deploy-time only:

```bash
# shared (today)
docker compose up -d
# isolated (after you create a second XM account)
# 1) fill MT5_BTC_LOGIN / MT5_BTC_PASSWORD etc in .env, set ACCOUNT_MODE=isolated
# 2) bring up second container
docker compose --profile isolated up -d
# 3) re-install systemd units (they read .env via EnvironmentFile)
sudo cp services/scalper-bot.service services/scalper-btc-bot.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl restart scalper-bot
```

Both bots check the portfolio file `logs/portfolio.json` every loop; both dashboards (`:8088` gold, `:8089` btc) show the same banner and `GET /api/portfolio` (also merged into `/api/status`).

See `docs/redesign_2026-10-04.md` (architecture) and `docs/btc_phase1c_hypotheses_2026-10-04.md` (next BTC hypotheses, untouched-data runbook).

---

## Troubleshooting: "Connection refused" / "MT5 bridge unreachable"

The bot talks to MT5 through an RPyC server (default `localhost:18812`) that
runs inside the MT5 Docker container. "Connection refused" means nothing is
listening on that port — almost always the MT5 container being down or still
booting (common right after a host reboot):

```bash
# 1. Is the MT5 container running?
docker ps

# 2. Is the RPyC port open on the host?
ss -tlnp | grep 18812

# 3. Restart the MT5 container (adjust name to yours)
docker restart mt5

# 4. Wait until the bridge is fully ready (TCP + MT5 initialized)
cd ~/scalper && mt5env/bin/python wait_for_mt5.py --timeout 120
```

No need to restart the bot — it retries with backoff and reconnects
automatically once the container is back. If you change the service files,
re-install them:

```bash
cp services/scalper-bot.service services/scalper-dashboard.service /etc/systemd/system/
systemctl daemon-reload && systemctl restart scalper-bot
```

---

## Forward-Test (Paper) Mode

`TRADING_MODE = "FORWARD_TEST"` (default) runs the exact same strategy and
risk gates on **real MT5 ticks**, but fills are simulated against a $300
paper balance (`SIM_START_BALANCE`, was $200 until 2026-10-04). Open simulated positions survive bot
restarts (`logs/paper_account.json`), exits resolve SL-first like the gold
bot, and every simulated close counts toward the daily trade/loss limits.

When the paper book proves out, set `TRADING_MODE = "LIVE"` in `config.py`
and restart the service — same engine, real orders.

---

## Risk Controls

- Spread filter, position guard, ATR filter
- Dynamic 1:2.5 R:R
- Portfolio gate (hybrid 2026-10-04): combined `PORTFOLIO_MAX_DAILY_LOSS=38` / `TRADES=25` when `ACCOUNT_MODE=shared` (plus per-bot `30/15` & `8/15`). `logs/portfolio_KILL_SWITCH` blocks both; per-bot `KILL_SWITCH` still works.
- Daily loss limit ($30)
- Max trades/day (15)
- Auto-reconnect

---

## Strategy (v5)

- M5 | 200 EMA trend filter | RSI(14) pullback | ATR volatility filter | Dynamic SL/TP
