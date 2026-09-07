#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator 2026-09-07, second sighting after #492:
#   "the fleet link now has dead space underneath, just autosize the ships in it to expand equally"
#
# #492 fixed a roster that GREW too much by setting #rosterview and #rosterlist to `flex:0 1 auto`.
# That over-corrected: the panel now refuses to grow at all, so with a short roster the panel is
# short and the COLUMN below it is empty. The operator wants neither extreme — the panel fills the
# column and the roster rows share the space.
#
# This is why the fix is not simply "put the grow back": that reintroduces the gap ABOVE the bus log
# that #492 removed. The distribution has to happen among the rows, not by stretching one child.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; V="$R/flagbridge/viewer/index.html"
[ -r "$V" ] || { echo "CHECK_BROKEN: cannot read $V"; exit 2; }
fail=0

rv=$(grep -oE '[^{}]*#rosterview[^{}]*\{[^}]*\}' "$V" | grep -v 'link-collapsed' | grep 'flex:' | head -1)
[ -n "$rv" ] || { echo "FAIL: VACUOUS — no #rosterview flex rule found to measure"; exit 1; }

# The panel must fill the column: it needs to grow (flex-grow >= 1) OR the column must distribute
# height to it some other way that is explicit in the rule.
if printf '%s' "$rv" | grep -qE 'flex:\s*0\s'; then
  echo "FAIL: #rosterview has flex-grow 0, so the panel cannot fill the column and leaves dead space below it: $(printf '%s' "$rv" | cut -c1-120)"
  fail=1
fi

# And the ROWS must share the space, not one child stretching — that is what reintroduces the old gap.
# A GROW FACTOR on the row, not the word "flex": `.roster li` already carries
# `display:flex` for its own internal layout, so `[^}]*flex` was satisfied with nothing
# distributing anything. Proven by mutation — stripping the row's flex-grow left both this
# and its sibling gate GREEN over the exact arrangement that produced the 174px gap.
grep -qE '\.roster (ul|li)[^{]*\{[^}]*(flex:\s*[1-9]|flex-grow:\s*[1-9])' "$V" \
  || grep -qE '#rosterlist[^{]*\{[^}]*(display:\s*flex|grid-auto-rows|justify-content:\s*space)' "$V" \
  || { echo "FAIL: nothing distributes the space AMONG the roster rows — stretching one child just moves the gap"; fail=1; }

# NON-VACUITY: the collapsed path must keep flex:0 0 auto, or the fix breaks the panel's own collapse.
grep -qE 'body\.link-collapsed[^{]*#rosterview\{[^}]*flex:\s*0\s+0' "$V" \
  || { echo "FAIL: VACUOUS — the link-collapsed rule no longer pins flex:0 0 auto; the collapse would grow"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: FLEET LINK fills the column and its rows share the space"
exit $fail
