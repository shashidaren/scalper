# Research notes

Read this before changing a signal or answering "does it work?".
Add to it when something is learned, with the date. Nothing here tunes itself:
this file, the test below and the data the server records are what carries
over to the next session.

## Where things stand (2026-12-22)

- **Nothing in this repository has shown an edge that holds up.** That includes
  nine years of broker 5-minute bars, the 4-of-7 vote, the London zone, a year of
  the zone BUY/SELL NOW calls, and break-retest-confirm with higher timeframes
  (results below). One fragile lead is on record: buying a new five-day high (last
  section).
- **Costs decide short trades** (below).
- **Signals and the paper bot are on, for the owner's reference** (their
  request, 2026-12-23, after seeing the results below). `scripts/restart_engine.sh`
  sets them on the server; the code's own defaults stay off.
- **The Manual Guide (`/simple`, 2026-12-23) gained a multi-timeframe
  confirmation check the same day:** closed M15/H1/H4 candles read top-down
  beside the M5 sweep trigger (`aligned` / `mixed` / `counter_trend` /
  `unknown`; H4 was always `unknown` until the longer bridge window below).
  Opposition warns rather than vetoes, because a fade
  at a swept PDH/PDL extreme fights the EMA trend by construction. This
  is a display/confirmation aid requested by the owner, **not** a tested
  filter and not evidence of an edge.
- **The Manual Guide tab (`/simple`, 2026-12-23) has a research-only sweep
  evaluator, but no proven edge.** Its closed-M5 sweep trigger (wick through
  PDH/PDL or the prior-session high/low with the close back) can now be
  replayed with `rule_eval --rules sweep`. **It failed on nine years of bars, in
  both of the tab's windows** (below).
