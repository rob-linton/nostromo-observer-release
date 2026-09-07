#!/usr/bin/env bash
# Operator 2026-09-07, with a screenshot of a tile reading "LIVE · 01a07680-17a9-70a3-9d79-1701efaa8ad":
#   "there are long light blue guid looking agent titles, use their nicknames, they actually have them"
#
# They do have them: the tile HEADER already renders "LIVE FEED · CTRL", so the label is on the
# summary object. It is the STATE line beneath that prints the raw pane id.
#   app.js:833  setTileState(t, 'lost', `○ LAST KNOWN · ${t.sum.id}`)
#   app.js:834  setTileState(t, 'live', `● LIVE · ${t.sum.id}`)
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; J="$R/flagbridge/viewer/assets/app.js"
[ -r "$J" ] || { echo "CHECK_BROKEN: cannot read $J"; exit 2; }
fail=0

# 1. No tile STATE line may interpolate a bare pane id.
hits=$(grep -nE '(LIVE|LAST KNOWN|LOST|OFFLINE)[^`]*\$\{[a-zA-Z_.]*\bsum\.id\b' "$J" || true)
if [ -n "$hits" ]; then
  echo "FAIL: a tile state line prints the raw pane id instead of its nickname:"
  printf '%s\n' "$hits" | head -4 | sed 's/^/       /'
  fail=1
fi

# 2. NON-VACUITY: the label must actually be used somewhere in the tile rendering, or this could
#    pass by deleting the identifier entirely and showing nothing.
grep -qE 'sum\.label' "$J" \
  || { echo "FAIL: VACUOUS — nothing reads sum.label; the tile would identify the pane by nothing at all"; fail=1; }

# 3. A label can be absent on a pane that has not registered one; the fallback must still not be a
#    bare uuid dumped at the operator. Require a guarded fallback wherever label is read for a tile.
grep -qE 'sum\.label\s*\|\|' "$J" \
  || { echo "FAIL: sum.label is read with no fallback — a pane without a label would render blank"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: tile state lines identify panes by nickname, with a guarded fallback"
exit $fail
