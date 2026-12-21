#!/usr/bin/env bash
# Pre-deploy gate. Run on the SERVER before and after any change lands.
#
#   bash scripts/preflight.sh              # sanity only
#   bash scripts/preflight.sh --network    # also probe the data feeds
#
# Exit 0 = safe to proceed. Exit 1 = do not trust results from this machine.
#
# Why a script and not a checklist: a checklist is a promise to remember.
# This re-derives the state of the actual box every time, so drift cannot
# accumulate silently across deployments.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 1
PY="${GOLD_BOT_PYTHON:-python3}"
ACTS_FILES="gold_bot/server.py gold_bot/consensus.py gold_bot/consensus_eval.py \
gold_bot/structure.py gold_bot/structure_eval.py gold_bot/guide.py \
gold_bot/live_guide.py gold_bot/alerts.py gold_bot/live_alerts.py \
gold_bot/notify.py gold_bot/engine.py gold_bot/levels.py gold_bot/sources.py \
gold_bot/london_zone.py gold_bot/london_zone_eval.py \
gold_bot/entries.py gold_bot/risk_estimate.py gold_bot/validate.py \
gold_bot/static/ui_helpers.js gold_bot/static/zone_visuals.js \
gold_bot/static/consensus.js gold_bot/static/trade_chart_helpers.js \
gold_bot/static/trade_chart.js"

echo "=== preflight $(date -u '+%Y-%m-%d %H:%M:%S UTC') ==="
echo "repo: $ROOT"

# 1. Record what we are about to check, so a later comparison is possible.
echo "commit: $(git -C "$ROOT" rev-parse --short HEAD 2>/dev/null || echo 'not a checkout')"
for f in $ACTS_FILES; do
  [ -f "$f" ] && printf '  %-28s %s\n' "$f" "$(sha1sum "$f" | cut -c1-12)"
done

# 2. Refuse to continue if the files changed while we were looking.
SNAP_BEFORE="$(cat $ACTS_FILES 2>/dev/null | sha1sum)"

# 3. The gate itself.
"$PY" -m gold_bot.selfcheck "$@"
RC=$?

# 4. Detect a mid-run edit (autosync / concurrent deploy).
SNAP_AFTER="$(cat $ACTS_FILES 2>/dev/null | sha1sum)"
if [ "$SNAP_BEFORE" != "$SNAP_AFTER" ]; then
  echo
  echo "WARNING: source files changed during the check."
  echo "         autosync or another deploy landed mid-run — re-run."
  RC=1
fi

echo
if [ $RC -eq 0 ]; then
  echo "preflight: OK — proceed."
else
  echo "preflight: FAILED — do not proceed."
fi
exit $RC
