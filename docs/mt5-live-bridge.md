> **Note (2026-12-24):** The new dashboard reads MT5 directly through the
> MetaTrader5 Python package (see README). The HTTP bridge below belongs to the
> previous version. The EA files in `mt5/` are kept for reference.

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
   quote, and up to 5,000 closed bars (4,000 by default) to `POST /api/mt5/ingest`.
3. The server requires a bearer token and the configured symbol (default
   `GOLD`), timeframe `M5`, 60–5,000 bars, valid OHLC/volume/spread, unique
   timestamps, completed five-minute candles, and a valid quote. Broker-server
   bar times are normalized to UTC and the snapshot is atomically replaced.
4. `/api/mt5/status` reports bridge configuration, quote/bar freshness, last
   closed-bar time, point size, UTC offset, and spread. `/api/consensus` uses
   live MT5 data only. It does not fall back to CSV or replay data when the
   bridge is absent or stale; the dashboard withholds guidance accordingly.

Only the H4 check on the Manual Guide tab (`/simple`) reads the whole window.
Consensus, zone calls, CHoCH, alerts and the journal read the last 1,200 bars
(`consensus.SIGNAL_BARS`), however many are sent, so a longer window does not
change a signal or slow one down.

The chart has a 5 min / 1 min toggle. The optional `m1_bars` snapshot is
validated separately and contains only closed M1 candles. Missing, malformed,
forming, or stale M1 data is withheld; it never interrupts the M5 feed or
falls back to M5/replay candles. Gaps in the most recent 90 M1 bars are shown
on the chart. The consensus, prior-value zones, risk levels and alerts remain
M5-based, even while viewing M1. M1 is context, not an M1 signal.

The live snapshot is held in memory and is empty after a dashboard restart
until the EA sends a new one (the EA polls every `InpPollSeconds`, default 10).
CSV import/replay is not part of the live dashboard workflow.

That means "the dashboard went blank after a reboot" is usually the EA not
having posted yet, not a lost token. `/api/mt5/status` and the dashboard's
**MT5 bridge status** card now say which side is silent:

- `configured: false` — `GOLD_MT5_INGEST_TOKEN` is missing/short; every POST
  gets HTTP 503 (the dashboard shows red **SETUP REQUIRED**). Fix the protected
  env file and restart.
- `configured: true, connected: false, snapshot_in_memory: false` — the token
  is fine (the pill reads **WAITING FOR MT5**); the server restarted and is
  waiting for the EA. `hint` says so and `last_accepted_at` /
  `server_started_at` show the gap.
- `last_ingest_result: "rejected"` with `last_ingest_reason` — the EA *is*
  reaching the server but the request failed (bad bearer token → 401, wrong
  symbol, forming bar, etc.). The reason is shown on the card.

Only these diagnostic timestamps/result strings are persisted, in
`data/mt5_ingest_state.json` (gitignored). No prices, account values or
tokens are written to disk; the live snapshot itself stays in memory.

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
5. `InpPollSeconds` sets how old the dashboard's price can be. The default is
   10 (the minimum). An EA already on a chart keeps its saved inputs, so on an
   existing install change it in MT5: press F7 on the chart, open **Inputs**,
   set `InpPollSeconds` to 10, check that the token row is filled (see
   "Changing EA inputs over VNC" below), **OK**. No recompile is needed. Each
   push sends the whole bar window (about 550 KB at 4,000 bars), so 10 s is
   roughly 5 GB a day if the terminal reaches the server over a network. On the
   same machine this does not matter.
6. Check the dashboard's live-bridge status. The latest closed bar advances
   after each completed five-minute candle. Independently check the reported
   UTC offset and point size against the broker's symbol specification.

### Update an older EA for the H4 check

EAs installed before 2026-12-23 send 1,200 bars and refuse more than 1,500, so
H4 on the Manual Guide tab stays `UNKNOWN`. Merging to `main` updates the
dashboard only. The EA has to be updated by hand, in this order:

1. **Wait until the server runs the new version** (autosync, up to 15 minutes
   after the merge). An older server rejects a longer window with HTTP 400 and
   the dashboard goes stale.
2. In MT5 press **F4** (MetaEditor), open `Experts/GoldReadOnlyBridge.mq5`,
   replace its contents with `mt5/GoldReadOnlyBridge.mq5` from this repository,
   and press **F7** to compile. It should report 0 errors.
3. On the GOLD M5 chart press **F7**, open **Inputs**, set **`InpBarsToSend`
   to `4000`**, then **OK**. This is needed even after compiling: an EA on a
   chart keeps its saved 1200. Leave the other inputs as they are, but check
   that the token row is filled before **OK** (see "Changing EA inputs over
   VNC" below).
4. The **Experts** log should say `published 4000 closed GOLD M5 bars`, and
   `/api/mt5/status` should show `"bars": 4000`. If the number is lower, scroll
   the M5 chart back so MT5 downloads more history.

To go back, set `InpBarsToSend` to 1200. Nothing else depends on it.

The whole window is converted with one UTC offset. For about three weeks after
a broker daylight-saving change, older H4 buckets are therefore shifted by an
hour. They still count as complete, but EMA values can differ slightly from MT5.

This repository does not change the terminal, broker connection, login,
service configuration, or deployment host. The EA derives the current offset
from `TimeTradeServer() - TimeGMT()` and applies it to recent snapshots;
broker DST changes or an incorrect host clock can still affect conversion.
After a seasonal offset change, verify the reported offset and latest bar time
against MT5.

### Changing EA inputs over VNC (MT5 under Wine)

- **The `InpBearerToken` row can be empty when the inputs open. Do not click
  OK until it is filled.** With an empty token the EA logs `set a long bearer
  token in the EA inputs` and sends nothing, so the dashboard goes stale.
  **Cancel** changes nothing.
- **Never kill `explorer.exe /desktop` or `terminal64.exe`.** The first is the
  Wine desktop that MT5 is drawn in, the second is MT5 itself. Killing either
  one stops the feed.

To fill the token, copy it into MT5's clipboard on the server. Run these in a
shell there, as the user MT5 runs under. They never print the token:

```sh
export DISPLAY=:99 XAUTHORITY="$(pgrep -ax Xvfb | grep -oPm1 ':99 .*-auth \K\S+')"
( . /etc/gold-scalper/mt5-bridge.env; printf %s "$GOLD_MT5_INGEST_TOKEN" | xclip -selection clipboard && echo "copied ${#GOLD_MT5_INGEST_TOKEN} characters" )
```

It should say 64 characters for a token made with `openssl rand -hex 32`, and
never less than 32. In the VNC window, double-click the value of
`InpBearerToken`, press **Ctrl+V**, check the row is filled, then **OK**. The
**Experts** log should say `published ...`; `HTTP 401` means the token is wrong.

Then overwrite the clipboard, in the same shell:

```sh
echo cleared | xclip -selection clipboard
```

A VNC viewer that shares its clipboard also puts the token on your own
computer's clipboard. Check that it is gone from there too.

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
