#!/usr/bin/env bash
# Restart the gold scalping bot (used by autosync, or run by hand).
#
#   bash scripts/restart_engine.sh          # kill + relaunch on :8080
#
# Config (environment):
#   GOLD_BOT_PORT     port to bind            (default 8080)
#   GOLD_BOT_BALANCE  dummy balance on reset  (default 200)
#   RESTART_ON_SYNC   checked by autosync.sh, not here (default 1)
#
# Notes: the bot keeps no state on disk except data/trades.json (gitignored);
# a restart resets the in-memory ledger — balance back to $200, open position
# flattened, stats pane starts at 0W/0L. The trades file keeps appending.
set -u

PORT="${GOLD_BOT_PORT:-8080}"
BALANCE="${GOLD_BOT_BALANCE:-200}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="$ROOT/out/engine.log"
mkdir -p "$ROOT/out"
log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*" | tee -a "$LOG"; }

if pgrep -f 'python3 -m gold_bot' >/dev/null 2>&1; then
  log "stopping running gold_bot"
  pkill -f 'python3 -m gold_bot'
  sleep 2
  pkill -9 -f 'python3 -m gold_bot' 2>/dev/null || true
else
  log "no running gold_bot found — starting fresh"
fi

cd "$ROOT" || exit 1
log "starting gold_bot on port $PORT (balance $BALANCE)"
nohup setsid python3 -m gold_bot --port "$PORT" --balance "$BALANCE" >>"$LOG" 2>&1 &
sleep 4
if curl -fsS -m 5 "http://127.0.0.1:$PORT/api/state" >/dev/null 2>&1; then
  log "gold_bot healthy on :$PORT"
  exit 0
fi
log "WARNING: gold_bot did not answer on :$PORT after restart (see $LOG)"
exit 1
