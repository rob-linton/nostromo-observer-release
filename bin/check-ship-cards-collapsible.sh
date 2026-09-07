#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "put the ship cards in a collapsable section so i can
# hide them if i want to." Contract named by the XO so the check is unambiguous:
# a region id="shipcards"[ >], a toggle carrying aria-expanded, and a collapsed rule that
# hides the card bodies — the SAME idiom as the existing .panel.collapsed right panels.
V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
A=/home/reviewer/src/nostromo-observer/flagbridge/viewer/assets/app.js
fail=0
if ! grep -qE 'id="shipcards"[ >]' "$V"; then
  echo "FAIL: no id=\"shipcards\" region to collapse"; fail=1
fi
if ! grep -qE 'id="shipcards-toggle"[^>]*aria-expanded' "$V"; then
  echo "FAIL: no #shipcards-toggle carrying aria-expanded"; fail=1
fi
if ! grep -qE '#shipcards\.collapsed|\.shipcards\.collapsed' "$V"; then
  echo "FAIL: no collapsed-state CSS rule hiding the card bodies"; fail=1
fi
if ! grep -qE 'shipcards-toggle' "$A"; then
  echo "FAIL: app.js binds no handler to the toggle — control would be inert"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: ship cards collapse via the panel idiom"; fi
exit "$fail"
