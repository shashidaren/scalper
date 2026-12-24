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
#
# Every real install also ships venv launcher templates such as
#   <install>\Lib\venv\scripts\nt\python.exe
# Running one of those directly fails with "No pyvenv.cfg file", and a bare
# `find ... | head -1` can pick it (or a venv's Scripts\python.exe stub that
# has no pyvenv.cfg beside it) ahead of the real interpreter. So validate
# each candidate instead of taking the first hit, best tier first:
#   0 = real install root (python.exe beside Lib\ or DLLs\), not in a venv
#   1 = any other python.exe outside a venv / Scripts launcher layout
#   2 = a venv Scripts\python.exe whose venv root carries a pyvenv.cfg
# Candidates under Lib\venv, a */scripts/nt/ template, WindowsApps, any
# other venv-shaped path, or a Scripts launcher with no pyvenv.cfg are
# skipped outright and never handed to wine. Within a tier the sorted
# (LC_ALL=C) first candidate wins, so the choice is deterministic instead
# of depending on filesystem traversal order.
PY=""
best_tier=3
while IFS= read -r cand; do
  [ -n "$cand" ] || continue
  lower="$(printf '%s' "$cand" | tr '[:upper:]' '[:lower:]')"
  dir="$(dirname -- "$cand")"
  dir_base="$(basename -- "$dir" | tr '[:upper:]' '[:lower:]')"

  # stdlib venv template tree shipped inside every real install
  case "$lower" in
    */lib/venv/*) continue ;;
  esac
  # venv launcher template (Lib\venv\scripts\nt\python.exe and copies)
  case "$lower" in
    */scripts/nt/python.exe) continue ;;
  esac
  # Microsoft Store stub, not a runnable interpreter
  case "/$lower/" in
    */windowsapps/*) continue ;;
  esac

  tier=1
  if [ "$dir_base" = "scripts" ]; then
    # Venv launcher: only usable when its venv root (the parent of
    # Scripts\) carries pyvenv.cfg. Without it the launcher dies with
    # "No pyvenv.cfg file", so skip it outright.
    if [ -f "$(dirname -- "$dir")/pyvenv.cfg" ]; then
      tier=2
    else
      continue
    fi
  else
    # Any remaining venv-shaped path is a copied launcher, not an install.
    case "/$lower/" in
      */venv/*) continue ;;
    esac
    # Real install root: the interpreter sits beside Lib\ / DLLs\.
    if [ -d "$dir/Lib" ] || [ -d "$dir/lib" ] || [ -d "$dir/DLLs" ] || [ -d "$dir/dlls" ]; then
      tier=0
    fi
  fi

  if [ "$tier" -lt "$best_tier" ]; then
    best_tier="$tier"
    PY="$cand"
  fi
done < <(find "$PREFIX/drive_c" -iname python.exe 2>/dev/null | LC_ALL=C sort)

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
