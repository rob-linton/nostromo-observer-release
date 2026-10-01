#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-loop-liveness.sh — is the /tick orchestration loop actually alive?
#
# Closes the `loops-running` instrument gap (adversary panel wsuo52bfr F2 / critic-2):
# `loops-running` had check_cmd:null and sat permanently UNKNOWN — the single most
# consequential directive ("make sure tick and super-tick are running") had NO mechanical
# liveness detector, so a silent /loop stall (pane-ops skill, Recovery.md: 20-40 min, no ticks) raised no
# alarm. The observable: /tick appends one decision row per pane per tick to
# reports/orchestrator/orchestrator-YYYY-MM-DD.jsonl every ~10 min, so the NEWEST row's
# mtime is a direct liveness signal for the reactive loop.
#
# NOTE ON SCOPE (honest): when this runs INSIDE /super-tick it cannot detect super-tick's
# OWN non-execution (the check only fires when the loop fires). It DOES catch a stalled
# /tick while /super-tick still runs, and flips loops-running from a silent-UNKNOWN sink
# to a real observable. The independent external detector remains the hourly
# /nostromo-watchdog cron (a separate process). Both together cover the failure modes.
#
# exit 0 = MET (a decision row within the freshness window)
# exit 1 = VIOLATED (newest row is older than the window — loop likely stalled)
# exit 2 = CHECK_BROKEN (no decision log found at all — cannot judge)
set -uo pipefail
REPO="${REPO:-/home/reviewer/src/nostromo-observer}"
DIR="$REPO/reports/orchestrator"
# 10-min cadence; allow 3 ticks of slack before calling it stalled.
MAX_AGE_SECS="${LOOP_MAX_AGE_SECS:-1800}"

newest="$(ls -t "$DIR"/orchestrator-20*.jsonl 2>/dev/null | head -1)"
if [ -z "$newest" ] || [ ! -f "$newest" ]; then
  echo "CHECK_BROKEN: no orchestrator-*.jsonl decision log found under $DIR"
  exit 2
fi

now="$(date +%s)"
mtime="$(stat -c %Y "$newest" 2>/dev/null || stat -f %m "$newest" 2>/dev/null)"
if [ -z "$mtime" ]; then
  echo "CHECK_BROKEN: could not stat $newest"
  exit 2
fi
age=$(( now - mtime ))

if [ "$age" -le "$MAX_AGE_SECS" ]; then
  echo "MET: newest decision row ${age}s old (<= ${MAX_AGE_SECS}s window) — /tick loop alive ($(basename "$newest"))"
  exit 0
else
  echo "VIOLATED: newest decision row ${age}s old (> ${MAX_AGE_SECS}s window) — /tick loop may be STALLED ($(basename "$newest"))"
  exit 1
fi
