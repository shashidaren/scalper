#!/usr/bin/env bash
# One-time, idempotent setup for a hands-off server:
#
#   bash scripts/install_autosync.sh            # install (or refresh) cron jobs
#   bash scripts/install_autosync.sh --uninstall
#   bash scripts/install_autosync.sh --status
#
# Installs two crontab lines for the current user, tagged so re-running
# replaces rather than duplicates them:
#
#   */15 * * * *  scripts/autosync.sh      — fetch/merge/commit/push, restart
#                                            the engine when bot files change
#   @reboot       scripts/restart_engine.sh — bring the bot back after a reboot
#
# Knobs are read from the environment at install time and baked into the
# cron lines: GOLD_BOT_PORT, GOLD_BOT_BALANCE, GOLD_BOT_AUTORUN,
# RESTART_ON_SYNC, GOLD_FEED / GOLD_FEED_SYMBOL / GOLD_FEED_INTERVAL,
# DATA_REFRESH, ENSURE_ENGINE, AUTOSYNC_MINUTES (default 15).
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TAG="# scalper-autosync"
EVERY="${AUTOSYNC_MINUTES:-15}"
ENV_PREFIX=""
for v in GOLD_BOT_PORT GOLD_BOT_BALANCE GOLD_BOT_AUTORUN RESTART_ON_SYNC GOLD_BOT_PYTHON \
         GOLD_FEED GOLD_FEED_SYMBOL GOLD_FEED_INTERVAL GOLD_BOT_CSV DATA_REFRESH ENSURE_ENGINE; do
  if [ -n "${!v:-}" ]; then
    ENV_PREFIX+="$v=$(printf '%q' "${!v}") "
  fi
done

current() { crontab -l 2>/dev/null || true; }
stripped() { current | grep -vF "$TAG" || true; }

case "${1:-install}" in
  --status|status)
    echo "repo: $REPO  (scripts resolve this from their own location)"
    if current | grep -qF "$TAG"; then
      echo "installed:"; current | grep -F "$TAG"
    else
      echo "not installed"
    fi
    if [ -f "$REPO/out/engine.pid" ]; then
      PID="$(tr -d '[:space:]' < "$REPO/out/engine.pid" 2>/dev/null || true)"
      if [[ "$PID" =~ ^[0-9]+$ ]] && kill -0 "$PID" 2>/dev/null; then
        echo "engine: running (pid $PID from engine.pid)"
      else
        echo "engine: not running (stale engine.pid=$PID)"
      fi
    elif pgrep -af 'python[0-9.]* -m gold_bot($| )' >/dev/null 2>&1; then
      pgrep -af 'python[0-9.]* -m gold_bot($| )'
    else
      echo "engine: not running"
    fi
    [ -f "$REPO/out/autosync.log" ] && { echo "last autosync lines:"; tail -n 5 "$REPO/out/autosync.log"; }
    exit 0 ;;
  --uninstall|uninstall)
    stripped | crontab -
    echo "removed scalper cron jobs"
    exit 0 ;;
  install|--install) ;;
  *) echo "usage: $0 [--status|--uninstall]"; exit 2 ;;
esac

command -v crontab >/dev/null 2>&1 || { echo "crontab not found — install cron first"; exit 1; }

# a checkout that moved/renamed (scalper -> scalper-app): warn about stale
# lines that point somewhere else and were not installed by this script
STALE="$(stripped | grep -E 'autosync\.sh|restart_engine\.sh' | grep -vF "$REPO" || true)"
if [ -n "$STALE" ]; then
  echo "WARNING: other cron lines run autosync/restart from a different path —"
  echo "         they are NOT managed by this script; remove them with 'crontab -e':"
  printf '         %s\n' "$STALE"
fi
command -v flock   >/dev/null 2>&1 || echo "WARNING: flock not found; autosync.sh needs it (util-linux)"
mkdir -p "$REPO/out"

QREPO="$(printf '%q' "$REPO")"
{
  stripped
  echo "*/$EVERY * * * * ${ENV_PREFIX}bash $QREPO/scripts/autosync.sh >> $QREPO/out/autosync.log 2>&1 $TAG"
  echo "@reboot sleep 20; ${ENV_PREFIX}bash $QREPO/scripts/restart_engine.sh >> $QREPO/out/engine.log 2>&1 $TAG"
} | crontab -

echo "installed for $(whoami):"
current | grep -F "$TAG"
echo
echo "logs: $REPO/out/autosync.log  $REPO/out/engine.log"
echo "run now: bash $REPO/scripts/autosync.sh && bash $REPO/scripts/restart_engine.sh"
