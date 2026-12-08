# Gold (XAUUSD) scalping bot — $200 dummy, one dashboard

A single autonomous bot: it replays gold M5 bars through a simulated broker,
scalps on its own, and records every trade's win/lose. **Dummy money only —
nothing here places a real order.**

```bash
python3 -m gold_bot --port 8080
# open http://localhost:8080
```

Needs Python 3.11+ only — standard library, nothing to install.
Tests: `pip install -r requirements-dev.txt && python -m pytest -q`.

**What changed recently?** → [`CHANGELOG.md`](CHANGELOG.md) (also served by
the running bot at `/changelog`; the dashboard footer shows which commit is
running). Every merged PR adds an entry there.

## Hands-off server (set up once, then leave it)

```bash
cd /path/to/your/checkout            # whatever the folder is called (e.g. scalper-app)
git pull
bash scripts/install_autosync.sh      # cron: autosync every 15 min + restart on reboot
bash scripts/restart_engine.sh        # start the bot now (port 8080)
bash scripts/install_autosync.sh --status   # is it installed / running? last log lines
```

The scripts find the repo from their own location — the folder name does
not matter and nothing has to be edited when you move or rename it. If you
*did* move it, re-run `install_autosync.sh`: it rewrites the cron lines to
the new path and warns about any leftover line that still points at the
old one (remove that one by hand with `crontab -e`).

From then on: merging a PR on GitHub is all you do. Every 15 minutes the
server **pulls fresh gold bars** (Yahoo by default) into the CSV — the
running bot appends them live and keeps trading, ledger intact — then
syncs with GitHub, restarts the bot only if *code* changed (autorun
repopulates the dashboard with no clicks), and makes sure the bot is up.
Logs: `out/autosync.log`, `out/engine.log`. Liveness: `curl localhost:8080/health`
(`data.added` = bars appended since start, `data.warning` = anything wrong).

Feed knobs (set in the environment when you run `install_autosync.sh`):
`GOLD_FEED=yahoo|stooq|off`, `GOLD_FEED_SYMBOL` (Yahoo `GC=F` COMEX with
volume — default — or `XAUUSD=X` spot without volume), `GOLD_BOT_CSV`. The
merge refuses a feed that is not the same instrument as the existing file
(> 0.3 % apart on overlapping bars) instead of splicing a price jump in —
see CHANGELOG #129 for what to do if that happens.

## The bot

- **$200 dummy balance**, risking **1% ($2) per trade**, sized in ounces from
  the stop: `oz = balance × risk% / stop$`, rounded **down** to 0.1 oz.
  Never more than planned: if the ideal size is under the 0.1 oz venue
  minimum the bot takes **no trade** rather than rounding up (a $40 stop on
  $200 = 0.05 oz ideal; 0.1 oz would risk 2%). Cap 2 oz.
- **Auto-scalp is ON by default**: the bot takes volume-confirmed setups
  rated ≥ 70% confidence, one position at a time, 2-bar cooldown after a
  close. You can switch it off and trade manually from the dashboard.
- **Exits**: half off at 1.5R, stop to breakeven, runner at 2.5R.
- **Weekend flat**: no entries from Friday 20:00 UTC, open positions closed
  at market — gold gaps over the weekend and a scalper never pays for it.
- **Reopen guard**: no entries for the first 3 bars after any session gap
  (daily 22:00–23:00 UTC break, weekend) — a reopen "breakout" is gap noise.
- **Closed bars only**: a candle is complete only once its close time has
  passed. Both odd-second snapshots and the *on-grid candle still forming*
  (Yahoo returns `06:40:00` at 06:43) are dropped on refresh and on load, so
  the bot never decides on an unfinished bar.
- **Daily loss limit**: after −3% on the **trading day** the bot stops for
  the day. Max 10 trades/trading day. Gold's day rolls at **22:00 UTC**
  (17:00 ET), not midnight — a 23:30 trade counts to the next day, so the
  22:00–24:00 window cannot double the daily budget.
