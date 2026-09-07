#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "The inbox doesn't have a purple collapsible title bar either."
# The mockup delineates every right-column section with a filled band; production gives one to
# #dockview and #rosterview and NOTHING to the fleet-inbox region between them. Same defect class
# as the 2026-09-07 purple-band finding that produced DIRECTIVE #4.
V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
A=/home/reviewer/src/nostromo-observer/flagbridge/viewer/assets/app.js
fail=0
# the inbox region carries the SAME canonical band its neighbours have
if ! grep -qE 'id="questionsview"[^>]*>[[:space:]]*<div class="panel-h"|questionsview.*panel-h' "$V"; then
  if ! grep -qE '<div class="panel-h"><span class="htitle">[^<]*[Ii]nbox' "$V"; then
    echo "FAIL: the fleet-inbox region has no .panel-h band (its neighbours dockview/rosterview both do)"; fail=1
  fi
fi
# and a WIRED collapse control, like its neighbours
if ! grep -qE 'hcollapse[^>]*data-collapse="inbox"[^>]*aria-expanded' "$V"; then
  echo "FAIL: the fleet-inbox band has no collapse control"; fail=1
fi
if ! grep -qE "COLLAPSIBLE\s*=\s*\{[^}]*inbox" "$A"; then
  echo "FAIL: 'inbox' is not in the COLLAPSIBLE registry — the control would be inert"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: the fleet-inbox region has the band and a wired collapse control"; fi
exit "$fail"
