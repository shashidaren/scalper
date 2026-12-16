#!/usr/bin/env bash
# Autosync for the gold bot server — one cycle, safe to run every 15 min:
#
#   0. refresh data: append fresh bars to the CSV (scripts/refresh_data.sh;
#      DATA_REFRESH=0 or GOLD_FEED=off disables). The running bot hot-loads
#      new bars by itself — no restart, the ledger keeps going.
#   1. commit local work first (so a merge can never be blocked by it)
#   2. fetch origin/<current branch>
#   3. merge incoming commits ("pull" side)
#        - a real content conflict is NOT left wedged: local commits are
#          saved on a rescue branch (autosync-conflict-<ts>), the checkout
#          is reset to origin, and the log says so loudly. The server keeps
#          following GitHub; nothing is lost.
#   4. push if ahead ("push" side)
#   5. restart the engine if the merge pulled CODE (gold_bot/*.py, static/,
#      scripts/restart_engine.sh) — RESTART_ON_SYNC=0 disables. CSV changes
#      do NOT restart: the bot appends them live.
#   6. make sure the engine is up at all (probe /health; start it if not) —
#      ENSURE_ENGINE=0 disables
#
# Everything is skipped when there is nothing to do. A per-checkout lock
# keeps two cycles from overlapping. The repo is found from this file's
# location, so the folder can be called anything.
set -u

# Load the protected env file if the cron line did not already source it.
# Log any failure visibly instead of swallowing it silently.
if [ -f /etc/gold-scalper/mt5-bridge.env ]; then
  set -a
  # shellcheck disable=SC1091
  if ! . /etc/gold-scalper/mt5-bridge.env; then
    echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] WARNING: failed to source /etc/gold-scalper/mt5-bridge.env" >&2
  fi
  set +a
fi

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*"; }

BRANCH="$(git symbolic-ref --quiet --short HEAD 2>/dev/null || true)"
if [ -z "$BRANCH" ]; then
  log "ERROR: detached HEAD in $REPO — run 'git checkout main' once, then autosync works again"
  exit 1
fi
LOCK="${TMPDIR:-/tmp}/scalper-autosync-$(printf '%s' "$REPO" | cksum | cut -d' ' -f1).lock"
PORT="${GOLD_BOT_PORT:-8080}"
BOT_FILES='^(gold_bot/[^/]+\.py|gold_bot/static/|scripts/restart_engine\.sh$)'

# --- one cycle at a time ------------------------------------------------
exec 9>"$LOCK"
flock -n 9 || { log "another sync holds the lock — skipping"; exit 0; }

# a previous cycle died mid-merge? never build on top of that
if [ -f .git/MERGE_HEAD ]; then
  log "stale merge state found — aborting it"
  git merge --abort >/dev/null 2>&1 || true
fi

# --- 0. fresh bars (opt-in; live dashboard reads MT5 directly) -----------
if [ "${DATA_REFRESH:-0}" != "0" ]; then
  bash "$REPO/scripts/refresh_data.sh" || log "data refresh failed — bot keeps running on existing bars"
fi

# --- 1. commit tracked changes (never blind `git add -A`) ---------------
if [ -n "$(git status --porcelain)" ]; then
  if [ "${AUTOSYNC_STAGE_ALL:-0}" = "1" ]; then
    git add -A || { log "git add failed (index locked?) — retry next cycle"; exit 1; }
  else
    git add -u || { log "git add -u failed (index locked?) — retry next cycle"; exit 1; }
    if [ -f data/GOLD_M5.csv ]; then
      git add -- data/GOLD_M5.csv 2>/dev/null || true
    fi
  fi
  if ! git diff --cached --quiet; then
    if git commit -q -m "autosync: local changes $(date -u '+%Y-%m-%d %H:%M UTC')"; then
      log "committed local changes: $(git show --stat --format= HEAD | tail -1 | sed 's/^ *//')"
    else
      log "commit failed (index locked?) — retry next cycle"; exit 1
    fi
  else
    log "untracked files present but skipped (set AUTOSYNC_STAGE_ALL=1 to stage them)"
  fi
fi

# --- 2./3. fetch + merge -------------------------------------------------
NEED_RESTART=0
REMOTE_EXISTS=1
git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1
rc=$?
if [ "$rc" -eq 2 ]; then
  REMOTE_EXISTS=0
  log "remote branch $BRANCH does not exist yet — first push will create it"
elif [ "$rc" -ne 0 ]; then
  log "cannot reach origin — skipping sync (engine check still runs)"
elif ! git fetch -q origin "$BRANCH"; then
  log "fetch failed — skipping sync (engine check still runs)"
else
  BEHIND=$(git rev-list --count "HEAD..origin/$BRANCH")
  if [ "$BEHIND" -gt 0 ]; then
    PRE_MERGE="$(git rev-parse HEAD)"
    log "merging $BEHIND incoming commit(s) from origin/$BRANCH"
    if git merge -q --no-edit "origin/$BRANCH" >/dev/null 2>&1; then
      :
    else
      git merge --abort >/dev/null 2>&1 || true
      RESCUE="autosync-conflict-$(date -u '+%Y%m%d-%H%M%S')"
      git branch "$RESCUE" "$PRE_MERGE"
      git reset -q --hard "origin/$BRANCH"
      log "CONFLICT with origin/$BRANCH — local commits kept on branch '$RESCUE', checkout reset to origin so the server keeps following GitHub. Inspect with: git log main..$RESCUE"
    fi
    CHANGED="$(git diff --name-only "$PRE_MERGE" HEAD)"
    if printf '%s\n' "$CHANGED" | grep -qE "$BOT_FILES"; then
      NEED_RESTART=1
      log "bot-relevant files changed ($(printf '%s' "$CHANGED" | tr '\n' ' ' | cut -c1-160))"
    else
      log "no bot-relevant files in merge — engine left running"
    fi
  fi

  # --- 4. push only if ahead ------------------------------------------
  AHEAD=$(git rev-list --count "origin/$BRANCH..HEAD")
  if [ "$AHEAD" -gt 0 ]; then
    if git push -q -u origin "$BRANCH" 2>/dev/null; then
      log "pushed $AHEAD commit(s) to origin/$BRANCH"
    else
      log "push rejected (someone pushed meanwhile) — will merge and push next cycle"
    fi
  elif [ "$BEHIND" -eq 0 ]; then
    log "in sync — nothing to do"
  fi
fi
if [ "$REMOTE_EXISTS" -eq 0 ]; then
  git push -q -u origin "$BRANCH" 2>/dev/null && log "created origin/$BRANCH" \
    || log "could not create origin/$BRANCH — check the remote URL / SSH key"
fi

# --- 5./6. engine ---------------------------------------------------------
engine_up() { curl -fsS -m 3 "http://127.0.0.1:$PORT/health" >/dev/null 2>&1; }

if [ "$NEED_RESTART" -eq 1 ]; then
  if [ "${RESTART_ON_SYNC:-1}" = "0" ]; then
    log "RESTART_ON_SYNC=0 — engine NOT restarted; it is running old code until you restart it"
  else
    log "restarting engine"
    RESTART_ON_SYNC=0 bash "$REPO/scripts/restart_engine.sh" 9>&- \
      || log "WARNING: engine restart failed — see out/engine.log"
  fi
elif [ "${ENSURE_ENGINE:-1}" != "0" ] && ! engine_up; then
  log "engine not answering on :$PORT — starting it"
  RESTART_ON_SYNC=0 bash "$REPO/scripts/restart_engine.sh" 9>&- \
    || log "WARNING: engine start failed — see out/engine.log"
fi
exit 0
