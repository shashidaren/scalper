# XM market-data setup and safety

Read this before touching anything XM. It records what has been **established**
about the broker's clock and data, what is still **unverified**, and the exact
steps that turn the broker's own BTCUSD candles on for `/btc`, `/btc/consensus`
and the Bitcoin Telegram card — with no silent public fallback.

Both books remain `FORWARD_TEST` / NO-GO, and only the user decides go-live.
Nothing in this document starts a bot, changes a strategy parameter, edits a
service unit or places an order.

The previous production `mt5` container and patched image must be preserved;
they contain writable terminal state and have no mounted volumes. The two bot
services and that container were last reported stopped/failed before the staged
feed was deployed, but the services remain enabled, so recheck after a reboot.
The old RPyC bridge failed to respond and a debugger dialog was seen; its root
cause is unknown. The effective systemd startup timeout was 90 seconds versus
the 180-second wait in the scripts; fixing that alone would not prove recovery.
Do not restart or replace the production container or bots for this read-only
feed. Verify open positions and protection before any future disruptive action.

The new native terminal runs as `scalper-mt5` in a separate Wine prefix on
`scalping`. Its VNC listens on loopback port 15900 and must be reached through
an SSH tunnel; keep the VNC password, terminal state, account credentials and
logs private. The terminal is connected to an XM real account; **exact account
identity, server name and read-only permissions have not been independently
verified**. Use the broker's investor password if one is available. Do not
enable automated trading or place orders. Do not disturb `metatrade`. The user
removed the assistant-created lab containers and images; do not recreate them
or run broad Docker cleanup.

## What runs today (read-only)

| Piece | What it does | State |
|---|---|---|
| `tools/mt5_xm_quotes.py` | Windows Python in the MT5 prefix; writes GOLD/BTCUSD bid/ask to a private JSON snapshot. Reads terminal status, company and ticks only. | Unit template (`scalper-xm-quotes.service`) — replaces the manual process |
| `xm_quotes.read_snapshot()` + `/xm`, `/api/xm/quotes` | Fail-closed bid/ask reader (30 s). Never a public fallback. | Deployed |
| `tools/mt5_xm_btc_history.py` | Separate publisher for BTCUSD M5/M15/H1/H4/D1 and GOLD M1/M5/M15/H1/D1 (300 bars each), raw broker-clock timestamps. | Unit template (`scalper-xm-btc-history.service`) — installed and enabled on `scalping` 2026-12-07; GOLD output lands in `xm-gold-history.json` after re-install + restart |
| `xm_quotes.read_btc_history()` + `/xm/btc`, `/api/xm/btc/candles` | Labelled broker-clock preview. Deliberately **not** UTC. | Deployed (`utc=1` adds the conversion below) |
| `docs/xm_clock_evidence_2026-12-06.json` + `tools/xm_clock_evidence.py` | Recorded offset runs from published quote logs, and the only place intervals come from. | In repo |
| `xm_quotes.read_btc_history_utc()` | Adds the recorded-offset UTC conversion and a UTC freshness verdict. | Deployed |
| `btc_view.build_xm()` + `btc_consensus` XM mode | `/btc` and `/btc/consensus` on the broker's own BTCUSD candles. | Behind `BTC_CLOCK_SOURCE=xm`, default off |
| `xm_quotes.read_gold_history_utc()` + `gold_view` XM mode | `/gold` and `/gold/consensus` on the broker's own GOLD CFD candles (UTC from the same terminal-wide clock evidence). | Behind `GOLD_CLOCK_SOURCE=xm`, default off |
| `tools/xm_btc_probe.py` | Host check: candle freshness per timeframe, clock intervals, optional conversion; writes the one-time claims file. | Ready for `scalping` |

The MT5 API itself and the terminal can still be order-capable; limited calls in
Python are not an account-security boundary. No publisher, reader, view or
alert reads account identifiers, positions or orders, and none of them can
submit a request to trade.

