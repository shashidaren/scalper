# Shared MT5 bridge incident and recovery plan — 2026-12-06

## Evidence, not assumptions

User-provided `scalping` output at 16:18–16:29 UTC showed both paper bots
repeatedly failing `ExecStartPre`, configured for a 180-second MT5 wait but
subject to an effective 90-second systemd startup timeout. TCP to 18812 works;
`rpyc.classic.connect` hangs and a lower-level RPyC ping times out. A host boot
at 16:24 and container startup did not restore the bots. Container logs showed
accepted RPyC connections, not a working protocol response.

The noVNC screen shows a recurring dialog reporting a detected debugger, with
no identified application. The user reports no open broker positions, checked
on the phone. `docker top` listed multiple terminal processes but no process
with `debug` in its name; neither observation proves the cause. Host memory and
disk were not exhausted. The `mt5` container reports Alpine 3.20, Wine 9.0,
image `lprett-mt5linux-patched` (ID
`sha256:8a951c9c1e39ac2ee537e495f4b5820fcc5d5cdd44e2eb6e298a5379a655f54e`),
no mounted volumes and kernel `6.17.2-1-pve`. Later, the user reported a
Proxmox resource view showing roughly 96% CPU, 99.5% memory and full swap;
the cause was not established. Following a user-initiated reboot around
17:42 UTC, available memory was 2.3 GiB with no swap in use, but both bots
again logged `result expired` at 17:43:45 and timed out at 17:44:09. At
17:44:29 both were retrying. The user subsequently increased the host container
allocation to 6 GiB RAM and 6 GiB swap. Their `free -h` reported 3.5 GiB
available and 498 MiB swap used; `ps` listed at least 15 `terminal64.exe`
processes and `docker stats` reported `mt5` using 2.334 GiB against a displayed
3.023 GiB limit with 85 PIDs. This is evidence of accumulated terminal
processes and memory pressure, not proof of the precise process-spawning cause
or Docker's effective enforcement after the allocation change. The user stopped
both `scalper-bot` and `scalper-btc-bot` and stopped (did not delete) `mt5`.
The stop was recommended conditional on no open positions, but a fresh position
check immediately before it was not explicitly confirmed. The host then reported
5.8 GiB available memory, roughly 836 KiB swap in use, and `mt5` status
`exited`. This is consistent with the container accounting for much of the
pressure, though it does not identify why the terminal processes accumulated.
The services remain enabled and may start following a reboot; the controlled
pause is not a repair. No successful post-incident MT5, bridge, or engine
verification has been observed. The user later reported that the active
`/opt/wineprefix/drive_c/MT5/terminal64.exe` had mtime `2026-12-06 15:32:59
UTC` and size 125,286,088 bytes; a distinct `liveupdate/terminal64.exe` had
mtime `2026-10-05 05:36:35 UTC` and size 121,825,224 bytes. The published
16:00:03 heartbeat recorded Gold's engine status age as 27.6 minutes (about
15:32 UTC), so the active executable's mtime and Gold's last status fall in the
same minute. The user subsequently supplied a filtered production MT5 log:
`20261206.log` reports `LiveUpdate` starting `terminal64.exe /update` for
`C:\MT5` at 15:32:58.317, immediately before the active executable's mtime.
That confirms an update was initiated and strongly correlates it with Gold's
outage, but does not establish why the later debugger dialog appeared or explain
BTC's earlier stale status (771.6 minutes at 16:00). The same filtered log
reported account authorization at 04:39; that does not establish connectivity
or account status later in the day. Do not replace the executable with the older
`liveupdate` file: its integrity, compatibility and relationship to the
installation are unverified. In a disposable, offline, read-only container
created from `lprett-mt5linux-patched`, the user found the image's own
`MT5/terminal64.exe` has mtime `2026-09-15 10:40:40 UTC` and size 121,728,584
bytes. It differs from the active file and is a possible baseline, but neither
its functionality nor the cleanliness of its saved terminal/account state is
verified. The image can contain account information and must not be published
or tested with broker network access or production mounts. A user-run offline
probe of this original image was restricted to 768 MiB, 0.75 CPU and 128 PIDs;
its peer RPyC client was also resource-limited and joined the loopback-only
network. Docker reported the requested restrictions were set. After 40 seconds,
`xdotool` counted two visible terminal-class windows, but an RPyC connection to
port 18812 returned `ConnectionRefusedError`. The test does not establish what
the windows displayed or whether Wine/the terminal was healthy; the test
container was stopped, and production remained stopped. The user supplied its
saved logs: Docker reported `OOMKilled=false`, and `bridge.log` showed the
PyInstaller embedded Python failing `init_sys_streams` with `[WinError 6]
Invalid handle`. The test launched the bridge with stdout/stderr redirected
to a file; Wine/Python invalid-handle failures under redirection are reported
upstream (https://forum.winehq.org/viewtopic.php?t=33992). This makes the
harness itself a plausible cause of the lab bridge failure, not proof that the
older image is broken. A subsequent PTY/no-file-redirection retry reused the
stopped lab container; its display check failed (`Failed creating new xdo
instance`), so it stopped before launching or checking the PTY bridge. The
user later supplied Xvfb's saved log: it reported `Server is already active
for display 88` and referred to `/tmp/.X88-lock`. The retry reused a stopped
lab container and did not test the bridge; this is a test-display failure,
not proof of a production or broker problem. A subsequent user-run fresh
container `scalper-pty-test-1796581648-19627` used the original image offline,
with 768 MiB, 0.75 CPU and 128 PIDs, no production mounts, and a PTY instead
of bridge output redirection. Its display check succeeded, and its isolated
RPyC client reported `Basic RPyC ping: OK` and `Classic RPyC connection: OK`.
The test container was stopped. This supports the harness explanation for the
previous bridge refusal but does not prove it; it does not demonstrate MT5
initialization, login, terminal health, absence of a debugger dialog, or safe
production recovery/rollback. A screenshot from the earlier offline test
(the one with redirected bridge output, not the later PTY test) shows the
terminal UI and a login dialog with a masked password and save-password
selected. The terminal journal explicitly warns that Wine 9.0 is unstable and
unsupported and requests Wine 10.0 or later; it also shows an authorization
failure attributed to `MQL5.community`, not necessarily the broker login. This
is direct evidence of a compatibility warning in the older image, not proof
of the production debugger-dialog cause, of a failed broker login, or that any
particular newer Wine version works. The screenshot may contain account data;
it is not stored in the repository.

The user later confirmed the stopped PTY lab's copied bridge executable at
`/opt/wineprefix/drive_c/mt5server.exe` has SHA-256
`eda5129716a28450e112856bac627d764198cadf5ca2243c108f6b5a4af60b19`.
`tools/mt5_offline_bridge_lab.sh` is a **draft, not yet run on Docker**:
its intended test combines that bridge with the fresh Debian installation in
an offline lab, probes bounded RPyC and portable MT5 initialization, and calls
no order API. Its client image must be identified and reviewed first. It copies
an entire installer-created lab directory, which may contain locally created
account data; never publish the copied files or private logs. No credentials
are supplied, but initialization may read saved local state; offline isolation
is essential and must be confirmed, not assumed. The helper checks the stopped
production container and bots, source hashes, resource limits and Docker
configuration; these checks cannot prevent concurrent restarts or prove an
image's contents are clean. Only early fail-closed paths and embedded syntax
have hermetic tests (`tests/test_mt5_offline_bridge_lab.py`); actual Docker,
Wine, bridge CLI behavior and initialization are unverified. A user-run offline,
read-only client probe of the Debian Wine lab image reported that `python3` was
not present; that image cannot currently serve as the Python RPyC client. A
second user-run offline, read-only probe of `scalper-bridge-test:1796578651-28524`
(image ID prefix `cdd709b09ec0`) found Python with RPyC 6.0.2 and successfully
imported `SlaveService`; image volumes and environment-name checks passed.
This image is a client candidate only, not a replacement terminal. Neither
probe says anything about Windows bridge or terminal compatibility. The first
integration attempt on `scalping` stopped safely in preflight: both bot units were
reported failed and the production and two source containers passed the
stopped checks; available RAM was 5,977 MiB, swap used 36 MiB, and Docker
storage free 3,654 MiB, below the helper's 4 GiB minimum. It stopped before
source hash verification or lab creation. Do not lower the storage guard or
remove production or preserved lab state to force the test. A subsequent
user-provided `docker system df` reported 12.96 GB of stopped-container writable
layers and described all of it as reclaimable; that is not evidence that its
contents are disposable. The retained Debian offline source showed 2.12 GB,
the Debian installer lab 2.42 GB and the Debian build lab 2.7 GB of writable
layers (`docker ps -a --size`, Docker's displayed decimal units). The aggregate
build cache was 1.184 GB but only 12.29 kB was reported reclaimable. The user
confirmed Docker's root is on the container's ext4 root filesystem, then
increased its Proxmox allocation. Their subsequent `df -h` displayed a 34G
filesystem with 7.4G available. A subsequent user-run helper checked the
executable hashes and offline lab/client restrictions, launched the lab, and
reported basic RPyC ping OK. The client printed `CLASSIC_SERVICE_CONNECT: OK`
then `AttributeError` before importing MetaTrader5; it did not initialize MT5.
Its saved server log and stopped containers `scalper-bridge-lab-iVL1Xz` and
`scalper-bridge-client-iVL1Xz` remain private. This is a diagnostic harness
error: the client selected `rpyc.core.service.SlaveService`, which does not
install `conn.modules`; in RPyC 6.0.2 `rpyc.classic` aliases the distinct
`ClassicService` under that name. The apparent classic connect marker did not
prove the module handshake. The helper now uses `ClassicService`, labels the
failing step without exposing exception text, and has a fake-client regression
test. A local loopback RPyC 6.0.2 test with a fake MetaTrader5 module reached
initialization; this tests the harness, not Wine, the copied Windows bridge or
the real terminal. The user then ran the corrected helper in fresh offline
lab `scalper-bridge-lab-jMoNPP` with client
`scalper-bridge-client-jMoNPP`. Host and source-hash preflights and the lab
and client restriction checks passed, basic RPyC ping and classic connection
succeeded, and `MetaTrader5` imported. `initialize` returned false with error
`-10005`; the official error table describes this as an internal timeout
(https://www.mql5.com/en/docs/python_metatrader5/mt5lasterror_py). The
helper used a 10-second initialization timeout and a 15-second RPyC request
timeout. This is a failed offline MT5 initialization, not proof of a broken
broker login or a diagnosed Wine/terminal issue. Account-free offline MT5
initialization has also been reported to time out in another setup
(https://www.mql5.com/en/forum/519788); that anecdote does not identify this
lab's cause or establish what account or network conditions are required.
No credentials were supplied and no order API was called; the copied lab
folder may contain locally created account data. The script saved its private
server log at `/tmp/scalper-bridge-lab.jMoNPP/server.log` and attempted to
stop both lab containers. A subsequent user-run inspection found both stopped
and `OOMKilled=false`; a private-log summary found no `debugger` mention and
zero `err:` lines. Those observations do not exclude a GUI dialog, an unlogged
terminal/IPC problem or a slow startup. The lab's 10-second initialization
timeout is shorter than the documented 60-second default
(https://www.mql5.com/en/docs/python_metatrader5/mt5initialize_py), but neither
raising it nor authentication is a proven fix. Avoid repeatedly creating
large lab containers without a distinct hypothesis. The user has since chosen
the Gold-style manual login direction; do not supply production credentials or
start a broker-connected test automatically. The user subsequently directed deletion of
the lab containers and images, as recorded below; preserve production `mt5`
and any remaining private logs. On this checkout the full smoke gate has intermittently reported a Gold-route
failure; in the latest run, an individual rerun also failed the real-clock
forming-minute assertion near a minute boundary, then passed individually and
in a full 38-check rerun, without changing tests. The failure remains a test
stability concern; this does not establish a live-feed failure. Plan validation
passed. No production cutover has been authorized by the
existence of the helper.
Upstream's current Docker launcher uses `--host` and `--port`
(https://github.com/lucas-campagna/mt5linux/blob/main/docker/src/mt5.sh),
but that does not establish the copied binary's exact version or compatibility.

The dialog is consistent with a *possible* Wine/MT5 compatibility issue, not
proof. One [user report](https://www.mql5.com/en/blogs/post/782401) describes
specific MT5 builds failing on Wine 9.22 through 10.2 and working on 11.6 in a
different environment; other reports differ. [Alpine's edge package listing](https://pkgs.alpinelinux.org/package/edge/community/x86_64/wine)
showed Wine 11.21-r0 on 2026-12-06, but edge packages and dependencies change;
this is not a tested upgrade instruction.

## Safety boundaries

- Both books remain `FORWARD_TEST`, NO-GO for LIVE. No parameter, service-unit,
  spread gate, account mode or trading-mode change is authorized by this plan.
- The current `mt5` container is the shared bridge. Its writable layer may
  contain saved accounts, terminal data and configuration, even with no mounted
  volumes. Do not remove or recreate it or use `docker compose down`. A restart
  retains the writable layer, but the host boot already failed to fix the issue.
- The patched image has local fixes not in the upstream image; see
  `docs/archive/HANDOFF_2026-10-07.md` §4. Preserve both current image and
  container. Do not overwrite their tags, prune Docker, or upgrade Wine inside
  the active container. Do not push a container snapshot: it may contain secrets.
- Check broker positions again immediately before any disruptive action; the
  earlier no-position observation can become stale. Never ask for or record
  credentials. Avoid publicly exposed RPyC or noVNC ports.

## Gold repository comparison and manual-login path

At the user's direction, the separate public `shashidaren/gold-trading-bot`
repository was inspected read-only at main commit
`f01a084321eca9a96f550bf655cbad680602f591`; the `metatrade` host was not
modified. Its archived `archive/wine_mt5_setup.md` describes a one-time GUI
broker login over VNC, preferably using a broker investor password, followed by
tests against the logged-in terminal. Its current `deploy/mt5feed.service` and
`tools/mt5_feed.py` run Windows Python and MetaTrader5 inside the **same Wine
prefix** as the logged-in terminal and write closed GOLD candles to a local
file. The current `deploy/mt5quotes.service` and `tools/mt5_quotes.py` use the
same model for quotes. They are not the `scalper` RPyC deployment; the existing
scalper engine expects the `mt5_bridge.py` API, and BTC's viewer uses public
feeds. Do not copy or deploy those units to either host unreviewed. The gold
feed script logs an account identifier, so do not share its raw logs.

The archived gold instructions claim login is always required for initialization;
treat that as a setup note, not proof of the `-10005` cause. They also use an
unauthenticated VNC listener on all interfaces; **do not repeat that exposure**.
The user's requested direction is to prepare the fresh `scalping` terminal for
manual login via a secured private GUI, keeping the original stopped container
and both bots unchanged. The user has now asked to delete all of the assistant's
lab-test Docker containers and images to free space and to follow the Gold
workflow directly. The user ran the explicit cleanup and reported removal of
all 19 named lab containers and the four named lab images, with 23G available
afterward. The isolated MT5 installation was removed with the lab containers,
so a fresh terminal must be installed again. The user reported `scalping` runs
Debian 12 (bookworm) and `wine`, `Xvfb`, and `x11vnc` were not installed on the
host. The cleanup checked the production container and image IDs before removal;
it did not prune Docker or remove them. Following the user-requested Gold-style
host setup, the user installed WineHQ stable and the Xvfb, x11vnc and xauth
packages on `scalping`; output reported `wine-11.0` and executable paths for
all three GUI tools. This added the WineHQ apt source and i386 architecture to
that host. The user then ran a manual GUI setup with a separate unprivileged
`scalper-mt5` user, Wine prefix and Xauthority; it verified the previously
downloaded installer hash, created a private VNC password, reported VNC ready
on host loopback port 15900 and attempted to launch the installer. The
password, Wine prefix and GUI logs must remain private. VNC access requires an
SSH tunnel. The user subsequently reported completing the MT5 installation
via VNC, and later confirmed that MT5 is connected and the GOLD and BTCUSD
quotes are updating in Market Watch. The user subsequently installed Windows
Python 3.12.10 and reported successful installation of MetaTrader5 5.0.6231
and numpy 2.5.5 in the same Wine prefix. At 2026-12-06 21:51:59 UTC a
user-run Wine Python check initialized MT5 and reported `terminal.connected`
true, but `symbol_info_tick` returned `(-4, 'Terminal: Not found')` for both
`GOLD` and `BTCUSD`. The GUI observations do not resolve whether the API
attached to the intended terminal/account or whether these symbols need
selection or have other names. The user then added the symbols in the GUI,
and a repeated Wine Python check at `2026-12-06T21:54:38.697110Z` returned
connected=true and ticks for both: GOLD bid/ask 3794.33/3794.86, timestamp
`2026-12-04T23:57:59Z`, age +165399.7 s; BTCUSD 46584.35/46624.35,
timestamp `2026-12-06T23:54:36Z`, age -7197.3 s relative to the Wine Python
clock. The BTC timestamp is almost two hours in the future and must not be
assumed fresh or corrected by guesswork; investigate clock and time semantics.
The old GOLD tick could reflect market closure but that has not been verified.
A two-sample check at 21:59:12 and 21:59:27 UTC found host timezone `Etc/UTC`,
`NTPSynchronized=yes`, company XM Global Limited and a real account (exact
account identity and permissions are unverified). GOLD's tick remained
unchanged; BTCUSD changed from bid/ask 46511.75/46551.75 to
46513.35/46553.75 and the raw timestamp advanced by 12 s. Both BTCUSD ticks
were approximately two hours ahead of the host clock. The Gold repository's
`tools/mt5_quotes.py` describes server-time encoding and an empirically
estimated, potentially DST-changing offset; this observation is consistent
with +02:00 but does not independently establish historical/DST rules or
latency. Do not hard-code a correction as permanent. No order calls or bots
were started by these checks. This native-host setup is not a container sandbox,
and outbound access is not restricted. Never remove the production `mt5`
container, its image or writable state. Do not copy production credentials or `.env` into a
lab or place them in chat. Any network-enabled candidate must be separately
reviewed for outbound access and saved account data; a GUI terminal or RPyC
bridge is order-capable, so lack of order calls and investor credentials (if
supported by the broker) are safeguards, not proof of a security boundary.
Verify the terminal connection and GOLD/BTC quote timestamps using only
read-only calls before proposing any production cutover. A later Wine Python
API call found both symbols, but GOLD's timestamp was from Friday and BTCUSD's
was almost two hours ahead of the reported clock. No freshness or cutover has
been demonstrated.

## Staged recovery

1. **Design an isolated full test, not yet executed.** The user authorized a
   new Wine installation while explicitly ruling out live trading and wants
   MT5 broker price updates for both Bitcoin and Gold rather than reliance on
   Yahoo. The trading engines already use MT5, and the Gold dashboard route
   uses its read-only MT5 adapter; the BTC reference view and consensus currently
   use separate public BTC-USD feeds, so routing those views to broker candles
   requires separate implementation and verification. Broker prices and public
   spot prices are not interchangeable. Keep bots stopped during recovery and
   do not treat a connected account or terminal as inherently read-only; the
   initial lab stays offline and later connectivity must prohibit orders. The
   user asked to stop the Alpine investigation and build a fresh MetaTrader
   setup on `scalping`, not the separate `metatrade` host; preserve the existing
   container and do not read or disclose `.env`. A user-run separate Debian
   package build pulled `debian:trixie-slim` at digest
   `sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0`;
   the resource-limited networked package container
   `scalper-debian-build-1796586342-25240` reported Wine staging 11.21 packages
   being set up, then exited 2 when the assistant's double-quoted `dpkg-query`
   format expanded `${Package}` under `set -u`. Docker reported no OOM kill.
   A subsequent user-run read-only package-database check confirmed WineHQ
   staging, Wine staging and both amd64/i386 runtime packages are installed
   at `11.21~trixie-1` with no incomplete package records. It confirmed the
   WineHQ key and provisioning checkpoints and then committed the stopped
   container as `scalper-debian-wine-lab:verified-1796586714-33907`, ID
   `sha256:6e7e65b6231f1f9913c5efe216dffedea54104c466327a18873793b9719b37e1`,
   with an inert default command. The user subsequently tested that image in
   a fresh, networked, resource-limited lab
   `scalper-debian-mt5-1796586941-34049`, with no production mounts, published
   ports or supplied credentials. Wine 11.21 staging, wineboot and the bounded
   wineserver wait succeeded and `system.reg` was present. The installer
   returned 1, but `terminal64.exe` appeared during 120 seconds of observation;
   its reported SHA-256 was
   `b647454e42cdb56fb750738f2f1497577e71cf9dd9593ac37f500048b688e67f`.
   The bounded lab wineserver stop failed or timed out, Docker reported no OOM
   kill, and the container is stopped. A user-run filtered `docker diff` found
   all three `MT5/terminal64.exe`, `MT5/MetaEditor64.exe`, and
   `MT5/metatester64.exe` paths. The full test log contained no specific
   installer error beyond the recorded markers. Docker storage was down to
   5.6 GiB free on a 30 GiB filesystem; memory was 5.8 GiB available and swap
   use was 34 MiB. This demonstrates files were produced, not a complete or
   functional installation, safe shutdown, broker login, or bridge recovery.
   Do not prune or remove existing images or containers. Logs and screens are private under
   `/tmp/scalper-debian-mt5.KXlvYC`; the stopped lab must be preserved. The
   user reported that its 90-second screen capture was blank, which does not
   establish whether the installed terminal can start. Any follow-on test must
   use a separate no-network container, treat the installed folder as possibly
   sensitive (the installer had outbound access), and not use `.env` or the
   existing production container's state. The user then ran fresh offline lab
   `scalper-debian-offline-1796588228-35356`, copying the 342 MiB lab install
   into a fresh Wine prefix with no network or production mounts. Wineboot and
   the wineserver wait returned 0, the registry was present, and terminal
   launch was attempted; after 50 seconds a process count based on an exact
   Linux `comm` match for `terminal64.exe` was 0. The container shell exited 0
   and reported no OOM kill; neither check establishes terminal health. The
   user supplied the window tree: it listed numerous `terminal64.exe`-class
   windows, including a titled `MetaTrader 5 - Netting - EURUSD,H1` window.
   This is evidence an MT5-class window existed at inspection time, and means
   the process-name count cannot be treated as proof the terminal was absent.
   The user-supplied terminal log contained no explicit error. The saved
   screenshot at `/tmp/scalper-debian-offline.l1N3cF/screen.xwd` was then
   supplied by the user: it visibly shows the MT5 terminal with an open-account
   wizard, and no debugger dialog in that capture. This establishes that the
   new installation rendered an MT5 UI offline, not continued stability, broker
   login, current prices, bridge compatibility, or safe production recovery.
   The screenshot chart values are not evidence of live prices. The user
   requested inspecting the logs and comparing the working separate `metatrade`
   setup; comparisons there must remain read-only and must not disturb that host.
   Subsequent user-supplied host checks showed production `mt5` exited, both bot services
   `failed` (not running), 17 GiB free on Docker storage, 5.8 GiB available
   memory and negligible swap use. A corrected user-run inspection confirms
   both the patched image (`sha256:8a951c9c1e39ac2ee537e495f4b5820fcc5d5cdd44e2eb6e298a5379a655f54e`)
   and the earlier Wine test image (`sha256:3d097a6415682cc78089c7dc8802a6f7fc1feb3c50cb4820339d72f3d9569694`)
   exist for linux/amd64 and declare no volumes; this corrects the preceding
   inspection-template failure. Build a separate, versioned candidate with a
   newer Wine and a clean, separate Wine prefix, no copied
   account data, no bot services, and no production ports or volumes. The user
   downloaded the upstream Dockerfile's MT5 installer URL over HTTPS to a private
   directory: 23,501,768 bytes, SHA-256
   `0c915da849b27ac09d7900a6a07239eae492b1b5e247ea37cf8a634aaa01e10e`;
   an MZ header was present. The hash identifies the file, but is not an
   independently authenticated checksum. The user then ran it in a fresh,
   no-network container `scalper-clean-install-1796583241-21509`, using the
   Wine test image and a new prefix, with 1 GiB memory/swap limit, one CPU,
   128 PIDs, a PTY, and no mounts. The container exited 127, `OOMKilled=false`,
   and no terminal executable was found at the requested path. This does not
   identify the failure by itself. Its private log at
   `/tmp/scalper-clean-install.3zU1aq/installer.log` showed
   `/bin/sh: line 11: xdotool: not found`: the harness exited before launching
   the installer. The user then retrieved its Xvfb log, which contained xkb
   warnings explicitly described as non-fatal; this alone does not establish
   that Xvfb remained available. A fresh user-run retry
   `scalper-clean-retry-1796583421-21799` used the same offline/resource
   constraints and a new prefix; Xvfb's process and socket were observed,
   Wine reported 11.21, and the harness attempted to launch the installer.
   It exited 1, without an OOM kill or a terminal at the expected path. The
   user supplied the private log: after `INSTALLER_START` it showed only Mesa
   EGL warnings about DRI3 acceleration, without an explicit installer error.
   Neither an offline-download failure nor a Wine compatibility failure is
   established. A user-run filtered `docker diff` showed the copied installer
   and Wine setup-related system files, but no MT5 installation or `system.reg`
   entry in the matching output; this suggests incomplete prefix initialization
   but is not conclusive. User-run `docker cp` checks reported `system.reg` and
   `user.reg` absent or inaccessible. The test image's Alpine package database
   listed `wine 11.21-r0` and `xvfb 21.1.26-r0`, but no matching GnuTLS package.
   Missing TLS libraries are a candidate lab dependency issue, not a proven
   cause of prefix or installer failure. The user subsequently installed GnuTLS
   with a separate resource-limited package-only container (outbound network
   allowed for package retrieval; no production mounts or credentials, no MT5
   launch) and committed the stopped result as
   `scalper-wine-gnutls-lab:1796583680-22347`, ID
   `sha256:84d70f46de66b33f07ae2c1e5b89ccdaa39f502e5b28453c9b0075f77b33d157`.
   Its database reports `gnutls 3.8.14-r0`, `wine 11.21-r0`. The package
   container exited 0 without an OOM kill. A fresh offline test
   `scalper-gnutls-offline-1796583773-22617` used that image, a clean prefix,
   a PTY and 1 GiB/one CPU/128 PID limits. Its display process/socket check
   passed; `wineboot -u` returned 0, but the immediate check for a nonempty
   `system.reg` failed, so the harness did not run the installer and exited 1.
   Docker reported no OOM kill. The user-supplied log contained only DRI3
   acceleration warnings, no explicit Wine error; the screenshot showed an
   empty X display. The immediate registry check was a harness flaw: other
   Wine 11 users report `wineboot` returning before the background wineserver
   flushes registry files, and use a bounded `wineserver -w` before checking
   (https://github.com/panxuc/uur/pull/23). This is a plausible explanation
   supported by a fresh offline, resource-limited user-run test `scalper-wine-wait-1796584170-23112`: `wineboot -u` and the
   bounded `wineserver -w` both returned 0, after which `system.reg` was present.
   The installer was then invoked but exited 1, with no terminal executable at
   the requested path and no OOM kill. The installer failure is not yet
   diagnosed; the host saved `/tmp/scalper-wine-wait.yzpTAE/installer.log` and
   `screen.xwd` privately. User later reported the installer log had no
   explicit installer error, and at 2026-12-06 19:26:16 UTC production `mt5`
   was exited and both services were `failed`. MetaTrader's official installer
   documentation calls `mt5setup.exe` a web installer and states that most
   platform components download during installation
   (https://www.metatrader5.com/en/terminal/help/start_advanced/installation).
   Therefore a complete install should not be expected to succeed entirely
   offline; this does not prove why the observed invocation exited 1. Any
   network-enabled installation requires a separate clean test with explicit
   egress and account safeguards; no production credentials, mounts, ports or
   bots. The user approved such an isolated installation, informed that its
   outbound network access is not restricted to MetaQuotes and the installer
   may launch a terminal automatically. The user ran the approved networked
   test `scalper-web-install-1796585339-23799`: it used a fresh prefix, no
   production mounts or supplied account credentials, no published ports and
   1 GiB/one CPU/128 PID limits. Wineboot and bounded wineserver wait returned
   zero and `system.reg` was present; the installer exited 1, no terminal was
   found at the requested path, and Docker reported no OOM kill. Wine server
   shutdown was requested in the lab, whose container is stopped and preserved.
   The network-enabled failure means the earlier offline failure cannot be
   attributed solely to missing internet; the cause remains unknown. The host
   retained private `/tmp/scalper-web-install.QzSZwt/installer.log` and
   `screen.xwd`. The user provided the log: it contained only the previously
   observed Mesa DRI3 warnings, with no specific installer error. `file`
   identified the downloaded installer as PE32+ x86-64; a filtered `docker diff`
   showed no matching installed MT5 files. The harness requested wineserver
   shutdown immediately when the installer returned. A third-party MT5 project
   reports that this installer can return 1 even on a successful installation
   (https://github.com/elitekaycy/mt5-gateway/pull/112); immediate shutdown
   could have terminated a child prematurely, although no such child was
   observed here. A subsequent user-run network-enabled fresh lab
   `scalper-install-wait-1796585502-24400` used the same resource and account
   boundaries: Wineboot and wineserver wait returned 0, registry existed, and
   the installer returned 1. No terminal appeared at the requested path during
   the subsequent 120-second observation. The lab's bounded `wineserver -k`
   command failed or timed out; the stopped container reported no OOM kill.
   The user saved `/tmp/scalper-install-wait.M73QzY/installer.log` and two
   screen captures privately. The user supplied the full log; apart from the
   status markers it contained only the same Mesa DRI3 warnings, no specific
   installer error. A subsequent user-run filtered `docker diff` returned no
   matching terminal, MetaQuotes, MetaTrader, WebInstall or MT5 paths. The
   20-second screenshot has not yet been reported. The Wine-server shutdown
   result is a lead, not proof of a
   particular kernel, Wine, networking or seccomp cause. Do not
   weaken Docker/LXC security settings to work around it without evidence and
   explicit review. This is an
   unverified lab image, not a production candidate. Production was
   checked stopped before the tests. Keep the initial test
   off broker networks for the initial terminal/bridge startup tests. Do not
   install packages or run an unverified script in the existing container.
   Alpine edge and a change in base OS can affect library and server binary
   compatibility; pin sources and versions, record image identity, and test
   dependencies, the two documented startup patches, and MT5 server/RPyC
   compatibility. This checkout has no Docker runtime or `scalping` access.
   A user-run offline Wine 11.21 executable-only probe on `scalping` reached
   Wine first-run, but a Wine Mono Installer dialog was open and the window
   tree did not show MT5. The single copied executable and new prefix were
   insufficient to establish terminal startup or MT5/RPyC compatibility;
   this was not a complete candidate. Wine also logged that libgnutls was
   unavailable. The probe made no production changes. A second user-run
   offline retry disabled optional Mono/Gecko prompts in a fresh test prefix;
   it showed no windows and logged missing libgnutls and a Wine nested
   exception. MT5 startup was not verified. Neither single-executable probe
   identifies the production failure or establishes that newer Wine is a fix;
   a clean, complete installation and independently verified bridge are still
   necessary. The retry's DLL overrides are a lab variable, not a production
   recommendation. The user subsequently confirmed that the locally patched
   image contains the terminal and bridge executables but not `/app/mt5.tar.gz`.
   A third offline probe used a clean Wine 11.21 image with gnutls and an
   isolated copy of `mt5server.exe`: `wineboot -u` failed or timed out, the
   bridge produced no logged output and an RPyC client got connection refused.
   The test did not reach a functioning bridge and cannot diagnose production.
   The user subsequently read the stopped container's `wineboot.log` and
   `xvfb.log` after the host reboot: Wine reported a `loader_section` critical
   section wait and `winebth` setup failures before termination; Xvfb reported
   explicitly non-fatal xkb warnings. These are observations about the isolated
   test only, not proof of the cause of the production debugger dialog.
2. **Prove the candidate in isolation.** Require successful Wine and terminal
   startup without the dialog, a responsive bounded RPyC ping and classic
   handshake, and successful MT5 initialization. Initial no-network startup
   proves neither broker login nor the bot data path; the initial 10-second
   offline initialization timed out. The user identified their existing Gold
   workflow as manual GUI login first, followed by a Wine Python feed. Prepare
   a separately reviewed, secured GUI candidate and account-connected
   read-only verification; do not treat offline initialization as a proven
   prerequisite for manual GUI login. Keep bots stopped and call no order APIs.
   Do not share the production bridge, container, ports or `.env` with it.
3. **Only then prepare a reversible cutover.** Record the original container,
   image, state/backup method and rollback procedure privately on the host.
   Account for sensitive data in any snapshot. Verify current broker positions,
   protect the shared account and keep bots in paper mode. A cutover or service
   restart must not be represented as tested or safe until the actual candidate
   and rollback have been verified on the host.
4. **Verify recovery.** Check service state and journals, RPyC/MT5 connectivity,
   both engines' fresh `live_status` and heartbeat timestamps, and the
   `tools/check_data.py` integrity result. Service `active` or an open port alone
   is insufficient. Confirm both configs are still `FORWARD_TEST`. Recheck the
   readiness gate; successful recovery does not imply trading edge or LIVE
   readiness.

The timeout mismatch is separately confirmed but adjusting it cannot fix an
unresponsive bridge. Service-unit edits require an explicit user decision per
`AGENTS.md`; no unit changes are proposed as an incident workaround.
