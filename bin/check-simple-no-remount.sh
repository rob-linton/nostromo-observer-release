#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/check-simple-no-remount.sh — the SIMPLE-view REMOUNT-storm regression gate.
#
# renderSimpleGrid rebuilds (tearing down + reconnecting every live tile — each reconnect replays
# the pane's `snap` = the on-open scroll-storm) when its signature changes. The sig must change only
# on a genuine ship/pane SET change, NOT on a pure REORDER (the roster order is non-deterministic —
# the ship broker's /api/panes iterates a DashMap — and reorders on any reconnect/restart). This
# drives a PRIVATE console (the live console is never touched), enters SIMPLE, serves the same pane
# set in a different order each poll, and FAILS if the grid rebuilds. Proven RED against the
# order-dependent sig, GREEN against the order-independent fix. exec so node's exit code is the gate's.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/check-simple-no-remount.mjs" "$@"
