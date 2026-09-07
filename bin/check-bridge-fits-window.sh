#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "the display of the ship bridge does not resize to fit
# the current window ... I would like to see everything resized to fit the current window
# so i can see it all without scrolling."
#
# NECESSARY conditions, mechanically checkable. The SUFFICIENT condition is a rendered
# no-scroll measurement the XO makes by eye (DIRECTIVE #4) — this check does not claim it.
V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
fail=0
if grep -qE 'main\.workspace\{[^}]*max-width:[0-9]+px' "$V"; then
  echo "FAIL: main.workspace is width-capped (max-width:<px>) — letterboxes instead of filling"; fail=1
fi
if grep -qE 'main\.workspace\{[^}]*align-items:\s*start' "$V"; then
  echo "FAIL: main.workspace align-items:start — columns do not stretch to the window height"; fail=1
fi
if grep -qE '#shipterm\{[^}]*min-height:[0-9]+px' "$V"; then
  echo "FAIL: #shipterm carries a fixed min-height — cannot shrink to fit a short window"; fail=1
fi
# a BARE height:, never min-/max-height:. min-height:100dvh is the property that CAUSES
# the scrolling (grow to at least the viewport); height:100dvh is the lock. Matching the
# former while claiming the latter is the adjacent-property defect this programme keeps finding.
if ! grep -qE '(body|\.appshell|#app)[^{]*\{[^}]*[^-]height:[[:space:]]*100dvh' "$V"; then
  echo "FAIL: no viewport-LOCKED shell (bare height:100dvh; min-height does NOT count) — page grows past the window and scrolls"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: layout is viewport-locked and uncapped"; fi
exit "$fail"
