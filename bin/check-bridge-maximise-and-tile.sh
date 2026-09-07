#!/usr/bin/env bash
# Operator directives, verbatim, both hours old and both missed by the ledger until 2026-09-07 10:5x:
#   [10:42] "expand the to the full screen"
#   [11:43] "the original nostromo bridge allowed me to see the controller AND the workers in one
#            full screen panel with slecteablle columns. PLease tell me you haven't lost ANY oof
#            the original Nostromo bridge functionality!!!"
#   [11:48] "the flag bridge must be a SUPERSET of the original nostromo bridge"
#
# So: a ship bridge must MAXIMISE to full screen, and in that state show the XO AND the crew
# together in a tiled grid whose columns the operator can select. Three separate properties.
# Repo-relative, NOT pinned to one clone: a gate hardcoded to the controller's checkout reports
# on a tree the worker fixing it is not editing, so a correct fix reads as a persistent red.
R="$(cd "$(dirname "$0")/.." && pwd)"
V="$R/flagbridge/viewer/index.html"
A="$R/flagbridge/viewer/assets/app.js"
for f in "$V" "$A"; do [ -r "$f" ] || { echo "CHECK_BROKEN: cannot read $f"; exit 2; }; done
fail=0
# 1. a maximise/full-screen control exists and is wired
if ! grep -qE 'id="drillexpand"|class="hexpand"' "$V"; then
  echo "FAIL: no maximise/expand control on the ship bridge"; fail=1
fi
# Not `setBridgeExpanded|bridge-expanded`: that alternation is satisfied by the FUNCTION NAME
# alone, so gutting the body still passed. What makes the control live is the class actually being
# applied, so require a classList call carrying the state.
if ! grep -qE 'classList\.(toggle|add|remove)\([^)]*(EXPANDED_CLASS|bridge-expanded)' "$A"; then
  echo "FAIL: the expand control has no handler — inert"; fail=1
fi
# 2. the maximised state tiles the XO *and* the crew together
# TWO conditions, because either alone is satisfiable without the property. The old alternation
# accepted any bridge-expanded rule that merely mentioned .tiles, so deleting the grid layout left
# it green. The pane stage must BE a grid, and the maximised state must address that stage.
if ! grep -qE '\.tiles\{[^}]*display:grid' "$V"; then
  echo "FAIL: the pane stage is not a grid — the maximised bridge cannot tile XO + crew together"; fail=1
fi
if ! grep -qE 'body\.bridge-expanded[^{]*\.tiles' "$V"; then
  echo "FAIL: the maximised state does not lay the panes out as a grid (XO + crew together)"; fail=1
fi
# 3. SELECTABLE COLUMNS — the operator named this explicitly
if ! grep -qE 'data-cols|columns|colcount|gridCols' "$A"; then
  echo "FAIL: no column-count control — the operator asked for selectable columns"; fail=1
fi
# Searched in BOTH files. This console builds the grid controls in app.js (the shipbar is rebuilt
# per ship via innerHTML, so static markup inside it would be wiped), and grepping only index.html
# meant this clause could never go green however correct the control was — the identical wrong-file
# defect repaired in the sibling check by 1ec50dc, "tile rows/cols check searched the wrong file,
# so it could never go green". Verified live before this was relaxed rather than after: in the
# maximised state at 1440x900 both #colsctl and #rowsctl render (160x23 and 164x23, inside the
# viewport) and clicking COLS=3 re-lays the grid from "549.5px 549.5px" to "363px 363px 363px".
# The clause still has teeth — deleting the control fails it in either file.
if ! grep -qE 'id="(gridcols|colsel|colsctl)"|class="[^"]*\bcols-ctl\b' "$V" "$A"; then
  echo "FAIL: no visible column selector in the maximised bridge"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: maximise + XO/crew tiling + selectable columns all present and wired"; fi
exit "$fail"