## The clock: what is proven, and what is not

MT5 stamps every bar in the **broker's server clock**, not UTC. XM's server
clock follows the London (EET/EEST) rule: +02:00 in winter, +03:00 in summer,
switching on the last Sunday of October and March. Two independent records were
used, and they answer different questions:

1. **The quote log** — `shashidaren/gold-trading-bot`, `xm_data/quotes-*.csv`
   at commit `f01a084321eca9a96f550bf655cbad680602f591`. Each row carries
   `ts_utc`, `srv_offset_s` and `flags`. Filtering to rows with a non-empty
   offset and none of `STALE`/`NOOFFSET`/`NOQUOTE`/`BADQUOTE` leaves 36,195
   observations between 2026-10-13 15:48:30Z and 2026-12-04 21:59:30Z. Every
   one of them equals the London rule's offset at that instant (0 mismatches over
   36,195 rows). Exactly **one** change of plate is in the record:
   `+03:00` observed until **2026-10-23 20:59:30Z** (Friday, the last valid row
   before the weekend close) and `+02:00` from **2026-10-25 22:00:30Z**
   (Sunday). The switch instant itself is **inside an unobserved band of about
   three days** and is not observed. These reduced facts, with the file counts,
   are in `docs/xm_clock_evidence_2026-12-06.json`; the CSVs are not committed.

2. **This repo's own Gold feed** — the `/gold` MT5 path printed its Friday close
   at `2026-11-27 22:00` broker clock (`STATUS.md`, 2026-12-01). 22:00 + 02:00 =
   23:59 server clock, XM's London close, in the winter plate the log had
   already switched to. That is an independent server-clock *instant*, so it is
   recorded as an anchor — but it is not a second source of offsets.

What that buys, and what it does not:

* **Current plate: +02:00, proven for the window from 2026-10-25 22:15Z to now.**
  Good enough for a live right edge.
* **The summer plate (+03:00) is proven only inside its own observed run**
  (2026-10-13 → 2026-10-23). Candles in the band between the runs are refused
  by the converter, not guessed.
* **Nothing before 2026-10-13 is covered.** Earlier years' switch instants are
  unknown and no historical DST is inferred from the zone rule alone. Daily and
  4-hour series that reach further back are **trimmed to the proven window and
  the trim is counted and shown** (`trimmed` in the API payload), never silently.
* **Evidence expires.** The builder refuses a record older than 14 days, and
  refuses any record last observed *before* the last time the stated rule
  changed offset. That is what makes the March 2027 switch fail closed instead
  of silently reusing +02:00.
* **The offset is not this terminal's.** It is the other repository's Gold
  collector. Account, server name and terminal build are unverified on both
  hosts, which is why the view refuses to run without an operator-stated server
  name (see the claims file below) and why provenance travels with every
  payload.

`tools/xm_btc_clock.convert_history()` remains the gate: it refuses missing
coverage, ambiguous intervals, candles spanning a boundary, off-grid stamps,
future-dated candles and invalid bars, and it preserves the broker's H4/D1 day
boundary (a broker D1 bar opens at 22:00 UTC in winter, not 00:00 UTC — that is
**not** a UTC-aligned day). The live edge is covered by growing the newest
interval to the end of the bar that contains *now* — coverage is quantised to 15
minutes while a 5m bar ends on a 5m boundary, so a one-bar extension would refuse
a bar that has already started (`tools/xm_clock_evidence.py --self-test` and the
mid-bar case in `tests/test_xm_btc_source.py` pin this). No later bar can fit,
and a stale snapshot still fails the freshness check.

## Candle freshness

Publisher freshness and candle freshness are different things, and only the
second one decides whether a chart is current. `read_btc_history_utc()` checks
the tape, per timeframe, **after** the offset is removed:

* newest candle in the future by more than 5 minutes → refused (host or broker
  clock disagrees);
* newest candle older than two bars of its own size → refused as delayed or
  market-shut;
