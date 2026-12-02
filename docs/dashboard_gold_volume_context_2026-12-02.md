# `/gold/consensus` volume & stop-run context (2026-12-02)

## Decision and scope

The Gold Consensus page now describes **where abnormal volume printed** on the
last definitely closed candle of each timeframe (1m, 5m, 15m, 1h), including an
M5 → M1 drill-down when the 5m candle is a volume spike. It is a **read-only
context label**. It adds no vote, changes no A+ quality gate, no setup state, no
entry/SL/TP level, no order and no engine input. `combine_votes()`,
`build_cautions()` and the 6-gate checklist are untouched.

This came from a review of volume-spike / algo stop-run notes (drill from a
higher timeframe to M5/M1, spikes clustering at prior swing highs/lows, channel
penetration triggering execution algos). The idea is useful for **timing and
location context**; it is not directional evidence. A separate exploratory
event study on the existing spent `data/GOLD_M5.csv` is in
`research/volume_spike_study.py` (stdlib, no look-ahead, writes nothing). Its
findings are descriptive and in-sample only — not a research protocol and not
evidence of edge.

## Rules (fixed in source, closed candles only)

`gold_consensus.volume_context_for(tf, closed)`:

| Item | Rule |
|---|---|
| Baseline | prior 50 closed candles; spike when volume > mean + 2 population stdev |
| Baseline caveat | rolling, **not time-of-day adjusted**; session opens can read abnormal |
| Channel | prior 20 closed candles (current excluded), 0.25 × ATR(14) tolerance |
| Upthrust | high above prior channel high, close back below it |
| Spring | low below prior channel low, close back above it |
| Breakout / breakdown | close above prior channel high / below prior channel low |
| Minimum | 51 closed candles; zero/absent volume or undefined ATR fails closed |
| Forming candle | never used; only the last definitely closed candle is described |

Per timeframe the payload (`volume_context.timeframes[tf]`) carries `available`,
`status` (`normal` / `elevated` / `spike` / `insufficient` / `unavailable`),
`last_volume`, `baseline_mean`, `baseline_stdev`, `z`, `rvol`, `atr14`,
`channel_high` / `channel_low`, `distance_to_*_atr`, `at_swing_high` /
`at_swing_low`, `location`, `patterns`, `pattern`, `spike`, `headline`,
`detail`, `localization` and `source_note`. `volume_context.labels` is a
separate list from `cautions`, so the existing volatility/data caution
semantics are unchanged.

### M5 → M1 localization

When the 5m candle is a spike, `build_volume_context()` finds the closed 1m bars
inside that 5m window and reports the one carrying the most volume
(`bar_time`, `volume`, `share_pct`, `bars`, `total_volume`, `detail`). If the 1m
feed is unavailable, stale or has no volume, `localization` is `None`; nothing
is inferred. This is the mechanical version of "step down to the exact bar
where the volume surged".

### A+ card timing text (not a gate)

`trade_setup.volume_timing` translates the 5m label into timing language:

* BUY + upthrust → **caution**: possible buy-stop run; avoid chasing, wait for a
  closed reclaim.
* SELL + spring → **caution**: possible sell-stop run; avoid chasing, wait for a
  closed rejection.
* BUY + spring / SELL + upthrust → **watch**: the sweep can support the timing
  but never confirms it.
* Other spikes → neutral wording; a breakout/breakdown is not treated as a
  continuation signal.

The field is rendered under the A+ card's condition check and is present in
`/api/gold/consensus`. It does not enter `checklist`, `gates_passed`,
`missing_conditions`, `status`, `primary` or `validity`, and it does not change
the Telegram card's state machine.

## Data caveat

Broker spot/CFD `tick_volume` is a quote/activity proxy, not centralized
futures contract volume, and it is specific to the configured feed. The note is
carried in `volume_context.source_note` and on the page. The rolling baseline is
also not adjusted for time of day. Any future rule that *acts* on this context
needs a pre-registered protocol, prospective out-of-sample data on the exact
MT5 feed, spread/execution modelling and the repo's adoption gates — the same
discipline as BREAKOUT-B. The event study's "80% of spikes at a level" check
showed the figure is tolerance-dependent (58% at 0.1 ATR, 65% at 0.25, 74% at
0.50, 88% at 1.00) and must be compared with the unconditional base rate
(30% / 37% / 49% / 71%), not with zero.

## Safety / deploy

No new import, I/O, MT5 call, account/position read, order path,
`TRADING_MODE` reference or engine input. `gold_consensus.py` remains
stdlib-only and the route tests still assert the adapter call allow-list and
that nothing is written under `LOG_DIR`. `gold_consensus.py` and
`templates/gold_consensus.html` are already viewer inputs in
`deploy.sh` / `tools/autosync.sh`, so this change restarts the dashboards only;
neither book is touched. `research/volume_spike_study.py`, `docs/` and
`tests/` are inert.

## Verification

* `python3 tests/test_gold_consensus.py` — 75/75, including: flat baseline is
  not a spike; short/zero-volume series fail closed; upthrust / spring /
  breakout classification; M5→M1 localization; volume labels kept separate
  from cautions; identical OHLC with normal vs spike volume produces identical
  votes, outcomes, gates and entry/SL; A+ `volume_timing` exists without a
  seventh gate; unavailable payload fails closed.
* `python3 tests/test_gold_consensus_route.py` — 9/9 (mocked RPyC), including
  the new page section and `volume_context` / `volume_timing` API fields; no
  public-feed token appears in the payload.
* `python3 tests/test_telegram_notify.py` — 183/183 (unchanged card state
  machine).
* `python3 tools/smoke_test.py` — 30/30 (0 skipped), including deploy/autosync
  classifiers.
* `python3 tools/execution_plan.py --validate` and `git diff --check`.

No live MT5 request was made from this checkout; verify on the MT5 box via
`RUNBOOK.md` → `/gold/consensus`.