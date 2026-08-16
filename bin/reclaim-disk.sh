#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reclaim-disk.sh — tick Step-0 disk guard for the NOSTROMO worker fleet.
#
# The 5 sampleproject clones' Rust `target/` dirs balloon during parallel builds
# (observed 2026-08-05: ~205 GB accumulated → the data volume hit 100% and the
# whole fleet — including the controller's own Bash tool — ENOSPC-wedged, unable
# even to write a task-output file). This guard runs every /tick: it checks the
# data volume and, at/above a threshold, reclaims space by deleting regeneratable
# `target/` dirs — LARGEST first, stopping as soon as usage drops back under the
# warn line — so it frees only as much as needed and interrupts the fewest
# in-flight builds. `target/` is always regeneratable (the next build recompiles
# cold); nothing else is ever touched.
#
# ~/.Trash is SURFACED, never auto-emptied (it is user data) — per the global
# disk-hygiene rule: on macOS, Finder routes deletes there and it can hide
# hundreds of GB that `du -h -d 2 ~` scans miss entirely.
#
# Thresholds (env-tunable): DISK_WARN_PCT (default 85), DISK_RECOVER_PCT (90).
# DRY_RUN=1 previews without deleting. Exit 0 ALWAYS (fire-and-forget; never
# blocks the tick).
set -uo pipefail

# Source the repo .env so DISK_WARN_PCT / DISK_RECOVER_PCT overrides take effect regardless of caller.
# The tick invokes this bare (no env export), so without this the .env thresholds were INERT — the
# guard kept firing at the default 90% and wiped in-flight builds mid-compile (guard-vs-build
# oscillation). Fixed 2026-08-06. Harmless if .env is absent.
_ENV="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)/.env"
[ -f "$_ENV" ] && { set -a; . "$_ENV" 2>/dev/null || true; set +a; }

WARN_PCT="${DISK_WARN_PCT:-85}"
RECOVER_PCT="${DISK_RECOVER_PCT:-90}"
DRY="${DRY_RUN:-0}"
# ALL SIX clones — sampleproject through sampleproject6. sampleproject6 was MISSED until
# 2026-08-14: it is not a live fleet pane, so its `backend/target` grew to 24 GB
# and the guard never touched it, then reported "pressure is ELSEWHERE" while a
# reclaimable 24 GB sat right there. Keep this list == every ~/src/sampleproject* clone.
CLONES=(sampleproject sampleproject2 sampleproject3 sampleproject4 sampleproject5 sampleproject6)

used_pct() { df -h "$HOME" | awk 'NR==2{gsub("%","",$5); print $5}'; }
avail()    { df -h "$HOME" | awk 'NR==2{print $4}'; }

U=$(used_pct)
[ -z "$U" ] && { echo "reclaim-disk: could not read df for \$HOME; skipping"; exit 0; }

# Healthy — stay silent so a clean tick prints nothing.
[ "$U" -lt "$WARN_PCT" ] && exit 0

TRASH=$(du -sh "$HOME/.Trash" 2>/dev/null | awk '{print $1}')

# WARN band: pressure building, not yet at the recover line. Alert only.
if [ "$U" -lt "$RECOVER_PCT" ]; then
  echo "reclaim-disk: WARN ${U}% used (avail $(avail)); ~/.Trash=${TRASH:-0}; no clean yet (recover at ${RECOVER_PCT}%)"
  exit 0
fi

echo "reclaim-disk: RECOVER ${U}% used (avail $(avail)) >= ${RECOVER_PCT}% — reclaiming rust target/ (regeneratable; in-flight builds on cleaned clones re-run cold)"

# Enumerate every clone's target dir with its size (KB) for largest-first order.
ROWS=()
for d in "${CLONES[@]}"; do
  for t in "$HOME/src/$d/backend/target" "$HOME/src/$d/target"; do
    [ -d "$t" ] || continue
    kb=$(du -sk "$t" 2>/dev/null | awk '{print $1}')
    [ -n "$kb" ] && ROWS+=("$kb|$t")
  done
done

if [ "${#ROWS[@]}" -eq 0 ]; then
  # No reclaimable target/ dirs — MEASURE the top non-target consumers so the operator
  # gets concrete numbers, not a vague "elsewhere" (2026-08-14: the real hog was 24 TM
  # local snapshots holding ~287 GB — invisible to a `du ~` scan).
  SNAPS=$(tmutil listlocalsnapshots / 2>/dev/null | grep -c com.apple)
  echo "reclaim-disk: no target/ dirs to clean — pressure is ELSEWHERE (${U}% used, avail $(avail))."
  echo "reclaim-disk:   TOP SUSPECT — ${SNAPS:-0} Time Machine LOCAL snapshots. On macOS these RETAIN deleted blocks, so clearing target/ frees NOTHING in df until they are thinned."
  echo "reclaim-disk:   reclaim (reversible; TM regenerates next backup):  sudo tmutil deletelocalsnapshots /"
  echo "reclaim-disk:   ⚠ APFS reclaims snapshot space ASYNCHRONOUSLY — the df IMMEDIATELY after the delete lags; re-measure after ~30-60s before concluding it did not help (2026-08-14: a same-second df showed only ~1 GB freed while ~287 GB was reclaiming)."
  echo "reclaim-disk:   other candidates per global CLAUDE.md: iOS sims (/Library/Developer/CoreSimulator), Docker.raw, ~/Library/Caches. ~/.Trash=${TRASH:-0}."
  exit 0
fi

cleaned=""
# Largest first; re-check df each pass and STOP once back under WARN.
while IFS='|' read -r kb path; do
  cur=$(used_pct)
  [ -n "$cur" ] && [ "$cur" -lt "$WARN_PCT" ] && break
  h=$(du -sh "$path" 2>/dev/null | awk '{print $1}')
  if [ "$DRY" = "1" ]; then
    echo "  DRY would rm $path ($h)"
  else
    rm -rf "$path" 2>/dev/null && cleaned="$cleaned ${path#$HOME/src/}($h)"
  fi
done < <(printf '%s\n' "${ROWS[@]}" | sort -t'|' -k1,1 -rn)

echo "reclaim-disk: cleaned:${cleaned:- none}; now $(used_pct)% used (avail $(avail))"
[ -n "$TRASH" ] && echo "reclaim-disk: NOTE ~/.Trash=${TRASH} — Finder → Empty Bin to reclaim more (NOT auto-emptied; user data)"
exit 0