* a candle off the broker-clock grid for that timeframe → refused;
* otherwise the age is reported and a still-forming newest candle is labelled
  (`newest_looks_forming`), never hidden.

`tools/xm_btc_probe.py` runs exactly this on the box and prints one line per
timeframe, plus the quote feed's own state.

## Turning on native XM BTCUSD — the switch, not a cutover

Default is **off** and unchanged: `/btc` and `/btc/consensus` read the public
BTC-USD path (Yahoo → Coinbase → Kraken → Binance, or local fixtures).

`BTC_CLOCK_SOURCE=xm` switches all three surfaces to the broker's own BTCUSD
CFD candles, converted to UTC as above:

* `/btc` and `/api/btc`,
* `/btc/consensus` and `/api/btc/consensus` (the page, the 3-beep alerts and the
  top-of-page setup card),
* the Bitcoin Telegram card (same `btc_consensus.build()` payload, so a card can
  never disagree with the page).

There is **no fallback in either direction**: in `xm` mode a missing, stale,
disconnected, off-grid or uncovered snapshot produces an explicit reason and no
vote, and it never reads the public feed; in public mode nothing reads the
broker snapshot. The mode is chosen once per request from the environment, so
there is no per-request mixing and no silent downgrade.

What changes in `xm` mode, in words that must stay on the page:

* the instrument is **XM Global's BTCUSD CFD** — an over-the-counter contract
  priced by the broker's own book, with its own spread, financing and possible
  brief pauses (e.g. Sunday rollover). It is **not spot BTC-USD** and not any
  exchange's last trade;
* volume is the **broker's tick count**, not exchange volume, and not
  comparable with the public feed's per-venue volume;
* timestamps are UTC from the recorded offset; the switch instant is bounded,
  not observed, and coverage starts at the record. H4/D1 keep the broker's day
  boundary;
* the A+ setup card's geometry (15m anchor, 6-candle validity, 1.75–2.75×ATR
  stop band, 1.5/2.5/3.5R targets, the 6 gates) is **unchanged** — the switch
  changes the input data and its labels, never a rule. Its `$120` volatility
  floor still comes from `btc_view.REF_CFD_SPREAD_USD`, which is an estimate,
  not a measured XM BTCUSD spread.

## Turning on native XM GOLD — the same switch, one symbol over

Default is **off** and unchanged: `/gold` and `/gold/consensus` read the
read-only MT5 bridge (or `Unavailable`), and nothing reads the broker's GOLD
snapshot.

`GOLD_CLOCK_SOURCE=xm` switches both Gold surfaces to the broker's own GOLD
CFD candles, converted to UTC from the **same recorded clock evidence and the
same claims file** the BTCUSD feed uses — the clock belongs to the terminal,
not to one symbol:

* `/gold` and `/api/gold`,
* `/gold/consensus` and `/api/gold/consensus` (the page and the 3-beep alerts).

There is **no fallback in either direction**, and there is no mixing with the
old RPyC bridge: in `xm` mode a missing, stale, disconnected, off-grid or
uncovered snapshot produces an explicit reason and no vote, and the bridge is
never opened; in the default mode the broker snapshot is never read. The mode
is chosen once per request from the environment, so there is no per-request
mixing and no silent downgrade.

What changes in `xm` mode, in words that stay on the page:

* the instrument is **XM Global's GOLD CFD** — an over-the-counter contract
  priced by the broker's own book, not spot gold and not COMEX GC=F;
* volume is the **broker's tick count**, never exchange volume;
* timestamps are UTC from the recorded offset; H4 keeps the broker's day
  boundary; 1m/5m/15m/1h/D1 are native, 2m/3m/4m are aggregated from native
  1m in UTC buckets;
* the dashboard probes GOLD with `tools/xm_btc_probe.py --gold`, which mirrors
  every BTCUSD check (freshness after the offset is removed, identity claim
  vs the terminal stamp, and `--convert` for the edges). GOLD has no D-frames
  beyond 1d and no 4h native frame, exactly like the page's resample design.

