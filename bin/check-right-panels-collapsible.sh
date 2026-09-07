#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator: "make the panels on the right collapsible back to their toolbar so i can hide
# panels when I dont need them, and expand the fleet link to fill the available space if
# there are no inbox messages."
#
# 2026-09-07: the PREVIOUS check asserted the ABSENCE of `align-items:start` on main.workspace.
# That is an implementation PROXY, not the property. w1's #450 achieved the fill with
# `aside.col{align-self:stretch}` while leaving the parent rule in place, so the check read
# VIOLATED over work that was DONE. The XO confirmed the property by eye at 1680px: both right
# panels carry a working collapse chevron and FLEET LINK stretches to the footer. Test the
# property.
V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
A=/home/reviewer/src/nostromo-observer/flagbridge/viewer/assets/app.js
fail=0
# 1. every right-column panel carries a real collapse control, not a decoration
if ! grep -qE 'hcollapse[^>]*data-collapse="dock"[^>]*aria-expanded' "$V"; then
  echo "FAIL: Dock-a-ship panel has no collapse control"; fail=1
fi
if ! grep -qE 'hcollapse[^>]*data-collapse="link"[^>]*aria-expanded' "$V"; then
  echo "FAIL: Fleet-link panel has no collapse control"; fail=1
fi
# 2. the control is WIRED — a chevron with no handler is a decoration
if ! grep -qE 'function setBlockCollapsed[(]' "$A"; then
  echo "FAIL: no setBlockCollapsed handler — the controls would be inert"; fail=1
fi
if ! grep -qE "COLLAPSIBLE\s*=\s*\{[^}]*dock[^}]*link" "$A"; then
  echo "FAIL: the collapse registry does not cover both dock and link"; fail=1
fi
# 3. the fleet-link column actually STRETCHES (however it is achieved)
if ! grep -qE 'aside\.col\{[^}]*align-self:\s*stretch|main\.workspace\{[^}]*align-items:\s*stretch' "$V"; then
  echo "FAIL: the right column does not stretch — fleet link cannot fill"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: both right panels collapse via a wired control, and the column stretches"; fi
exit "$fail"
