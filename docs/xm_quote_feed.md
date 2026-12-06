# XM bid/ask snapshot (read-only staging path)

`tools/mt5_xm_quotes.py` runs **Windows Python in the logged-in MT5 Wine
prefix** and periodically atomically writes a private JSON snapshot for GOLD
and BTCUSD. It reads terminal status, the broker company and ticks; it does not
read account identifiers, positions or orders, submit requests to trade, or
read/write engine state. The MT5 API itself and terminal can still be
order-capable; the Python code's limited calls are not an account security
boundary. Use the broker investor password if available.

`xm_quotes.py` reads this local snapshot and `dashboard.py` offers `/xm` and
`/api/xm/quotes` on either dashboard. They never use Yahoo or any public price
fallback. A publisher older than 30 s, a disconnected terminal, a wrong company,
an invalid quote, a corrupt snapshot or an inconsistent host clock fail closed.
On process start a quote is **waiting for an update** until a subsequent tick
changes; 30 seconds without an observed change is **stale**. Observed change is
not a guarantee of the broker event's age, accurate clock offset, market hours,
or executable liquidity. Raw broker timestamps are deliberately not presented
as UTC, and no fixed UTC+2/DST assumption is used. Market closures or illiquid
symbols can legitimately remain stale. Restarting the publisher clears its
observations.

At 2026-12-06 22:18:42 UTC the user ran the publisher on `scalping`; the
snapshot reported XM connected, GOLD waiting for an update and BTCUSD recently
changed. The local `/api/xm/quotes` returned the same status. This is a
user-reported host trial; the publisher remains manual and temporary.

## Staged BTC candle preview

`tools/mt5_xm_btc_history.py` is a separate, optional Wine Python publisher
for `BTCUSD` M5, M15, H1, H4 and D1 candles. Its private snapshot is read by
`/api/xm/btc/candles?tf=5m` and displayed at `/xm/btc`. It has no public
fallback, emits no account identifiers or positions, and makes no order calls.
A missing, stale, disconnected, malformed, wrong-broker or wrong-symbol
snapshot fails closed. The publisher writes the original numeric MT5 timestamps;
the viewer decodes them as **broker-clock labels**, not UTC. It does not infer
DST or historic offsets, certify candle freshness, compute UTC sessions or
produce signals; the newest candle may be forming, and equal spacing on the
chart does not represent gaps. Tick volume is broker tick count, not exchange
volume. Read-only calls do not make the underlying real account a security
boundary. No Gold candles are added by this preview.

Existing `/btc` and `/btc/consensus` still use separate public-market candles
(Yahoo first, then other sources), and `/gold` still uses its prior RPyC bridge.
The preview is not a substitution or a completed cutover. Historical XM clock
rules and DST, data freshness, data semantics, and the BTC consensus's
assumptions must be established before switching those views. No bots, source
configuration, services or order logic have been switched. `deploy.sh` and
`tools/autosync.sh` classify the shared reader as a dashboard input but not an
engine input. PR #85 was merged and deployed. The user ran the separate
history publisher on `scalping` and reported that `/api/xm/btc/candles?tf=5m`
returned `available: true`, source `XM MT5`, 300 bars, and latest broker-clock
label `2026-12-07 00:35`. That validates the 5m snapshot/API path, not candle
freshness, other timeframes, historical UTC conversion or readiness for the
existing consensus. The publishers remain manual and temporary.

## Manual trial on scalping (after this source is available on the host)

No service unit or deployment is included. Keep the original container and
bots stopped, leave the GUI terminal logged in, and ensure the logged-in
account is the intended one. The Wine process may initialize or launch a
terminal; it never specifies credentials. The following expects the checkout
containing these files at `/root/scalper`, and the separate `scalper-mt5` user,
Wine prefix and Xvfb session previously created there. Do not use it on a
different host or overwrite an unrelated file.

Run as root on `scalping`, in a foreground shell:

```bash
(
  set -e
  home=/var/lib/scalper-mt5
  cd "$home"
  mapfile -d '' -t py < <(find "$home/wineprefix/drive_c" -type f \
    -ipath '*/python312/python.exe' -print0)
  [ "${#py[@]}" -eq 1 ] || { echo 'Python not uniquely found'; exit 1; }
  install -o scalper-mt5 -g scalper-mt5 -m 0600 \
    /root/scalper/tools/mt5_xm_quotes.py "$home/mt5_xm_quotes.py"
  runuser -u scalper-mt5 -- env HOME="$home" DISPLAY=:88 \
    XAUTHORITY="$home/Xauthority" WINEPREFIX="$home/wineprefix" WINEDEBUG=-all \
    wine "${py[0]}" -u 'Z:/var/lib/scalper-mt5/mt5_xm_quotes.py' \
    --out 'Z:/var/lib/scalper-mt5/xm-quotes.json'
)
```

The script runs until Ctrl-C; in another root shell `cat
/var/lib/scalper-mt5/xm-quotes.json` shows the snapshot. It contains only
allow-listed bid/ask and observation times, not credentials or account data.
The directory is private to the dedicated user and root. The reader's default
path is that JSON file; `XM_QUOTES_FILE` can override it for a dashboard process
without changing a service unit. A deployed dashboard is needed for `/xm`;
merely starting the publisher does not update an older deployed dashboard.
After a publisher stops, the reader reports the snapshot stale within 30 s.
Terminal/VNC/publisher are manual and not reboot-persistent. Secure the host
and dashboard access; the quote page adds no authentication.

## Manual BTC history trial (after history code is deployed)

Keep the quote publisher and MT5 terminal running. Start this **separate**
process in a foreground shell; do not run multiple copies or overwrite an
unrelated file. It reads data only and can be stopped with Ctrl-C:

```bash
(
  set -e
  home=/var/lib/scalper-mt5
  cd "$home"
  mapfile -d '' -t py < <(find "$home/wineprefix/drive_c" -type f \
    -ipath '*/python312/python.exe' -print0)
  [ "${#py[@]}" -eq 1 ] || { echo 'Python not uniquely found'; exit 1; }
  install -o scalper-mt5 -g scalper-mt5 -m 0600 \
    /root/scalper/tools/mt5_xm_btc_history.py "$home/mt5_xm_btc_history.py"
  runuser -u scalper-mt5 -- env HOME="$home" DISPLAY=:88 \
    XAUTHORITY="$home/Xauthority" WINEPREFIX="$home/wineprefix" WINEDEBUG=-all \
    wine "${py[0]}" -u 'Z:/var/lib/scalper-mt5/mt5_xm_btc_history.py' \
    --out 'Z:/var/lib/scalper-mt5/xm-btc-history.json'
)
```

The root-owned dashboard reads the private snapshot at the default path;
`XM_BTC_HISTORY_FILE` can override the path in a dashboard process. Open the
`/xm/btc` preview after the dashboard code has also been deployed. When the
history process stops, its snapshot ages out within 90 seconds. Neither the
quote publisher nor the history publisher is reboot-persistent. The API
connection may initialize/launch a terminal but never supplies credentials.
Do not start or reconfigure bot services to try this preview.

For context see `docs/mt5_bridge_recovery_2026-12-06.md` and `STATUS.md`.