### Gold host checks on `scalping` (read-only, in addition to the BTCUSD ones)

```bash
cd /root/scalper
# 1. after re-installing tools/mt5_xm_btc_history.py and restarting
#    scalper-xm-btc-history.service (see below), the publisher also writes:
cat /var/lib/scalper-mt5/xm-gold-history.json | head -c 400

# 2. the GOLD probe: same verdicts as BTCUSD, on the gold snapshot.
mt5env/bin/python tools/xm_btc_probe.py --gold --now --convert \
  --json /tmp/xm-gold-probe.json

# 3. the claims file (xm-btc-clock.json) is shared — --write-clock only needs
#    to be run once per terminal, not once per symbol. If it exists already,
#    step 3 is done; no second claims file is written.

# 4. only after 2 is clean: set GOLD_CLOCK_SOURCE=xm in /etc/scalper/xm-clock.env
#    (next to BTC_CLOCK_SOURCE=xm) and restart ONLY the two dashboards
#    (deploy.sh does this on the next timer tick, or by hand:
#     systemctl restart scalper-dashboard scalper-btc-dashboard)
```

The GOLD snapshot is written by the **same** publisher process as BTCUSD; there
is no second unit and no second terminal. Re-installing means copying the two
files into `/var/lib/scalper-mt5/` and restarting the unit — the installer block
below is unchanged apart from the added `--gold-out` flag, which is already in
the unit template.

### Dashboard switches file (no service unit is edited)

The dashboard units do not read `/root/scalper/.env`, and adding
`EnvironmentFile=` to a unit means editing a service unit, which this task does
not do. Instead the dashboards read a small hand-installed file once at import:

`/etc/scalper/xm-clock.env` (template in `services/scalper-xm-clock.env.example`;
the repo ignores `*.env`, so the template carries the `.example` suffix the same
way `.env.example` does):

```bash
install -o root -g root -m 0600 \
  /root/scalper/services/scalper-xm-clock.env.example /etc/scalper/xm-clock.env
# then, to switch on, edit that file and set:
#   BTC_CLOCK_SOURCE=xm
```

Only these keys are read: `BTC_CLOCK_SOURCE`, `GOLD_CLOCK_SOURCE`,
`XM_CLOCK_COMPANY`, `XM_QUOTES_FILE`, `XM_BTC_HISTORY_FILE`, `XM_GOLD_HISTORY_FILE`,
`XM_BTC_CLOCK_FILE`. A real environment variable always wins. An account number
or login must never appear in that file or on a dashboard.

### One-time claims: which server is this terminal?

The offset evidence cannot name the server it belongs to, so the view refuses to
convert until the operator states it once. `--write-clock` writes
`/var/lib/scalper-mt5/xm-btc-clock.json` (mode 0600) containing:

* `server` — the exact server MT5 reports (e.g. `XMGlobal-MT5 17`). Prefer
  `--write-clock --from-snapshot`, which copies it from the publisher's own
  `location.server` stamp instead of asking you to type it. A typed name that
  disagrees with the stamp is **refused**, and a snapshot published before this
  change carries no stamp, so restart the publishers first (an unstamped
  snapshot is flagged, never trusted). `server` is broker-side: a Linux
  `hostname` such as `SCALPING` is not a server name and will be rejected;
* `observed_from` — optional: the earliest candle UTC this host actually saw,
  which narrows the converted window to what this terminal can vouch for;
* `account_footprint` — optional: a sha256 of a non-secret fingerprint. **Never
  the login.**

Re-record it if the terminal is re-pointed, and re-record the offset evidence
after each DST switch (late March, late October).

### Host checks to run on `scalping` (read-only)

