# Read-only MT5 live bridge

The bridge supplies the live GOLD trade-guide dashboard with current quotes
and completed M5 bars, plus optional M1 chart candles, from an existing MetaTrader 5 terminal. It is strictly
read-only: the EA has no `CTrade`, `OrderSend`, or position-management calls,
and the dashboard has no order-placement endpoint. Indicators and levels are
heuristics, not guarantees.

## Data flow and validation

1. `mt5/GoldReadOnlyBridge.mq5` reads closed candles from shift 1 (never the
   forming shift-0 candle), plus the current bid/ask and quote timestamp.
2. The EA sends its symbol, timeframe, symbol point size, server UTC offset,
   quote, and up to 1,500 closed bars to `POST /api/mt5/ingest`.
3. The server requires a bearer token and the configured symbol (default
   `GOLD`), timeframe `M5`, 60–1,500 bars, valid OHLC/volume/spread, unique
   timestamps, completed five-minute candles, and a valid quote. Broker-server
   bar times are normalized to UTC and the snapshot is atomically replaced.
4. `/api/mt5/status` reports bridge configuration, quote/bar freshness, last
   closed-bar time, point size, UTC offset, and spread. `/api/consensus` uses
   live MT5 data only. It does not fall back to CSV or replay data when the
   bridge is absent or stale; the dashboard withholds guidance accordingly.

The chart has a 5 min / 1 min toggle. The optional `m1_bars` snapshot is
validated separately and contains only closed M1 candles. Missing, malformed,
forming, or stale M1 data is withheld; it never interrupts the M5 feed or
falls back to M5/replay candles. Gaps in the most recent 90 M1 bars are shown
on the chart. The consensus, prior-value zones, risk levels and alerts remain
M5-based, even while viewing M1. M1 is context, not an M1 signal.

The live snapshot is held in memory and is empty after a dashboard restart
until the EA sends a new one. CSV import/replay is not part of the live
dashboard workflow.

## Configure the dashboard service

Generate a private random token on the dashboard host, for example:

```sh
openssl rand -hex 32
```

Set it in the **dashboard service's** environment, not in Git or chat. For a
systemd service, an environment file can be referenced using a drop-in:

```ini
[Service]
EnvironmentFile=/etc/gold-scalper/mt5-bridge.env
```

The protected file should contain:

```ini
GOLD_MT5_INGEST_TOKEN=<the-generated-random-value>
GOLD_MT5_SYMBOL=GOLD
```

Restrict access to the file (mode `600` is appropriate for a root-owned
service), then reload/restart the dashboard using the host's normal procedure.
Ingestion remains disabled when the token is unset or shorter than 32
characters. The token is compared in constant time and is never returned by
status APIs.

Keep port 8080 private/firewalled. The example EA sends to `127.0.0.1`; if the
MT5 terminal and dashboard are not on the same host, use a private network or
VPN and HTTPS rather than exposing plain HTTP to the Internet.

## Install the EA in the existing terminal

1. Copy `mt5/GoldReadOnlyBridge.mq5` into the existing terminal's
   `MQL5/Experts/` directory and compile it with that terminal's MetaEditor.
2. In MT5 **Tools → Options → Expert Advisors**, allow WebRequest to
   `http://127.0.0.1:8080`.
3. Attach **GoldReadOnlyBridge** to the broker's `GOLD` chart on M5. Configure
   the same bearer token, symbol `GOLD`, and endpoint
   `http://127.0.0.1:8080/api/mt5/ingest` in the EA inputs.
4. To enable the 1-minute chart on an existing installation, copy this updated
   EA source into the terminal, recompile it in MetaEditor, and reload/re-attach
   it using your existing private inputs. `InpM1BarsToSend` defaults to 180;
   set it to 0 to disable M1. Existing M5-only EAs remain compatible, but the
   M1 chart will say it is waiting until the updated EA publishes M1 data.
5. Check the dashboard's live-bridge status. The latest closed bar advances
   after each completed five-minute candle. Independently check the reported
   UTC offset and point size against the broker's symbol specification.

This repository does not change the terminal, broker connection, login,
service configuration, or deployment host. The EA derives the current offset
from `TimeTradeServer() - TimeGMT()` and applies it to recent snapshots;
broker DST changes or an incorrect host clock can still affect conversion.
After a seasonal offset change, verify the reported offset and latest bar time
against MT5.