- **Conservative fills**: you buy the **ask** and sell the **bid**, so a
  round trip pays the **full spread**, plus **0.05 adverse slippage** on
  every market fill and **0.10** on stops; gaps fill at the open. Corrected
  2026-12-08 — exits used to fill at the raw price, so only half the spread
  was ever charged and `MKT_SLIP` was declared but never applied.
- **Win/lose record**: every closed position is one trade (partial fills are
  legs of the same trade, so a T1-then-breakeven is one win, not a win plus
  a scratch). The dashboard shows W/L count, win rate, profit factor,
  expectancy and max drawdown live; trades persist to `data/trades.json`
  and export to CSV from the dashboard.

Press **⚡ Full backtest** to run the bot through the whole dataset at once,
or **▶ Play** to watch it scalp bar by bar. Keyboard: `space` = play/pause,
`→` = step.

## Autosync (what the cron job runs)

`scripts/autosync.sh` runs one cycle: **commit local work → fetch → merge
incoming → push (only if ahead) → restart the engine (only if the merge
pulled bot-relevant files) → make sure the engine is up at all**. Everything
is skipped when there is nothing to do and a lock keeps two cycles from
overlapping. A real merge conflict never wedges the server: local commits
are parked on an `autosync-conflict-<timestamp>` branch, the checkout
follows origin, and the log says so (`git log main..autosync-conflict-…`
to see what was parked). `ENSURE_ENGINE=0` turns off the engine check.

```bash
bash scripts/autosync.sh   # run one cycle by hand any time
tail -f out/autosync.log   # or watch what it's doing (see out/)
```

The engine restart (`scripts/restart_engine.sh`) fires only when a merge
pulls `gold_bot/`, `data/*.csv`, or the restart helper itself; docs-only or
config-only syncs leave the running bot alone. Disable it with
`RESTART_ON_SYNC=0 bash scripts/autosync.sh`. Run the helper by hand any
time to bounce the bot; knobs are `GOLD_BOT_PORT` (default 8080),
`GOLD_BOT_BALANCE` (default 200), `GOLD_BOT_AUTORUN` (default 1),
`GOLD_BOT_PYTHON` (default python3); logs in `out/engine.log`. Set the knobs
in the environment when you run `install_autosync.sh` and they are baked
into the cron lines.

Two things to know:
- A restart flattens any open position and resets the in-memory ledger to
  $200 / 0W-0L, then autorun replays the whole CSV — so with the same data
  the dashboard looks the same a few seconds later. `data/trades.json`
  (gitignored) is the record of the *current* run.
- Autosync pushes through whatever remote `origin` points at; use the SSH
  remote (`git remote set-url origin git@github.com:OWNER/REPO.git`) — plain
  HTTPS without a credential helper cannot push.

## Trade guide (manual trading) — `/guide`

A second tab for trading by hand: the prior-value playbook turned into
concrete **buy / sell ranges**, each with trigger, stop, two targets, R
multiple and size for the account. The headline is the day's *mode*:

| situation | mode | what the guide shows |
|---|---|---|
| RTH open inside yesterday's value | **mean-reversion** | sell zone at prev VAH, buy zone at prev VAL, first target the POC |
| open outside, first 30 min pending | **wait** | zones armed, nothing to do yet |
| open outside and held 30 min | **trend-long / trend-short** | acceptance retest of the old value edge, LVN dip-buys / rip-sells in the regime direction |
| held, but price now back inside value | **trend-failed** | gap trade is over — rotation zones only |
| within 0.25 ATR of a POC | **no-fly banner** | no breakout / trend entries |

