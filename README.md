# GOLD live trade guide

A single, **read-only live-MT5 dashboard** for GOLD. It presents a closed-bar
technical lean, a checklist for entry timing, live bid/ask reference levels,
indicative stop-loss and take-profit levels, and supporting M5/M15/H1 market
context. It does not place, modify, or close orders, and no signal guarantees
an outcome.

The dashboard uses authenticated MT5 data only. When MT5 is missing, stale, or
not warmed up, it says so and withholds a live setup; it does not substitute
CSV/replay history.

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
execution path.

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
- A closed-bar candlestick chart, session range, volatility, momentum, volume
  profile, and M15/H1 context.

These are decision-support heuristics, not financial advice or a promise of
profit. Always independently verify the quote, contract specifications, risk,
and market conditions. Nothing on the page sends a trade.

## Tests

```bash
.venv/bin/python -m pytest -q
node --check gold_bot/static/consensus.js
```

Recent changes are recorded in [`CHANGELOG.md`](CHANGELOG.md). The API liveness
probe is `/health`; the live guide data is `/api/consensus`, and bridge status
is `/api/mt5/status`.
