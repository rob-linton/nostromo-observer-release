#!/usr/bin/env bash
# Operator 2026-09-07: "i think the right hand side panel needs to be resizable".
# The workspace is a two-column grid (index.html:140, grid-template-columns), so "resizable" means a
# draggable splitter that rewrites the column track — not a CSS `resize:` on a grid child, which does
# nothing for a grid track.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"
H="$R/flagbridge/viewer/index.html"; J="$R/flagbridge/viewer/assets/app.js"
for f in "$H" "$J"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail(){ echo "FAIL: $1"; exit 1; }

# 1. A grab handle exists.
grep -qE 'id="colresize"|\bcol-resize\b|\bsplitter\b|data-resize' "$H" "$J" \
  || fail "no resize handle for the right column (looked for id=colresize / .col-resize / splitter / data-resize)"

# 2. It is WIRED to a drag, not just painted.
grep -qE '(pointerdown|mousedown).{0,120}(resize|splitter)|(resize|splitter).{0,120}(pointerdown|mousedown)' "$J" \
  || fail "the resize handle has no drag handler in app.js — a decorative grip"

# 3. The drag must change the GRID TRACK. A `resize:` property on a grid child cannot move a track.
# COLUMN-specific. `gridTemplateColumns` on its own is satisfied by the TILE grid's own
# `grid.style.gridTemplateColumns` (app.js, from #481), which has nothing to do with the right
# column — an unrelated feature kept this clause green with the resize gutted. Ask for the property
# the workspace track is actually defined in terms of.
grep -qE '\-\-col-w|setProperty\(.{0,24}col-w' "$J" \
  || fail "the drag never rewrites the column track (gridTemplateColumns / a --col-w custom property) — resizing a grid child does not move the grid"

# 4. The width PERSISTS — an operator who resizes every reload has not been given a setting.
grep -qE '(localStorage).{0,80}(col|panel|width)' "$J" \
  || fail "the chosen width is not persisted; it resets on every reload"

# 5. NON-VACUITY: the two-column workspace grid must still exist.
grep -qE 'main\.workspace\{[^}]*grid-template-columns' "$H" \
  || fail "VACUOUS: the workspace is no longer a two-column grid — the layout must survive the fix"

echo "PASS: the right column has a wired, track-rewriting, persisted resize handle"
