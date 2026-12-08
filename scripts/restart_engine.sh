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
#   RESTART_ON_SYNC   checked by autosync.sh, not here (default 1)
#
# Notes: the live guide is read-only. The legacy CSV simulator is disabled by
# default; set GOLD_BOT_AUTORUN=1 only when intentionally running that tool.
set -u

if [ -f /etc/gold-scalper/mt5-bridge.env ]; then
  set -a
  . /etc/gold-scalper/mt5-bridge.env
  set +a
fi

PORT="${GOLD_BOT_PORT:-8080}"
BALANCE="${GOLD_BOT_BALANCE:-200}"
PY="${GOLD_BOT_PYTHON:-python3}"
AUTORUN="${GOLD_BOT_AUTORUN:-0}"
# matches "python3 -m gold_bot", "python -m gold_bot", "/usr/bin/python3.12 -m gold_bot"
PATTERN='python[0-9.]* -m gold_bot'
# the gold_bot's own cmdline is the only thing that must match: exclude ourselves
PGREP() { pgrep -f "$PATTERN" | grep -vx "$$" ; }
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$ROOT/out/engine.log"
mkdir -p "$ROOT/out"
log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*" | tee -a "$LOG"; }

if PGREP >/dev/null 2>&1; then
  log "stopping running gold_bot (pids: $(PGREP | tr '\n' ' '))"
  pkill -f "$PATTERN"
  sleep 2
  pkill -9 -f "$PATTERN" 2>/dev/null || true
else
  log "no running gold_bot found — starting fresh"
fi

cd "$ROOT" || exit 1
EXTRA=()
[ "$AUTORUN" = "1" ] && EXTRA+=(--autorun)
log "starting gold_bot on port $PORT (balance $BALANCE, autorun $AUTORUN, $PY)"
# 9>&- : never inherit autosync's lock fd — a long-lived bot holding it
# would make every later autosync cycle think another sync is running.
nohup setsid "$PY" -m gold_bot --port "$PORT" --balance "$BALANCE" "${EXTRA[@]}" >>"$LOG" 2>&1 9>&- </dev/null &
for _ in 1 2 3 4 5 6 7 8 9 10; do
  sleep 1
  if H="$(curl -fsS -m 3 "http://127.0.0.1:$PORT/health" 2>/dev/null)"; then
    log "gold_bot healthy on :$PORT  $H"
    exit 0
  fi
done
log "WARNING: gold_bot did not answer on :$PORT after restart (see $LOG)"
exit 1
