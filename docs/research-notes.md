# Research notes

Read this before changing a signal or answering "does it work?".
Add to it when something is learned, with the date. Nothing here tunes itself:
this file, the test below and the data the server records are what carries
over to the next session.

## Where things stand (2026-12-22)

- **Nothing in this repository has shown an edge.**
- **Buy/sell signals are off** (`GOLD_SIGNALS` unset). The zones tab shows
  zones for reference, and no Telegram message tells you to buy or sell.
- The server keeps recording prices, and the journal silently records what the
  engine would have called.
- The owner wants to revisit this another day.

## What was tested

| Tested | Data | Result |
|---|---|---|
| 1-hour zones: order blocks, FVGs, previous day high/low, swings | `data/GOLD_1H.csv`, 10,882 bars, Dec 2024 to Dec 2026 (futures, Yahoo) | Held 37% of 4,388 visits. Shifted random levels 35%, random times 37%. At 2 x ATR: 23 / 23 / 23%. **No edge.** |
| 1-hour rejection candle, stop beyond the zone | same, 1,190 trades | -0.08 R (1R target), -0.02 R (2R). Random: -0.05 to -0.10 R. **No edge.** |
| 5-minute zones | 2-16 Dec (`data/GOLD_M5.csv`) plus a 17-22 Dec capture | Held 36% of 925 visits. Shifted 33% (noise +-3), random times 36%. **No edge.** |
| 5-minute zone + rejection trades | same, small samples | Worse than shifted levels (-0.30 vs -0.16 R waiting for the range, 38 trades; -0.22 vs -0.11 R at market). |
| 5-minute real turns that had a zone at them | same | Turns of $10+: 49% (43% had any candle's high or low). Turns of $20+: 28% vs 43%. |
| BUY NOW / SELL NOW calls, final rules | 2-22 Dec, bid prices, spread counted | 23 calls: 12 reached TP1, 11 stopped, **-1.6 R**. Of 337 bounces off zones, NOW lit on 11. |
| Earlier H1 strategy (`CHANGELOG.md`, 2026-12-08) | 120 trades | -0.079 R, 95% CI -0.29 to +0.13. Parked. |
| BOS / CHoCH structure read (`README.md`) | 66 trades | +0.06 R, 95% CI -0.24 to +0.37. Fail. |

Not validated here at all: the 4-of-7 consensus vote and the London zone.

One cell looked positive: previous-day high/low at a 2R target, +0.16 R over
133 trades. With ten such cells, one like that is expected by luck. It counts
only if it repeats on data recorded after 2026-12-22.

## Predeclared 2026-12-22: nine years of broker M5 bars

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

## Pass bar for any new idea

1. Write the rule down before looking at results.
2. Compare with random: the same rule at shifted levels, and at random times
   with the same side, stop and target distance. For levels:
   `python3 -m gold_bot.level_eval` (add `--csv FILE` for other data).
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
  repo. No real spread.
- Server `data/research_capture/`: real M5 bid bars and sampled spread, growing
  with every MT5 snapshot. Not committed. Export with
  `python3 -m gold_bot.research_capture --output data/GOLD_M5_CAPTURED.csv`.
- Server `data/journal.jsonl` (needs `GOLD_JOURNAL=1`): the calls the engine
  would have made, with TP1/stop/timeout outcomes. A restart closes open ones
  as unknown. Report: `python3 -m gold_bot.journal_report`.

## Next time

1. Ask for a fresh capture export and the journal report.
2. Run `level_eval` on the export.
3. Compare the journalled calls with random entries (pass bar, step 2).
4. If the other trader's messages were saved, score them.

### Proposed, not yet agreed: score the other trader's calls

Save each message when it arrives, so a deleted one cannot disappear: time and
timezone, side, entry, stop, TP1/2/3. After 30 or more, score them against the
recorded bid bars and against random entry times with the same stop and target
distances. If they are not clearly better, stop trading them. **Keep the
messages out of this repository: it is public.**

## Turning signals back on

`GOLD_SIGNALS=1` in the server's `.env`, then restart. That restores BUY/SELL
NOW on the zones tab and every buy/sell Telegram message.

Known issues to fix first if that day comes:

- A confirmation that closes more than 0.5 x ATR past the range is marked
  MISSED at once.
- NOW can light while the guide says pre-market, wait or blocked.
- The printed stop and risk do not allow for the worst fill in the range.
- A call can show NOW with less than 0.8 reward-to-risk to TP1.
- A restart forgets that a call's stop, TP1 or chase limit already traded.
- The "If you are already in..." text on a SELL card can mislead a BUY holder.
- Step "In the zone" can stay lit when price is in neither zone.
- The consensus tab was not checked for the two-zone display.
