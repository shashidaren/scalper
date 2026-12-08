# Read-only MT5 live bridge

This bridge publishes completed **GOLD M5** bars from an MT5 Expert Advisor to
the Gold Consensus dashboard. It has no `CTrade`, `OrderSend`, or position
management calls. It does not submit or modify broker orders. The existing
simulated dashboard bot and its dummy ledger remain separate; the consensus
page selects live bars after the first valid snapshot and falls back to the
current replay source before then.

## Data flow and checks

1. `mt5/GoldReadOnlyBridge.mq5` copies bars from shift 1 (never the forming
   shift-0 candle), by default the latest 180 bars every 30 seconds.
2. The EA sends symbol, timeframe, symbol point size, server UTC offset, OHLC,
   tick volume, and spread points to `POST /api/mt5/ingest` on loopback.
3. The dashboard requires a bearer token, the configured symbol (default
   `GOLD`), timeframe `M5`, 60–800 bars, valid OHLC/volume/spread, unique
   timestamps, and completed 5-minute candles. It converts broker-server bar
   times to UTC and atomically replaces its in-memory live snapshot.
4. `/api/mt5/status` reports whether the token is configured, whether the EA
   has sent a recent snapshot, last closed-bar time, point size, UTC offset,
   and market-data age. `GET /api/consensus` uses the live snapshot when one
   exists; it does not silently fall back to replay after a live snapshot goes
   stale. The consensus page marks stale data.

The live snapshot is in memory only and is empty after a dashboard restart
until the EA sends again. The dashboard's replay/import file is not modified.

## Configure the dashboard server

Generate a private random token on the server (do not put it in Git or chat):

```sh
openssl rand -hex 32
```

Set that value in the **dashboard service's** environment, not the MT5 service.
A systemd drop-in can reference a root-readable environment file, for example:

```ini
[Service]
EnvironmentFile=/etc/gold-scalper/mt5-bridge.env
```

The protected file should contain:

```ini
GOLD_MT5_INGEST_TOKEN=<the-generated-random-value>
GOLD_MT5_SYMBOL=GOLD
```

Restrict the file to the dashboard service account (for a root-run service,
mode `600` is appropriate), then reload systemd and restart the dashboard using
your host's normal deployment procedure. The endpoint is disabled when the
token is unset. The token is compared in constant time and is never returned by
status APIs.

Keep port 8080 private/firewalled. The example EA sends to `127.0.0.1`; if the
MT5 terminal and dashboard are not on the same host, use a private network or
VPN and HTTPS rather than exposing a plain-HTTP endpoint to the Internet.

## Install the EA in the existing portable terminal

1. Copy `mt5/GoldReadOnlyBridge.mq5` into the portable terminal's
   `MQL5/Experts/` directory and compile it with that installation's
   MetaEditor.
2. In MT5 **Tools → Options → Expert Advisors**, allow WebRequest to
   `http://127.0.0.1:8080`.
3. Attach **GoldReadOnlyBridge** to the broker's `GOLD` chart on M5. In its
   inputs, set the same bearer token, symbol `GOLD`, and endpoint
   `http://127.0.0.1:8080/api/mt5/ingest`. The default batch is 180 bars; the
   server accepts 60–800.
4. Confirm the EA is running and inspect `/api/mt5/status` or the
   **Live MT5 bridge** section on `/consensus`. The latest bar should advance
   after each completed five-minute candle. Check the status-reported UTC
   offset and point size against the broker's symbol specification.

The EA derives the current offset from `TimeTradeServer() - TimeGMT()` and
applies it to the recent snapshot. Broker DST changes or a badly configured
host clock can still affect time conversion; after a seasonal offset change,
check the reported offset and last-bar UTC time against MT5. The CSV import
workflow remains available as an alternative and fallback.
