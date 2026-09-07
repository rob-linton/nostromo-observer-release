#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# SUPERSEDED 2026-09-07, kept as a shim so anything still pointing at this name gets a real
# measurement instead of the answer that was wrong.
#
# This script used to grep index.html for `.roster li{… flex:[1-9] …}`. :393 genuinely said
# `flex:1 0 auto`, so it PASSED — while the operator was looking at a screenshot of the defect
# it existed to catch. It was not wrong about the source. It was wrong about the SUBJECT: a
# check that reads the SOURCE cannot see the RENDER. Measured afterwards on a real console in
# real Chrome, the row's BOX was already exactly 1/N at every N (one ship 321.5px in a 321.5px
# pane) and the VISIBLE row was 17.3px, because the box painted nothing.
#
# So this now delegates to the check that measures what the operator can see.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
echo "note: this grep-based check is superseded — running the render measurement instead"
exec node "$R/bin/check-fleet-link-rows-fill.mjs" "$@"
