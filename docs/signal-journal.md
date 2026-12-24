# Hypothetical Telegram signal journal

The journal evaluates **the engine's signals, not your real MT5 trades**. The dashboard is read-only and does not place orders or verify fills. Do not treat any journal statistic as a promise of profit, a trading edge, or an approval to trade.

## Enable it

Set `GOLD_JOURNAL=1` in the service environment (or its private `.env`) and restart the service. Journal storage is append-only at `data/journal.jsonl`, which is gitignored and remains local to the service host. Telegram entry/outcome messages use the existing `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`; no live-alert opt-in is needed just for journaling. To send messages, Telegram credentials must be configured. If `GOLD_JOURNAL` is off, neither file records nor journal messages are created.

## What gets recorded

Only BUY/SELL `CONSENSUS_READY`, prior-value zone `TRIGGER` and `/zones` BUY/SELL NOW (`ZONE_CALL`, see [zone-calls.md](zone-calls.md)) events create entries. WAIT, STALK, INVALID and CANCEL do not create new entries. Each signal records signal time, source, side, entry, stop, TP1–3 where available, risk per ounce and available consensus strength. A **market context snapshot** is also captured at the moment the signal fires — guide price, ATR, spread, stretch, value-area regime, session kind, and the liquidity-proxy level — so a later review can correlate conditions (e.g. did BUY NOW signals under HIGH liquidity stop out more often?) with each outcome. Context fields are facts already computed for the guide/alert path; nothing is guessed or fetched separately, and records without a value simply omit the field. A single open message is sent at entry and a single close message at outcome. These are hypothetical reference levels — not fills or position-sizing instructions.

The entry is the live ask for a buy and the live bid for a sell when the signal fires, and R is measured from it. For zone signals the plan's own reference (the middle of the zone) is kept as `plan_entry`. A zone signal whose stop or TP1 is already behind the live price is not recorded. Slippage is not included: `journal_check` adds it and comes out about 0.02 R lower.

Outcome tracking processes subsequent closed M5 bars: the first target (TP1), stop, or timeout after 12 bars. If a bar touches both stop and TP1, stop is counted first (conservative ordering). Timeout exits at that bar's close. MFE/MAE and R-multiple are tracked from the reference entry and risk. MT5 bars are bid prices and a SELL closes at the ask, so for a SELL the stop, TP1, timeout exit and MFE/MAE use the bar price plus that bar's recorded spread (an approximation of the spread when the price traded). A feed gap, stale feed, queue overflow, or process restart marks any still-open signal `unknown_gap`, not as a win/loss; on restart, stale open records are closed unknown before any new signal can be evaluated. Signals missing entry/stop/TP1 or valid risk are skipped rather than guessed.

SELL records closed before the 2026-12-22 spread fix ignore the spread, so some that show TP1 or timeout may really have stopped, and their MFE/MAE are wrong (each was measured from the opposite end of the candle). They are not corrected.

A timestamp comparison bug before the 2026-12-21 fix could leave signals open or record incorrect later outcomes. Historical journal results affected by it are unreliable and are **not** automatically corrected by the fix. Back up the journal before deploying. Deployment requires restarting the service; existing open records are then marked `unknown_gap`, not retrospectively reconstructed or converted into wins/losses. This does not affect actual MT5 positions.

## Review results

**Zone signals recorded before the PR #237 update are left out.** The journal booked them
at the middle of the zone, a price usually gone by the time NOW lights, which made
them look about 0.28 R better than they were (`docs/research-notes.md`). They stay
in the file, the report says how many there are, and the Today page marks them
"not counted". `journal_check` (below) still scores them, at real prices.

`python -m gold_bot.journal_check`, on the server, compares the recorded calls
with random entries on the captured MT5 prices and spread, and says whether
there are enough calls to judge.

Run `python -m gold_bot.journal_report` to see totals, TP1 rate, expectancy and total R overall and by side, source, consensus strength, **liquidity level, regime and guide mode**. Use `--json` for machine-readable output, or `--path FILE` for an alternate JSONL file. These are descriptive observations, not causal evidence. A small or selected sample is especially unreliable: require enough fresh, unseen signals across different market conditions and report uncertainty before considering any changes. Compare against a holdout/backtest and paper forward-test proposed changes; do not change production rules or trade live based only on this report.

## Trust and limitations

The journal uses the same alert levels and closed M5 data as the dashboard, but cannot model slippage, spread at actual execution, broker rules, partial fills, commissions, missed alerts, or real account exposure. A stop and target can both be crossed inside one candle; the conservative stop-first convention avoids overstating results but does not reconstruct tick order. `unknown_gap` closes are excluded from TP1 rate and R expectancy. Storage failures are intentionally non-fatal to the live alert worker. Back up or export the local JSONL file before replacing the service host.
