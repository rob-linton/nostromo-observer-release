#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/check-simple-xo-overwrites.sh — the root-cause SIMPLE-storm gate: the XO/controller pane is a
# fullscreen-TUI pty that redraws its spinner IN PLACE via cursor-up; a cursor-blind <pre> appends
# every redraw = the flood. PTY panes must render through xterm (overwrites in place). This drives a
# PRIVATE console, replays a spinner-redraw stream into the XO pane, and FAILS if the tile shows many
# distinct spinner frames at once (a flood) or is not an xterm. Proven RED against the <pre> path.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/check-simple-xo-overwrites.mjs" "$@"
