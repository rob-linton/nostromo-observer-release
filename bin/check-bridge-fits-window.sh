#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "the display of the ship bridge does not resize to fit
# the current window ... I would like to see everything resized to fit the current window
# so i can see it all without scrolling."
#
# WHY THIS FILE WAS REWRITTEN (2026-09-07)
#   Every clause of the previous version was a STATIC CSS GREP of index.html — no max-width on
#   main.workspace, not align-items:start, no fixed min-height on #shiptiles, some shell rule
#   carrying a bare height:100dvh. All four held, this check printed
#   "PASS: layout is viewport-locked and uncapped" and exited 0 — while the operator was
#   scrolling the deployed console and sent a screenshot of tiles for sampleproject4, sampleproject2
#   and DOCS-BUILD sitting below the fold. A layout can satisfy every one of those properties
#   and still put content out of reach. That is the measuring-the-adjacent-property defect,
#   inside the check written to catch the operator's complaint about it.
#
#   The verdict now comes from RENDERING the served console and measuring it. The static
#   clauses are kept, but DEMOTED: they can only ever ADD a failure. They can no longer
#   produce a pass, because they never had the standing to.
#
# WHAT THE MEASUREMENT IS, AND WHY IT IS NOT ONLY THE DOCUMENT
#   `page_fits_viewport` (bin/flagbridge-gate.mjs, #466) compares documentElement.scrollHeight
#   against innerHeight, and bin/flagbridge-page-fit-measure.mjs applies it by extracting the
#   SHIPPED bytes of that rule, so there is exactly one page-fit rule in this repo.
#
#   That measurement is NECESSARY AND NOT SUFFICIENT, which was only visible once it was run.
#   On the live deployed console at 1440 with the drill-in open it reports
#   `scrollHeight=1050 innerHeight=1050 overflow=0px` — a clean pass — while `main.workspace`
#   holds 2545px of content in a 922px box and the tile grid is 2675px tall. The page IS
#   viewport-locked; the CONTENT still cannot be seen without scrolling, which is the
#   complaint. So the measurer also asserts that the named STRUCTURAL regions do not hide
#   content behind a scrollbar. Asserting only the document would have shipped a green over
#   the operator's screenshot — the same defect one level down.
#
# NOT MEASURED IS NOT A PASS
#   Chrome missing, no console binary, login refused, the gate's rule renamed, or none of the
#   asserted regions present -> the measurer exits 2 and this check fails. A check that goes
#   quiet when it stops working is the failure being repaired here.
#
# Usage: bin/check-bridge-fits-window.sh [--live]     (--live measures https://127.0.0.1:8930,
#        which needs the console password via `sudo -n cat`; the default spawns a PRIVATE
#        instance of the deployed binary and needs no secret.)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
# Grade the tree this check SHIPS IN. The previous version hardcoded the controller's clone,
# so every worker clone graded someone else's viewer; the fallback keeps it working where the
# repo-relative file is absent.
V="${FLAGBRIDGE_VIEWER:-$REPO/flagbridge/viewer/index.html}"
[ -f "$V" ] || V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
fail=0

# ---------------------------------------------------------------------------------------
# 1. THE MEASUREMENT. This is the verdict.
# ---------------------------------------------------------------------------------------
args=(--widths 1680,1440,900)
if [ "${1:-}" = "--live" ]; then
  PASS_VALUE="$(sudo -n cat /home/reviewer/.nostromo-flag-review/env 2>/dev/null \
    | sed -n 's/^[[:space:]]*\(export[[:space:]]*\)\?FLAGBRIDGE_PASS=//p' | tr -d "\"'" | head -1)"
  if [ -z "$PASS_VALUE" ]; then
    echo "FAIL: --live needs the console password via \`sudo -n cat /home/reviewer/.nostromo-flag-review/env\` and it could not be read — NOT MEASURED, which is a failure, not a skip"
    exit 1
  fi
  export FLAGBRIDGE_FIT_URL=https://127.0.0.1:8930 FLAGBRIDGE_PASS="$PASS_VALUE"
  args+=(--live --drill)
fi

node "$HERE/flagbridge-page-fit-measure.mjs" "${args[@]}"
measured=$?
if [ "$measured" -eq 2 ]; then
  echo "FAIL: the fit was NOT MEASURED (see the reason above). A fit that was not measured is not a fit."
  fail=1
elif [ "$measured" -ne 0 ]; then
  echo "FAIL: the rendered console does not fit the window at one or more widths (numbers above)"
  fail=1
fi

# ---------------------------------------------------------------------------------------
# 2. NECESSARY CONDITIONS, demoted. These may ADD a failure; they may not create a pass.
#    Kept because each names a real way to break the layout, and a static hit is a faster,
#    more specific message than a pixel measurement. None of them is evidence of a fit.
# ---------------------------------------------------------------------------------------
if [ ! -f "$V" ]; then
  echo "FAIL: $V is absent — the static clauses below cannot run"
  fail=1
else
  if grep -qE 'main\.workspace\{[^}]*max-width:[0-9]+px' "$V"; then
    echo "FAIL: main.workspace is width-capped (max-width:<px>) — letterboxes instead of filling"; fail=1
  fi
  if grep -qE 'main\.workspace\{[^}]*align-items:[[:space:]]*start' "$V"; then
    echo "FAIL: main.workspace align-items:start — columns do not stretch to the window height"; fail=1
  fi
  if grep -qE '#shipterm\{[^}]*min-height:[0-9]+px' "$V"; then
    echo "FAIL: #shipterm carries a fixed min-height — cannot shrink to fit a short window"; fail=1
  fi
  # A BARE height:, never min-/max-height:. min-height:100dvh is the property that CAUSES the
  # scrolling (grow to at least the viewport); height:100dvh is the lock.
  #
  # THE OLD PATTERN WAS `[^-]height:` AND IT IS WRONG IN BOTH DIRECTIONS. It excludes
  # min-height correctly, but it also requires SOME character between the block brace and the
  # property, so `body{height:100dvh}` — the exact declaration it is looking for — does NOT
  # match. It only ever matched this file because index.html happens to write
  # `...100dvh;height:100dvh`, with a semicolon in front; move that declaration to the front of
  # its block and the clause would have flipped to FAIL over working CSS. Making the delimiter
  # an OPTIONAL leading group matches the bare property wherever it sits and still refuses
  # min-/max-. Proven on seven fixtures: body{height:100dvh}, body{display:grid;height:100dvh}
  # and .appshell{ height:100dvh } match; min-height, max-height and ` min-height` do not.
  # `height:100dvh` being a SUBSTRING of `min-height:100dvh` is the trap the delimiter closes.
  if ! grep -qE '(body|\.appshell|#app)[^{]*\{([^}]*[;[:space:]])?height:[[:space:]]*100dvh' "$V"; then
    echo "FAIL: no viewport-LOCKED shell (bare height:100dvh; min-height does NOT count) — page grows past the window and scrolls"; fail=1
  fi
fi

if [ "$fail" = 0 ]; then
  echo "PASS: the RENDERED console fits the window at every measured width, and no shell region hides content behind a scrollbar"
fi
exit "$fail"
