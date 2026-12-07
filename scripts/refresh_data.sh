#!/usr/bin/env bash
# Pull fresh gold bars and append them to the bot's CSV (history is kept,
# only newer bars are added). Run by autosync every cycle; safe by hand.
#
#   bash scripts/refresh_data.sh
#
# Config (environment):
#   GOLD_FEED           yahoo | stooq | off      (default yahoo)
#   GOLD_FEED_SYMBOL    Yahoo: GC=F (COMEX, has volume) or XAUUSD=X (spot, no
#                       volume) · Stooq: xauusd   (default: source default)
#   GOLD_FEED_INTERVAL  Yahoo 5m · Stooq m5       (default: source default)
#   GOLD_BOT_CSV        file the bot replays      (default data/GOLD_M5.csv)
#   GOLD_BOT_PYTHON     interpreter               (default python3)
#
# The merge REFUSES a feed that does not look like the same instrument as
# the existing file (median close differs > 0.3 % on overlapping bars), so
# a wrong symbol can never splice a price jump into the data. Then it says
# so in the log and the bot keeps running on what it has.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
FEED="${GOLD_FEED:-yahoo}"
CSV="${GOLD_BOT_CSV:-data/GOLD_M5.csv}"
PY="${GOLD_BOT_PYTHON:-python3}"
log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] refresh: $*"; }

if [ "$FEED" = "off" ] || [ "$FEED" = "0" ]; then
  log "GOLD_FEED=off — skipped"; exit 0
fi
ARGS=(--source "$FEED" --merge-into "$CSV")
[ -n "${GOLD_FEED_SYMBOL:-}" ] && ARGS+=(--symbol "$GOLD_FEED_SYMBOL")
[ -n "${GOLD_FEED_INTERVAL:-}" ] && ARGS+=(--interval "$GOLD_FEED_INTERVAL")

OUT="$("$PY" -m gold_bot.sources "${ARGS[@]}" 2>&1)"
rc=$?
if [ $rc -eq 0 ]; then
  log "$(printf '%s' "$OUT" | tail -1)"
else
  log "FAILED (rc=$rc): $(printf '%s' "$OUT" | tail -1)"
fi
exit $rc
