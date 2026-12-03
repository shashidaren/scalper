# Bitcoin Consensus tab — `/btc/consensus` + `/api/btc/consensus` (2026-12-03)

Companion to `docs/dashboard_gold_consensus_2026-12-01.md`. The Gold Consensus
tab (`/gold/consensus`) was adapted to Bitcoin as a new read-only tab behind the
same shared dashboard: **Bitcoin Consensus** (`/btc/consensus`, JSON at
`/api/btc/consensus`), evaluated from **BTC-USD candles on the `btc_view` path
only**. Everything on the page is a descriptive read of definitely closed
candles — not a trade signal, not a probability, not evidence of edge, and not
an instruction to buy or sell.

The consensus core lives in `btc_consensus.py` (stdlib-only, no I/O, pinned
clock in tests). The evidence machinery — family votes, closed-candle rules,
cross-timeframe comparison, volume/stop-run context and the setup-card
geometry — is **shared** with `gold_consensus.py` (imported as `_core`;
`gold_consensus.split_candles` gained keyword parameters for the new bar sizes
and stale windows, with gold's own call sites unchanged). Bitcoin-specific
behaviour is confined to `btc_consensus.py`: timeframe layout, feed guard,
market gate, setup parameters and labels.

## Bitcoin-specific decisions (recommended and implemented)

| Area | Gold (`/gold/consensus`) | Bitcoin (`/btc/consensus`) | Why |
|---|---|---|---|
| Data source | MT5 broker OHLC (`config.SYMBOL`, `GOLD`) via the read-only `_ReadOnlyMT5GoldFeed` | BTC-USD candles on the `btc_view` path (local `data/btc_view/` fixtures or the public Yahoo Finance / Coinbase / Kraken / Binance feeds), `btc_view.SYMBOL` | The BTC instance has no MT5 symbol; `btc_view` is the repo's existing, tested BTC-USD candle path (`btc_view.build(include_bars=True)`, default off, `/api/btc` unchanged) |
| Timeframes | 1m fast / 5m primary / 15m + 1h context | **5m fast / 15m primary / 1h + 4h context** | BTC's 24/7 tape and wider noise make 1m timing brittle; 5m is the fast tape, 15m the main context, 1h/4h the trend frame (matches `/btc`'s own frame set) |
| Fast-feed guard | 1m verification + M1 stale flag | **`check_fast_feed`**: ≥ 60 closed 5m bars, ≥ 120 min span, ≥ 97% of stamps exactly 5 min apart, ≥ 99% unique stamps, no bars > 2 min ahead, and the 5m tape must aggregate to the native 15m closes within **0.35%** on their shared buckets | Multi-source public feeds can re-bucket or disagree; the vote is withheld (5m only) with the reason, never silently trusted |
| Staleness | 1m keeps the 10-min M1 flag; 5m+ six candles | Six own-size bars for every timeframe (5m→30 min, 15m→90 min, 1h→6 h, 4h→24 h) | The M1 flag is a Gold-page concept; BTC uses one uniform, own-size rule |
| Market gate | `07:00–20:00 UTC` London/NY + Friday `20:00 UTC` weekend-gap cutoff | **Always open — 24/7.** No session gate, no Friday cutoff, no weekend close. Weekend thin-book is a caution label (`market.weekend_thin`) only | Bitcoin trades around the clock; a session block would be fiction. The label still lets a trader size around thinner weekend books |
| Setup validity | 6 closed 5m candles = 30 min | **6 closed 15m candles = 90 min** from the anchor 15m close (live countdown, `next_close_reeval_at` per 15m close) | The setup is 15m-anchored |
| Stop Loss | 1.50–2.20×ATR(14) + 0.25×ATR buffer | **1.75–2.75×ATR(14) + 0.30×ATR buffer** | BTC's 15m ATR is wider; the band is proportionally looser |
| Take-profit ladder | TP1 +1.5R→BE / TP2 +2.5R / TP3 +3.5R | Same R-multiples | R-relative geometry transfers unchanged |
| Stretch limit | `0.65×ATR` + RSI 72/28 → limit order | **`0.75×ATR` + RSI 75/25** | BTC stretches further before a pullback is statistically meaningful |
| Volatility floor | 5m ATR ≥ `0.10×` reference spread (`gold_consensus.SETUP_MIN_ATR_MULT`) | 15m ATR ≥ **`$120` = `3×` `btc_view.REF_CFD_SPREAD_USD` ($40)** (`SETUP_MIN_ATR_USD`) | Same "SL must cover the spread several times" rule, in absolute BTC-USD dollars; derived from the documented reference spread, not fitted to any inspected tape |
| Fast vote role | 1m shows a row + never overrides | 5m shows a `fast_check` row + never overrides 15m/1h/4h; a failed check withholds **only** the 5m vote | Same one-way relationship |

