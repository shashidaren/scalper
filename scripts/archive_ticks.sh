#!/usr/bin/env bash
# Archive the EA's tick exports out of the MT5 terminal folder.
#
#   bash scripts/archive_ticks.sh [--dry-run]
#
# Why: the EA writes rolling tick files into the terminal's Common/Files
# directory and overwrites them. Those files are the only record of *observed*
# spreads, so losing them means losing the only evidence source the CHoCH
# research screen has. This copies them, once, into
# `data/research_capture/ticks/<UTC date>/` (gitignored) and never deletes or
# modifies the originals.
#
# Config (environment):
#   GOLD_MT5_FILES   terminal Common/Files directory
#                    (default: the Wine path used on the bot host)
#   GOLD_TICK_ARCHIVE  where to archive
#                    (default: data/research_capture/ticks)
#
# Re-running is cheap and safe: a file is skipped when a byte-identical copy is
# already archived on an earlier day. The manifest (manifest.tsv) records every
# archived file with its size and sha256 so a later reader can prove which
# bytes the research CSV was built from.
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SOURCE="${GOLD_MT5_FILES:-/root/.mt5/drive_c/users/root/AppData/Roaming/MetaQuotes/Terminal/Common/Files}"
ARCHIVE="${GOLD_TICK_ARCHIVE:-$ROOT/data/research_capture/ticks}"
STAMP="$(date -u +%Y-%m-%d)"
DEST="$ARCHIVE/$STAMP"
MANIFEST="$ARCHIVE/manifest.tsv"
DRY=0
[ "${1:-}" = "--dry-run" ] && DRY=1

log() { echo "[$(date -u '+%Y-%m-%d %H:%M:%S UTC')] archive_ticks: $*"; }

if [ ! -d "$SOURCE" ]; then
  log "source directory not found: $SOURCE"
  log "set GOLD_MT5_FILES to the terminal's Common/Files on this host"
  exit 1
fi

shopt -s nullglob
FILES=("$SOURCE"/*.csv)
shopt -u nullglob
if [ ${#FILES[@]} -eq 0 ]; then
  log "no CSV files in $SOURCE — nothing to archive"
  exit 0
fi

if [ "$DRY" -eq 0 ]; then
  mkdir -p "$DEST" || { log "cannot create $DEST"; exit 1; }
  [ -f "$MANIFEST" ] || printf 'archived_utc\tsha256\tbytes\tsource\tcopy\n' > "$MANIFEST"
fi

copied=0
skipped=0
for src in "${FILES[@]}"; do
  name="$(basename "$src")"
  size="$(stat -c %s "$src" 2>/dev/null || echo 0)"
  sum="$(sha256sum "$src" 2>/dev/null | cut -d' ' -f1)"
  if [ -z "$sum" ]; then
    log "skip (unreadable): $name"; skipped=$((skipped + 1)); continue
  fi
  # Already archived anywhere? Same bytes under any date is the same evidence.
  if [ -f "$MANIFEST" ] && cut -f2 "$MANIFEST" | grep -qx "$sum"; then
    log "skip (already archived): $name"
    skipped=$((skipped + 1))
    continue
  fi
  target="$DEST/$name"
  if [ "$DRY" -eq 1 ]; then
    log "would copy $name ($size bytes) -> $target"
    copied=$((copied + 1))
    continue
  fi
  if cp -p "$src" "$target"; then
    printf '%s\t%s\t%s\t%s\t%s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" \
      "$sum" "$size" "$src" "$target" >> "$MANIFEST"
    log "copied $name ($size bytes)"
    copied=$((copied + 1))
  else
    log "FAILED to copy $name"
  fi
done

log "done: $copied copied, $skipped skipped, destination $DEST"
if [ "$DRY" -eq 0 ] && [ -d "$ARCHIVE" ]; then
  days="$(find "$ARCHIVE" -mindepth 1 -maxdepth 1 -type d | wc -l)"
  total="$(du -sh "$ARCHIVE" 2>/dev/null | cut -f1)"
  log "archive holds $days day(s), $total"
  log "rebuild research bars with:"
  log "  python3 -m gold_bot.tick_import $ARCHIVE/*/*.csv --server-offset-minutes 120 \\"
  log "      --output data/GOLD_M5_TICKS.csv --force"
fi
