#!/usr/bin/env bash
# Check that the server can run gold_bot under the MT5 Wine prefix.
# Read-only: it connects to MT5 and disconnects. It places no orders.
#
#   WINEPREFIX=/path/to/prefix bash scripts/check_wine_mt5.sh
#
# Run it while MT5 is open and logged in (VNC session, same user).
set -u
PREFIX="${WINEPREFIX:-$HOME/.wine}"
echo "WINEPREFIX=$PREFIX"

if ! command -v wine >/dev/null 2>&1; then
  echo "FAIL: wine is not on PATH"; exit 1
fi

# Windows Python is often installed below the user/Application Data directory,
# deeper than the old three-level search. Search the whole prefix so the check
# finds the interpreter used by the MT5 Wine installation.
PY="$(find "$PREFIX/drive_c" -iname python.exe 2>/dev/null | head -1)"
if [ -z "$PY" ]; then
  echo "FAIL: no Windows python.exe in the prefix."
  echo "      Install Python 3.11 (Windows amd64) with wine, then re-run this check."
  exit 1
fi
echo "python: $PY"

WINEPREFIX="$PREFIX" wine "$PY" -c "
import sys
print('python version', sys.version.split()[0])
try:
    import MetaTrader5 as mt5
except ImportError:
    print('FAIL: MetaTrader5 not installed. Run: wine python -m pip install MetaTrader5 pandas numpy')
    sys.exit(1)
print('MetaTrader5 package', mt5.__version__)
ok = mt5.initialize()
print('initialize()', ok, mt5.last_error())
if ok:
    info = mt5.terminal_info()
    print('terminal connected:', info.connected if info else None)
    mt5.shutdown()
else:
    print('FAIL: open MT5 in the VNC session, log in, then re-run.')
    sys.exit(1)
"