```bash
cd /root/scalper
# 1. publishers running in their foreground shells (docs below), then:
cat /var/lib/scalper-mt5/xm-btc-history.json | head -c 400

# 2. the probe: freshness per timeframe, clock intervals, optional conversion.
#    It also prints `identity:` — the claim compared with the terminal's own
#    stamp. Always read that line before believing the freshness rows.
#    `--convert` uses the dashboard's own live-edge + trim path, so a 4h/1d
#    series shows "(N kept, M dropped before the proven clock window)".
mt5env/bin/python tools/xm_btc_probe.py --now --convert --json /tmp/xm-probe.json

# 3. one-time claims (optional but recommended; enables the dashboards).
#    --from-snapshot copies the server from the publisher's MT5 stamp, so the
#    claim cannot disagree with the terminal (a typed name that does is refused).
mt5env/bin/python tools/xm_btc_probe.py --write-clock --from-snapshot
#    Omit --observed-from: the probe defaults it to the oldest candle in the
#    snapshot (the widest provable window), refuses a value newer than that
#    candle, and refuses one less than 3 days old because a daily candle only
#    counts once it is wholly inside the window — a 1–2 day value makes the
#    pages withhold the 1D frame (the 2026-12-07 box incident).

# 4. only after 2 and 3 are clean: install the switches file, set
#    BTC_CLOCK_SOURCE=xm, and restart ONLY the two dashboards
#    (deploy.sh does this on the next timer tick, or by hand:
#     systemctl restart scalper-dashboard scalper-btc-dashboard)
```

`/tmp/xm-probe.json` stays outside the repository — on the box a dirty tracked
file is a deploy freeze. Do not start or reconfigure bot services to try this.

## Manual publisher trials (unchanged)

No service unit or deployment is included for the publishers. Keep the original
container and bots stopped, leave the GUI terminal logged in, and ensure the
logged-in account is the intended one. The Wine process may initialize or
launch a terminal; it never specifies credentials. The following expects the
checkout at `/root/scalper` and the separate `scalper-mt5` user, Wine prefix and
Xvfb session already created there.

Quotes (run as root on `scalping`, foreground shell):

```bash
(
  set -e
  home=/var/lib/scalper-mt5
  cd "$home"
  mapfile -d '' -t py < <(find "$home/wineprefix/drive_c" -type f \
    -ipath '*/python312/python.exe' -print0)
  [ "${#py[@]}" -eq 1 ] || { echo 'Python not uniquely found'; exit 1; }
  install -o scalper-mt5 -g scalper-mt5 -m 0600 \
    /root/scalper/tools/mt5_location.py /root/scalper/tools/mt5_xm_quotes.py "$home/"
  runuser -u scalper-mt5 -- env HOME="$home" DISPLAY=:88 \
    XAUTHORITY="$home/Xauthority" WINEPREFIX="$home/wineprefix" WINEDEBUG=-all \
    wine "${py[0]}" -u 'Z:/var/lib/scalper-mt5/mt5_xm_quotes.py' \
    --out 'Z:/var/lib/scalper-mt5/xm-quotes.json'
)
```

Both publishers import `tools/mt5_location.py`, so **re-install both files** —
copying only the publisher gives `ModuleNotFoundError: mt5_location` on start.
A restarted publisher prints `publishing BTCUSD candles as: <server> (<path>)`,
which is the terminal's own identity, before its first snapshot.

BTCUSD + GOLD history (a **separate** process; do not run two copies):

```bash
(
  set -e
  home=/var/lib/scalper-mt5
  cd "$home"
  mapfile -d '' -t py < <(find "$home/wineprefix/drive_c" -type f \
    -ipath '*/python312/python.exe' -print0)
  [ "${#py[@]}" -eq 1 ] || { echo 'Python not uniquely found'; exit 1; }
  # BOTH files: the publisher imports its sibling helper. Installing only the
  # publisher leaves it with ModuleNotFoundError: mt5_location.
  install -o scalper-mt5 -g scalper-mt5 -m 0600 \
    /root/scalper/tools/mt5_location.py /root/scalper/tools/mt5_xm_btc_history.py "$home/"
  runuser -u scalper-mt5 -- env HOME="$home" DISPLAY=:88 \
    XAUTHORITY="$home/Xauthority" WINEPREFIX="$home/wineprefix" WINEDEBUG=-all \
    wine "${py[0]}" -u 'Z:/var/lib/scalper-mt5/mt5_xm_btc_history.py' \
    --out 'Z:/var/lib/scalper-mt5/xm-btc-history.json' \
    --gold-out 'Z:/var/lib/scalper-mt5/xm-gold-history.json'
)
```

