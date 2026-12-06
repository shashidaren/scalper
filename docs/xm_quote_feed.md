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

This is **quotes only**, not an OHLC history feed. Existing `/btc` and
`/btc/consensus` still use their separate public-market candles (Yahoo first,
then other sources) and `/gold` still uses its prior RPyC bridge. No bots,
existing views, source configuration, services or order logic have been
switched to this feed. Historical candles and correct historical server-time
conversion require separate work and verification. `deploy.sh` and
`tools/autosync.sh` classify the new reader as a dashboard input but not an
engine input; no service unit was changed and no deployment was performed.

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

For context see `docs/mt5_bridge_recovery_2026-12-06.md` and `STATUS.md`.
