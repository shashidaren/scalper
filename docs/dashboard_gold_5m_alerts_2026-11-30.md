# Gold 5m manual guide and browser alerts — 2026-11-30

> **Current source note (2026-12-01):** the display-only guide/alerts remain, but
> the active dashboard now supplies configured-symbol MT5 candles, not `GC=F`.
> The Yahoo/futures wording and copy-label behavior below describe the original
> implementation only. Current route, price basis, and read-only limits are in
> [`dashboard_gold_mt5_readonly_2026-12-01.md`](dashboard_gold_mt5_readonly_2026-12-01.md).

The `/gold` page and `/api/gold` retain the illustrative scenarios and
`manual_5m.playbook`: the same 5m EMA/RSI/ATR, pullback, breakout,
higher-timeframe confluence, bearish-reference and downside-radar heuristics as
the BTC guide. In the original implementation these used **unmodified GC=F
futures**; the active route now applies them to configured-symbol MT5 candles.
The heuristics have **not been validated on gold**. Their labels, including
`BUY READY`, describe a pattern, not a recommendation or execution signal.
They are not the gold engine's strategy and do not establish an edge or LIVE
readiness. The newest candles can still be forming.

## Important gold differences

- In the original Yahoo version, GC=F was a futures proxy, not the XM Gold CFD
  bid/ask; futures basis, contract roll and exchange hours could differ. The
  active MT5 route uses broker-symbol OHLC history, still not a live bid/ask or
  guaranteed fill. Verify the current broker price, spread, contract size, news,
  hours and risk independently; never treat candle levels as order prices.
- The BTC guide's fixed $40 spread and $75/$120 BTC volatility thresholds do
  not apply. Gold's spread check is explicitly **Unknown**, contributes no
  bullish confluence point, and does not gate the pattern status. A BUY READY
  pattern therefore **does not mean spread or execution is viable**. BTC's
  sizing fields are omitted; no gold lot sizing is assumed. The separate
  manual calculator requires broker-specific values entered by the user. The shared plan
  geometry retains BTC's $0.10 minimum stop-distance rounding floor.
- The guide requires a valid and fresh 5m feed (at least 20 bars, newest bar
  within 15 minutes) and 15m and 1h feeds (at least 20 bars each, newest bars
  within 45 minutes and 3 hours respectively). Missing or stale inputs withhold
  the playbook, not a made-up direction. The radar needs at least 60 5m bars;
  BTC's in-sample coincidence history is omitted and is not evidence for gold.
- The spot-proxy overlay is never an input. The original `manual_5m.buy` and
  `.sell` scenarios remain available separately for compatibility.

## Using alerts

1. Open `/gold`, turn **Alerts ON**, then click **Test Sound** to unlock and
   check browser audio. Optionally enable desktop notifications when prompted.
2. Choose the BUY READY, bearish and downside HIGH radar pattern triggers.
   Pin the current primary BUY or active bearish SELL playbook to monitor its
   entry zone, TP1 and SL. Select which level events to watch; clear or
   re-pin to reset one-shot TP1/SL alerts. The pin is a frozen reference, not
   an order, and does not track automatically changing guide levels. Old pins
   retain their single-price entry watch until re-pinned to capture the zone.
3. The guide polls `/api/gold` every 60 seconds; **Check Now** polls immediately.
   Other panels are frozen while polling, and return to full-page refresh when
   alerts are off. The tab must remain open; browser throttling, permission
   restrictions, feed delays, outages and movements between polls can prevent
   alerts. Only sampled closes are checked, not every tick or bar high/low.
   Stale or failed 5m data suspends all alerts; unavailable higher timeframes
   suspend pattern alerts but existing pins can still watch a fresh 5m close.
4. Preferences, a bounded pattern deduplication history and pinned levels are
   stored in browser localStorage, not on the server. Entry-zone alerts need
   an observed sample outside the zone followed by one inside; a jump across
   the zone can be missed. TP1/SL fire once per pin. Notifications are optional and
   require permission. Browser audio can require another gesture after reload.

## Layout and broker-input risk preview

The primary reference displays entry, entry zone, stop, TP1, TP2, a visual
price ladder, trigger and stop basis; the alternate, bearish reference,
confluence details and radar remain visible when available. In this historical
Yahoo implementation, copying the primary explicitly labelled **GC=F futures**.
The active MT5 route labels the configured broker symbol and still marks copied
levels as candle references, not quotes or orders.

The calculator is a browser-only arithmetic preview. It starts blank and never
imports chart levels or assumes a gold spread, contract size, fees or broker
lot step. Enter broker **mid-price** entry, stop and targets (USD/oz), ounces
per lot, volume in lots, full spread and round-trip slippage (USD/oz), round-trip
commission (USD/lot), and a USD risk budget. The direction and level geometry
are checked. For each lot, estimated loss at the stop is
`(abs(entry − stop) + spread + slippage) × ounces_per_lot + commission`;
profit at each target is `(abs(target − entry) − spread − slippage) ×
ounces_per_lot − commission`. Multiply by lots for totals. The budget bound is
`budget / loss_per_lot`, floored to six decimals and not rounded to broker
volume rules. Costs are assumed constant; commission is charged once per
round trip, and spread once between mid-price entry and exit. Calculations can
be negative even at a target. This is not a position recommendation and does
not model gaps, swap, asymmetric fills, changing spreads, margin or non-USD
account conversion. Confirm contract specs, executable bid/ask and actual risk
with the broker before acting.

Read-only: no orders, engine state, configuration, strategy parameters,
services, datasets or plan phases changed. See `AGENTS.md`, `STATUS.md`,
`docs/dashboard_btc_price_2026-11-29.md` and
`docs/dashboard_gold_minute_timeframes_2026-11-30.md`.

## Checks

```sh
python3 tools/check_gold_manual_guide.py
python3 tools/check_gold_playbook.py
node tools/check_gold_alerts.js
node tools/check_gold_calculator.js
python3 tools/check_gold_manual_page.py
python3 tools/smoke_test.py
python3 tools/execution_plan.py --validate
```