`--gold-out` defaults to `/var/lib/scalper-mt5/xm-gold-history.json` when
omitted, so the unit needs no change when the publisher is re-installed as-is;
the flag is spelled out here so a hand-run is not mistaken for a BTC-only run.

### The reboot chain (install once)

`services/` ships four templates that together survive a reboot; nothing here
is installed by deploy. The observed manual processes map one-to-one:

| Unit | Replaces | Depends on |
|---|---|---|
| `scalper-xm-xvfb.service` | `Xvfb :88 ...` | — |
| `scalper-xm-terminal.service` | `wine ...terminal64.exe` | Xvfb (real readiness: waits for `/tmp/.X11-unix/X88`) |
| `scalper-xm-quotes.service` | `mt5_xm_quotes.py --out .../xm-quotes.json` | Terminal (real readiness: waits for `terminal64.exe`, max 180 s) |
| `scalper-xm-btc-history.service` | `mt5_xm_btc_history.py --out .../xm-btc-history.json --gold-out .../xm-gold-history.json` | Terminal (same wait) |

The chain is `xvfb → terminal → publishers`. The publisher readiness checks
(`pgrep terminal64.exe`) prove a process exists, not that it is logged in or
serving IPC — a publisher that connects too early exits and is restarted by
systemd until it sticks; watch the identity lines. Deliberately NOT included:
`x11vnc` (your eyes via SSH tunnel, not required by the feed; if you want it as
a unit too, say so), and any bot/trading state (untouched). The terminal reuses
its stored login — no credential ever goes into a unit.

Install block (on `scalping`, as root). It stops the hand-started copies
first — **two writers on the same JSON file race and corrupt it** — then starts
the units in dependency order. **Verify the parse before enabling anything —
this would have caught the 2026-12-07 failure outright:**

```bash
sudo systemd-analyze verify /etc/systemd/system/scalper-xm-terminal.service \
  /etc/systemd/system/scalper-xm-quotes.service \
  /etc/systemd/system/scalper-xm-btc-history.service \
  /etc/systemd/system/scalper-xm-xvfb.service && echo PARSE-OK
# expect silence or only unrelated warnings; NO "Unknown key" / "Ignoring escape"
```

Hard-won unit-file rules (all three were violated on 2026-12-07, and the boards
went dark): `StartLimitIntervalSec`/`StartLimitBurst` belong in **[Unit]**, not
[Service] ("Unknown key … ignoring"); systemd parses backslashes as escape
sequences, so Windows paths in ExecStart must use **forward slashes** —
`C:/Program Files/MetaTrader 5/terminal64.exe` — never `C:\...\terminal64.exe`
(`\t` ate the t and wine reported exit 53); the five `Environment=` lines in
the publishers are mandatory because `runuser -u` injects nothing (missing them
→ wine: no display driver → `-10003 x64 not found`). If a unit fails anyway,
the journal is the truth: `journalctl -u <unit> --no-pager | tail -30`.

```bash
cd /root/scalper && git pull -q
sudo cp services/scalper-xm-xvfb.service services/scalper-xm-terminal.service \
  services/scalper-xm-quotes.service services/scalper-xm-btc-history.service \
  /etc/systemd/system/
sudo systemctl daemon-reload
# stop the manual copies (SIGTERM; the terminal takes a few seconds to wind down)
sudo pkill -f 'mt5_xm_quotes.py'
sudo systemctl stop scalper-xm-btc-history.service
sudo pkill -f '[t]erminal64[.]exe'
sudo pkill -f '[X]vfb :88'
sleep 2
sudo systemctl enable --now scalper-xm-xvfb.service
sudo systemctl enable --now scalper-xm-terminal.service
sudo systemctl enable --now scalper-xm-quotes.service scalper-xm-btc-history.service
```

