#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reap-rust-analyzer.sh — WATCH rust-analyzer memory; reap stale dart daemons.
#   (a) rust-analyzer instances: TRACKED, not killed (see "Why we stopped
#       killing" below), and
#   (b) STALE (orphaned) dart tooling daemons (frontend_server / dartdev /
#       analysis_server) left behind by flutter/dart commands: reaped.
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
# ---------------------------------------------------------------------------
# Why we stopped killing rust-analyzer (operator directive 2026-07-28)
# ---------------------------------------------------------------------------
# rust-analyzer here is owned by VS Code, which is always running and respawns
# it immediately after any kill. So killing it is pure churn: it never stays
# dead, and the next run finds it again. The operator's call is to TRACK the
# hogs instead of reaping them. Default is therefore observe-only; pass
# --kill-ra to opt back in.
#
# TWO BUGS this rewrite fixes, both from the same root cause:
#   macOS `top` prints the PID column with a TRAILING ASTERISK ("16200*").
#   The old code used awk's $1 verbatim, so:
#     1. `kill "16200*"` was an ILLEGAL PID — silenced by `2>/dev/null || true`,
#        so EVERY kill silently no-opped. The `kill -0` survivor check failed
#        identically, so even the "survived SIGTERM" warning never printed.
#        Meanwhile `killed=N` counted DETECTIONS, not kills, and reported
#        success on all of them. A counter that reports success when nothing
#        happened is the worst kind of false green — it was believed for weeks.
#     2. fp_mb()'s `$1 == p` compared "16200*" against a clean pid, so the dart
#        orphan footprint lookup ALWAYS returned 0.
#   Both are fixed by stripping the asterisk at parse time (strip_star / sub).
#
# dart tooling: a daemon is "stale" iff its PARENT is gone — on macOS an orphan
# re-parents to launchd (PPID 1). We reap ONLY ppid==1 ones, so a daemon still
# attached to a running `flutter build`/`run`/`test` (live parent) is never
# touched. No memory threshold — an orphan is pure waste. These are NOT owned
# by a respawning editor, so reaping them is still correct.
#
# Reaped processes get SIGTERM, then SIGKILL for any survivor after a 2s grace.
#
# Usage:
#   bin/reap-rust-analyzer.sh                 # watch RA, reap stale dart daemons
#   bin/reap-rust-analyzer.sh --kill-ra       # ALSO kill RA over the caps (opt-in)
#   bin/reap-rust-analyzer.sh --dry-run       # report only, kill nothing
#   bin/reap-rust-analyzer.sh --watch-mb=3000 # footprint that counts as a hog
#   bin/reap-rust-analyzer.sh --no-dart       # skip the dart-tooling sweep
#   RA_WATCH_MB=3000 bin/reap-rust-analyzer.sh
#
# Tracking: any rust-analyzer at or over RA_WATCH_MB appends a row to
#   reports/orchestrator/memory-watch.jsonl
# so growth is visible over time instead of only at the moment of a kill.
#
# Exit 0 always (safe to call unconditionally from /tick).

set -euo pipefail

MAX_MB="${RA_MAX_MB:-6000}"
WATCH_MB="${RA_WATCH_MB:-3000}"
DRY=0
DART=1
KILL_RA=0

for arg in "$@"; do
  case "$arg" in
    --dry-run)         DRY=1 ;;
    --no-dart)         DART=0 ;;
    --kill-ra)         KILL_RA=1 ;;
    --watch-mb=*)      WATCH_MB="${arg#*=}" ;;
    --max-mb=*)        MAX_MB="${arg#*=}" ;;
    # Accepted but inert: the aggregate-kill pass is gone now that RA is
    # watch-only. Kept so an existing .env / caller does not hard-fail.
    --max-total-mb=*)  echo "note: --max-total-mb is inert (rust-analyzer is watch-only; see --kill-ra)" >&2 ;;
    -h|--help)
      sed -n '2,62p' "$0" | sed 's/^# \{0,1\}//'
      exit 0 ;;
    *) echo "unknown arg: $arg (use --dry-run, --kill-ra, --no-dart, --watch-mb=N, --max-mb=N, --max-total-mb=N)" >&2; exit 2 ;;
  esac
