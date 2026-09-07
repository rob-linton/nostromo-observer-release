#!/usr/bin/env bash
# Operator directive 2026-09-07, with a screenshot:
#   "You keep purple for section headers and avoid the use of purple within sections."
# accent-4 (#664466) is the SECTION-HEADER colour. Painting it on interior toolbars, chip rows and
# tile controls makes a section read as one continuous purple slab, which is the opposite of using
# colour to mark where a section begins.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; V="$R/flagbridge/viewer/index.html"
[ -r "$V" ] || { echo "CHECK_BROKEN: cannot read $V"; exit 2; }
fail=0
# Selectors that are INTERIOR, not section headers. Each is a known offender as of 2026-09-07.
for sel in '\.shipbar' '\.tile \.zoom' '\.tile \.follow'; do
  if grep -qE "\[data-theme=\"lcars\"\][^{]*${sel}\{[^}]*background:var\(--accent-4\)" "$V"; then
    echo "FAIL: ${sel//\\/} is painted accent-4 — purple inside a section, not a section header"; fail=1
  fi
done
# NON-VACUITY: the header rule MUST still be purple, or this check would pass by deleting the colour
# scheme entirely rather than by scoping it.
if ! grep -qE '\[data-theme="lcars"\][^{]*\.panel-h\{[^}]*background:var\(--accent-4\)' "$V"; then
  echo "FAIL: VACUOUS — .panel-h is no longer accent-4; purple must still mark section headers"; fail=1
fi
[ "$fail" = 0 ] && echo "PASS: accent-4 marks section headers only"
exit $fail