Verify — **all of these must show the expected line, else do the rollback
below instead of trusting it**:

```bash
systemctl status scalper-xm-xvfb.service --no-pager | grep -E 'Active|Main PID'
systemctl status scalper-xm-terminal.service --no-pager | grep -E 'Active|Main PID'
journalctl -u scalper-xm-quotes.service -n 20 --no-pager | grep -iE 'publishing|initialization failed|error'
journalctl -u scalper-xm-btc-history.service -n 20 --no-pager | grep -iE 'publishing|initialization failed|error'
# then the proof that matters — the boards themselves:
#   http://<host>:8088/btc  and  http://<host>:8089/btc   -> clock_source=xm, available=True
```

Expected: Xvfb `active (running)`; terminal `active (running)`; both journals
show `publishing BTCUSD candles as: XMGlobal-MT5 17` / the quotes equivalent.
The first publisher cycle waits up to 180 s for the terminal to log in.

**Rollback to the manual way** (nothing is lost; the units are just supervisors):

```bash
sudo systemctl disable --now scalper-xm-quotes.service scalper-xm-btc-history.service scalper-xm-terminal.service scalper-xm-xvfb.service
# then relaunch by hand exactly as before (recipe above): Xvfb, x11vnc, terminal, publishers
```

**Known limits:** (1) the terminal unit's launch line is reconstructed from
`ps`, not copied from your notes — if `wine ...terminal64.exe` is wrong for any
local reason, the unit fails and the rollback above gets you back; (2) if the
stored terminal login is ever logged out (forced logout, password prompt),
the units keep the terminal up but un-logged-in and the publishers go dark —
by design on both dashboards, and visible in the journals; (3) x11vnc is not
under systemd, so after a reboot nobody can see the terminal until someone
starts VNC by hand.

### The evidence expires, and autosync says so

`BTC_CLOCK_SOURCE=xm` turns an expired clock evidence into a **dark page**, not a
public fallback. The builder refuses evidence older than 14 days
(`MAX_EVIDENCE_AGE`) or last observed before a rule switch, so the deadline is a
property of the file, not a constant: today it is `2026-12-18 21:59Z`.

`tools/xm_clock_deadline_telegram.py` runs in every autosync tick, asks the same
builder which instant it will refuse on, and sends one Telegram message per band
(7/3/1 days, then once on expiry). It adds no timer and changes no service; it
reads only the evidence JSON.

The quote snapshot ages out in 30 seconds, the history snapshot in 90.

The reboot chain above is the only set of units for the feed. Restarting a
publisher clears its observations; after a publisher stops, the reader reports
the snapshot stale. The dashboards' pages add no authentication beyond what the
dashboards already have, so secure dashboard access separately.

## Open items

* Verify on `scalping` that the terminal's server name matches the stated claim
  and that the account is the intended one (investor password preferred).
* Install and enable the four-unit reboot chain from the section above; until
  then a reboot still darkens the BTC boards (the journals and the stale
  snapshot are the signals).
* Refresh `docs/xm_clock_evidence_2026-12-06.json` after each DST switch; the
  builder refuses stale evidence rather than reusing an offset. Autosync
  Telegrams you in 7/3/1-day bands and once on expiry.
* Measure the actual XM BTCUSD spread (the `$120` ATR floor uses a reference
  constant) and record swaps per `plans/btc.json` → `btc-recon`.
* The publishers are not services; decide whether that changes before treating
  any XM-sourced view as durable.

See `STATUS.md` for current status. The removed detailed incident/lab history
remains available in Git, e.g. `git show 0e78d8a:docs/mt5_bridge_recovery_2026-12-06.md`.
