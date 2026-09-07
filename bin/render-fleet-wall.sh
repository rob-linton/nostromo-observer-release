#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/render-fleet-wall.sh — capture the LIVE console FLEET WALL and the design mockup side by side
# (same width/theme) so the controller can diff the wall region-by-region against the LCARS mockup
# (MASTER_PLAN §1b items 5/6, DIRECTIVE #4). Populates the console via the gate's synthetic-fleet
# fetch-override; loads the mockup from disk. Writes live-wall{,-region}.png + mock-wall{,-region}.png.
#   bin/render-fleet-wall.sh --out reports/orchestrator/renders/wall
# Needs node>=22 + a local Chrome + a built console binary (or FLAGBRIDGE_BIN).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/render-fleet-wall.mjs" "$@"
