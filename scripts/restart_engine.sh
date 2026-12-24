#!/usr/bin/env bash
# Restart the GOLD live trade-guide dashboard (used by autosync, or run by hand).
#
#   bash scripts/restart_engine.sh          # kill + relaunch on :8080, no CSV backtest
#
# Config (environment):
#   GOLD_BOT_PORT     port to bind            (default 8080)
#   GOLD_BOT_BALANCE  dummy balance on reset  (default 200)
#   GOLD_BOT_PYTHON   interpreter             (default python3)
#   GOLD_BOT_AUTORUN  1 = run legacy CSV simulator at startup (default 0)
#   GOLD_SIGNALS      BUY/SELL NOW and Telegram buy/sell messages (default 1 here)
#   GOLD_PAPER        paper-trading bot, dummy money, no orders (default 1 here)
#   GOLD_NEW_HIGH     new-five-day-high buy, frozen lead — NOT a proven edge
#                     (default 1 here; it is journaled + paper-eligible only)
#   RESTART_ON_SYNC   checked by autosync.sh, not here (default 1)
#
# Notes: the live guide is read-only. The legacy CSV simulator is disabled by
# default; set GOLD_BOT_AUTORUN=1 only when intentionally running that tool.
set -u

if [ -f /etc/gold-scalper/mt5-bridge.env ]; then
  set -a
  # shellcheck disable=SC1091
  if ! . /etc/gold-scalper/mt5-bridge.env; then
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] ERROR: failed to source /etc/gold-scalper/mt5-bridge.env" >&2
    exit 1
  fi
  set +a
fi

PORT="${GOLD_BOT_PORT:-8080}"
BALANCE="${GOLD_BOT_BALANCE:-200}"
PY="${GOLD_BOT_PYTHON:-python3}"
AUTORUN="${GOLD_BOT_AUTORUN:-0}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# The owner asked for buy/sell signals and the paper-trading bot, for reference
# (2026-12-23). Neither has beaten random entries: docs/research-notes.md.
# The new five-day-high buy (GOLD_NEW_HIGH) is also a frozen lead, not a proven
# edge (2026-12-24) — same standing, same reference-only treatment.
# GOLD_SIGNALS=0, GOLD_PAPER=0 or GOLD_NEW_HIGH=0 in .env or the env file above
# turns one off.
for name in GOLD_SIGNALS GOLD_PAPER GOLD_NEW_HIGH; do
  if [ -z "${!name:-}" ] && ! grep -qs "^[[:space:]]*$name[[:space:]]*=" "$ROOT/.env"; then
    export "$name=1"
  fi
done

LOG="$ROOT/out/engine.log"
PIDFILE="$ROOT/out/engine.pid"
mkdir -p "$ROOT/out"
log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*" | tee -a "$LOG"; }

# Match ONLY the exact `python* -m gold_bot` server process belonging to this
# checkout and port (never CLI submodules like evaluate/selfcheck/notify or
# instances running in a different checkout or port).
is_our_engine() {
  local pid="$1"
  [ -r "/proc/$pid/cmdline" ] || return 1
  local cwd=""
  cwd="$(readlink -f "/proc/$pid/cwd" 2>/dev/null || true)"
  [ "$cwd" = "$ROOT" ] || return 1
  local args=()
  mapfile -d '' -t args < "/proc/$pid/cmdline" 2>/dev/null || return 1
  [ "${#args[@]}" -ge 3 ] || return 1
  [[ "$(basename "${args[0]}")" =~ ^python[0-9.]*$ ]] || return 1
  [ "${args[1]}" = "-m" ] && [ "${args[2]}" = "gold_bot" ] || return 1
  local proc_port="8080" i=3
  while [ "$i" -lt "${#args[@]}" ]; do
    if [ "${args[$i]}" = "--port" ] && [ $((i + 1)) -lt "${#args[@]}" ]; then
      proc_port="${args[$((i + 1))]}"
      break
    elif [[ "${args[$i]}" == --port=* ]]; then
      proc_port="${args[$i]#--port=}"
      break
    fi
    i=$((i + 1))
  done
  [ "$proc_port" = "$PORT" ]
}

find_engine_pids() {
  local seen="" pid
  if [ -f "$PIDFILE" ]; then
    pid="$(tr -d '[:space:]' < "$PIDFILE" 2>/dev/null || true)"
    if [[ "$pid" =~ ^[0-9]+$ ]] && [ "$pid" != "$$" ] && is_our_engine "$pid"; then
      echo "$pid"
      seen=" $pid "
    fi
  fi
  for pdir in /proc/[0-9]*; do
    pid="${pdir##*/}"
    [ "$pid" = "$$" ] && continue
    case "$seen" in *" $pid "*) continue ;; esac
    if is_our_engine "$pid"; then
      echo "$pid"
    fi
  done
}

PIDS="$(find_engine_pids | tr '\n' ' ' | sed 's/ *$//')"
if [ -n "$PIDS" ]; then
  log "stopping running gold_bot (pids: $PIDS)"
  for pid in $PIDS; do kill -TERM "$pid" 2>/dev/null || true; done
  for _ in 1 2 3 4 5; do
    sleep 1
    ALIVE=""
    for pid in $PIDS; do kill -0 "$pid" 2>/dev/null && ALIVE+="$pid "; done
    [ -z "$ALIVE" ] && break
  done
  for pid in $PIDS; do
    if kill -0 "$pid" 2>/dev/null && is_our_engine "$pid"; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done
else
  log "no running gold_bot found for $ROOT:$PORT — starting fresh"
fi
rm -f "$PIDFILE"

cd "$ROOT" || exit 1
EXTRA=()
[ "$AUTORUN" = "1" ] && EXTRA+=(--autorun)
log "starting gold_bot on port $PORT (balance $BALANCE, autorun $AUTORUN, $PY)"
# 9>&- : never inherit autosync's lock fd — a long-lived bot holding it
# would make every later autosync cycle think another sync is running.
nohup setsid "$PY" -m gold_bot --port "$PORT" --balance "$BALANCE" "${EXTRA[@]}" >>"$LOG" 2>&1 9>&- </dev/null &
ENGINE_PID=$!
echo "$ENGINE_PID" > "$PIDFILE"
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if H="$(curl -fsS -m 3 "http://127.0.0.1:$PORT/health" 2>/dev/null)"; then
    log "gold_bot healthy on :$PORT (pid $ENGINE_PID) $H"
    exit 0
  fi
done
log "WARNING: gold_bot did not answer on :$PORT after restart (see $LOG)"
exit 1
