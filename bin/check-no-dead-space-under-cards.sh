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

[ "$fail" = 0 ] && echo "PASS: the fleet wall sizes to its cards — nothing reserves space below them"
exit $fail
