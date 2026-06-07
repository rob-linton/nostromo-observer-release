#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reap-rust-analyzer.sh — kill runaway / piled-up rust-analyzer processes.
#
# Multiple `claude` / editor sessions across the sampleproject clones each spawn a
# rust-analyzer; they accumulate and chew GIGABYTES (commonly 4-5 GB each on a
# big workspace), forcing the machine into heavy memory compression + swap.
#
# IMPORTANT: we measure the real memory FOOTPRINT (phys_footprint, what Activity
# Monitor's "Memory" column shows), NOT `ps` RSS. macOS compresses/swaps idle
# pages, so `ps rss` can report 17 MB for a process actually using 4.6 GB —
# RSS-based reaping silently misses the worst offenders. `top -l 1`'s MEM column
# is phys_footprint and lists every process in one cheap call.
#
# Two guards:
#   1. Per-process cap (RA_MAX_MB, default 6000): kill any single rust-analyzer
#      whose footprint exceeds the cap — a clear runaway.
#   2. Aggregate cap  (RA_MAX_TOTAL_MB, default 6000): if the COMBINED footprint
#      of the survivors still exceeds the cap, kill the largest first until under
#      it — handles "lots of instances each chewing GBs". Keeps the smaller ones.
#
# rust-analyzer is killed with SIGTERM (graceful); the owning editor/LSP client
# respawns one on demand, so a kill only costs a re-index on next use.
#
# Usage:
#   bin/reap-rust-analyzer.sh                 # reap using the default caps
#   bin/reap-rust-analyzer.sh --dry-run       # report what WOULD be killed
#   bin/reap-rust-analyzer.sh --max-mb=4000 --max-total-mb=4000
#   RA_MAX_MB=4000 bin/reap-rust-analyzer.sh
#
# Exit 0 always (safe to call unconditionally from /tick).

set -euo pipefail

MAX_MB="${RA_MAX_MB:-6000}"
MAX_TOTAL_MB="${RA_MAX_TOTAL_MB:-6000}"
DRY=0

for arg in "$@"; do
  case "$arg" in
    --dry-run)         DRY=1 ;;
    --max-mb=*)        MAX_MB="${arg#*=}" ;;
    --max-total-mb=*)  MAX_TOTAL_MB="${arg#*=}" ;;
    -h|--help)
      sed -n '2,33p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "unknown arg: $arg (use --dry-run, --max-mb=N, --max-total-mb=N)" >&2; exit 2 ;;
  esac
done

# "pid footprintMB" per rust-analyzer process, measured via top's MEM column
# (phys_footprint). top's MEM is like 4689M / 1.63G / 512K / 123B — normalize.
list="$(top -l 1 -stats pid,mem,command 2>/dev/null | awk '
  function tomb(s,   u, n) {
    u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
    if (u == "K") return int(n / 1024);
    if (u == "M") return int(n);
    if (u == "G") return int(n * 1024);
    if (u == "B") return int(n / 1048576);
    return int((s + 0) / 1048576);   # bare number = bytes
  }
  /rust-analyzer/ && !/reap-rust-analyzer/ && !/awk/ { printf "%s %d\n", $1, tomb($2) }
')"

if [ -z "$list" ]; then
  echo "reap-rust-analyzer: no rust-analyzer processes found"
  exit 0
fi

killed=0
total=0
survivors=""

# Pass 1 — per-process cap.
while read -r pid mb; do
  [ -z "${pid:-}" ] && continue
  if [ "$mb" -ge "$MAX_MB" ]; then
    echo "reap: pid=$pid mem=${mb}MB  (over per-process cap ${MAX_MB}MB)"
    [ "$DRY" = 0 ] && kill "$pid" 2>/dev/null || true
    killed=$((killed + 1))
  else
    survivors="${survivors}${pid} ${mb}"$'\n'
    total=$((total + mb))
  fi
done <<EOF
$list
EOF

# Pass 2 — aggregate cap: kill largest survivors until total is under the cap.
if [ "$total" -gt "$MAX_TOTAL_MB" ]; then
  sorted="$(printf '%s' "$survivors" | grep -v '^$' | sort -k2 -nr)"
  while [ "$total" -gt "$MAX_TOTAL_MB" ] && [ -n "$sorted" ]; do
    read -r pid mb <<< "$(printf '%s\n' "$sorted" | head -1)"
    [ -z "${pid:-}" ] && break
    echo "reap: pid=$pid mem=${mb}MB  (trimming aggregate to under ${MAX_TOTAL_MB}MB)"
    [ "$DRY" = 0 ] && kill "$pid" 2>/dev/null || true
    killed=$((killed + 1))
    total=$((total - mb))
    sorted="$(printf '%s\n' "$sorted" | tail -n +2)"
  done
fi

echo "reap-rust-analyzer: killed=${killed} remaining≈${total}MB (caps: per-proc ${MAX_MB}MB / aggregate ${MAX_TOTAL_MB}MB, dry_run=${DRY})"
exit 0