## Optional private indicative sizing

This feature is **off by default**. The optional EA input
`InpShareRiskSnapshot` sends currency, balance, equity, credit and broker
volume/tick details to authenticated ingestion; it never sends an account
number and the EA places no orders. `OrderCalcProfit` supplies read-only
one-tick loss estimates. Account data is held only in server memory and is
cleared when a later accepted snapshot omits it or is invalid. Do not enable
sharing on an untrusted host or unencrypted remote connection.

To enable the separate private endpoint, configure all of the following in the
server's protected environment file; otherwise it fails closed:

```ini
GOLD_RISK_ACCESS_TOKEN=<a-separately-generated-random-secret-of-at-least-32-ASCII-characters>
GOLD_RISK_BASIS=equity
GOLD_RISK_PERCENT=0.5
```

Generate the access secret privately with `openssl rand -hex 32`; it must be
**different** from the MT5 ingest token. Never put either secret in Git, URLs,
logs, chat, or screen sharing. Restrict the environment file and server access.
The dashboard's private estimate form accepts only this separate risk-access
secret, over HTTPS or a same-device loopback connection; the secret stays in
the form, not in browser storage, and is sent as a bearer header. Protect the
entire dashboard host from untrusted users, scripts and browser extensions.
The endpoint itself requires the token regardless of how the dashboard is
accessed. Remote access must use HTTPS (or a properly secured private tunnel),
not plain HTTP. No account amounts are returned by the public consensus API.

For estimates, the server requires a snapshot and quote no older than 45
seconds, a fresh M5 feed, an available directional stop and explicitly
configured settings. It uses the current ask for a buy or bid for a sell, the
broker's directional one-tick loss at minimum lot, and rounds volume **down**
to the broker step, capped at **0.01 lots**. If the broker minimum exceeds
the cap or the estimated budget, it gives no size; it never rounds up. A smaller
valid size may be returned when supported by the broker.
The estimate on the page expires after ten seconds; request a fresh one rather
than relying on an old display. After any restart an updated opt-in EA snapshot
is required. The normal risk-verification checklist remains closed; the
estimate is not a trade recommendation or authorization.

The calculation extrapolates a one-tick estimate to the stop and assumes it
scales linearly with price and lot size. Actual broker calculations, currency
conversion, commissions, financing, spread changes, slippage, gaps, margin and
fills may differ, and losses can exceed the budget. Independently verify the
symbol contract and loss at the actual stop with the broker before trading.
The EA must be compiled and tested with the actual MT5 terminal before use.

## Experimental regime and Telegram gate

This pipeline is **off by default** and should not be enabled until the new EA
has been compiled and the calendar, broker point size, and behavior have been
checked on the user's terminal. `InpShareCalendar` opts in to the MT5 built-in
USD calendar; successful queries cover the prior day and following seven days,
refresh roughly every two minutes, and include **all USD events**, not just high-impact labels, as a deliberately
conservative safeguard against provider misclassification. This may result in
many extra blackouts. Empty/unavailable queries and event lookup failures are withheld. MT5
uses trade-server time; event and query timestamps are converted using the
bridge's reported UTC offset. MT5 does not provide proof that its upstream
calendar is complete or current: classifications can differ, times can change,
and unscheduled news can be missed. Independently verify the news calendar.
Unknown-time events near the current day block the gate conservatively.

When ready for an intentionally enabled deployment, `GOLD_REGIME_ALERTS=1`
activates the gate and its Telegram transitions. With it enabled, the previous
ungated live-zone Telegram sender is disabled to avoid bypassing the gate.
The existing Telegram `.env` credentials are reused; never share them. No
account data, token, or order instructions are sent to Telegram. The server
stores non-secret transition state in `data/regime_state.json`, mode 600.
Back up the state file if migrating; it is excluded from Git. A missing or
unwritable state file fails closed. Alerts use at-most-once delivery: state is
saved before sending, and failed sends are not retried, so messages can be lost.
A stopped service or lost Telegram connectivity cannot send STAND DOWN. Never
infer safety from alert silence; check the dashboard and calendar independently.

