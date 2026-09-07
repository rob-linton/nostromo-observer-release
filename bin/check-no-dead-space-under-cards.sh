#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator 2026-09-07, with a screenshot: "there is black empty space under the ship card".
#
# FIRST DRAFT OF THIS CHECK PASSED WHILE THE OPERATOR COULD SEE THE DEFECT. It looked for a
# min-height on .fleet-wall and found none — the wrong mechanism. The actual cause is
# index.html:245:
#     #fleetview > #shipcards, #drillview > .panel-b{flex:1 1 auto;min-height:0;overflow:auto}
# `flex: 1 1 auto` sets flex-GROW to 1, so #shipcards stretches to fill the whole column height
# regardless of how few cards it holds. One ship therefore leaves a large black band beneath it.
# A height reserved by flex-grow is invisible to a min-height grep — measure the mechanism that
# actually reserves the space.
set -uo pipefail
R="$(cd "$(dirname "$0")/.." && pwd)"; V="$R/flagbridge/viewer/index.html"
[ -r "$V" ] || { echo "CHECK_BROKEN: cannot read $V"; exit 2; }
fail=0

# 1. THE REAL MECHANISM: #shipcards must not flex-GROW. `flex:1 1 auto` / `flex-grow:1` both do it.
sc_rule=$(grep -E '#shipcards[^{]*\{[^}]*\}' "$V" | tr -d '\n')
[ -n "$sc_rule" ] || { echo "FAIL: VACUOUS — no #shipcards rule found to measure"; exit 1; }
if printf '%s' "$sc_rule" | grep -qE 'flex:\s*1\s+[01]\s|flex-grow:\s*[1-9]'; then
  echo "FAIL: #shipcards flex-GROWS to fill the column, so a single ship card leaves dead space below it: ${sc_rule:0:150}"
  fail=1
fi

# 2. A large min-height would reserve it too — keep the original clause as a second mechanism.
for sel in '\.fleet-wall' '#shipcards'; do
  r=$(grep -E "${sel}[^{]*\{[^}]*\}" "$V" | tr -d '\n')
  printf '%s' "$r" | grep -qE '(^|[^-])min-height:[^;]*(vh|dvh|[0-9]{3,}px)' && {
    echo "FAIL: ${sel//\\/} carries a viewport/large min-height, reserving space the cards do not fill"; fail=1; }
done

# 3. NON-VACUITY: the wall must still BE a grid — this cannot pass by deleting the layout.
grep -qE '\.fleet-wall\{[^}]*display:\s*grid' "$V" \
  || { echo "FAIL: VACUOUS — .fleet-wall is no longer a grid; the layout must survive the fix"; fail=1; }


# ---- ROSTER ----
# SUPERSEDED, and left in place rather than deleted because the reasoning is the point.
#
# This clause was added on the operator's "why is there all of this dead space in the fleet link?"
# and forbade #rosterview/#rosterlist from growing at all, because a growing panel with
# natural-height rows left 174px of black inside it. #492 did exactly that — and the operator
# looked again: "the fleet link now has dead space underneath, just autosize the ships in it to
# expand equally". A panel that cannot grow cannot fill its column either, so forbidding growth
# only moved the same slack from inside the panel to beneath it.
#
# Growth was never the defect. UNDISTRIBUTED growth was. So the clause now fails a container that
# grows while nothing shares the space among the ROWS, and passes growth that the rows absorb —
# which is the only arrangement with no leftover anywhere to put. Written this way rather than
# dropped, so a future "fix" cannot quietly restore either half of the oscillation; and it must
# agree with check-fleet-link-fills-column.sh, which requires the growth this used to forbid. Two
# gates that cannot both be green is how a correct fix gets reverted.
rows_share=0
# A GROW FACTOR on the row, not the word "flex": `.roster li` already carries
# `display:flex` for its own internal layout, so `[^}]*flex` was satisfied with nothing
# distributing anything. Proven by mutation — stripping the row's flex-grow left both this
# and its sibling gate GREEN over the exact arrangement that produced the 174px gap.
grep -qE '\.roster (ul|li)[^{]*\{[^}]*(flex:\s*[1-9]|flex-grow:\s*[1-9])' "$V" && rows_share=1
grep -qE '#rosterlist[^{]*\{[^}]*(display:\s*flex|grid-auto-rows|justify-content:\s*space)' "$V" && rows_share=1

for sel in rosterview rosterlist; do
  hit=$(python3 - "$V" "$sel" <<'PY2'
import re,sys
css=open(sys.argv[1]).read(); sel=sys.argv[2]
for blk in re.findall(r'[^{}\n]*#'+sel+r'[^{}]*\{[^}]*\}', css):
    if 'link-collapsed' in blk: continue
    if re.search(r'flex:\s*1\s+[01]\s|flex-grow:\s*[1-9]', blk):
        print(' '.join(blk.split())[:130]); break
PY2
)
  if [ -n "$hit" ] && [ "$rows_share" = 0 ]; then
    echo "FAIL: #${sel} grows but nothing distributes the space among the roster rows, so a short roster leaves dead space INSIDE fleet link: ${hit}"
    fail=1
  fi
done

[ "$fail" = 0 ] && echo "PASS: the fleet wall sizes to its cards — nothing reserves space below them"
exit $fail