- **The journal used to make zone calls look about 0.28 R better than they are**,
  enough to turn a loss into a profit. Fixed on 2026-12-23: zone signals are now
  booked at the live ask or bid, and older ones are left out of the totals ("The
  journal's scoreboard was too kind", below).
- The server keeps recording prices, and the journal records every call.

## What was tested

| Tested | Data | Result |
|---|---|---|
| 1-hour zones: order blocks, FVGs, previous day high/low, swings | `data/GOLD_1H.csv`, 10,882 bars, Dec 2024 to Dec 2026 (futures, Yahoo) | Held 37% of 4,388 visits. Shifted random levels 35%, random times 37%. At 2 x ATR: 23 / 23 / 23%. **No edge.** |
| 1-hour rejection candle, stop beyond the zone | same, 1,190 trades | -0.08 R (1R target), -0.02 R (2R). Random: -0.05 to -0.10 R. **No edge.** |
| 5-minute zones | 2-16 Dec (`data/GOLD_M5.csv`, futures) plus a 17-22 Dec capture | Held 36% of 925 visits. Shifted 33% (noise +-3), random times 36%. **No edge.** |
| 5-minute zone + rejection trades | same, small samples | Worse than shifted levels (-0.30 vs -0.16 R waiting for the range, 38 trades; -0.22 vs -0.11 R at market). |
| 5-minute real turns that had a zone at them | same | Turns of $10+: 49% (43% had any candle's high or low). Turns of $20+: 28% vs 43%. |
| BUY NOW / SELL NOW calls, final rules | 2-22 Dec (futures to the 16th, then broker), spread counted | 23 calls: 12 reached TP1, 11 stopped, **-1.6 R**. Of 337 bounces off zones, NOW lit on 11. |
| Would-be calls, broker prices only (live code replayed) | 17-22 Dec capture | 8 scored (4 zone NOW, 4 vote): 3 ended in profit, -0.30 R; random entries -0.16 R. Far too few to judge. |
| Earlier H1 strategy (`CHANGELOG.md`, 2026-12-08) | 120 trades | -0.079 R, 95% CI -0.29 to +0.13. Parked. |
| BOS / CHoCH structure read (`README.md`) | 66 trades | +0.06 R, 95% CI -0.24 to +0.37. Fail. |
| ICT-style break, retest, confirmation, H1/H4 trend, killzone (2026-12-23) | 9 years of broker M5 bars, 735 to 1,373 trades | -0.16 to -0.20 R, same as random. **No edge.** |
| Bottom and top of a one-hour M1 range, 15-minute holds (2026-12-23) | 9 years of broker M1 bars, 14,921 to 16,876 trades | -0.15 to -0.18 R; without costs about zero. **No edge.** |
| `/simple` sweep guide, both windows (2026-12-23) | 9 years of broker M5 bars, 4,509 and 1,828 trades | -0.21 and -0.34 R, same as random. **No edge.** |
| The calls in a rising market, BUY and SELL apart (2026-12-23) | 1-2 years of broker M5 bars, 4,202 calls | Lost either way. **No edge.** |
| Buy a new five-day high, held up to 48 hours (2026-12-23) | 9 years of broker M5 bars, 248 trades | +0.26 R, t +3.3, **but +0.03 to +0.15 R if acted on 10 to 45 minutes later. A lead only.** |

The 4-of-7 vote and the London zone are covered in the nine-year test below,
and a year of the zone calls after it.

One cell looked positive: previous-day high/low at a 2R target, +0.16 R over
133 trades. With ten such cells, one like that is expected by luck. It counts
only if it repeats on data recorded after 2026-12-22.

## Nine years of broker M5 bars (2026-12-22)

### Rules, written down before the results

Written and committed before any result was seen.

Data: `sherwynjoel/xauusd-historical-data` at commit `c6aa574` (Exness MT5
`XAUUSDm`, M1, April 2017 to August 2026, UTC), resampled to M5 bid bars.
Third-party and unlicensed, so not committed here. Its hourly returns match
`data/GOLD_1H.csv` (correlation 0.95). Spread is the owner's broker median,
$0.51 at $3,675, scaled with price (about $0.18 in 2017); slippage $0.05, stops
$0.10.

Entry at the next bar's open. One position at a time. Stop wins when a bar
touches both. Flat for the weekend.

| Test | Rule | Bars used |
|---|---|---|
| A1 4-of-7 vote | Exactly the live BUY/SELL message (`entry_timing` checks pass): stop and TP1 from the plan, 12 bars max | Sep 2024 to Aug 2026 |
| A2 London zone | Exactly `london_zone.collect_events`, long only, flat at session end, 48 bars max | all |
| A2b London entries, 1.2R | The same confirmations within the card's risk limits, target 1.2R. Added after a smoke test showed the card rejects nearly every plan (target too near); no result for it had been seen | all |
| B1 Asian range breakout | First M5 close outside the 00:00-07:00 UTC range, between 07:00 and 12:00. Stop at the range middle, target 1R, flat 17:00 | all |
| B2 1-hour breakout | H1 close beyond the previous 24 H1 highs or lows. Stop 1.5 x H1 ATR, target 3 x, 48 h max | all |
| B3 Fade a stretch | M5 close more than 4 x ATR from the day's VWAP: trade back. Stop 2 x ATR, target 2 x, 24 bars max | all |
| B4 Follow a big candle | M5 range at least 3 x ATR, closing in the outer 20%. Stop at its middle, target 1R, 12 bars max | all |
| B5 Asian-hours drift | Buy at 00:00 UTC, sell at 07:00. Safety stop 3 x H1 ATR | all |

Control: 20 random entries per trade, same calendar month and hour of day, same
side, stop, target (scaled by ATR) and time limit. For B5 the control starts at
any hour, since the hour is the rule.

A rule passes only if, after costs: mean R is above zero; it beats its control
by more than 3 standard errors (clustered by day); and both halves (split at
1 Jan 2022, or 1 Sep 2025 for A1) are above zero and above control. A pass
still needs bars recorded after 2026-12-22 before signals are suggested.
Positive control: a rule that peeks ahead with 55% accuracy must beat its
control by more than 3 standard errors.

The spread scaling, the B5 control and the positive control's wording were
fixed before the first run.

### Results

Every rule failed. R is profit per trade as a multiple of the amount risked,
after costs. t is the gap to random in standard errors (more than 3 needed).

| Test | Trades | Win | R | Random | t |
|---|---|---|---|---|---|
| A1 4-of-7 vote | 3,732 | 46.5% | -0.095 | -0.125 | +1.7 |
| A2 London card | 22 | 45.5% | +0.013 | -0.149 | +0.6 |
| A2b London entries, 1.2R | 1,918 | 40.4% | -0.164 | -0.161 | -0.1 |
| B1 Asian range breakout | 1,872 | 48.6% | -0.074 | -0.077 | +0.2 |
| B2 1-hour breakout | 2,424 | 36.3% | -0.016 | -0.028 | +0.4 |
| B3 Fade a stretch | 22,715 | 45.2% | -0.188 | -0.195 | +1.3 |
| B4 Follow a big candle | 3,629 | 43.7% | -0.277 | -0.233 | -2.9 |
| B5 Asian-hours drift | 2,354 | 47.6% | -0.012 | -0.003 | -0.9 |
| Positive control (peeks, 55%) | 17,184 | 44.8% | -0.286 | -0.324 | +5.4 |

No rule was above zero in both halves. The positive control shows the test can
see a small edge. London events were scanned with 1,200 bars of history, as the
live server holds. Fading big candles (B4 reversed) was not predeclared, and
would not cover costs.

### Costs decide short trades

At the owner's spread ($0.51) and December 2026 volatility (median M5 ATR
$3.73), a round trip costs $0.61: 16% of a one-ATR stop. Random entries on the
5-minute-sized rules lost 0.08 to 0.32 R a trade to costs; on the hourly-sized
ones, 0.00 to 0.03 R. A tight stop starts far behind, whatever picks the entry.

### Run it again

`python3 -m gold_bot.rule_eval --csv m5.csv` (add `--rules vote --from ...
--split ...` for the vote, which takes about 20 minutes). The nine-year file:

```python
import pandas as pd            # xauusd_m1_full.parquet from the repo above
m1 = pd.read_parquet("xauusd_m1_full.parquet")
m5 = m1.resample("5min").agg({"open": "first", "high": "max", "low": "min",
                              "close": "last", "tick_volume": "sum"}).dropna()
m5["spread"] = (51 * m5.close / 3675).round()      # points of $0.01
m5.index = m5.index.tz_localize(None).rename("time")
m5.to_csv("m5.csv", date_format="%Y-%m-%d %H:%M:%S")
```

## Zone BUY/SELL NOW calls on a year of broker bars (2026-12-22)

### Rule, written down before the result

Data: the Exness M5 bars of the nine-year test, spread and slippage as there.
Calls: the live code's own, replayed bar by bar with 1,200 bars of history
(`live_guide.compute`, then `_journal_zone_call` with signals on): the first NOW
of each candidate, as the server journals it. Entry at the next bar's open, its
own stop and TP1, 12 bars max, each call scored on its own as the journal does.
Period: 1 September 2025 to 18 August 2026, none of which the zone rules have
seen. Halves split at the median call.

Passes only if, after costs: mean R is above zero; it beats 200 random entries
per call (same month and hour, side, ATR-scaled stop and target) by more than 3
standard errors clustered by day; and both halves are above zero and above
random. A pass still needs bars recorded after 2026-12-22.

### Result

Not a pass. 474 calls over 251 trading days, about two a day (4 more were too
close to the weekend close to score).

| Calls | Count | Ended in profit | R per call | Random | t |
|---|---|---|---|---|---|
| All | 474 | 51.5% | -0.127 | -0.186 | +1.3 |
| First half | 237 | 52.3% | -0.119 | -0.196 | +1.2 |
| Second half | 237 | 50.6% | -0.135 | -0.177 | +0.7 |

Looked at afterwards, not part of the rule: before spread and slippage the calls
made +0.025 R and random entries -0.019 R (t +0.9), close to a coin flip. The
median stop was $3.81, TP1 was 1.12 stops away and the median spread $0.61.

Run it again: `python3 -m gold_bot.journal_check --csv m5.csv --replay --from
2025-09-01`, with the nine-year file above (about ten minutes).

## Pass bar for any new idea

1. Write the rule down before looking at results.
2. Compare with random: the same rule at shifted levels, and at random times
   with the same side, stop and target distance. For levels:
   `python3 -m gold_bot.level_eval` (add `--csv FILE` for other data). For
   entry rules: add it to `gold_bot/rule_eval.py`.
3. Check the test can see an edge: the positive control must score far above
   random.
4. No look-ahead: a level exists only after the bar that reveals it has closed.
5. Use bid prices properly (MT5 bars are bid). A buy enters at the ask and
   exits at the bid. A sell enters at the bid and exits at the ask, so its stop
   triggers when bid high + spread reaches it. If stop and target are both in
   one bar, count the stop.
6. It must beat both controls by more than the noise, in both halves, and then
   again on data recorded after the rule was written.
7. Only then suggest turning signals on. The owner decides.

With 30 trades, a win rate is only known to about +-18 points, so only a very
large edge shows.

## Mistakes made here

- Fixed the calls three times (#221, #222, #223) before testing whether the
  zones had any edge. **Test the idea first.**
- Scored MT5 bid bars as mid prices: the calls looked much better than they
  were (-0.6 R instead of -2.9 R in that replay).
- Compared zones with random levels that were not matched for distance and
  width: 38% vs 31% looked like an edge. Matched, it was 40% vs 38%: none.
- Tried filters on a few days of calls (an EMA filter made the kept calls
  worse). A handful of calls proves nothing.
- Asked for a data export before checking `data/`, which already had two years.
- Kept giving a manual update command without checking that autosync was
  already installed on the server (`install_autosync.sh --status` shows it).

## Data

- `data/GOLD_1H.csv`, `GOLD_1D.csv`, `GOLD_M5.csv`, `xauusd_annual.csv`: in the
  repo. No real spread. These are Yahoo futures, not the broker's prices,
  `GOLD_M5.csv` (2-16 December 2026) included.
- Server `data/research_capture/`: real M5 bid bars and sampled spread, growing
  with every MT5 snapshot. Not committed. Export with
  `python3 -m gold_bot.research_capture --output data/GOLD_M5_CAPTURED.csv`.
- Server `data/journal.jsonl` (needs `GOLD_JOURNAL=1`): the calls the engine
  would have made, with TP1/stop/timeout outcomes. A restart closes open ones
  as unknown. Report: `python3 -m gold_bot.journal_report`.

## Next time

1. Ask for a fresh capture export and the journal report.
2. Run `level_eval` and `rule_eval` on the export (bars after 2026-12-22 are
   new to every rule here).
3. To check the zone calls on the broker's own prices: on the server,
   `python3 -m gold_bot.journal_check` scores the journalled ones (about 225
   calls are needed, months of them). Sooner: export M5 history from MT5
   (Symbols > Bars > Export Bars), convert it with `mt5_research_import` and add
   `--csv FILE --replay`. Leave December 2026 out, the zone rules were set on
   it.
4. If the owner has notes of the other trader's zones, compare them (below). They
   put this off for later studies on 2026-12-23 and asked for the running chart on
   `/zones` instead. It shows the zones; it is not evidence that they work.

### The other trader's calls: compared by hand (2026-12-23)

The owner decided against forwarding or copying the messages to a bot. **Do not
build a reader or a log for them.** The owner notes the zones by hand and
compares them with ours on the **Compare zones** tab (`/compare`), which draws
both on a chart and keeps the list in the browser only, or for older times with:

```bash
python3 -m gold_bot.zone_compare "2026-12-23 14:30 buy 3598-3600.5"
```

It rebuilds the zones `/zones` had at that Malaysia time from the server's
recorded prices, and says how many matches luck alone would give. Agreement is
not evidence that either works. For that, the notes also need the time of his
NOW, the stop and the first target: with 30 or more, score them against the
recorded bid bars and random entries with the same distances. If they are not
clearly better, stop trading them. **Keep the notes out of this repository: it
is public.**

## London–NY sweep research evaluator (2026-12-23)

`rule_eval.sweep` is a research-only replay of the existing `/simple` closed-M5
sweep rule in the London–NY overlap. It reuses the completed-session levels,
ambiguity and middle-zone filters; requires the decision and entry bars to be
in the overlap; fills at the next bar's open with spread and slippage; uses
SL beyond the wick plus 0.15 ATR, TP1 at 2R, and a 12-bar maximum hold. It does
not change live signals or place orders.

Run it with the positive control on a canonical M5 file:

```bash
python3 -m gold_bot.rule_eval --csv m5.csv --rules sweep,peek
```

The bundled `data/GOLD_M5.csv` is short, unverified Yahoo-futures data with
zero spread, not broker evidence. Its screening result was 18 trades, 44.4%
wins, +0.178 R versus -0.044 R random, t +0.7: **fail**. The positive control
also did not pass on that short sample (76 trades, t +0.9), so the sample is
underpowered and cannot validate the test. A verified MT5 M5 export with
spread and enough history is still required before drawing any conclusion.

The later server replay on `data/GOLD_M5_TICKS.csv` (1,467 bars, 2026-12-06
to 2026-12-17, median spread $0.55) also failed: 15 sweep trades, +0.010 R,
t +0.6; the second half had only 4 trades and lost 1.017 R. The positive
control had 35 trades, t +0.1, and only 1 trade in its second half, so it was
`NOT SEEN`. This is an underpowered/inconclusive sample, not evidence of an
edge. Continue only with a larger verified MT5 M5 export with observed spread,
a holdout chosen before reviewing results, and both a valid positive control
and a passing sweep before any paper forward-test.

### On nine years of bars: rules, written down before the results (2026-12-23)

Written and committed before any result was seen. Data, costs, fills, random
control and halves (split 1 January 2022) as in the nine-year test above.

- **London-NY** is the test: `rule_eval.sweep` exactly as it stands, not changed.
- **Asia Morning** (08:00-11:00 MYT, the tab's other window) is run beside it:
  the same code with only the window swapped. It has never been tested.
- A pass needs the nine-year test's bar: mean R above zero after costs, more than
  3 standard errors above random, and both halves above zero and above random.
  It then still needs bars recorded after 2026-12-22.

Also checked on the year of zone calls (September 2025 to August 2026): how the
journal's own scoring, which fills at the zone's middle with no slippage, compares
with `journal_check`, which fills at the next bar's open. This is a check of the
scoreboard, not a new rule.

### Results

Both windows failed. 656,385 bars, April 2017 to August 2026.

| Window | Trades | Win | R | Random | t | Halves, R (random) |
|---|---|---|---|---|---|---|
| **London-NY** | 4,509 | 33.8% | **-0.211** | -0.222 | +0.6 | -0.224 (-0.268), -0.197 (-0.176) |
| Asia Morning | 1,828 | 31.6% | -0.341 | -0.371 | +1.2 | -0.402 (-0.459), -0.288 (-0.294) |

A target of twice the risk needs 33.3% wins to break even before costs. The M15,
H1 and H4 check beside the guide was not tested as a filter.

Run it again: `rule_eval --csv m5.csv --rules sweep --split 2022-01-01` (about an
hour on one core). Asia Morning needs the `lny_overlap` test in `rule_eval.sweep`
swapped for `asia_morning`.

## The journal's scoreboard was too kind (2026-12-23, fixed)

The journal booked a zone call at the **middle of the zone**
(`zone_calls` plan `entry`). NOW lights only after price has already turned, so by
then the price is worse: by $1.05 on average at the alert, in 88% of calls, and by
$1.40 after spread and slippage. The same 470 calls (September 2025 to August
2026, the year test above), scored four ways:

| Filled at | Ended in profit | R per call | $ per oz, total |
|---|---|---|---|
| Zone middle, **as the journal did** | 52.1% | **+0.152** | +549 |
| Mid price at the alert, no spread | 51.7% | -0.055 | +55 |
| Real ask or bid at the alert | 51.5% | -0.115 | -89 |
| Next bar's open, spread and slippage (`journal_check`) | 51.3% | **-0.13** | -133 |

- **The win rate barely moves, so it hides the problem.** Wins get smaller and
  losses bigger: the median TP1 is 1.12 stops away from the zone's middle, 0.68
  from a real fill.
- The journal showed a profit in 10 of 12 months. Real fills made one in 2.
- Its +0.152 R has a 95% range of +0.05 to +0.26, so more calls would only make
  the wrong answer look surer.
- **A limit order at the zone's middle does not rescue it.** Looked at afterwards:
  426 of 470 filled within the hour and lost 0.12 to 0.17 R each. The 44 that never
  came back are the winners the journal counts, at +1.27 R each.
- Checked with a second simulator that shares no scoring code: same figures.
- Prior-day zone alerts (`ZONE_TRIGGER`) were also booked at the zone's price, so
  the same fault is likely; not measured, but fixed the same way. The 4-of-7 vote is booked at the live ask
  or bid, so it only misses slippage. The paper bot uses live quotes and is not
  affected.

**Fixed the same day** (the owner left the decision to the assistant). Zone signals
are booked at the live ask or bid, with the zone's middle kept as `plan_entry`.
Run through the fixed journal, the same 470 calls make -0.115 R, the third row
above. Records without `plan_entry` were booked the old way: they stay in the file
but out of `journal_report` and Net R, and `journal_check` still scores them. The
signals, their messages and the paper bot did not change.

## Published results run again (2026-12-23)

From a fresh download of the nine-year file. Every verdict repeated: all rows of
the nine-year table, the 4-of-7 vote (3,728 trades, -0.095 R, t +1.7), the year of
zone calls (474, -0.13 R, t +1.3) and the range scalps. R was within 0.002 of the
published figure everywhere. `retest_eval` and `level_eval` were not run again.

## Longer bridge window for the H4 check (2026-12-23)

The owner asked for H4 to work on `/simple`. The bridge sent 1,200 M5 bars, and
the trend read needs 50 complete H4 buckets, so H4 could never show. The EA now
sends 4,000 by default and the server takes up to 5,000. The H4 definition (50
buckets, EMA20/50) did not change. This is display context, not a tested filter.

- **Live and confirmed by the owner on 2026-12-23.** PR #233 is merged and the
  EA in MT5 was updated with `InpBarsToSend` = 4000. Status showed 4,000 bars
  and `connected: true`, and `/simple` showed 72 H4 buckets, in line with the
  table below. No step is left over.
- **MT5 runs under Wine on the same server as the dashboard**, and the owner
  reaches it through VNC, so the size of each push does not matter. Before
  giving the owner an MT5 step, read "Changing EA inputs over VNC" in
  `docs/mt5-live-bridge.md`: the token row can open empty, and
  `explorer.exe /desktop` and `terminal64.exe` must never be killed.
- **Count complete buckets, not bars / 48.** The 20:00 UTC H4 bucket always
  spans the daily break, so a market day gives 5, not 6. Fewest complete buckets
  in any window over a simulated year of gold hours, holidays included:

  | M5 bars | None missing | 0.2% missing | 0.5% missing |
  |---|---|---|---|
  | 1,200 | 20 | 13 | 9 |
  | 2,400 | 42 | 33 | 26 |
  | 3,000 | 53 | 40 | 32 |
  | 4,000 | 71 | 57 | 46 |
  | 5,000 | 89 | 75 | 61 |

  The live server showed 21 from 1,200 bars, the "none missing" median.
- **H4 is still `unknown` from 00:00 to 04:00 UTC (08:00-12:00 MYT) every day**,
  and from the week's open to Monday 04:00 UTC, about 18% of bars: the read
  needs the latest bucket to be complete, and that is the one with the break.
  It covers the whole Asia Morning window. Fixing it means changing the shared
  definition, which was out of scope: ask the owner first.
- **Signals still read 1,200 bars** (`consensus.SIGNAL_BARS`), as before and as
  in the zone-call and 4-of-7 tests above. More history changes them: on
  `data/GOLD_M5.csv`, reading up to 2,925 bars instead of 1,200 changed a
  zone-call plan in 17 of 126 snapshots and the CHoCH zones in 92 of 126. On
  `data/GOLD_1H.csv`, 333 H1 buckets instead of 100 changed the H1 direction in
  1.6% of hours. Only the `/simple` H4 row reads the full window.
- Cost per call on a sandbox machine, 1,200 to 4,000 bars: ingest 9 to 40 ms,
  `/api/simple-guide` 11 to 31 ms, `/api/consensus` about the same (13 to
  17 ms; 28 ms had it read everything). The payload grows from about 180 to 550 KB.

## Break, retest and confirm, with higher timeframes (2026-12-23)

The owner shared another trader's chart and asked whether its method can run
live: mark the zone, wait for the retest, check several timeframes, then flash
BUY or SELL NOW. The chart shows the free TradingView script "ICT Killzones &
Pivots [TFO]" (New York session times), a fair value gap, a buy zone on the
last broken high, and the Asian high as a target. That is the ICT / "smart money"
method. What follows is our reading of it as rules; the trader's own were not
seen.

### Rules, written down before the results

Written and committed before any result was seen. Data, costs, fills and halves
as in the nine-year test above. Buys are described; sells mirror them.

- **Break:** a closed candle with a body of at least 0.25 ATR closes above the
  last confirmed swing high (3 candles each side), the first close to do so.
- **Zones from that break:** the broken high, from the swing candle's body top
  to its high (at least 0.5 ATR tall, widened downward); and the fair value gap
  the break leaves, completed on the break candle or the one after.
- **Charts:** zones on M5 (72 M5 bars to be reached, trades held 48 at most) and
  on M15 (216 and 144). Taps and confirmations are always M5 closes. A close
  through the far edge ends the zone.
- **Stop:** 0.15 ATR beyond the zone, or beyond the low since the tap if that is
  lower. The risk must be 0.5 to 3.5 ATR. ATR is that of the zone's chart.
  Target twice the risk.

Each step adds one condition to the one before:

| Step | Buys when |
|---|---|
| 1 touch | An M5 bar reaches the zone |
| 2 confirm | Within 12 bars after the tap, an M5 bar goes below the zone's middle and closes back above it, up, in the top 40% of its range (the app's confirmation) |
| 3 trend | and the last closed H1 and H4 candles both read bullish (close > EMA20 > EMA50) |
| 4 killzone | and it is 02:00-05:00 or 08:00-12:00 in New York |
| 5 liquidity | step 4, but the target is the nearest untraded Asian, London or previous-day high at least one risk away, as on the chart |

**Step 4 is the test**, on M5 and on M15. The others show what each condition
adds. H1 and H4 candles count even if a bar is missing, so that the H4 candle
with the daily break is usable; the app shows `unknown` there.

Two controls: random entries as in `rule_eval`, and **fake zones**, one at a
random time in the same month and hour for each real one, same side, distance
and height in ATR, put through the same steps (three draws). A pass needs all of
the nine-year test's bar, and more than 3 standard errors above the fake zones
too. A pass still needs bars recorded after 2026-12-22.

### Results

Every step failed, on both charts. 656,385 bars, April 2017 to August 2026.

| Chart, step | Trades | Win | R | Random | t | Fake zones, R | Real - fake, t |
|---|---|---|---|---|---|---|---|
| M5, 1 touch | 25,871 | 28.8% | -0.364 | -0.346 | -2.4 | -0.340 | -2.5 |
| M5, 2 confirm | 13,667 | 29.6% | -0.306 | -0.291 | -1.4 | -0.293 | -0.1 |
| M5, 3 trend | 3,889 | 31.1% | -0.272 | -0.249 | -1.2 | -0.266 | -0.5 |
| **M5, 4 killzone** | 1,373 | 32.5% | **-0.201** | -0.191 | -0.3 | -0.236 | +0.9 |
| M5, 5 liquidity | 668 | 24.9% | -0.263 | -0.158 | -1.7 | -0.232 | -0.7 |
| M15, 1 touch | 10,116 | 32.0% | -0.199 | -0.222 | +1.8 | -0.213 | +0.9 |
| M15, 2 confirm | 5,544 | 30.9% | -0.226 | -0.230 | +0.2 | -0.214 | -0.1 |
| M15, 3 trend | 1,795 | 33.5% | -0.161 | -0.181 | +0.7 | -0.210 | +1.2 |
| **M15, 4 killzone** | 735 | 32.8% | **-0.158** | -0.146 | -0.3 | -0.219 | +1.0 |
| M15, 5 liquidity | 377 | 25.5% | -0.199 | -0.168 | -0.3 | -0.217 | +0.6 |

- **Extra conditions lose less, but so do random entries at the same times.**
  They pick hours and stops where costs weigh less, not better entries.
- A target of twice the risk needs 33.3% wins to break even before costs. Step 4
  won 32.5% and 32.8%.
- The real zones did no better than the fake ones.
- Step 4 would show an edge of about 0.1 R (M5) or 0.12 R (M15), not a smaller
  one. The positive control scored t +5.5 on the same bars.

Looked at afterwards, not part of the rules:

- Without any costs, step 4 made +0.013 R (M5) and +0.024 R (M15); random
  entries made +0.047 and +0.058.
- **M15 step 3 was positive lately:** +0.148 R since July 2025 (212 trades,
  random -0.072, t +2.3), by year +0.05 in 2025 and +0.14 in 2026. It lost in
  every year from 2017 to 2024. With ten versions tried, one stretch like that is
  expected by luck, and it was picked after seeing it. It counts only if this
  exact rule repeats on bars after 18 August 2026. If the gap is real, showing it
  takes about 360 trades, at 16 a month: about two years.

Checked: the breaks match `structure._breaks` (2,768 of 2,768 on 40,000 bars);
the H1/H4 read matches the app's in 295 of 311 samples (it uses more history,
and counts candles with a missing bar).

This tests our reading of the method, not the trader's own judgement. Only
their calls, noted before the result is known, can test that (see "Next time").

Run it again: `python3 -m gold_bot.retest_eval --csv m5.csv --split 2022-01-01`.

## Signals and paper trading

`GOLD_SIGNALS=0`, `GOLD_PAPER=0` or `GOLD_NEW_HIGH=0` in the server's `.env`, then
restart, turns one off. The paper bot uses dummy money and places no orders; real
orders were not asked for and are not built. The new five-day-high signal
(`GOLD_NEW_HIGH=1`) is a frozen reference lead — see "The five-day-high lead,
implemented live" below.

Known issues, left as they are so that what is shown matches what was tested:

- A confirmation that closes more than 0.5 x ATR past the range is marked
  MISSED at once.
- NOW can light while the guide says pre-market, wait or blocked.
- The printed stop and risk do not allow for the worst fill in the range.
- A call can show NOW with less than 0.8 reward-to-risk to TP1.
- A restart forgets that a call's stop, TP1 or chase limit already traded.
- The "If you are already in..." text on a SELL card can mislead a BUY holder.
- Step "In the zone" can stay lit when price is in neither zone.
- The consensus tab was not checked for the two-zone display.
- The London card almost never produces a plan: its target is the nearest swing
  high, usually too close for its own 1.2R gate (22 plans in nine years).

## Short range scalps on M1 (2026-12-23)

The owner asked for a tab that picks a range for very short scalps, and whether
one can "just enter based on the price". Holds of 5-15 minutes, bottom and top of
the range only, no breakouts.

### Rules, written down before the results

Written and committed before any result was seen. Data: the nine-year test's
Exness file, as M1 bid bars. Costs, fills and halves as there. Code:
`gold_bot/range_eval.py`. Buys are described; sells mirror them.

- **Range:** high and low of the 60 closed M1 candles before the decision candle
  (at most 5 minutes missing). Price must have gone end to end at least twice
  (bottom-top-bottom or top-bottom-top; an end is the outer 20%).
- **Wide enough:** spread plus $0.10 slippage is at most 20% of the distance from
  the middle of the entry area to the target.
- **`price`:** the candle closes inside the bottom 20%. Nothing else is asked.
- **`confirm`:** the candle reached the bottom 20%, closed up, in the top 40% of
  its own height, and no higher than 35% of the range.
- Buy at the next open. Stop 20% of the range below it, target the middle, out
  after 15 minutes.

**The 60-minute range is the test**, once for `price` and once for `confirm`. The
30-minute range is run beside it to see if a shorter one differs.

Two controls: random entries as in `rule_eval`, and `flip`, the opposite trade at
the same moment with the same distances, so with the same costs. A pass needs the
nine-year test's bar and more than 3 standard errors above `flip` too, and then
bars recorded after 2026-12-22. A run without costs is for diagnosis only.

### Results

Every version failed. 3,276,127 M1 bars, April 2017 to August 2026.

| Range, entry | Trades | Win | R | Random | t | Flip | t |
|---|---|---|---|---|---|---|---|
| **60 min, price** | 16,876 | 41.7% | **-0.182** | -0.198 | +2.4 | -0.159 | -1.9 |
| **60 min, confirm** | 14,921 | 47.1% | **-0.148** | -0.162 | +2.3 | -0.121 | -2.5 |
| 30 min, price | 13,071 | 41.8% | -0.175 | -0.231 | +6.0 | -0.161 | -0.9 |
| 30 min, confirm | 10,402 | 51.3% | -0.138 | -0.181 | +5.5 | -0.133 | -0.4 |
| Positive control (peeks) | 74,332 | 34.3% | -0.659 | -0.689 | +8.6 | -0.721 | +13.0 |

- **Entering on price alone does not work, and waiting for a turning candle does
  not rescue it.** Doing the opposite trade lost no more.
- Without costs: -0.021, -0.019, +0.000 and +0.000 R, a coin flip.
- The +6.0 for the 30-minute range is a cost effect, not an edge: the rule asks
  for a wide range, random entries do not, so theirs pay more spread per R.
  Without costs that gap is zero (t +0.1), and `flip` shows none.
- Looked at afterwards, 2025-2026 only: 60 min price -0.212 R (random -0.169,
  t -4.0; flip -0.107). Fading did worse than usual while gold trended. The
  opposite trade lost too, so that is not a rule either.

### The tab (`/range`)

Built as agreed with the owner, as a filter: it finds the range, or takes theirs,
and says NO CLEAR RANGE, TOO NARROW, BROKEN, middle or edge. **It sends no signal,
alert, journal entry or paper trade, and says on the page that the edges were
tested and lost.** Do not turn it into BUY/SELL NOW. The range rules are shared
with the test (`scalp_range.py`), so changing them makes the result above stale.

Run it again: write the nine-year file as one CSV a year (M1, `spread` as in "Run
it again" above, no resampling), then `python3 -m gold_bot.range_eval --csv
m1_*.csv` (under a minute; `--no-costs` for the diagnosis).

## Do the calls work better with a rising market? (2026-12-23)

The first live `journal_check` had buys losing 6 of 6 and sells reaching TP1 in 9
of 14, and the owner saw gold as very bullish that evening. The question: once gold
has turned up, trust the BUY calls and skip the SELLs?

### Rules, written down before the results

Written and committed before any result was seen. Data, costs, fills and random
control as in the nine-year test. Read at the close of the decision bar, with no
later bar; a "day" is 276 M5 bars.

- **New high:** the highest high of the last day is above that of the five days
  before it.
- **Strong bounce:** the close is at least 1% above the last day's low, and in the
  top 20% of the last day's range.
- Calls: the 4-of-7 vote (September 2024 to August 2026) and the zone calls
  (September 2025 to August 2026), BUY and SELL apart, inside each state and
  outside both. Trades are the ones already scored above, only sorted.
- Also, on nine years: simply **buy** the first M5 close in each state after a day
  without it. Stop 1.5 x H1 ATR, target 3 x, 48 hours at most, as B2.

Ten cells, so one that looks good is expected by luck. A pass needs the nine-year
test's bar: above zero after costs, more than 3 standard errors above random, both
halves above zero and above random.

### Results

**No: the calls lost either way.** R per trade after costs (trades):

| Calls | All | New high | Strong bounce | Neither |
|---|---|---|---|---|
| Vote BUY | -0.090 (1,890) | -0.074 (852) | -0.034 (673) | -0.111 (720) |
| Vote SELL | -0.100 (1,838) | -0.110 (272) | +0.017 (52) | -0.101 (1,516) |
| Zone BUY | -0.126 (206) | -0.120 (60) | -0.147 (58) | -0.172 (113) |
| Zone SELL | -0.128 (268) | -0.050 (104) | -0.204 (51) | -0.193 (142) |

None passed; the largest t was +1.9. Buys and sells do equally badly over time, so
the live split (buys 0 of 6, sells 9 of 14) reflects a market that fell for those
days, not a better side.

| Plain buy, nine years | Trades | Win | R | Random | t | Halves, R |
|---|---|---|---|---|---|---|
| Strong bounce | 588 | 39.8% | +0.083 | -0.015 | +1.7 | +0.122, +0.050 |
| **New high** | 248 | 47.2% | **+0.258** | -0.028 | **+3.3** | +0.173, +0.349 |

### "Buy a new five-day high" passed the bar. Treat it as a lead, not an edge

The first rule here to pass. Attacked afterwards, so none of this is predeclared:

- **It depends on acting at once.** The same trigger acted on later: 5 minutes
  +0.197, 10 minutes +0.107, 30 minutes +0.033, 60 minutes +0.101, at the hour's
  close +0.117 R (each +-0.17). Holding for up to two days should not hang on ten
  minutes, so a good part of the +0.258 is probably luck.
- For it: every look-back from 2 to 20 days was positive (+0.06 to +0.36), as was
  every stop and target tried, and a second simulator gave +0.255.
- Against it: gold more than tripled in this file. The mirror (sell a new five-day
  low) made +0.144 +-0.190, no pass. 2026 lost 0.33 R (19 trades). About 30 other
  rules have been tried here.
- Unseen data, `data/GOLD_1H.csv` from 18 August to 8 December 2026, acted on at the
  hour's close: 6 trades, -0.03 R. Far too few to say anything.
- It fires about 27 times a year. If the true figure is near +0.1 R, no realistic
  wait would prove it.

**Do not turn this into a signal.** The rule is frozen as written above; count only
bars after 2026-12-22. Do not tune it: the look-backs above are already spent.

2026-12-24 — the owner asked, in person, for the five-day-high rule to be implemented
live, for reference. It is now `gold_bot/new_high.py` (source `NEW_HIGH`), off by
default (`GOLD_NEW_HIGH`, enabled in scripts/restart_engine.sh), journaled and
paper-eligible like the other reference signals. It is **not** presented as working
and it is never a proven edge: this is a reference implementation of a frozen rule,
not a claim that it works. Do not tune it: the look-backs above are already spent;
count only bars after 2026-12-22; the 5-day-high implementation must keep the exact
state, guard, entry and stop/target geometry frozen above.

### First live check (2026-12-23)

`journal_check` on the server: 22 calls over 3 days, -0.08 R against -0.14 R for
random, t +0.6. Vote +0.11 R (17), zone NOW -0.62 R (4), prior-day zone -1.02 R (1).
Too early to judge; about 225 are needed. The journal's own scoring gave +0.01 R
(20 calls) and -0.52 R for the zone calls, kinder in both cases, as expected. That
was before the fix, so later reports will not match these totals.

## The five-day-high lead, implemented live (2026-12-24)

The owner asked for the new five-day-high rule (above) to be implemented live, for
reference. What was built, and exactly what it does not claim:

- `gold_bot/new_high.py`: the frozen rule, pure and fail-closed. State = highest
  high of the last day (276 M5 bars) above the highest high of the five days
  before it. Trigger = the first M5 close in the state, after a full day (276
  bars) with no state. H1 ATR = the 14-period hourly ATR of the latest closed hour
  (rule_eval's exact convention). Guards: gap, weekend-flat, warmup (a full day
  of history before the trigger bar), and no second trigger in the same state.
- Entry at the next bar's open — booked in the journal at the live ask, the same
  way every other reference signal is. Stop = entry - 1.5 x H1 ATR; target =
  entry + 3 x H1 ATR; max hold 48 hours (576 M5 bars), a per-signal override of
  the journal's default 12-bar cap (2026-12-24, journal.py).
- The journal records source `NEW_HIGH` once per state trigger (one-shot per
  process, like the zone-call branch) and the paper bot opens one dummy-money
  position on it, first-eligible like the other reference calls.
- Dashboard: a `new_high` block on `/api/consensus` (state / ready / trigger /
  reasons), fail-closed with no live feed; no tab, no order path. Unlike the
  other blocks it evaluates over the full bridge history (it needs ~1,900 bars
  — last day + five prior days + the no-state gap), passed separately from the
  1,200-bar slice every other path reads. The journal worker sees the same
  full window.
- Env: `GOLD_NEW_HIGH=1` enables it (scripts/restart_engine.sh enables it at the
  owner's request, 2026-12-24). `GOLD_NEW_HIGH=0` turns it off.
- Tests: `tests/test_new_high.py` (22 tests: state, guards, geometry, live
  plumbing through the real LiveAlerts, journal hold override, paper acceptance).
  Full suite: 779 passed.

2026-12-24 — the dashboard frontend now renders that block: a read-only
"New five-day high" card (`RESEARCH ONLY · FROZEN LEAD`) next to the London-zone
card, driven by the same `/api/consensus` poll (`newHighModel` in
`zone_visuals.js`, `renderNewHigh` in `consensus.js`). Display only and
fail-closed — missing/disabled/stale renders UNAVAILABLE with the server's
reason and no invented levels; entry/stop/target/H1 ATR/trigger time appear
only when the block itself says `ready`. No backend, journal, paper or
Telegram change, and the card stays out of the majority, timing gate,
zone-call lifecycle and every order path. Covered by
`tests/js/new_high.test.js`.

Its standing is unchanged: a lead, not an edge. It is journaled and papered for
review only — never presented as working, never a trade approval. Count only
bars after 2026-12-22; 2026 records so far are not evidence. Do not tune it.

### Re-score on post-2026-12-22 bars (2026-12-24)

The owner asked for this re-score to be run. **It cannot run from this
workspace**: there are no bars recorded after 2026-12-22 anywhere here —
`data/GOLD_1H.csv` ends 2026-12-08, `data/GOLD_M5.csv` ends 2026-12-16, there
is no `data/research_capture/` directory and no `data/journal.jsonl`. Those
bars live only on the owner's server.

So nothing is re-scored today, and nothing here may be presented as a result:
a re-score from the spent historical window would be exactly the look-back
the rule says not to spend. Verified today, cleanly:

- `python3 -m gold_bot.journal_report` — 0 opened / 0 closed / 0 open; empty,
  by design (the journal starts recording from now on).
- `python3 -m gold_bot.journal_check` — "No captured prices yet (0 recorded
  calls)."
- `gold_bot/journal_check.py` now names `NEW_HIGH` in its report ("new
  five-day high"), so the frozen rule's records (whenever the server records
  them) print like any other — no other change to scoring.

What will count (as the notes above demand): journal records with bars
after 2026-12-22, e.g. once `data/journal.jsonl` on the server holds NEW_HIGH
records, `journal_report` / `journal_check` on those records; nothing else.
Expected one trigger per five-day-high state region (~27/year); the 0-record
state today is the expected state, not a failure.

## Fast reactive on M1: react to the change, no forecast (2026-12-24)

The owner asked to drop the predictive part (the 1H alignment veto) and act only on
an event that has just printed, on 1-minute bars. This is a test of two reactive
events, written before any result was seen. Code: `gold_bot/fast_m1.py`. No
higher-timeframe bias is read; the event alone gives the direction.

### Rules, written down before the results

Data: the same Exness M1 file as the M1 range test above (`xauusd_m1_full.parquet`,
April 2017 to August 2026), used as bid bars, not resampled. Costs as in that test:
spread $0.51 at $3,675, scaled with the close; market slippage $0.05; stop slippage
$0.10. Same fills, one position at a time, weekend flat, cooldown and gap rules as
`rule_eval.Market`. Buys are described; sells mirror them. Decision on the close of
bar i, fill at the open of bar i+1.

Levels: the high and low of the 30 closed M1 bars before bar i (`hi30`, `lo30`).
ATR is the 14-bar M1 ATR.

- **E1, sweep and reclaim (fade):** bar i's low is below `lo30`, and it closes above
  `lo30`. Confirmation: the bar is bullish and closes in the top 40% of its own
  height. Stop `low_i - $0.10`. Target at 1.5 times the risk, from the close.
- **E2, structure break (continuation):** bar i closes more than 0.25 ATR above
  `hi30`, and its body is at least half its range, bullish. Stop `hi30 - 0.25 ATR`.
  Target at 1.5 times the risk, from the close.
- **Cost guard:** skip any signal whose risk (close minus stop) is below 4 times the
  round-trip spread plus slippage at that bar, or outside 0.3 to 2.0 ATR.
- **Hold:** 15 M1 bars, then out at the market.

Two controls, as in the range test: random entries with the same side, stop and
target distance and hold, in the same month and hour; and `flip`, the opposite trade
at the same moment with the same distances and costs. `peek` must pass.

**Pass bar:** the same as the M1 range test. Mean R above zero after costs, more
than 3 standard errors above random, and more than 3 standard errors above `flip`,
with a split at 1 January 2022 where both halves have mean R above zero after
costs. A run without costs is for diagnosis only.

**Not tested here:** CHoCH retest, VWAP/POC reclaim, and any forward live result.
These need their own rules before any run. The 2022 split is in-sample history, not
a holdout; a forward result on live bars is still required before use.

### Results (2026-12-24, rules unchanged)

Run: `python3 -m gold_bot.fast_m1 --csv m1_2017.csv ... m1_2026.csv` (yearly CSVs
from the same Exness file, not committed). Split 1 January 2022.

| Event | n | Mean R after costs | Random | Win | t vs random | Flip R | 2017-21 / 2022-26 | Pass |
|---|---|---|---|---|---|---|---|---|
| E1 sweep and reclaim | 9,721 | -0.205 | -0.287 | 37.5% | 7.6 | -0.184 (t -1.1) | -0.191 / -0.210 | no |
| E2 structure break | 9,931 | -0.231 | -0.286 | 35.5% | 4.8 | -0.154 (t -4.0) | -0.261 / -0.217 | no |

Without costs (diagnosis only): E1 -0.013R against random +0.000R (t -1.3); E2
-0.057R against random +0.015R (t -6.9). Neither event has an edge before costs.

Positive control `peek` failed under costs (n 74,364, -0.659R), so this run does
not meet the rule that `peek` must pass. Without costs `peek` is +0.036R (52% win,
2019 only), so the fill logic is not what fails. The cost drag is what makes the
control fail: median round-trip cost was about 1.1 ATR in 2019 (ATR $0.22) and
about 0.3 ATR in 2026 (ATR $2.29).

**Verdict: no pass.** Both reactive events lose money after costs and have no edge
before costs. E1 beats random by about 0.08R, and that gap is not enough to be
profitable. The fast M1 mode is not adopted: it is not wired into the live server,
the alerts, or the journal. Any new variant (different stop or target, a CHoCH or
VWAP trigger, a session filter) needs its own rules written here before it is run.

## A cost-aware positive control on M1 (2026-12-24, rules written before the run)

The fast reactive verdict above rested on "`peek` must pass", and `peek` did not.
This section settles *why* before any new M1 event is written, because until the
control can pass, a "no pass" on a new event cannot be told apart from a harness
that cannot see an edge at all.

**Diagnosis, made before these rules were written.** `peek` on M1 beat random by
t +9.02 and its flip by t +12.83, with both halves significant (t +5.4 and
+7.4). On the nine-year M5 test the same control scored -0.286R at t +5.4 and
was recorded as "the positive control shows the test can see a small edge": the
M5 control bar was **t > 3 against random**, not a positive R. Judged that way
the M1 control passes, more decisively than the M5 one did. It fails only on
absolute R, and the reason is arithmetic. `peek` is right 55% of the time, so
its gross edge is about 0.1 times the absolute move; the round trip costs
1.34 ATR in 2019 and 0.32 ATR in 2026, while the median 15-bar move is only
1.6 to 2.0 ATR. The edge is smaller than the cost in every year. The barrier
asymmetry makes 2019 worse: 2,692 of 9,520 signals (28%) are dropped outright
because the target sits inside the spread, and the survivors win 26.4% at
-0.996R. The cost model itself was checked and is fair: the parquet's prices
are exact multiples of 0.001, so one point is $0.001 and the recorded Exness
XAUUSDm spread has a median of $0.20 to $0.26, in line with the harness's
$0.51-at-$3,675 scaling and tighter than it in 2024 to 2026.

So the question is not whether the fill mechanics work. It is **at what
horizon, if any, a known 10% edge can pay for these costs on M1 bars.**

### Rules, written down before the run

`peekH(h, b)` is `rule_eval.peek` with three changes and nothing else:

1. the 55% accuracy is measured over `h` bars, not 12:
   `long = (close[i+h] > close[i]) == (rng.random() < 0.55)`;
2. the stop and target are `b` times the 14-bar ATR from the close, not 1 ATR;
3. the hold is `h` bars, not 12.

Same seed (2), same stride (37 bars), same guard that `i + h` exists. Data,
spread scaling, slippage, fills, one position at a time, weekend flat, the gap
and cooldown rules, the decision on the close of bar `i` and the fill at the
open of bar `i+1` are all exactly as in the fast reactive section.

**Grid, fixed now:** `h` in {12, 60, 240, 960} and `b` in {1, 4}. Eight cells.
All eight are reported and none is dropped; no cell is chosen after the fact.

**Controls:** random entries with the same side, stop and target distance
scaled by ATR, the same hold, in the same month and hour; and `flip`, the
opposite trade at the same moment with the same distances and costs. Both as
`fast_m1` already computes them.

**Split:** 1 January 2022, unchanged. Per-year mean R is printed as a
diagnostic only and is not a pass criterion. A no-cost run of the same grid is
diagnosis only.

**Pass criterion for a cell ("seen"):** mean R above zero after costs, more
than 3 standard errors above random, more than 3 standard errors above `flip`,
and both halves with mean R above zero. That is the event bar from the fast
reactive section applied unchanged to the control, and it is deliberately
strict: the question is whether the harness can see an edge that *pays*, not
merely an edge. The looser M5-style reading (t > 3 against random alone) is
reported beside it, labelled, so the gap between the two standards is visible
rather than argued about later.

**What each outcome means, written before the run:**

- If no cell is "seen", then under these costs the harness cannot see a
  payable edge on M1 at any tested horizon, and no new M1 event (CHoCH retest,
  VWAP/POC reclaim, any E1 or E2 variant) is worth pre-registering against the
  existing bar. The M1 programme closes on cost grounds and this is where the
  reason is recorded.
- If a cell is "seen", that horizon is the only one at which an M1 event could
  pay, and any future M1 event must be written at that horizon or longer.

Either way nothing here is adopted: no live wiring, no alerts, no journal.

**Not tested here:** any new entry event; any change to E1, E2 or the original
`peek`; any change to the cost model; any forward live result. The event pass
bar is unchanged by this section.

### Results (2026-12-24, rules unchanged)

Run: `python3 -m gold_bot.fast_m1 --csv m1_2017.csv ... m1_2026.csv
--control-grid` (and the same with `--no-costs`, diagnosis only). Split
1 January 2022. Eight cells, all reported, none dropped. The `h=12, b=1` cell
reproduces the published `peek` exactly (n 74,364, R -0.659, t +9.0, flip
t +12.8), which is the check that the grid shares the original control's
arithmetic.

With costs:

| cell | n | Win | R | Random | t | Flip | t vs flip | Halves | Strict | M5 reading |
|---|---|---|---|---|---|---|---|---|---|---|
| 12/1 | 74,364 | 34.3% | -0.659 | -0.690 | +9.0 | -0.720 | +12.8 | -0.816 / -0.523 | no | seen |
| 12/4 | 87,104 | 39.3% | -0.171 | -0.219 | +23.4 | -0.266 | +26.1 | -0.217 / -0.125 | no | seen |
| 60/1 | 74,218 | 33.4% | -0.680 | -0.689 | +2.5 | -0.697 | +3.5 | -0.833 / -0.548 | no | no |
| 60/4 | 64,060 | 47.4% | -0.161 | -0.222 | +17.7 | -0.275 | +17.9 | -0.210 / -0.109 | no | seen |
| 240/1 | 74,126 | 33.1% | -0.689 | -0.689 | -0.1 | -0.698 | +1.8 | -0.835 / -0.563 | no | no |
| 240/4 | 50,985 | 47.4% | -0.181 | -0.220 | +9.3 | -0.242 | +7.8 | -0.233 / -0.124 | no | seen |
| 960/1 | 74,077 | 33.1% | -0.691 | -0.689 | -0.3 | -0.699 | +1.7 | -0.844 / -0.558 | no | no |
| 960/4 | 47,567 | 46.8% | -0.191 | -0.218 | +6.0 | -0.223 | +3.9 | -0.244 / -0.133 | no | seen |

Without costs (diagnosis only):

| cell | n | Win | R | Random | t | Flip | t vs flip | Halves | Strict |
|---|---|---|---|---|---|---|---|---|---|
| 12/1 | 87,305 | 52.0% | +0.037 | -0.008 | +13.3 | -0.054 | +14.0 | +0.035 / +0.039 | SEEN |
| 12/4 | 87,313 | 55.2% | +0.051 | -0.000 | +25.0 | -0.054 | +25.9 | +0.054 / +0.049 | SEEN |
| 60/1 | 87,265 | 50.4% | +0.006 | -0.008 | +4.1 | -0.024 | +4.5 | +0.004 / +0.008 | SEEN |
| 60/4 | 63,976 | 53.6% | +0.060 | +0.001 | +15.8 | -0.063 | +16.9 | +0.057 / +0.063 | SEEN |
| 240/1 | 87,213 | 50.1% | +0.000 | -0.009 | +2.7 | -0.018 | +2.7 | -0.004 / +0.005 | no |
| 240/4 | 50,849 | 51.7% | +0.031 | -0.002 | +7.4 | -0.035 | +7.5 | +0.021 / +0.041 | SEEN |
| 960/1 | 87,018 | 50.0% | -0.001 | -0.009 | +2.1 | -0.016 | +2.2 | -0.009 / +0.006 | no |
| 960/4 | 47,400 | 50.9% | +0.018 | -0.003 | +4.5 | -0.021 | +4.2 | +0.010 / +0.027 | SEEN |

Counts differ slightly between the two runs because with zero costs fewer
trades are dropped for a target that sits inside the spread.

**No cell is "seen" with costs, in either half, at any horizon or stake
tested.** Without costs six of the eight are seen, and the control's edge is
stable across the whole sample: at `60/4` it is between +0.049R and +0.078R in
every one of the ten years, and at `12/4` between +0.045R and +0.058R. The
harness sees a known 10% edge cleanly, in every year, with t up to +26.

**The gap is the cost, and it is not close.** Comparing the two runs cell by
cell, the round trip costs about 0.21R at a 4-ATR stake and about 0.69R at a
1-ATR stake. The control's gross edge is at most +0.06R. So the cost is between
3.5 and 12 times the entire edge, and raising the stake from 1 to 4 ATR buys
about 0.48R of drag while lengthening the hold from 12 to 960 bars buys nothing
at all (the best cell is `60/4`; `960/4` is worse). Linear in accuracy, a
control would need to be right about 68% of the time rather than 55% before an
M1 rule at this stake could break even. That extrapolation is an estimate, not
a result.

**Verdict, as written before the run: the M1 programme closes on cost
grounds.** No new M1 event (CHoCH retest, VWAP/POC reclaim, any E1 or E2
variant) is worth pre-registering against the existing nine-year bar, because
a control with a real, stable, statistically overwhelming edge cannot pay for
the round trip at any horizon or stake tested. Nothing is adopted: no live
wiring, no alerts, no journal.

Two things this does *not* say, recorded so they are not read into it later.
First, the harness is not broken: the fills are sound and the control is seen
without costs in every year. Second, the closure is a property of the
**nine-year bar**, not of M1 bars as such. The per-year diagnostic (not a pass
criterion) shows the drag falling with volatility: at `12/4` the control is
-0.036R in 2026 against +0.045R without costs, so in the recent regime the
drag is about 0.08R and the control is within 0.04R of break-even, while in
2017 to 2019 the drag is 0.34R and the control is 0.3R short. Re-scoping the
bar to the regime where the costs are payable is the owner's decision, not
this one, and it has not been done here.

## The cost drag by calendar month (2026-12-24, context only)

The owner noticed that the market looks quiet nearing Christmas and that there is
"not much info other than a graph showing the price". This section measures both
halves of that. It is market description and a diagnosis of the cost finding
above. **No rule is tested here and no seasonal filter is proposed** - a session
or season filter is exactly the kind of variant the fast reactive section says
needs its own rules written before it is run.

Data: the same ten yearly CSVs. Round trip is the harness's price-scaled spread
plus 2 x $0.05 slippage. The file ends 2026-08-18, so this covers Decembers 2017
to 2025, not the one now in progress.

### Volatility and the cost ratio by month

| month | ATR p50 | vs annual | round trip | cost/ATR |
|---|---|---|---|---|
| Jan | 0.420 | -3.8% | 0.357 | 0.86 |
| Feb | 0.427 | -2.3% | 0.355 | 0.83 |
| Mar | 0.577 | +32.0% | 0.365 | 0.66 |
| Apr | 0.604 | +38.2% | 0.368 | 0.63 |
| May | 0.457 | +4.7% | 0.357 | 0.78 |
| Jun | 0.436 | -0.2% | 0.355 | 0.81 |
| Jul | 0.419 | -4.0% | 0.351 | 0.86 |
| Aug | 0.420 | -3.7% | 0.350 | 0.85 |
| Sep | 0.389 | -11.0% | 0.348 | 0.89 |
| Oct | 0.403 | -7.8% | 0.347 | 0.86 |
| Nov | 0.397 | -9.1% | 0.349 | 0.87 |
| Dec | 0.383 | -12.4% | 0.351 | 0.93 |

December is the quietest month of the year and carries the worst cost-to-move
ratio of any month. The spread in dollars barely moves across the year, about
$0.35 throughout; what changes is how far price has to move to pay for it. That
is the same quantity that closed the M1 programme, and it is at its worst in the
month the owner was looking at.

The pre-Christmas week itself is a weaker and less reliable effect than the
month. The five trading days up to Christmas Eve were quieter than their own
December median in six of nine years, but more volatile in 2018 (+11.1%) and
2020 (+11.7%):

| year | 2017 | 2018 | 2019 | 2020 | 2021 | 2022 | 2023 | 2024 | 2025 |
|---|---|---|---|---|---|---|---|---|---|
| pre-Christmas ATR vs December | -12.0% | +11.1% | -18.3% | +11.7% | -9.9% | -3.4% | -11.1% | -0.3% | -5.5% |
| pre-Christmas cost/ATR | 2.04 | 1.37 | 2.06 | 0.68 | 1.27 | 0.92 | 0.91 | 0.66 | 0.48 |

### The calendar is a 10% effect; the volatility level is a 10x one

At the same point in the calendar, the pre-Christmas cost ratio was 2.04 in 2017
and 2.06 in 2019 against 0.66 in 2024 and 0.48 in 2025. December 2025's ATR
($1.584) is ten times December 2017's ($0.154). The seasonal swing moves the cost
ratio by roughly a tenth; the multi-year regime moves it by a factor of four or
more. So the Christmas lull nudges the cost problem slightly harder and is not
the explanation for it, and the break-even estimate in the section above gets
marginally worse in December rather than dramatically so.

### Why a quiet market shows less on the dashboard

The E1 and E2 candle patterns fire at almost exactly the same rate in every
month. E1 runs between 362 and 379 matches per 10,000 eligible bars and E2
between 573 and 613, with December at 370 and 588 against annual averages of 369
and 588. The market structure does not thin out in a quiet month.

What thins out is the share that survives the cost guard, which requires risk of
at least 4 round trips of spread and slippage and at least 0.3 ATR:

| month | E1 per 10k | E1 kept | E2 per 10k | E2 kept |
|---|---|---|---|---|
| Jan | 366.0 | 7.6% | 593.8 | 5.8% |
| Feb | 362.5 | 10.0% | 593.8 | 8.1% |
| Mar | 362.0 | **16.7%** | 581.5 | **13.7%** |
| Apr | 364.9 | 15.0% | 572.6 | 11.2% |
| May | 367.9 | 8.7% | 580.4 | 6.6% |
| Jun | 372.3 | 8.8% | 578.1 | 6.0% |
| Jul | 379.2 | 6.5% | 577.6 | 4.8% |
| Aug | 367.4 | 7.3% | 584.2 | 5.9% |
| Sep | 373.4 | 5.7% | 608.7 | 4.2% |
| Oct | 371.2 | 7.7% | 612.6 | 5.9% |
| Nov | 370.7 | 6.6% | 588.3 | 5.0% |
| Dec | 369.8 | **5.3%** | 587.5 | **3.6%** |
| all | 369.1 | 8.8% | 588.0 | 6.7% |

In December about one E1 pattern in nineteen and one E2 pattern in twenty-eight
survive the guard, against one in six and one in seven in March. That is a
three-fold difference in how much there is to look at, produced entirely by the
cost guard rejecting small-risk setups in a quiet month rather than by the
market offering fewer setups. It is the mechanical reason a quiet chart looks
empty: the events are being printed at the normal rate and then filtered out
because their risk is too small to pay for the round trip.

**What this does not say.** Nothing here measures whether the kept trades do
better or worse in any month, and no claim is made about one. A seasonal or
session filter is a new variant and would need its own rules written here before
it is run; none is proposed, and none of the numbers above should be read as
support for one.