A snapshot and its quote must both be no more than 45 seconds old.
The current spread must satisfy both an absolute cap (default 75 broker
**points**, `GOLD_REGIME_MAX_SPREAD_POINTS`) and a multiple of the median of the
previous 20 M5 bar spreads (default 1.5x, `GOLD_REGIME_SPREAD_MEDIAN_MULTIPLE`).
The median rule does the day-to-day work; the cap catches a ceiling breach even
when the median is itself inflated. Neither default is derived from a tested
edge, and a spread normal for one broker can be extreme for another, so measure
your own broker's GOLD point size and spread distribution before trusting them.
The calendar blackout is a fresh USD calendar with a 30-minute before / 20-minute
after window around the named majors only: CPI, PPI, NFP, FOMC/rate decisions,
retail sales and Fed Chair speeches. Matching uses provider event names, so a
renamed release can be missed; other releases such as EIA crude inventories or
Existing Home Sales are ignored regardless of their importance label. The bridge
still sends each event's importance for diagnostics, but the gate does not use
it, M15 and H1 simple ATR(14) each within 0.6–2.2 times its
20-ATR average, and weekdays 07:00–17:00 UTC. These fixed UTC hours do not
adjust for daylight saving and are only a rough liquidity proxy.

The strategy-aware H1/H4 check uses H1 Wilder ADX(14) and EMA20/50, plus H4
EMA8/20. Trend-long/short requires H1 ADX above 20 and the matching H1/H4 EMA
alignment; mean-reversion requires H1 ADX at most 20 with neutral H1 alignment.
Other modes wait. It needs 50 complete H1 and 20 complete H4 buckets. Missing
M5 history is tolerated only where the broker's own reported quote sessions say
the market was closed (see `InpShareSessions`); without that metadata the buckets
must be strictly contiguous, so limited history still keeps the gate closed. Setup messages are on new closed M5 bars
only and require an existing consensus entry window and strategy-mode alignment.
They are hypothetical, have an ATR-scaled reference stop, and never open orders.
The risk-verification gate remains separate. None of these filters or the green
light proves a profitable or safe trade; the prior negative evaluation remains
relevant. Thresholds have not been validated against a live broker or a
prospective study and should not be treated as tuned parameters.

### Isolated calendar diagnostic

`mt5/GoldCalendarDiagnostic.mq5` is a one-shot MT5 **script**, not an EA. It
reads the automatic USD calendar and GOLD point/spread data and writes a report
under `MQL5/Files/GoldCalendarDiagnostic.txt`. It does not read account
identifiers or credentials, contact Telegram, or place orders. Running it does
not test the web dashboard or Telegram alert pipeline. It cannot prove that
calendar data is complete or up to date; compare its results with an
independent reliable calendar. MT5 supports one script and one EA on a chart,
but do not replace the currently running EA or interrupt other scripts.

`mt5/GoldSessionDiagnostic.mq5` is another optional one-shot read-only script
that reports the broker's weekly GOLD trade and quote session metadata (server
clock). It writes `MQL5/Files/GoldSessionDiagnostic.txt`; it does not read or
print account identifiers or credentials, make orders, or contact Telegram.
Weekly session metadata may not account for holidays, exceptional closures,
or historical broker clock changes, and quote and trade sessions may differ.

Broker session sharing (`InpShareSessions`) is a separate opt-in. When enabled,
the bridge sends only GOLD's weekly quote windows from `SymbolInfoSessionQuote`
on the trade-server clock. The regime gate then accepts missing M5 history only
where those windows report the market closed, and only for readable
timeframes; absent, malformed or unexpected schedules revert to the strict
contiguous-history rules. Broker metadata can omit holidays, exceptional
closures and historical clock changes, so this narrows rather than removes that
risk. `mt5/GoldSessionDiagnostic.mq5` reports the same schedule read-only.

The scoreboard (`data/regime_history.jsonl`, mode 600, read-only) stores one
compact sample when the state changes or every 15 minutes, capped at 4,000
records. Snapshots taken without a live feed — startup, reconnects, outages —
are never recorded, so an outage is not counted as a market condition. Each line holds only the time, the state, the names of failing checks
and the current spread in points: no prices, account data or tokens. The
dashboard shows the 24-hour green percentage, the last green time and which
checks caused stand-downs. A corrupt or unwritable file is reported in the
dashboard and never changes a gate decision. Treat the numbers as a record of
filter behaviour, not evidence of profitability.
