#!/usr/bin/env bash
# Autosync for shashidaren/scalper — one cycle:
#
#   1. fetch origin/<current branch>
#   2. merge any incoming commits ("pull" side)
#   3. commit local work if there is any (respects .gitignore)
#   4. push if we are ahead ("push" side) — only then
#   5. if the merge pulled bot-relevant files (gold_bot/, data/*.csv,
#      scripts/restart_engine.sh), restart the engine via
#      scripts/restart_engine.sh — set RESTART_ON_SYNC=0 to disable
#
# Everything is skipped when there is nothing to do, so a 15-minute loop
# around this script only touches the server when needed. Safe to run by
# hand at any time; a lock keeps two cycles from overlapping.
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 1

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
LOCK="${TMPDIR:-/tmp}/scalper-autosync-$(printf '%s' "$REPO" | cksum | cut -d' ' -f1).lock"   # per checkout

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] $*"; }

# --- one cycle at a time ------------------------------------------------
exec 9>"$LOCK"
flock -n 9 || { log "another sync holds the lock — skipping"; exit 0; }

# --- 1. talk to the server --------------------------------------------
REMOTE_EXISTS=1
git ls-remote --exit-code --heads origin "$BRANCH" >/dev/null 2>&1
rc=$?
if [ "$rc" -eq 2 ]; then
  REMOTE_EXISTS=0
  log "remote branch $BRANCH does not exist yet — first push will create it"
elif [ "$rc" -ne 0 ]; then
  log "cannot reach origin — skipping this cycle"
  exit 1
elif ! git fetch origin "$BRANCH"; then
  log "fetch failed — skipping this cycle"
  exit 1
else
  BEHIND=$(git rev-list --count "HEAD..origin/$BRANCH")
  if [ "$BEHIND" -gt 0 ]; then
    PRE_MERGE="$(git rev-parse HEAD)"
    log "merging $BEHIND incoming commit(s) from origin/$BRANCH"
    if ! git merge --no-edit "origin/$BRANCH"; then
      log "CONFLICT merging origin/$BRANCH — merge aborted, resolve by hand"
      git merge --abort >/dev/null 2>&1 || true
      exit 1
    fi
    # --- 5. restart the engine if the merge pulled bot-relevant files ---
    if [ "${RESTART_ON_SYNC:-1}" != "0" ]; then
      CHANGED="$(git diff --name-only "$PRE_MERGE" HEAD)"
      if printf '%s\n' "$CHANGED" | grep -qE '^(gold_bot/|data/.*\.csv|scripts/restart_engine\.sh)'; then
        log "merge pulled bot-relevant files ($(printf '%s' "$CHANGED" | tr '\n' ' ' | cut -c1-160)) — restarting engine"
        RESTART_ON_SYNC=0 bash "$REPO/scripts/restart_engine.sh" || \
          log "WARNING: engine restart failed — bot may be down until next manual restart"
      else
        log "no bot-relevant files in merge — engine left running"
      fi
    else
      log "RESTART_ON_SYNC=0 — engine left running"
    fi
  fi
fi

# --- 2. commit local work, if any --------------------------------------
if [ -n "$(git status --porcelain)" ]; then
  git add -A || { log "git add failed (index locked?) — retry next cycle"; exit 1; }
  git commit -m "autosync: local changes $(date -u '+%Y-%m-%d %H:%M UTC')" \
    || { log "commit failed (index locked?) — retry next cycle"; exit 1; }
  log "committed local changes"
fi

# --- 3. push only if ahead ---------------------------------------------
if [ "$REMOTE_EXISTS" -eq 1 ]; then
  AHEAD=$(git rev-list --count "origin/$BRANCH..HEAD")
else
  AHEAD=$(git rev-list --count "origin/main..HEAD" 2>/dev/null || echo 1)
fi
if [ "$AHEAD" -eq 0 ]; then
  log "in sync — nothing to push"
  exit 0
fi

if git push -u origin "$BRANCH"; then
  log "pushed $AHEAD commit(s) to origin/$BRANCH"
  exit 0
fi

# push raced with another writer: merge their work and retry once
log "push rejected — merging remote work and retrying"
git fetch origin "$BRANCH" \
  && git merge --no-edit "origin/$BRANCH" \
  && git push -u origin "$BRANCH" \
  && { log "pushed after merge"; exit 0; }

log "push still failing — will retry next cycle"
exit 1
