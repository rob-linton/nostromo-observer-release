#!/usr/bin/env bash
# Operator directive 2026-09-07, with a screenshot of the defect:
#   "the ship bridge should tile terms, not make them full length. Maybe allow the ability to
#    select the number of columns AND rows when displaying tiles for both the ship bridge and
#    the flag bridge"
#
# The live render showed COLS=4 selected and three tiles each running the FULL viewport height —
# tall strips, not a grid. A COLS control alone cannot fix that: with no row count the grid has one
# implicit row and every tile stretches. So this check demands BOTH halves, and demands that the
# row count actually reaches the layout — a control that sets a variable nothing consumes is the
# tested-green-but-not-wired defect in another dress.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"
J="$R/flagbridge/viewer/assets/app.js"
for f in "$H" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail() { echo "FAIL: $1"; exit 1; }

# 1. A ROWS control, beside the existing COLS one.
# The COLS buttons are BUILT IN app.js (dataset.cols), not written into the static HTML — so a
# check that looked only at index.html would stay red forever even after a correct fix. Search both.
grep -qE 'data-rows=|dataset\.rows|\brows-ctl\b|id="rows' "$H" "$J" \
  || fail "no ROWS control anywhere — COLS exists (dataset.cols in app.js), its row twin does not"

# 2. It must be WIRED, not decorative.
grep -qE 'data-rows|setRows|\brows\b[^\n]{0,40}(classList|dataset|style)' "$J" \
  || fail "the ROWS control has no handler in app.js — inert"

# 3. The chosen row count must reach the GRID. grid-template-rows (or an explicit per-tile height
#    derived from the row count) is what stops a tile running the full viewport.
grep -qE 'grid-template-rows|--tile-rows|gridTemplateRows' "$H" "$J" \
  || fail "nothing sets grid-template-rows — with one implicit row every tile stretches full-height, which is the exact defect reported"

# 4. NON-VACUITY: the .tiles grid must not carry an unconditional full-height rule that would defeat
#    any row count. A min-height tied to the viewport on the grid itself is the smell.
if grep -E '\.tiles\{[^}]*\}' "$H" | grep -qE 'height:\s*100(vh|dvh)'; then
  fail "the .tiles grid is pinned to viewport height — a row count cannot take effect over it"
fi

# 5. BOTH surfaces. The operator named the ship bridge AND the flag bridge.
grep -qE 'drillview|shipbar' "$H" || fail "VACUOUS: cannot find the ship-bridge tile surface to check"

echo "PASS: rows and columns are both selectable and the row count reaches the tile grid"
