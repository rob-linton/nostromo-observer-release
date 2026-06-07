#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reap-rust-analyzer.sh — reap memory-hogging dev daemons.
#   (a) runaway / piled-up rust-analyzer instances, and
#   (b) STALE (orphaned) dart tooling daemons (frontend_server / dartdev /
#       analysis_server) left behind by flutter/dart commands.
# (Name kept for the /tick + /reap-rust-analyzer references; scope is broader.)
#
# Multiple `claude` / editor sessions across the clones spawn these; they
# accumulate and chew GIGABYTES, forcing heavy memory compression + swap.
#
# IMPORTANT: rust-analyzer is sized by real memory FOOTPRINT (phys_footprint,
# what Activity Monitor's "Memory" column shows), via `top -l 1`'s MEM column —
# NOT `ps` RSS. macOS compresses/swaps idle pages, so `ps rss` can report 17 MB
# for a process actually using 4.6 GB; RSS-based reaping misses the worst ones.
#
# rust-analyzer guards:
#   1. Per-process cap (RA_MAX_MB, default 6000): kill any single rust-analyzer
#      over the cap.
#   2. Aggregate cap  (RA_MAX_TOTAL_MB, default 6000): kill the largest survivors
#      until the combined footprint is under the cap (keeps the smaller ones).
#
# dart tooling: a daemon is "stale" iff its PARENT is gone — on macOS an orphan
# re-parents to launchd (PPID 1). We reap ONLY ppid==1 ones, so a daemon still
# attached to a running `flutter build`/`run`/`test` (live parent) is never
# touched. No memory threshold — an orphan is pure waste.
#
# Everything is killed with SIGTERM, then SIGKILL for any survivor after a 2s
# grace — a heavily-swapped rust-analyzer ignores/is-slow on SIGTERM. The owning
# tool respawns on demand, so a kill only costs a re-index / re-spawn.
#
# Usage:
#   bin/reap-rust-analyzer.sh                 # reap using the default caps
#   bin/reap-rust-analyzer.sh --dry-run       # report what WOULD be killed
#   bin/reap-rust-analyzer.sh --max-mb=4000 --max-total-mb=4000
#   bin/reap-rust-analyzer.sh --no-dart       # skip the dart-tooling sweep
#   RA_MAX_MB=4000 bin/reap-rust-analyzer.sh
#
# Exit 0 always (safe to call unconditionally from /tick).

set -euo pipefail

MAX_MB="${RA_MAX_MB:-6000}"
MAX_TOTAL_MB="${RA_MAX_TOTAL_MB:-6000}"
DRY=0
DART=1

for arg in "$@"; do
  case "$arg" in
    --dry-run)         DRY=1 ;;
    --no-dart)         DART=0 ;;
    --max-mb=*)        MAX_MB="${arg#*=}" ;;
    --max-total-mb=*)  MAX_TOTAL_MB="${arg#*=}" ;;
    -h|--help)
      sed -n '2,38p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "unknown arg: $arg (use --dry-run, --no-dart, --max-mb=N, --max-total-mb=N)" >&2; exit 2 ;;
  esac
done

# One snapshot of every process's footprint (MEM = phys_footprint). Shared by
# the rust-analyzer pass (matches by command) and the dart pass (looks up MB by
# pid, since top's command column truncates the long dart snapshot name).
TOPOUT="$(top -l 1 -stats pid,mem,command 2>/dev/null || true)"

# footprint MB for a pid, from TOPOUT (0 if not found).
fp_mb() {
  printf '%s\n' "$TOPOUT" | awk -v p="$1" '
    function tomb(s,   u, n) {
      u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
      if (u == "K") return int(n / 1024);
      if (u == "M") return int(n);
      if (u == "G") return int(n * 1024);
      if (u == "B") return int(n / 1048576);
      return int((s + 0) / 1048576);
    }
    $1 == p { print tomb($2); found = 1 }
    END { if (!found) print 0 }'
}

killed=0
victims=""   # collected pids; killed in one TERM→SIGKILL pass at the end

# ---- rust-analyzer ---------------------------------------------------------
list="$(printf '%s\n' "$TOPOUT" | awk '
  function tomb(s,   u, n) {
    u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
    if (u == "K") return int(n / 1024);
    if (u == "M") return int(n);
    if (u == "G") return int(n * 1024);
    if (u == "B") return int(n / 1048576);
    return int((s + 0) / 1048576);
  }
  /rust-analyzer/ && !/reap-rust-analyzer/ && !/awk/ { printf "%s %d\n", $1, tomb($2) }
')"

if [ -z "$list" ]; then
  echo "reap-rust-analyzer: no rust-analyzer processes found"
else
  total=0
  survivors=""
  # Pass 1 — per-process cap.
  while read -r pid mb; do
    [ -z "${pid:-}" ] && continue
    if [ "$mb" -ge "$MAX_MB" ]; then
      echo "reap: pid=$pid mem=${mb}MB  (rust-analyzer over per-process cap ${MAX_MB}MB)"
      victims="$victims $pid"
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
      echo "reap: pid=$pid mem=${mb}MB  (rust-analyzer trimming aggregate to under ${MAX_TOTAL_MB}MB)"
      victims="$victims $pid"
      killed=$((killed + 1))
      total=$((total - mb))
      sorted="$(printf '%s\n' "$sorted" | tail -n +2)"
    done
  fi
fi

# ---- stale (orphaned) dart tooling daemons --------------------------------
if [ "$DART" = 1 ]; then
  # ppid==1 ⇒ parent died ⇒ stale. Match the long dart snapshot command (ps has
  # the full command; top truncates it).
  dart_orphans="$(ps -axo pid=,ppid=,command= | awk '
    $2 == 1 && /dart-sdk/ && !/awk/ &&
    (/frontend_server/ || /dartdev/ || /analysis_server/) { print $1 }')"
  for pid in $dart_orphans; do
    [ -z "$pid" ] && continue
    mb="$(fp_mb "$pid")"
    echo "reap: pid=$pid mem=${mb}MB  (orphaned dart tooling daemon, ppid=1)"
    victims="$victims $pid"
    killed=$((killed + 1))
  done
fi

# ---- kill pass: SIGTERM, then SIGKILL survivors ---------------------------
# A heavily-swapped rust-analyzer (multi-GB compressed) is slow to handle — or
# outright ignores — SIGTERM, so a graceful-only kill leaves it running (observed
# live). Send SIGTERM, give a short grace, then SIGKILL anything still alive.
if [ "$DRY" = 0 ] && [ -n "${victims// /}" ]; then
  for pid in $victims; do kill "$pid" 2>/dev/null || true; done
  sleep 2
  for pid in $victims; do
    if kill -0 "$pid" 2>/dev/null; then
      echo "  pid=$pid survived SIGTERM → SIGKILL"
      kill -9 "$pid" 2>/dev/null || true
    fi
  done
fi

echo "reap-rust-analyzer: killed=${killed} (caps: per-proc ${MAX_MB}MB / aggregate ${MAX_TOTAL_MB}MB, dart_sweep=${DART}, dry_run=${DRY})"
exit 0
