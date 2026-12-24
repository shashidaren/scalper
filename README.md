# GOLD live trade guide

A single, **read-only live-MT5 dashboard** for GOLD (XAUUSD), not a general
stock-picking system. It presents a closed-bar technical lean, a checklist for
entry timing, live bid/ask reference levels, indicative stop-loss and
take-profit levels, and supporting M5/M15/H1 market context. It does not place,
modify, or close orders, and no signal guarantees an outcome.

**Risk-first behavior:** technical agreement is not trade approval. The live
checklist deliberately remains `WAIT — RISK NOT VERIFIED` because this
read-only dashboard cannot verify account equity, open exposure, broker
contract rules, or actual-fill loss. Do not use its planning levels as order
instructions; if you are unsure or trying to recover losses, stand aside.

The dashboard uses authenticated MT5 data only. When MT5 is missing, stale, or
not warmed up, it says so and withholds a live setup; it does not substitute
CSV/replay history.

## Optional dummy-money forward simulation

The Today page can show a separate local paper account using live MT5 quote
samples. It starts at $200, plans $2 stop risk, takes one consensus or zone
signal at a time, and exits on the first observed quote at/after 30 minutes,
stop or TP1. It never sends orders or uses real funds. It is off until
`GOLD_PAPER=1` is set (`scripts/restart_engine.sh` sets it unless told `0`).
Its sampled quotes can miss stop/target crossings, commissions are assumed
zero, and fills are only estimates—not proof of a trading edge. Read
[`docs/paper-simulation.md`](docs/paper-simulation.md) for the cost model,
unknown-outcome handling and deployment steps.

## Run

```bash
python3 -m gold_bot --host 0.0.0.0 --port 8080
# open http://localhost:8080
```

The web app uses Python's standard library. The repository's legacy simulator
and CSV utilities remain available as separate developer tools, but are not a
source for this dashboard. Automatic legacy simulator runs are off by default.

## Connect the existing MT5 terminal

