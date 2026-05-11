#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# rotate-logs.sh — gzip orchestrator + audit JSONLs older than 7 days,
# delete gzipped ones older than 90 days. Idempotent; safe to cron.
#
# Run by hand for now: ./broker/scripts/rotate-logs.sh
# Add to cron (or launchd) once stable. Example daily cron entry at 03:30:
#   30 3 * * * /Users/reviewer/src/nostromo-observer/broker/scripts/rotate-logs.sh >/dev/null 2>&1
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DIRS=(
  "$REPO/reports/orchestrator"
  "$HOME/.observer-term-review"
)

GZIP_AFTER_DAYS=7
DELETE_AFTER_DAYS=90

gz_count=0
del_count=0

for dir in "${DIRS[@]}"; do
  [ -d "$dir" ] || continue
  # Gzip JSONLs older than the threshold.
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    [ -f "$f" ] || continue
    gzip -- "$f"
    gz_count=$((gz_count + 1))
  done < <(find "$dir" -type f \( -name '*.jsonl' -a ! -name '*.gz' \) -mtime "+$GZIP_AFTER_DAYS" 2>/dev/null)

  # Delete gzipped JSONLs older than the long threshold.
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    [ -f "$f" ] || continue
    rm -- "$f"
    del_count=$((del_count + 1))
  done < <(find "$dir" -type f -name '*.jsonl.gz' -mtime "+$DELETE_AFTER_DAYS" 2>/dev/null)
done

echo "rotation: gzipped=$gz_count deleted=$del_count"