**Telegram alerts** follow those zones: 👀 STALK (zone armed, with what is
still *Missing*) → 🚨 ENTRY TRIGGERED (rejection close at the zone, with
size) → 🎯 TARGET / 🛑 STOPPED, plus ❌ INVALID / ⚪ CANCELLED / 🔁 MODE. Put
`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_TIMEZONE` in `.env` in
the repo root and restart; test with `python3 -m gold_bot.notify --test`.
The same feed is on the guide page. One alert per level per session: a
stopped level is burned until the next session.

Stops hide behind the nearest HVN or value edge with ≥ 0.5 ATR buffer and
are never closer than 1 ATR; targets prefer an untouched prev POC. LVNs
(25-bin, < 30 % of mean, flanked) come with today's test count — first
test is the trade, third test burns the zone. `GET /api/guide` returns the
same payload as JSON. Details and the reasoning in `CHANGELOG.md` (#128).

## Gold consensus & voting — `/consensus`

A separate dashboard tab votes the current **closed replay bar** through
seven technical rule groups: EMA20/50 trend, RSI(14), MACD histogram, session
VWAP, rolling volume-profile POC, 20-bar structure, and relative-volume
impulse. Each votes BUY, SELL, or NEUTRAL; **4 of 7** is required for a BUY or
SELL indication. Otherwise the result is HOLD, with the bullish/bearish lean
still shown. The page reports each vote and an ATR/swing-based stop plus
TP1/TP2/TP3 at 1R/1.5R/2R. If there is no majority, those levels are labeled
indicative only. Open it from the dashboard's **🗳 Gold consensus** link;
`GET /api/consensus` provides the same snapshot as JSON.

This is a transparent confluence aid, not an order system or a measured
probability. The indicator groups are correlated (not independent sources),
and their displayed agreement is not win probability. Levels are planning
references, not guarantees. The strategy remains unproven on the evidence
above.

## The five entries (volume confirms, price decides)

All signals are decided at the **close** of a bar, with structural stops and
1.5R/2.5R targets:

1. **Value breakout / LVN drive** — close beyond VAH/VAL with rvol ≥ 1.25;
   bonus when a low-volume node sits beyond (fast travel).
2. **POC pullback** — trend pullback tags the POC inside value and closes
   back with rvol ≥ 1.0.
3. **VWAP reclaim** — close back over session VWAP after a dip, rvol ≥ 1.15.
4. **Volume climax reversal** — rvol ≥ 2.0 at a 20-bar extreme with an
   opposing close: fade the crowd.
5. **Value reversion** — >1 ATR beyond value on *fading* volume (rvol < 0.9):
   no conviction, fade back to the POC.

## Fresh data (no MT5)

Hands-off: autosync does this every cycle via `scripts/refresh_data.sh`.
By hand:

```bash
# append only NEW bars to the bot's file (history kept, instrument checked)
python3 -m gold_bot.sources --source yahoo --merge-into data/GOLD_M5.csv

# Yahoo Finance — no key: 5m for the last 5 days
python3 -m gold_bot.sources --source yahoo --symbol GC=F --interval 5m

# Stooq — no key: m5/m15/h1/d1 history as CSV
python3 -m gold_bot.sources --source stooq --symbol xauusd --interval m5

# anything else: drop an OHLCV CSV into data/ and point at it
python3 -m gold_bot --csv data/YOUR_FILE.csv
```

Both fetchers normalise into `time,open,high,low,close,tick_volume,spread`,
the one format the bot reads. Fetch failures raise `FeedError` with a plain
message; the local CSV keeps working regardless.

### Import MT5-exported bars

Open **🗳 Gold consensus** and use **MT5 CSV import**. Choose the broker's
bar export, enter the symbol, the timezone used for its timestamps (`UTC`, a
fixed offset such as `+02:00`, or an IANA timezone), and the dollar price per
spread point (often `0.01` for XAUUSD; verify your broker's contract). Click
**Validate CSV** first. The importer recognizes common Date/Time or timestamp
columns, OHLC, Tick Volume/Volume, and optional Spread; headerless 8-column
exports are interpreted as `Date,Time,Open,High,Low,Close,Tick Volume,Spread`
in exactly that order. It checks duplicate bars, malformed OHLC, timezone/DST
ambiguity, and closed-bar count before activation. At least 60 closed bars are
needed for consensus. Confirm the inferred schema for headerless files in the
preview before activating.

Activation saves a normalized copy as `data/mt5_import.csv` (git-ignored),
switches the whole replay to it, and resets the **dummy** trade ledger. The
original CSV is not modified. **Restore original data** switches back and
resets the ledger again. This imports bars only; it does not connect to an
MT5 terminal or place orders. The symbol name is a user-provided label, not
verified from the file. Incorrect symbol, timezone, or point-size assumptions
can still make the comparison misleading, so verify the preview before
activating.

### Read-only live MT5 bridge

For a terminal running on the same host, `mt5/GoldReadOnlyBridge.mq5` sends
closed GOLD M5 bars to an authenticated loopback endpoint. Set
`GOLD_MT5_INGEST_TOKEN` on the dashboard service and the same private token in
the EA inputs; the expected symbol defaults to `GOLD`. The consensus tab uses
the live snapshot after the first accepted batch and displays its connection
and freshness. It keeps the CSV replay as fallback until then. The bridge sends
market data only—there are no MT5 order functions. Install and security
instructions are in [`docs/mt5-live-bridge.md`](docs/mt5-live-bridge.md).

## Layout

- `gold_bot/engine.py` — the bot: simulated broker, risk rules, W/L record.
- `gold_bot/entries.py` — the 5 volume-confirmed setups + position sizing.
- `gold_bot/levels.py` — sessions (**RTH 09:30–17:00 ET**, overnight
  18:00–09:30 ET), volume profiles (POC/VAH/VAL/HVN/LVN), bias.
- `gold_bot/sources.py` — Yahoo/Stooq fetchers + CSV normaliser.
- `gold_bot/validate.py` — the statistics that decide whether any of this is
  real: data audit, confidence intervals, split-sample, walk-forward,
  parameter surface, bootstrap and the deflated Sharpe ratio.
- `gold_bot/evaluate.py` — `python -m gold_bot.evaluate`; prints the whole
  case for and against the strategy and exits non-zero when it fails.
- `gold_bot/backfill.py` — `python -m gold_bot.backfill`; downloads a
  multi-year M5 archive into the bot's CSV format (Stooq only — see below).
- `gold_bot/guide.py` — the manual trade guide (regime, gates, zones).
- `gold_bot/consensus.py` — the seven-rule majority vote and indicative SL/TP levels.
- `gold_bot/mt5_import.py` — strict MT5 CSV validation and UTC normalization.
- `mt5/GoldReadOnlyBridge.mq5` — read-only GOLD M5 publisher; deployment notes in `docs/mt5-live-bridge.md`.
- `gold_bot/alerts.py` + `notify.py` — zone state machine and Telegram.
- `gold_bot/server.py` + `static/` — the dashboard, guide, and consensus tabs
  (`/guide`, `/api/guide`, `/consensus`, `/api/consensus`,
  `/api/mt5/preview`, `/api/mt5/import`, `/api/mt5/restore`,
  authenticated `/api/mt5/ingest`, `/api/mt5/status`, `/health`, `/changelog`,
  `/api/state`, `/api/export`).
- `scripts/` — `install_autosync.sh` (cron), `autosync.sh`,
  `refresh_data.sh`, `restart_engine.sh`.
- `CHANGELOG.md` — every update, newest first.
- `data/GOLD_M5.csv` — sample M5 bars (tick volume).
- `data/xauusd_annual.csv` — **verified** yearly OHLC for 2023–2025. Not
  backtest input: an independent yardstick used to prove or disprove that
  other bar files really are gold at the dates they claim.
- `data/trades.json` — the recorded trades (written by the bot).

## Is the strategy actually any good? (`python -m gold_bot.evaluate`)

The dashboard reports P&L. It does not report whether that P&L means anything.
These are different questions, and on this repo the honest answer to the second
one is **no** — see `CHANGELOG.md` for the entry that says so.

```
python -m gold_bot.evaluate --provenance "IC Markets MT5 export, 2023-2025"
```

Prints, in order: what the data can support, the edge with a confidence
interval, a split-sample check, a bootstrap, the parameter surface, an anchored
walk-forward, and the deflated Sharpe ratio. Exit code **0** only if every
check passes; **1** if the evidence falls short; **2** on bad input.

What it reports today on the bundled sample:

| check | result |
|---|---|
| data | 7 days, no provenance, contains weekend bars |
| expectancy | −0.010 R, 95% CI **[−0.58, +0.56]** (p = 0.97) |
| split sample | first half **+0.41 R**, second half **−0.39 R** — sign flip |
| parameter surface | **0 of 15** cells profitable |
| walk-forward | pooled out-of-sample **−0.38 R** |
| deflated Sharpe | **3%** — indistinguishable from the best of 15 lucky trials |

**Read this as: the strategy is unproven, not disproven.** 19 trades cannot
distinguish a real edge from noise. What the harness establishes is that no
claim in this repo's dashboard is currently supported by its data.

### Cross-checking the data (`--reference`)

`data/xauusd_annual.csv` holds verified yearly OHLC for 2023–2025 (every value
reconciles with public gold history, including the December 2025 record high
of ~$4,550). Any intraday bar must fall inside its own year's high/low
envelope, so the file works as a **falsifier**: a bar claiming a price the
metal never traded that year is provably not gold.

```
python -m gold_bot.evaluate --reference data/xauusd_annual.csv ...
```

A violation is fatal to the verdict. The bundled 7-day sample is dated 2026,
which the reference does not cover, so it is reported as **unverifiable**
rather than merely unverified — an honest "I cannot tell", not a pass.

`--ledger data/trials.json` accumulates the number of configurations tried
(N). That number is not bookkeeping: the deflated Sharpe ratio is meaningless
without it, and every grid run without a ledger underestimates how much of the
best result is luck.

## Getting real history (`python -m gold_bot.backfill`)

The bot already downloads data by itself: `scripts/refresh_data.sh` runs every
15 minutes from autosync and appends new bars, so **live top-up needs nothing
from you**. What it cannot do is produce *years* of history in one go, because
Yahoo's 5-minute range is capped by the API at 5 days.

| source | explicit date window | usable 5m history | role |
|---|---|---|---|
| Yahoo `GC=F` | no (`range` is relative to now) | 5 days | live top-up |
| Stooq `xauusd` | **yes** (`d1`/`d2`) | multi-year | **backfill** |

```
python -m gold_bot.backfill --source stooq --interval m5 \
    --start 2024-01-01 --end 2025-12-31 --out data/GOLD_M5_real.csv
```

Before fetching it **checks that the machine can reach the source at all**.
A blocked host fails in about a second with exit code 3 and a diagnosis,
rather than timing out once per window and blaming the data:

```
$ python -m gold_bot.backfill --start 2024-01-01 --end 2025-12-31
UNREACHABLE: this machine cannot reach the source at all.
  stooq.com: host did not answer before the timeout — usually a firewall or
  ISP block, not a data problem
```

To find out what your machine *can* reach:

```
python -m gold_bot.sources --check
```

It probes Yahoo 5m, 1h and 1d plus Stooq (5 s each) and prints OK or BLOCKED
for each.

Then measure how much history that host can really obtain:

```
python -m gold_bot.depth
```

Yahoo's `range=5d` cap for 5-minute bars is only one way to ask; the chart
endpoint also takes explicit `period1`/`period2` windows. Whether those
actually return years is an empirical question, so this asks for a long window
and reports a **retention ratio** — `bars returned / bars expected`. A ratio
near 1 means the archive is real; a ratio near 0.02 means Yahoo accepted the
request and kept the last few days, which looks identical to success unless
you measure it.

It then **bisects for the longest window each interval really serves**, since
a refusal bounds the answer. An `HTTP 422` is reported as a *refusal*, not a
network failure — it means "that interval does not go back that far", which is
information, not an outage.

Measured on the reference host:

| interval | longest window served | bars | note |
|---|---|---|---|
| 5m | ~5 days | ~1.9k | API cap; no free archive exists |
| **1h** | **~724 days** | **~11.4k** | **the practical backtest target** |
| 1d | ~3650 days | ~2.5k | multi-regime, but too coarse for the ruleset |

Hourly is the sweet spot: two years of real intraday structure from a source
that is reachable when Stooq is not.

Once the limit is known, write it out:

```
python -m gold_bot.backfill_yahoo --interval 1d --days 1093 \
    --out data/GOLD_1D.csv
```

It fetches month by month, de-duplicates, sorts, and reports **empty and
failed windows explicitly** — a backfill that quietly returns less history than
you asked for is worse than one that errors. Then verify it:

```
python -m gold_bot.evaluate --csv data/GOLD_M5_real.csv \
    --provenance "stooq backfill 2024-01-01..2025-12-31" \
    --reference data/xauusd_annual.csv
```

Archives are written to their **own** file. Mixing years of broker data into
the live `data/GOLD_M5.csv` would rewrite bars the running bot already
replayed and make every past result irreproducible.

## Before trusting any result: the sanity gate

A checklist in a document is a promise to remember. This is the checklist as
code, and it inspects **the machine that actually trades**:

```
python3 -m gold_bot.selfcheck            # human report, exit 1 if not sane
python3 -m gold_bot.selfcheck --json     # machine-readable
bash scripts/preflight.sh --network      # same, plus feed probe
```

It verifies: interpreter version · required files · every module parses and
imports · the checkout commit · the live CSV loads, has enough warm-up bars and
is current · bar spacing and the gap rule are sane for that feed · bars sit
inside verified price history · the running server's build matches the
checkout · **core behaviour** · the test suite. Every failure prints what to
**do**.

**Core behaviour** is `python3 -m gold_bot.selftest` — 13 smoke checks that
need nothing but the standard library (fills, sizing, trading-day roll, gap
rule, statistics, reference checking, a full backtest). Run it on any box:

```
python3 -m gold_bot.selftest
```

A runtime machine without pytest is no longer a hole: the suite is *skipped
with a reason*, not failed, and the smoke checks still prove the
decision-critical code executes.

| result | meaning |
|---|---|
| **exit 0 / SANE** | the installation is consistent |
| **exit 1 / FAIL** | do not trust numbers from this box until fixed |

**It never judges the strategy.** That is `gold_bot.evaluate`. A PASS here is
not evidence of edge — it only means the measurement apparatus is sound.

### The loop this enables

1. `bash scripts/preflight.sh` → must be SANE *before* you start.
2. Make the improvement, deploy, wait for autosync.
3. `bash scripts/preflight.sh` again → must still be SANE *after*.
4. `python3 -m gold_bot.evaluate --csv ... --provenance ... --reference ...`
5. Only then compare results, and record the commit you compared at.

Step 3 is the one that catches regressions: a change that fixes the new case
while quietly breaking the old setup fails here before it reaches a decision.

`preflight.sh` also fingerprints `engine.py`, `levels.py`, `sources.py`,
`entries.py` and `validate.py` before and after the run, and aborts if they
changed underneath it — which is what happens when autosync lands mid-check.

## Project status: parked on evidence (2026-12-08)

**This strategy was tested and did not work. The project is stopped here, by
decision, with the result recorded rather than argued away.**

Two years of real hourly gold (`GC=F`, 11,310 bars, 2024-12-18 → 2026-12-08),
measured by `python3 -m gold_bot.evaluate`:

| metric | value |
|---|---|
| trades | 120 |
| expectancy | **−0.079 R** per trade |
| 95% confidence interval | **[−0.29, +0.13]** (p = 0.46) |
| win rate | 39.2% (CI 30.9–48.1%) |
| profit factor | **0.84** |
| split sample | −0.235 R then +0.078 R — **sign flip** |
| bootstrap P(profitable) | **19%** |
| median drawdown | 13.6% (p95: 25.9%) |

### Why this is a conclusion and not a shrug

The first "result" this repo produced was −$0.80 over 19 trades spanning seven
unverifiable days. That number was compatible with everything: ruin, genius,
and nothing at all. 120 trades over two years is different — the *expectation
itself* is negative, the two halves disagree on sign, and resampling the trades
gives a 19% chance of finishing up.

Three specific findings, in order of how much they matter:

1. **The loss is structural.** A 39% win rate against 1.5R/2.5R targets needs
   roughly 40%+ to break even *before* costs. It is close to the boundary and
   the spread pushes it under. This is not bad luck; it is arithmetic.
2. **There is no stable edge to wait for.** The second half was positive
   (+0.078 R) only while the first was −0.235 R. A sign flip between halves is
   the signature of noise, not of a regime the strategy is waiting out.
3. **Drawdown binds before edge does.** A median 13.6% drawdown at 1% risk per
   trade repeatedly trips the −3% daily limit, so live behaviour would diverge
   from backtest even if the expectancy were positive.

### What would be different next time

The honest bar for revisiting this is not "a better parameter set" — the
parameter neighbourhood was already shown to be uniformly negative, and 20+
configurations have been searched, which the deflated Sharpe accounts for.
It would take a genuinely different thesis about *why* a level should hold,
tested on data this repo has never touched.

### What is worth keeping

The measurement apparatus outlived the hypothesis, which is the usual outcome
and the reason it was worth building:

- honest fills (full spread both ways, slippage on every exit)
- verified data (`--reference` rejects bars that gold never traded)
- a validation harness that cannot be flattered (CIs, split sample,
  walk-forward, bootstrap, deflated Sharpe, trial ledger)
- `selfcheck` + `selftest`, which run on the trading box with no dependencies

All of it is reusable against a different strategy. None of it is a reason to
run this one.

---

## Assumptions (checked 2026-12-08, see CHANGELOG)

- **Timezone:** CSV timestamps are **UTC** (`SOURCE_TZ` in `levels.py`).
  Confirmed for the bundled file: the daily hole is 21:55→23:00 UTC, which
  is 16:55→18:00 **ET** (the 17:00 ET COMEX halt) — note it is *not* the
  textbook 16:00–18:00 ET maintenance window, which is why the RTH close
  here is **17:00 ET**, not 16:00. A broker export in UTC+2/+3 would shift
  sessions — re-check if you swap the data source.
- **Spread:** CSV `spread` column (points × 0.01); the bundled file has
  zeros, so every fill pays the 0.30 default.
- **Volume:** tick volume is the proxy; profile price bin is 0.50 USD.
- **Day boundary:** daily loss limit / trade cap use the **trading day**
  (rolls 22:00 UTC / 17:00 ET), not the UTC calendar day. Corrected
  2026-12-08 — the dashboard shows which trading day is being counted.
- **Partial exits:** a 0.1 oz position cannot take half — it is closed whole
  at T1 (round(0.05, 1) = 0.1). 0.2 oz and larger take a real partial.
- **1% risk is a cap, not a promise:** risk is 1% of the balance *at entry*,
  and the 0.1 oz floor means small accounts usually trade below it
  (0.53%–1.00% of the balance on the bundled data). The bot refuses the
  trade entirely when even 0.1 oz would exceed the cap. Verified: **zero**
  trades in the record breach the cap of the balance at their entry.

## Not yet

- Any order placement. Live trading is much later, by explicit decision.