## What the tab renders

* **Top-of-page A+ Bitcoin Consensus Trade Setup** — Entry + 15m EMA(20) value
  zone (Buy/Sell Limit when stretched or RSI-extended), Stop Loss (1R) with the
  1.75–2.75×ATR band, TP1 (+1.5R, breakeven lock) / TP2 (+2.5R) / TP3 (+3.5R),
  a 6-gate readiness checklist (15m + 1h/4h consensus aligned, ≥ 2/3 15m
  families, 24/7 market gate (always passes — reported, never a block),
  non-compressed 15m ATR ≥ $120, unstretched value zone / limit instruction,
  and non-conflicting 5m fast timing), and a **validity window** (6 closed 15m
  candles = 90 min, live remaining countdown, anchor 15m close, expiry time,
  next 15m re-evaluation, invalidation rules incl. "No weekend cutoff").
  States: `A+ SETUP READY` / `WAIT FOR ENTRY / PULLBACK` (stalking, with
  conditional BUY/SELL watch zones) / `WAIT FOR GOOD CONDITIONS` /
  `UNAVAILABLE` (fail-closed).
* **Volume & stop-run context** (descriptive only — never a vote or a gate):
  last closed candle's tick volume vs its prior 50 closed candles (spike = mean
  + 2 population stdev), location vs the prior 20-bar channel (0.25×ATR
  tolerance), upthrust / spring / breakout / breakdown signatures, and a
  15m→5m localization of a 15m spike to the exact closed 5m bar. Broker tick
  volume is labelled as an activity proxy. `trade_setup.volume_timing` turns
  the label into timing text without changing any gate or level.
* Per-timeframe votes (5m/15m/1h/4h) with family-level detail and reasons,
  the cross-timeframe picture (15m vs 1h/4h, 5m informational), caution labels
  (volatility + data quality + weekend thin book), the rules panel and the
  data-state table.
* **Fail-closed everywhere**: no candles → no vote, nothing invented; a
  non-`BTC-USD` view or a view without candle series is rejected without a
  vote; no Yahoo/spot/other-symbol/Gold/MT5 substitution is ever consulted
  (`source_mode` stays `btc_view`).

## 3-beep away-from-desk alerts

`templates/_btc_consensus_alerts.js.html` mirrors the Gold alerts block with
Bitcoin's own `localStorage` key (`scalper_btc_consensus_alerts_v1`) and poll
target (`/api/btc/consensus`, 30 s): opt-in `Alerts: ON (3 Beeps)`, mute,
volume, **Test 3 Beeps** (unlocks Web Audio), optional desktop notifications,
`Check Now`, triggers for `A+ SETUP READY` (default ON), `STALKING` and repeat
per 15m close; dedup keys `READY|STALK|REPEAT` × anchor 15m close. Alerts ON
pauses full-page reload (`__btcConsensusRefreshCtrl.pause()`) so speaker audio
stays unlocked; every poll updates the setup card in place. Ascending beeps for
BUY, descending for SELL; fail-closed offline. Hermetic checks:
`node tools/check_btc_consensus_alerts.js` (mirrors
`tools/check_gold_consensus_alerts.js`, incl. "no Telegram transport" pins).

