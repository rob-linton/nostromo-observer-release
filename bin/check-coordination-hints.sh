#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-coordination-hints.sh — is the /tick bias channel LIVE, or merely written?
#
# WHY THIS EXISTS (2026-07-31). /super-tick computed per-pane bias hints and wrote them with
# `date '+%Y-%m-%dT%H:%M:%S%z'`, which emits `+1000`. rfc3339 wants `+10:00`, and
# `datetime.fromisoformat` REJECTS the former. /tick's mandated try/catch then swallowed the error
# and proceeded "with default behaviour (no biases applied)" — so every hint was silently discarded.
# All five entries were affected. The file existed, was well-formed JSON, carried a fresh timestamp,
# and was INERT.
#
# That is this programme's signature defect — a mechanism in place, not in the path — sitting in the
# one file whose entire job is to carry signal from the hourly loop to the reactive one. A tolerant
# reader plus a malformed writer equals a channel that reports success exactly when it has stopped
# working.
#
# Exit 0 = hints are live. Exit 1 = inert (empty, unparseable, or a bad valid_until).
set -uo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO_ROOT/bin/_coordination_hints_check.py" "$REPO_ROOT/reports/orchestrator/coordination-hints.json"