done

# Where the tracking log lives (repo root = parent of bin/).
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WATCH_LOG="${RA_WATCH_LOG:-$REPO_ROOT/reports/orchestrator/memory-watch.jsonl}"

# One snapshot of every process's footprint (MEM = phys_footprint). Shared by
# the rust-analyzer pass (matches by command) and the dart pass (looks up MB by
# pid, since top's command column truncates the long dart snapshot name).
TOPOUT="$(top -l 1 -stats pid,mem,command 2>/dev/null || true)"

# footprint MB for a pid, from TOPOUT (0 if not found).
# NOTE the sub(/\*$/...): macOS `top` suffixes the PID column with "*", so a
# naive `$1 == p` never matched and this always returned 0.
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
    { pid = $1; sub(/\*$/, "", pid) }
    pid == p { print tomb($2); found = 1 }
    END { if (!found) print 0 }'
}

killed=0
victims=""   # collected pids; killed in one TERM→SIGKILL pass at the end
watched=0    # rust-analyzer instances at/over the watch threshold

# ---- rust-analyzer: WATCH (default) or kill with --kill-ra ------------------
# sub(/\*$/, "", pid): macOS `top` suffixes the PID with "*". Using $1 verbatim
# made every kill an illegal-pid no-op while the counter still claimed success.
list="$(printf '%s\n' "$TOPOUT" | awk '
  function tomb(s,   u, n) {
    u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
    if (u == "K") return int(n / 1024);
    if (u == "M") return int(n);
    if (u == "G") return int(n * 1024);
    if (u == "B") return int(n / 1048576);
    return int((s + 0) / 1048576);
  }
  /rust-analyzer/ && !/reap-rust-analyzer/ && !/awk/ {
    pid = $1; sub(/\*$/, "", pid);
    if (pid ~ /^[0-9]+$/) printf "%s %d\n", pid, tomb($2)
  }
')"

if [ -n "$list" ]; then
  ra_total=0
  hogs=""
  while read -r pid mb; do
    [ -z "${pid:-}" ] && continue
    ra_total=$((ra_total + mb))
    if [ "$mb" -ge "$WATCH_MB" ]; then
      watched=$((watched + 1))
      hogs="${hogs}${hogs:+,}{\"pid\":${pid},\"mb\":${mb}}"
      if [ "$KILL_RA" = 1 ] && [ "$mb" -ge "$MAX_MB" ]; then
        echo "reap: pid=$pid mem=${mb}MB  (rust-analyzer over per-process cap ${MAX_MB}MB)"
        victims="$victims $pid"
        killed=$((killed + 1))
      else
        # Owned by VS Code, which respawns it instantly — track, don't kill.
        echo "watch: rust-analyzer pid=$pid footprint=${mb}MB (>= ${WATCH_MB}MB; not killed — VS Code owns it)"
      fi
    fi
  done <<EOF
$list
EOF

  # Append one tracking row per run, but ONLY when there is something to track,
  # so the log stays a record of hogs rather than a heartbeat.
  if [ "$watched" -gt 0 ] && [ "$DRY" = 0 ]; then
    mkdir -p "$(dirname "$WATCH_LOG")" 2>/dev/null || true
    printf '{"ts":"%s","ra_total_mb":%d,"watch_mb":%d,"hogs":[%s]}\n' \
      "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$ra_total" "$WATCH_MB" "$hogs" \
      >> "$WATCH_LOG" 2>/dev/null || true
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

# Stay silent when there is nothing to say, so /tick output does not carry a
# reassuring line every run. Report only real events.
if [ "$killed" -gt 0 ] || [ "$watched" -gt 0 ]; then
  echo "reap-rust-analyzer: killed=${killed} ra_watched=${watched} (ra_kill=${KILL_RA}, watch=${WATCH_MB}MB, dart_sweep=${DART}, dry_run=${DRY})"
fi
exit 0