## Verification (mocked, hermetic; no live feed or box access)

* `tests/test_btc_consensus.py` — 75/75 (pinned clock, stdlib-only): timeframe
  layout and stale windows, split-candle states, per-timeframe outcomes and
  family independence, combine-votes thresholds, closed-candle discipline
  (forming/stale/invalid/future/duplicate), `check_fast_feed` (count, spacing,
  duplicates, clock, 5m→15m cross-check withholds only the 5m vote),
  cross-timeframe pictures, caution labels never voting, BTC-USD-only labels
  and fail-closed views, an integration build through `btc_view.build`
  (mocked fetcher), the A+ setup card (BUY/SELL geometry, 1.75–2.75×ATR band,
  90-min validity pins, stretched STALKING + Buy Limit zone, opposing 5m
  holds, 15m vs 1h/4h conflict, 24/7 gate, Saturday still actionable, Friday
  cutoff absent, invalidation rules), volume context (baseline, upthrust,
  15m→5m localization, spike-vs-normal vote equality, 6 gates), and the
  read-only/stdlib-only AST boundary (`FORWARD_TEST` pinned).
* `tests/test_btc_consensus_route.py` — 6/6 (TestClient, mocked fetcher):
  page + JSON render pins, fast-check surface + 5m-only withhold, offline
  fail-closed with nothing written under `LOG_DIR`, vote-only JSON (no candle
  series), nav on both instances, no trading state change.
* `node tools/check_btc_consensus_alerts.js` and
  `node tools/check_gold_consensus_alerts.js` — pass.
* `tests/test_deploy_services.sh` — 64/64 (new cases:
  `btc_consensus_restarts_both_dashboards`,
  `btc_consensus_template_restarts_both_dashboards`).
* `tools/smoke_test.py` (with `tests/test_btc_consensus.py`,
  `tests/test_btc_consensus_route.py` and `btc_consensus` in `ENGINE_MODULES`)
  and `tools/execution_plan.py --validate`.

Two flaky pins in `tests/test_gold_consensus_route.py` were de-flaked (STATUS.md
2026-12-03): the 10-min stale wording accepts either honest phrase (the fixture
sits exactly on the 600 s boundary), and the `_server_rates` live-edge guard
threshold was corrected from `< 10` to `< 5` seconds so the shifted newest bar
is always still forming under the 5 s grace (the old `< 10` left a 5-second
hole per bar where `forming == 1` failed on a clock boundary). 20/20 repeat
runs green.

## Deploy policy (split merge — classifier first)

`btc_consensus.py` is imported by `dashboard.py` → viewer input in `deploy.sh`
and `tools/autosync.sh` (both dashboards restart, neither book). Following the
2026-12-01 lesson ("an inert-list entry can never protect the merge that
introduces it — split such merges: classifier first, new paths second"), the
land is two merges from `arena/ea14ab1e-scalper`:

1. **Classifier first** — `deploy.sh`, `tools/autosync.sh`,
   `tests/test_deploy_services.sh` learn `btc_consensus.py` while the path does
   not exist yet (harmless; the new `run_case` entries pass standalone).
2. **New paths second** — `btc_consensus.py` and everything else, now already
   recognised by the box's classifier.

## Follow-up (out of scope here)

* ~~A Bitcoin analogue of `tools/gold_consensus_telegram.py` +
  `services/scalper-gold-telegram.{service,timer}` (server-side Telegram card
  sender polling `dashboard.btc_consensus_context()`)~~ — **done 2026-12-03**:
  `tools/btc_consensus_telegram.py` + `services/scalper-btc-telegram.{service,timer}`
  with their own 15m/90-minute rules and state file. Details:
  `docs/dashboard_btc_consensus_telegram_2026-12-03.md`.
* `AGENTS.md` still says "21 suites" (stale; suite-count edits belong in a
  separate maintenance change per that file's own rule).
