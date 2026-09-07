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

# ---- Operator restatement 2026-09-07: "add a collapsable toolbar to the fleet cards
# section so i can hide them if i want to". The toggle clauses above are necessary but not
# sufficient — the operator asked for a TOOLBAR: the same banded header the rest of the
# console uses, carrying the control. A bare chevron floating over the cards satisfies
# every clause above and is not what was asked.
# ---- FLEET-WALL TOOLBAR ----
tb_line=$(grep -nE 'id="shipcards-toggle"' "$V" | head -1 | cut -d: -f1)
if [ -z "$tb_line" ]; then
  echo "FAIL: no fleet-wall toolbar — there is no #shipcards-toggle to anchor one"; fail=1
else
  ctx=$(sed -n "$(( tb_line > 3 ? tb_line - 3 : 1 )),$(( tb_line + 1 ))p" "$V")
  if ! printf '%s' "$ctx" | grep -qE 'class="[^"]*\b(panel-h|section-head|toolbar)\b'; then
    echo "FAIL: the fleet-cards toggle sits in no toolbar (.panel-h/.section-head/.toolbar) — a collapsable TOOLBAR was asked for, not a bare control"; fail=1
  fi
fi

if [ "$fail" = 0 ]; then echo "PASS: ship cards collapse via the panel idiom"; fi
exit "$fail"
