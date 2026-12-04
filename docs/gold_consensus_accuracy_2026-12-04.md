# Gold Consensus — accuracy measured, not assumed (2026-12-04)

## The question and the answer

Asked: *can `/gold/consensus` accuracy be improved — or is it working as planned?*

Both are true, and the distinction matters:

* **It is working exactly as designed.** Every contract in
  `docs/dashboard_gold_consensus_2026-12-01.md` holds in a replay of the repo's
  own 19,640 5m bars: closed candles only, equal-weight families, two families
  to call a direction, timeframes compared not counted, cautions never voting.
  No bug was found in the read itself.
* **It has no measured directional edge**, and the A+ card's gate stack does not
  create one. On the shipped rules, the read is ~48–49 % accurate at the next
  bar and the A+ walk-forward expectancy is **−0.05 R to 0.0 R** before costs.
* The highest-leverage "improvement" is not a parameter tweak. It is that a
  consensus with a **~2×ATR stretch from the 5m EMA(20)** gets rendered with a
  stop distance the card itself calls unusable, and that its fixed 2.5R/3.5R
  targets are the least likely part of the card to be reached.

**No rule, threshold, template or Telegram card was changed.** This is a
measurement, and per `AGENTS.md` a measurement is not a licence to re-tune.

## What was built

| File | What it is |
|---|---|
| `research/gold_consensus_accuracy.py` | Read-only replay. Imports `gold_consensus` and calls its **unmodified** `evaluate_families`, `combine_votes`, `cross_timeframe` and `_build_side_plan`. Stdlib only, no network, no MT5, no writes. |
| `tests/test_gold_consensus_accuracy.py` | 14 checks pinning the replay's arithmetic and its look-ahead safety. Registered in `tools/smoke_test.py` as `gold consensus accuracy`. |

Reproduce:

```
python3 research/gold_consensus_accuracy.py          # full report (~40 s)
python3 research/gold_consensus_accuracy.py --json   # machine-readable
python3 tests/test_gold_consensus_accuracy.py
```

## Method, and its limits

`data/GOLD_M5.csv`, 2026-07-15 → 2026-10-23. 15m and 1h are resampled from the
same 5m series and **cut on their close**, so a still-forming higher-timeframe
bucket is never visible. Indicators are causal recursions indexed per bar.
Horizons are 1/3/6/12 closed 5m bars. Trades are walked bar by bar with the
stop winning ties, and entries the tape never revisits are `unfilled`, not wins.

Limits, stated plainly:

* **This is spent history.** Inspected data scores a baseline; it cannot prove
  edge. Per `AGENTS.md`, a fresh pull of already-looked-at history is not cold
  OOS either.
* **The 1m fast-timing gate (gate 6) is not replayed.** The CSV holds 5m bars
  only. Everything below is `A+ SETUP READY` *minus* gate 6, and is labelled
  that way.
* **Overlapping horizons.** `h=12` shares 11 bars with its neighbour, and ~14
  buckets × 4 horizons are scored. Read a lone `|z| > 2` row as description, not
  as a finding; the tool prints that caveat itself.
* **No spread, no slippage, no swap.** Spot XAUUSD round-trip cost is roughly
  0.05–0.10 R at these stop distances, which is enough to erase the entire
  measured expectancy.

## Result 1 — the read is a coin flip; the ALIGNED gate does not rescue it

Hit rate on the next closed candles, 19,640 bars (`h` = closed 5m bars):

| bucket | n | h1 | h3 | h6 | h12 |
|---|---|---|---|---|---|
| 5m read (BULLISH/BEARISH) | 10,439 | 48.6 % | 48.5 % | 48.9 % | 49.4 % |
| …2 of 3 families agree | 5,539 | 49.4 % | 49.4 % | 49.9 % | 50.4 % |
| …all 3 families agree | 4,900 | 47.6 % | 47.4 % | 47.8 % | 48.3 % |
| 5m read + ALIGNED (gates 1+2) | 6,455 | 48.4 % | 48.3 % | 48.3 % | 48.5 % |
| …and prime session (1+2+3) | 3,774 | 48.5 % | 48.4 % | 48.0 % | 48.3 % |
| ALIGNED, both 15m **and** 1h agree | 3,057 | 47.9 % | 48.2 % | 49.4 % | 50.1 % |
| baseline: always long, same bars | 19,640 | 49.6 % | 49.4 % | 48.9 % | 49.0 % |

