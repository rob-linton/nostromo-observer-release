#!/usr/bin/env bash
# Operator 2026-09-07:
#   "Also dont put scrollbars in the agent tiles, just shrink them, i'll just expand them if i
#    need to read the text"
#
# The mechanism they are asking for ALREADY EXISTS: fitTile() (app.js:1245) scales the terminal FONT
# to the column width, and app.js:1036 documents that tiles keep the ship's pty cols x rows and scale
# the font rather than reflowing. So this is about removing the scroll escape hatches so fitTile is
# the only thing that decides what fits, plus the zoom control for when they want to read.
#
# Two INSIDE-the-tile sources, both index.html:
#   :1194  .tile .term{...overflow:hidden;overflow-x:auto}   <- horizontal scrollbar on the terminal
#   :740   .tile pre.scrollback{...overflow:auto}            <- the scrollback pre
#
# DELIBERATELY NOT ASSERTED: `.tiles` (:1146) carries height:var(--tile-stage-h) + overflow:auto —
# that is the STAGE, not a tile, and it is what stops the grid growing the page (the operator's
# earlier "window is WAY too long" complaint). Removing it would trade this defect for that one.
# Naming the exclusion here so a future reader does not "fix" it and reopen the other bug.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
V="$R/flagbridge/viewer/index.html"; J="$R/flagbridge/viewer/assets/app.js"
for f in "$V" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail=0

# EVERY matching rule, not `head -1`. The first `.tile .term` block in the file is the narrow
# override `body.bridge-expanded #drillview .tile .term{min-height:220px}` at :1114, which carries
# no overflow — so with head -1 this clause measured a rule that can never fail and reported PASS
# with `overflow-x:auto` sitting untouched on the real rule 80 lines below. Proven by mutation:
# restoring the scrollbar left the check green.
for sel in '\.tile \.term' '\.tile pre\.scrollback'; do
  while IFS= read -r r; do
    [ -n "$r" ] || continue
    if printf '%s' "$r" | grep -qE 'overflow(-x|-y)?:\s*(auto|scroll)'; then
      echo "FAIL: ${sel//\\/} can show a scrollbar inside the tile — shrink to fit instead: $(printf '%s' "$r" | cut -c1-120)"
      fail=1
    fi
  done <<EOF
$(grep -oE "${sel}[^{]*\{[^}]*\}" "$V")
EOF
done

# NON-VACUITY: the shrink-to-fit machinery must still be wired, or this passes by clipping content
# with no way to see it — which is worse than a scrollbar.
grep -qE 'function fitTile' "$J" \
  || { echo "FAIL: VACUOUS — fitTile() is gone; without it, removing scrollbars just hides text"; fail=1; }
grep -qE 'fitTile\(' "$J" | head -1 >/dev/null
[ "$(grep -c 'fitTile(' "$J")" -ge 2 ] \
  || { echo "FAIL: fitTile is defined but called $(grep -c 'fitTile(' "$J")x — it must actually run on layout"; fail=1; }

# And the operator's stated escape hatch — expanding a tile to read it — must exist.
grep -qE '\.tile \.zoom|data-zoom|tiles\.zoomed' "$V" \
  || { echo "FAIL: no zoom/expand control on a tile — the operator said they would expand to read"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: tiles shrink to fit rather than scrolling, with fitTile wired and zoom available"
exit $fail