The MT5 Expert Advisor source is [`mt5/GoldReadOnlyBridge.mq5`](mt5/GoldReadOnlyBridge.mq5).
It sends completed GOLD M5 bars and a current quote to the dashboard over an
authenticated local HTTP endpoint. It is read-only; it contains no order
execution path. It sends 4,000 M5 bars by default (`InpBarsToSend`, 5,000 at
most). An EA installed before 2026-12-23 must be recompiled and set to 4000 by
hand for the Manual Guide's H4 check to work; merging does not update it. Steps:
[Update an older EA](docs/mt5-live-bridge.md#update-an-older-ea-for-the-h4-check).

See [`docs/mt5-live-bridge.md`](docs/mt5-live-bridge.md) for the data contract,
security notes, and steps to install the EA. This repository does not configure
your MT5 terminal, broker login, or server service. Set up the bridge only in
your existing environment if and when you choose to do so. The dashboard
requires `GOLD_MT5_INGEST_TOKEN` (at least 32 characters) to enable ingestion.
Never publish or share that token.

## What the dashboard shows

- Feed and quote freshness, last completed bar, bid, ask, and spread.
- Seven transparent technical votes and the resulting directional lean; a
  strict 4-of-7 majority is required for a directional indication.
- Entry-timing checks for feed freshness, spread, bar confirmation, VWAP
  extension, and higher-timeframe opposition.
- Live ask/bid entry reference with structural/ATR-based SL and three
  illustrative target levels. A directional lean without a majority is
  explicitly provisional.
- A closed-bar M5 chart with an optional live M1 view (requires the updated MT5 EA); the decision checklist and alerts remain M5-based.
- A separate **Live trade chart** tab at `/chart`: a large live M5/M1 candlestick
  chart with the reference plan (entry / SL / TP with risk and reward boxes),
  prior-value zones, descriptive structure overlays (BOS/CHoCH levels, unfilled
  FVGs, order-block candidates, last confirmed swings), hypothetical target/SL
  tracking against the last closed bar and live mid, recent alert markers, a
  bar-close countdown, and hover OHLC/crosshair. It reads the same live-MT5-only
  `/api/consensus` payload; overlays are withheld whenever the feed is
  disconnected or stale, layer toggles can hide any group, and nothing on the
  tab is an order or trade approval. A rendered sample (simulated payload, not
  live data) is in [`docs/trade-chart-preview.png`](docs/trade-chart-preview.png).
- Session range, volatility, momentum, volume
  profile, and M15/H1 context.
- **Buy/sell signals are off by default.** In tests the zones turned price no
  more often than random levels, so `/zones` shows them for reference only and
  no Telegram message tells you to buy or sell. `GOLD_SIGNALS=1` turns signals on
  (`scripts/restart_engine.sh` does, at the owner's request). See
  `docs/research-notes.md`. What follows describes them switched on.
- **New five-day high** — a separate reference signal (frozen rule, see
  `docs/research-notes.md` and `gold_bot/new_high.py`): the buy the rule backtested
  on nine years of bars (+0.26 R, t +3.3) but which degrades to +0.03–0.15 R if
  acted on 10–45 minutes late. It is journaled (source `NEW_HIGH`) and
  paper-eligible exactly like the other reference signals, and is **off** unless
  `GOLD_NEW_HIGH=1` — `scripts/restart_engine.sh` enables it at the owner's
  request (2026-12-24). It is a lead, not a proven edge; it is not presented as
  a working strategy, and it is not trade approval. A fresh trigger is the
  first M5 close of the state, after a full day without it; the entry is the
  next bar's open (booked at the live ask), stop = entry − 1.5 × H1 ATR,
  target = entry + 3 × H1 ATR, max hold 48 h. Its `new_high` block now renders
  as a read-only “New five-day high” card on the consensus dashboard (fail-closed
  when off/stale; display only — not in the 4-of-7 majority, timing gate,
  zone-call lifecycle or any order path).
- A separate **Scalp range** tab at `/range`: the last hour's sideways range on M1
  candles against the live spread, or a range you type. It says when to skip. It is
  not a signal: trading the edges lost money in testing.
- A separate **Buy/Sell zone calls** tab at `/zones`: the two-step
  premium-channel lifecycle over the same live snapshot — PAY ATTENTION
  (a buy/sell zone range is armed) → IN ZONE (price tapped it on a closed
  M5 bar; wait) → BUY NOW / SELL NOW (a later closed-M5 rejection candle
  confirmed and live price is still inside the tightened entry range),
  with the frozen SL/TP1/TP2/TP3 plan, live progress in R, and a
  MISSED — do not chase state when price runs away before you can act.
  Zones come from prior-day value, M5 order blocks and unfilled FVGs;
  H1/M15 are shown as bias checks and M5 is the only trigger timeframe.
  A NOW headline is a zone-confirmation statement, never account-risk
  verification or trade approval. Confirmed plans also carry a
  TP/partial-close/BE ladder (default 0.08 lot, adjustable volume/step/
  contract/risk-$ inputs) showing how much to close at each TP and where
  to move the stop after each partial — display only, executed by hand in
  MT5. With `GOLD_JOURNAL=1`, the first NOW of each zone is also recorded
  in the hypothetical signal journal (source `ZONE_CALL`) for later
  review on the Today tab / `journal_report`. With `GOLD_LIVE_ALERTS=1` the
  server also sends one Telegram message the first time a call shows NOW, so
  it reaches a locked phone (`GOLD_ZONE_CALL_ALERTS=0` turns it off). See
  `docs/zone-calls.md`; disable the tab with `GOLD_ZONE_CALLS=0`.
- A separate **Manual Guide** tab at `/simple`: one clean, high-contrast card
  for hands-on trading — the DST-aware MYT session window (Asia Morning
  08:00–11:00 MYT; London–NY overlap 21:00–01:00 MYT winter / 20:00–00:00 MYT
  summer; OFF-SESSION · WAIT otherwise), the four key horizontal levels
  (PDH/PDL and the completed PRIOR_SESSION high/low, with distance from the
  current price), the no-trade middle zone (middle 50% of the active range),
  and a closed-M5 sweep trigger (BUY GUIDE / SELL GUIDE / WAIT / STALE) with
  read-only trade numbers: reclaim close entry, sweep wick + small ATR(14)
  buffer stop, fixed 1:2 TP1, midpoint-or-opposite-level TP2, and an
  indicative lot capped at 0.01 from `risk_estimate.py`. It reads only the
  live MT5 ingest, `sessions.py` and `risk_estimate.py`; a stale feed
  (same `liquidity.fresh_feed` gate as the liquidity proxy) withholds the
  trigger and numbers. No OB, FVG, consensus, CHoCH or volume-profile
  overlays, no Telegram, and no order path. See `docs/simple-guide.md`.
  A multi-timeframe confirmation card checks the closed M15/H1/H4 candles
  top-down (H4 regime → H1 trend → M15 structure → M5 trigger) beside any
  guide: `aligned` / `mixed` / `counter_trend` / `unknown`, using the
  shared closed-bucket trend read. H4 needs the bridge to send about
  4,000 M5 bars (`InpBarsToSend`), and reads `unknown` from 08:00 to 12:00
  MYT every day, when the tab says to read the H4 candle in MT5. Higher-timeframe opposition
  warns (a counter-trend fade at a swept extreme is the normal shape)
  rather than vetoing the M5 reclaim trigger.

These are decision-support heuristics, not financial advice or a promise of
profit. Always independently verify the quote, contract specifications, risk,
and market conditions. Nothing on the page sends a trade.

The market-structure panel labels the current character and the most recent
CHoCH within its bounded lookback. After a break, character describes the last
break direction; before any break it falls back to the confirmed swing sequence
(`ranging` also includes an incomplete or mixed sequence). The prior → current
label is descriptive, not a reversal forecast. It is separate from the CHoCH
reversal state machine and adds no alerts, votes, entry gates, or orders.

## Evaluating the live consensus rules

`python -m gold_bot.consensus_eval` is a research-only replay of the live
consensus timing rules. It requires a canonical broker M5 CSV, positive
observed spread on every bar, a provenance description, and a **predeclared**
UTC holdout start. It will not silently replace a missing spread with the
engine's illustrative default. Example:

```bash
python -m gold_bot.consensus_eval --csv /path/to/broker_m5.csv \
  --provenance "Broker, GOLD symbol, feed/account type, dates, export date" \
  --holdout-start 2025-01-01
```

Signals use closed bars; the signal-time quote is proxied by the close plus
or minus half the recorded spread. Simulated entries are no earlier than the
next bar's open, with recorded spread and adverse slippage. The first target
closes the entire hypothetical position, stop wins ambiguous same-bar
stop/target bars, and positions time out after 12 bars. A 2x spread-and-
slippage stress is also reported. The report gives holdout expectancy
confidence intervals, a chronological split, and a normalized IID bootstrap;
it does not estimate an account's position size or actual fills. The provenance
string is user-supplied and is **not independently authenticated**. Declare the
holdout date before looking at results; if the rules are changed after seeing
holdout performance, reserve a new untouched period. Even a screening PASS
would only justify paper forward-testing, not live trading.

The screen fails closed unless there are at least 60 days before the holdout
for indicator history, 60 holdout days, 30 holdout trades, at least 15 trades
in each chronological half, positive expectancy confidence intervals, and
positive results under 2x costs. The bundled `data/GOLD_M5.csv` has zero spread
values and is short/unverified, so this evaluator rejects it as evidence; that
is intentional. Obtain a verified export from your broker before drawing
conclusions. This test harness does not change the live rules or prove a
trading edge.

For prospective data when the broker has no older tick history, the live
read-only MT5 bridge now stores fresh Bid/Ask samples and newly closed M5 bars
locally under gitignored `data/research_capture/`. Run
`python3 -m gold_bot.research_capture` after collecting data to produce a
canonical CSV using median sampled spread per M5 bucket; this is not a complete
tick tape. Capture must run long enough to meet the same 60-day pre-holdout and
60-day holdout requirements. See
[`docs/prospective-market-data.md`](docs/prospective-market-data.md).

## Market structure (BOS / CHoCH) — descriptive only

`gold_bot/structure.py` labels confirmed swing pivots on closed M5 bars
(`DEFAULT_STRENGTH = 3`), tracks the HH/HL vs LH/LL sequence, and reports:

* **BOS** — close beyond the last swing in the prevailing direction;
* **CHoCH / break of character** — first close against the prevailing
  sequence;
* **liquidity sweep** — wick through a swing extreme with a close back inside;
* **FVG** — unfilled three-bar imbalance.

Every break is close-confirmed, displacement-filtered (body ≥ 0.25 ATR) and
non-repainting for the requested bar. The dashboard shows it in a separate
card and draws break levels faintly on the chart. It is **not** part of the
4-of-7 majority and does **not** open the entry window — it is context, not a
signal. A CHoCH is a hypothesis that character changed, not a reversal.

It has been measured with the repo's honest harness, not assumed:

```bash
python -m gold_bot.structure_eval --csv data/GOLD_1H.csv \
    --provenance "…where these bars came from…"
```

Bundled 2-year H1 fixture, structure rule alone: 66 trades, expectancy
+0.06R, 95% CI [-0.24, +0.37], split sample positive in both halves, bootstrap
P(profitable) 61%. The CI straddles zero, so the verdict is **FAIL — not
enough evidence to justify risking money** (the 6-day M5 fixture even flips
sign across the split: noise). The README above still stands: this is a
decision-support tool, and no signal guarantees an outcome.

### Consensus alert lifecycle and Telegram noise controls

Consensus analysis remains read-only and retains the existing 4-of-7 vote and
entry-timing definitions. `CONSENSUS_WAIT` records are dashboard-only by default;
set `GOLD_CONSENSUS_SEND_WAIT=1` to opt into silent Telegram WAIT messages.
READY alerts and hard closed-M5 stop breaches remain eligible for Telegram when
`GOLD_LIVE_ALERTS=1` is enabled. Soft vote/side/1H failures require two
consecutive qualifying closed bars by default before withdrawal. Set
`GOLD_CONSENSUS_SOFT_FAILURE_BARS` (1–10, default 2) to configure this.
Set `GOLD_CONSENSUS_COOLDOWN_BARS` (default 5) to configure the per-side
re-arm delay, and `GOLD_CONSENSUS_MAX_SETUP_BARS` (1–288, default 24) to expire
watches that never become READY. Brief stale-feed intervals pause processing
without emitting market invalidations or dropping the tracked consensus setup;
explicit history resets and processing/queue failures still reset tracking.
Stale data never produces new signals. These settings reduce noisy messages;
they do not establish a trading edge or validate broker execution.

### CHoCH reversal setup — on the dashboard, Telegram off by default

A full SMC "CHoCH reversal" (HTF POI → liquidity sweep → displacement CHoCH →
retest zone) now runs as a **read-only state machine** and is shown as its own
card on the live dashboard. It is decision support: it never votes, never sizes
a position and never sends an order. The descriptive building blocks — confirmed
swings, close-confirmed BOS/CHoCH, sweeps, FVGs, order-block candidates, ATR
displacement — already existed in `structure.py`; the *lifecycle* did not.

Three modules implement it (`IDLE → POI_TOUCHED → SWEPT → CHOCH_CONFIRMED →
RETEST_ZONE`), and `consensus.py`/`live_alerts.py`/`server.py` wire it in:

* `gold_bot/sessions.py` — Asian / London / New York windows (DST-correct) and
  completed-session + prior-day extremes. A running session is reported as
  `developing` and is never a level.
* `gold_bot/poi.py` — M15/H1 points of interest (unmitigated FVGs, order-block
  candidates, session and prior-day extremes) with mitigation, priority and
  distance. H4 is deliberately absent: the 1,200 M5 bars
  signals read cannot build it.
* `gold_bot/choch.py` — the four-check state machine, a pure `evaluate()` plus a
  stateful `ChochObserver` (one armed POI per direction, one shot per level,
  reset on restart).
* `gold_bot/choch_alerts.py` — the five `CHOCH_*` Telegram events, state-change
  only, with an announced-set so a withdrawal never arrives for a setup nobody
  heard about.

The dashboard card shows the five-step lifecycle, the four checks
*(location, right level, body close, displacement)*, the read-only plan (entry
zone, invalidation, TP1 and its R) and exactly **what is missing**. Everything is
evaluated on confirmed closed M5 bars, so nothing repaints; a request only reads
the snapshot and cannot advance it. The block rides along in `/api/consensus` and
in `/api/live-alerts` as `choch`, and is excluded from the 7-vote majority and
the entry-timing gate.

**Telegram is off by default.** Set `GOLD_CHOCH_ALERTS=1` (with
`GOLD_LIVE_ALERTS=1` and Telegram credentials) to receive
`CHOCH_CONFIRMED` (buzz) and `CHOCH_RETEST` (buzz) plus `CHOCH_INVALID` for a
setup that was announced. `POI_TOUCHED`/`SWEPT` are recorded on the card but
muted unless you add them to `GOLD_CHOCH_TELEGRAM_EVENTS`. A setup whose **TP1
pays under 1.2R is shown but never pushed** — the alert is a hypothesis that
character changed, never an instruction.

### Does the CHoCH reversal actually work? Not established

`gold_bot/choch_eval.py` is the evidence screen: it replays the live loop bar by
bar (1,500-bar window, live signals read 1,200; same gap reset, same state machine — no bespoke
research detector), takes every retest the machine printed, fills at the next
bar's open with half the observed spread plus adverse slippage, resolves
stop-first, keeps one position at a time, and reports expectancy with its CI, a
split-sample check, a bootstrap and a 2× cost stress run on a predeclared
holdout. It exits non-zero unless every gate passes, so it can gate a deploy.

```bash
# 1. convert the broker export (refuses files that cannot carry a cost)
python3 -m gold_bot.mt5_research_import <export.csv> \
    --timezone Europe/Athens --holdout-start 2026-06-01
# 2. screen it on the predeclared holdout
python3 -m gold_bot.choch_eval --csv data/GOLD_M5_real.csv \
    --provenance "broker, symbol, feed, date range, export date" \
    --holdout-start 2026-06-01
```

If your broker stores no historical spread but the EA has been writing **tick**
files (the MT5 terminal's `Common/Files` folder), build the bars from ticks
instead — the spread is then observed per tick rather than inferred:

```bash
python3 -m gold_bot.tick_import <ticks1.csv> <ticks2.csv> ... \
    --server-offset-minutes 120 --output data/GOLD_M5_TICKS.csv
# have real spreads but only a few weeks? describe the detector without
# pretending it is evidence (always exits 1):
python3 -m gold_bot.choch_eval --csv data/GOLD_M5_TICKS.csv \
    --provenance "XM ticks, 2026-12-06..12-17" --explore
```

### London-zone approximation — research only, no evidence yet

`gold_bot/london_zone.py` adds a separate, read-only research card: on
closed M5 bars it tracks bullish structure/order-block candidates formed
inside a configurable `Europe/London` session window (default
08:00–17:00 London, DST-correct via `zoneinfo`, **not** read off any
screenshot), requires a closed-bar tap into the zone and then a *later*
bullish rejection close above the zone and the previous bar's high, and
only then records a hypothetical entry (confirmation close plus assumed
spread/slippage), a stop below the zone plus buffer, and a target taken
solely from the next confirmed structural resistance — candidates with
invalid levels or under the configured reward/risk gate are marked
rejected, never given an invented target. It is excluded from the
4-of-7 majority and every other live path, sends no Telegram (there is
no notification code for it), and is withheld entirely on a stale feed.
Full rules, env vars (`GOLD_LONDON_ZONE`, `GOLD_LONDON_SESSION_START/END`,
…) and lifecycle in [`docs/london-zone.md`](docs/london-zone.md).

It is **not validated**. A descriptive replay over the bundled fixture
printed 41 candidates → 27 taps → 13 confirmation candles → **0 valid
plans** (every plan rejected on reward/risk), and the fixture itself
(~11 days, zero observed spread, one unaligned partial bar) cannot price
anything. `gold_bot/london_zone_eval.py` is the chronological
train/validation/out-of-sample screen (next-open fills, spread +
slippage, 2× stress, session-end flattening) that a long, spread-observed
broker export would need before anyone could even discuss evidence:

```bash
python3 -m gold_bot.london_zone_eval --csv data/GOLD_M5_real.csv \
    --provenance "broker, symbol, feed, date range, export date" \
    --validation-start 2026-01-01 --holdout-start 2026-04-01
```

### Does the quick-test panel pay on dummy money? Screen it, don't assume

`gold_bot/quicktest_eval.py` replays the `/chart` quick-test panel's exact
conditions bar by bar (recent sweep side, agreeing consensus majority, timing
gate's technical checks, liquidity risk not HIGH), enters at the next bar's
open with half the observed spread plus adverse slippage, and resolves
stop-beyond-the-wick / +1R target / 30-minute time exit, one position at a
time. The dummy-money translation is fixed-risk ($200 start, $2 per trade by
default, no compounding); expectancy CI, split sample, bootstrap and a 2x
cost stress run mirror `choch_eval`. It simulates the closed-bar confirmed
version only — a live screen reaction inside the bar cannot be replayed from
M5 OHLC — and it refuses to price files without observed spread.

```bash
python3 -m gold_bot.quicktest_eval --csv data/GOLD_M5_TICKS.csv \
    --provenance "XM ticks, 2026-12-02..12-16" --explore
```

The ingredients are rare together — in a 15-day fixture replay the panel
reached all-present only a handful of times — so until a long tick-derived
file exists the screen can only describe how often the panel fires, never
prove it pays. `tests/test_quicktest_eval.py` covers the ingredient
predicate, cost-charged resolution and the unpriced-file refusals.

The EA overwrites those tick files, so archive them before they roll over —
`scripts/archive_ticks.sh` copies (never moves) them into
`data/research_capture/ticks/<UTC date>/`, skips files whose bytes are already
archived, and records a sha256 manifest so the research CSV can be traced back to
exact inputs. It is safe to run repeatedly, and a cron entry is enough:

```bash
bash scripts/archive_ticks.sh            # add --dry-run to see what it would do
# 15 4 * * * cd /root/scalper-app && bash scripts/archive_ticks.sh >> data/research_capture/archive.log 2>&1
```

`GOLD_MT5_FILES` overrides the terminal folder, `GOLD_TICK_ARCHIVE` the
destination. Rebuild from the whole archive when it is long enough:

```bash
python3 -m gold_bot.tick_import data/research_capture/ticks/*/*.csv \
    --server-offset-minutes 120 --output data/GOLD_M5_TICKS.csv --force
```

Add `--cross-check <gold_m5_diag.csv>` to compare the tick-derived bars against
the terminal's own bars on whatever period they overlap: it reports the median
and worst close/high/low delta plus the spread delta, and says PASS or DIFFERS.
The live card runs on MT5 bars while research runs on these, so if the two
disagree the screen is studying a different market than the dashboard shows: a
DIFFERS verdict then **refuses to write the file** (exit 4) unless
`--accept-mismatch` says you have explained it and want it anyway. No overlap is
reported as unverified — not as agreement.

`tick_import` aggregates every tick file given (overlaps de-duplicated) into
closed M5 UTC bars: OHLC from **bid** (what MT5 charts), `tick_volume` = tick
count, `spread` = median ask−bid per bucket. It reads this EA's three layouts,
including the legacy `time_msc_utc` column that actually holds **server** time —
it subtracts the server offset rather than trusting the column name, and never
guesses a timezone from the clock. `--explore` prints the full report under a
"descriptive only, not evidence" banner and exits 1; it exists so a short
capture can be watched before the 40-day gate is reachable.

`--explore` also answers the question a zero invites: *why did nothing
confirm?* Every lifecycle that ends without a retest is recorded with which of
the four checks ever passed, so the output separates "no CHoCH candidate formed"
from "the break was a wick" from "the body was too small for the ATR":
`checks that ever passed: location 53/60 · right_level 39/60 · body_close 20/60 ·
displacement 24/60`. It runs on files with no observed spread too (the state
machine never reads the spread) and simply omits every priced number.

A `SAMPLE BUDGET` block then turns that funnel into a per-day rate and asks the
only planning question that matters: **can 30 retests happen at this rate?** If
it says a verdict is ~200 days of capture away, that is information about the
strategy's selectivity, not a defect — and it is better known now than after
three months of waiting.

Both files stay local (`data/*_real.csv` is gitignored). The converter is a gate,
not a formality: MT5 exports often have a `SPREAD` column that is entirely zero,
and `gold_bot.mt5_import` substitutes the engine's **$0.30 default** in that case
— fine for the simulator, fatal for research, because the evaluator would then
charge a made-up spread and call it broker-observed. `mt5_research_import`
checks the parser's `spread_observed` flag and stops (exit 3), and it also
refuses non-M5 files, files under 500 bars, and holdout dates that leave under
20 days of warm-up or under 20 days of data after them. `--timezone` is the
**broker server** timezone: MT5 stamps bars in server time, and the session and
POI logic assumes UTC.

**Current verdict: cannot be evaluated on anything in this repository.** The
bundled `data/GOLD_M5.csv` has no observed spread (the loader refuses to invent
one) and spans 15 days; the predeclared gates need 20 holdout days and 30
retests. The screen therefore fails closed — which is the correct answer, not a
bug. Until a real export is run against a holdout chosen in advance, treat every
CHoCH card as an untested hypothesis and leave `GOLD_CHOCH_ALERTS=0`.

Proven by `tests/test_sessions.py`, `tests/test_poi.py`, `tests/test_choch.py`,
`tests/test_choch_alerts.py`, `tests/test_choch_eval.py` (68 Python tests, plus
4 `chochModel` cases in `tests/js/zone_visuals.test.js`) — anchoring, wick-only
rejection, internal-vs-external swing rejection, expiry, the R gate, the
announced-set rule, fill/resolution accounting and the holdout guards. The
design, the locked decisions and the one remaining optional PR (H4 POIs) are in
[`docs/choch-reversal-plan.md`](docs/choch-reversal-plan.md).
`GoldReadOnlyBridge.mq5` is unchanged and `selfcheck` greps it for every
order-execution symbol.

## If the dashboard is blank after a reboot

The MT5 snapshot lives in memory only, so a restart leaves it empty until the
GoldReadOnlyBridge EA posts again (every 10 s by default). Check whether the
token or the EA is the silent side:

```bash
curl -s localhost:8080/api/mt5/status | python3 -m json.tool
```

- `SETUP REQUIRED` / `configured: false` → `GOLD_MT5_INGEST_TOKEN` missing.
- `WAITING FOR MT5` / `configured: true, connected: false` → token fine; the
  EA has not posted since the restart. `hint` and `last_accepted_at` say when
  the last snapshot arrived; check MT5 is running, the EA is attached to GOLD
  M5 with Algo Trading on, and its endpoint points at this server.
- `last_ingest_result: "rejected"` → the EA is reaching the server but the
  request failed; `last_ingest_reason` gives the cause (usually a token
  mismatch → HTTP 401).

`python3 -m gold_bot.selfcheck --no-tests` also reports an `mt5 bridge
token` / `mt5 bridge delivering` line with the same diagnosis.

## Tests

```bash
python3 -m pytest -q
node --check gold_bot/static/ui_helpers.js
node --check gold_bot/static/zone_visuals.js
node --check gold_bot/static/consensus.js
node --check gold_bot/static/trade_chart_helpers.js
node --check gold_bot/static/trade_chart.js
node --check gold_bot/static/liquidity_beep.js
node --test tests/js/zone_visuals.test.js tests/js/trade_chart.test.js tests/js/liquidity_beep.test.js
bash -n scripts/*.sh
python3 -m gold_bot.selftest
```

Recent changes are recorded in [`CHANGELOG.md`](CHANGELOG.md). The API liveness
probe is `/health`; the live guide data is `/api/consensus`, and bridge status
is `/api/mt5/status`.

## Live prior-value zones and alerts

The live dashboard shows a separate prior-value zone guide based only on the
MT5 M5 snapshot. It requires fresh quotes and bars, two complete prior RTH
sessions (09:30–17:00 New York time), and an uninterrupted current session.
If history is missing, it stands aside rather than falling back to CSV. The
profile uses MT5 tick volume, not centralized exchange volume. Its zone
confirmation is independent of the consensus timing checklist; check both,
as well as the current bid/ask and spread. Midpoint sizing is illustrative,
not the risk at an actual fill.

A live alert monitor evaluates new, consecutive closed bars after its first
snapshot. It does not replay historical alerts; tracking is reset on restart,
missing bars, stale data, or errors. Its feed is visible on the dashboard.
Telegram delivery is **off by default**, even if Telegram is configured; to opt
in, add `GOLD_LIVE_ALERTS=1` to the server's existing environment and restart
the service (a `.env` value is honoured too — it is read before the opt-in).
The CHoCH-reversal card is always visible; its own pushes need the separate
`GOLD_CHOCH_ALERTS=1` opt-in described below. Liquidity-state pushes likewise
need their own `GOLD_LIQUIDITY_ALERTS=1` opt-in (see the liquidity paragraph
below).
Verify with `python3 -m gold_bot.notify --test` and
`python3 -m gold_bot.selfcheck --no-tests` (the `telegram` lines). If no
message arrived, `docs/telegram-checklist.md` names the gate that blocked it.
The Telegram credentials remain in the existing private env file;
do not put them in the repository or share them. A rejection alert concerns a
previously stalked prior-value zone, not an order or actual position. Any
subsequent target/stop alerts are hypothetical and cannot track your fills.

Optional **liquidity beeps** (browser sound, off by default) play when the
`/chart` liquidity proxies escalate — one soft ping for WATCH, a distinct
ascending double-tone for HIGH — or when a new liquidity sweep completes. A
separate, higher confirmation ping plays when the Quick-test newly reaches
**ALL PRESENT** (fresh feed, risk not HIGH, recent sweep, matching consensus,
and timing checks). It fires only on the transition, never on every poll or
on the first snapshot after load/reconnect; no beep plays while the feed is
withheld. Ready, new-sweep, and repeat alerts share the 60s cooldown;
escalation to HIGH bypasses it so a recent warning beep cannot mask the
higher-priority alert.
Enable it with the 🔔 toggle in the Liquidity card on `/chart` (or the
structure card on the guide); the choice is remembered on that device only.
Browsers require one click to unlock sound — use **Test beep** to check

Directly under the `/chart` liquidity strip (same vicinity as the level
headline, for fast reference) sits a **Quick-test timing** panel for
users testing a screen-reaction idea (quick entries off live price action).
It puts a live **countdown to the next M5 close** next to the checklist of
ingredients such an idea usually claims — fresh feed, liquidity risk not
HIGH, a recent sweep and which side it contextually favours, a consensus
majority agreeing with that side, and the timing gate's technical checks —
and says plainly which ingredient is missing, including a plain-language
“Potential buy-side/sell-side reaction” line for the latest sweep (paired
with “not a buy/sell signal”). It deliberately never says
“press buy/sell” and cannot know the most profitable moment: the countdown
is also the proof of the lag (a sweep is only knowable at bar close, long
after a screen watcher saw the wick). Treat “all ingredients present” as a
hypothesis to log with its spread and outcome, not an instruction or edge.

The same liquidity states can also be **sent to Telegram** (off by default).
Set `GOLD_LIQUIDITY_ALERTS=1` together with `GOLD_LIVE_ALERTS=1` and Telegram
credentials, and the alert worker pushes one message per transition, evaluated
once per new closed M5 bar with the same proxy model the `/chart` card shows
(`gold_bot/liquidity.py` is the server-side port of the browser model, and
the two produce the same level/flags for the same inputs): `LIQUIDITY_WATCH`
when the proxies enter WATCH, `LIQUIDITY_HIGH` (buzz) when they escalate to
HIGH, `LIQUIDITY_SWEEP` when a new closed-bar liquidity sweep completes, and
`LIQUIDITY_OK` when they return to normal. Sweep messages label their side
context explicitly — buy-side for a low sweep (raided and reclaimed),
sell-side for a high sweep (raided and rejected), always as *context, not a
buy/sell signal* — while WATCH/HIGH/OK state `Direction: NONE` (conditions
warnings only; being near a swing low is not a sell). Defaults send WATCH/HIGH/SWEEP and
leave OK out; `GOLD_LIQUIDITY_TELEGRAM_EVENTS` selects (`ALL` adds the silent
OK recovery, `NONE` mutes). Like the beep, the first fresh snapshot after a
start or reconnect only baselines the state — an already-HIGH feed is shown
but never pushed as if watched arriving — and a withheld (stale) feed never
sends. The current state and switches are visible at
`/api/live-alerts` → `liquidity` and in `/api/consensus` → `liquidity` even
with pushes off. These remain **proxies only**: reactive heuristics from the
live quote, the closed-bar spread/volume baseline and swing sweeps — not a
signal, not trade approval, and no order is placed.

The optional **hypothetical signal journal** logs BUY/SELL `CONSENSUS_READY`,
zone `TRIGGER`, buy/sell zone-call `ZONE_CALL` NOW calls, and the `NEW_HIGH`
new-five-day-high reference call (not real MT5 positions) to local `data/journal.jsonl` and
sends one Telegram message at entry and one at outcome. Enable it separately
with `GOLD_JOURNAL=1`; Telegram journal messages use the configured Telegram
credentials and do not require the live alert opt-in. WAIT/STALK/INVALID/CANCEL
stay silent in the journal. Outcomes use subsequent closed M5 bars and resolve
TP1/stop/timeouts; feed gaps and restarts are marked unknown. Run
`python3 -m gold_bot.journal_report` to review descriptive R-based statistics.
The journal is not trade approval or evidence of a trading edge; read
[`docs/signal-journal.md`](docs/signal-journal.md) for limitations and
responsible interpretation. The dashboard's **Today** tab (`/today`) lists today's journal trades (your local day) with outcomes and net R for a quick same-day read.

The historical consensus evaluator also reports an **observational FVG
confluence breakdown** on the holdout: it compares the unchanged baseline
trades tagged with versus without a touched, direction-aligned unfilled FVG at
the signal bar. This does not add an FVG filter to the engine; see
[`docs/fvg-evaluation.md`](docs/fvg-evaluation.md) before interpreting subgroup
results.

speakers. The beep is attention only, not trade approval.