Monthly stability at `h=6`: ALIGNED reads 48.4 % / 47.0 % / 50.7 % / 46.9 % for
Jul/Aug/Sep/Oct — no month clears 51 %.

### The finding worth acting on

**Two-out-of-three agreement beats three-out-of-three.** Exactly 2/3 is ≈49–50 %
while a unanimous 3/3 is ≈47.5–48.3 %, and the `z` on the unanimous bucket is
negative at every horizon. A stricter "both 15m and 1h must agree" variant — the
obvious first idea for "improve accuracy" — **also fails** (47.9–50.1 %).

The mechanism is not subtle. `history_vote.py`'s siblings all measure the same
thing: at the moment the consensus turns directional, price is already extended.
Measured signed distance from the 5m EMA(20) at the signal bar:

| read | n | mean distance |
|---|---|---|
| 2 of 3 families | 5,539 | **+1.28 ATR** |
| 3 of 3 families | 4,900 | **+1.92 ATR** |

So the read is a *lagging description of a move that already happened*. Requiring
more agreement selects bars further into the extension, which is why unanimity
scores worse. Mean reversion explains the negative `z`: being 2×ATR from the
mean is a poor place to buy for a 5–60 minute horizon. The same table shows why
"wait for full agreement" is precisely backwards.

## Result 2 — the A+ card's own levels

`_build_side_plan` replayed with its real Entry/SL/TP1–TP3, TP1 banking half at
+1.5R and moving the stop to breakeven, TP2 runner, 5-hour cap, worst case
inside each bar:

| bucket | signals | filled | TP1+ | TP2 | SL | expectancy |
|---|---|---|---|---|---|---|
| A+ card, entry zone reached (1+2, in zone, stop inside cap) | 312 | 311 | 38.3 % | 20.3 % | 57.6 % | **−0.011 R** |
| …plus prime session (1+2+3) | 187 | 186 | 36.0 % | 19.9 % | 57.0 % | **−0.035 R** |
| …plus healthy ATR (1+2+3+4) ≈ READY minus the 1m gate | 154 | 153 | 34.6 % | 20.3 % | 56.9 % | **−0.046 R** |
| ALIGNED but entry zone never reached (limit working) | 4,926 | 3,725 | 35.4 % | 19.7 % | 56.7 % | −0.039 R |

Adding the session gate does not help. Subtracting an idealised 1m gate (the CSV
cannot supply it) would not close a 0.05 R gap either. **The full stack is not
selective — it is rare.** On 19,640 bars the card reaches `A+ SETUP READY`-minus-
1m only 154 times (0.8 %), and the reads it does pass are no more accurate than
the ones it filters out.

### The gate stack is internally inconsistent

Of 6,455 ALIGNED bars:

* **312 (4.8 %)** had price inside the ±0.65×ATR entry zone with an unstretched
  EMA read — gate 5's first condition;
* **1,217 (18.9 %)** were rejected because the 10-candle structural stop was
  wider than the `2.20×ATR` cap.

That is the design tension, visible as numbers: gate 1 requires two higher
timeframes to agree, which happens when trend and momentum have already extended
price; gate 5 then refuses to buy until price returns to the EMA. The card
therefore mostly sits in `WAIT FOR ENTRY / PULLBACK` (4,926 signals awaiting an
entry the tape rarely delivers), and when the pullback does arrive the swing is
usually wide enough to breach the 2.2×ATR stop cap. The 2026-12-03 refinement
(honest structural stop, `stop_warning`, stand aside) is the correct handling of
that geometry — but it does not resolve the tension, it reports it.

### The target ladder is the weakest part

First-touch, same signals, exited in full at a fixed R against the card's own
stop (A+ core, n=312; the READY-minus-1m row is n=154):

| target | hit | stop | expectancy (A+ core) | expectancy (READY−1m) |
|---|---|---|---|---|
| 0.5R | 62.8 % | 36.2 % | −0.048 | −0.065 |
| **1.0R** | 50.3 % | 47.8 % | **+0.026** | −0.052 |
| **1.25R** | 44.6 % | 52.2 % | **+0.034** | −0.058 |
| 1.5R (TP1) | 38.1 % | 57.4 % | −0.002 | −0.049 |
| 2.5R (TP2) | 23.1 % | 67.3 % | −0.096 | −0.123 |
| 3.5R (TP3) | — | — | not reached often enough to report | |
| max excursion, 5 h, all bars | median 6.5 ATR, p95 18.1 ATR | | | |

**TP2 is reached on ~23 % of A+ signals and TP3 on ~0 %.** The 20–26 % of
`_walk_trade` results labelled TP2 come from the *runner half* touching TP2
after TP1 banked — the full 2.5R single exit is not the common path. A fixed
`+2.5R` / `+3.5R` ladder is described on the page as a "primary target" and a
"trend runner" while the tape reaches 1R half the time.

Note the two right-hand columns disagree: 1.0–1.25R is positive for A+ core and
negative once the ATR gate is added. With n=154 that is noise, not a discovery —
and it is exactly why any ladder change needs a pre-registration and a cold
window rather than an edit made because this table looks encouraging.

## What is *not* broken (verified, no change made)

Checked against the documented contract; all held in the replay and in
`tests/test_gold_consensus.py` (80/80):

* closed candles only, forming candle excluded, FUTURE/stale/non-monotonic fail
  closed;
* third indicators cannot manufacture a vote — the family casts at most one;
* cautions (ATR regime, gaps, abstentions) never enter `combine_votes`;
* 1m cannot override 5m/15m/1h; cross-timeframe is a comparison;
* `build()` rejects a non-MT5 view and never substitutes a public feed;
* the A+ card's structural stop is never pulled inside the swing.

One caveat found and left alone deliberately: `gold_consensus` labels a 1m bar
opening at 04:05 as `04:05 UTC`, while the Gold Price tab labels the same bar
`04:06` (close time). A 1–2 minute skew on a descriptive card is harmless and
changing it would touch the shared `_fmt_utc`; it is recorded here rather than
"fixed" as a drive-by.

## Recommendations (in order, none applied)

1. **Do not re-tune thresholds.** `RSI 55/45`, `±0.5 ATR` ROC, `0.67/0.33` range
   and `2 of 3` families were all measured here and none of them carries the
   signal. The 2-of-3 structure is *already* the better half; loosening or
   tightening it moves hit rate inside noise.
2. **Pre-register one falsifiable hypothesis** if the card is to be touched —
   the honest candidate is the one this measurement points at: *"the consensus
   read has no forward edge on 5–60 min horizons on this feed; any future
   version must beat 50 % out of sample on a fresh pull before it is described
   as an A+ setup."* Score it on a cold window, not this one.
3. **Separate "is the read right" from "are the levels usable."** The page is
   honest that it is not a signal; the top card's A+/Entry/SL/TP framing reads
   like one. The cheapest, lowest-risk change is presentational: show the
   measured hit rate and expectancy next to the card, so a reader cannot mistake
   a 0.8 %-of-bars state for an edge.
4. **The target ladder is the only lever with a visible shape** (1.0–1.25R beats
   1.5/2.5R on this sample). That is a hypothesis, not a change: it needs the
   pre-registration in (2) and a cold window before `SETUP_TP2_R` moves.
5. **Gate-5 tension is a design question for the owner**, not a bug: either the
   card accepts entries ~1.3–2.0 ATR from the EMA (giving up the pullback rule
   and its stop cushion), or it keeps waiting and stays rare. Both are defensible;
   silently "fixing" it would be a strategy change.

## State

Read-only throughout. No change to `gold_consensus.py`, `gold_view.py`,
`telegram_notify.py`, templates, `config.py`, `TRADING_MODE`, service units,
`MAX_SPREAD_POINTS`, `.env.example`, `tests/test_gold_consensus.py` or
`btc/golden.py`. Both books remain `FORWARD_TEST`; LIVE remains **NO-GO**.

Checks: `tests/test_gold_consensus_accuracy.py` 14/14 (new),
`tests/test_gold_consensus.py` 80/80, `tools/smoke_test.py` green for every suite
runnable in this sandbox (the `pandas`/`numpy`/`fastapi` suites SKIP here and
must be run on the box), `tools/execution_plan.py --validate` OK.

Research tooling only: `research/` and `tests/` are inert paths in `deploy.sh`
and `tools/autosync.sh`, so merging this restarts nothing. No live feed was read,
no Telegram card was sent, and no box was contacted.
