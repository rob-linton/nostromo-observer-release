#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-directive1-idle.sh
# DIRECTIVE #1 observable: no worker pane sits parked-idle at an empty prompt for too long.
# A ready+connected worker with idle_for_secs > IDLE_MAX (default 900s = 15min) and NO live build
# on its clone is a DIRECTIVE #1 breach (the loop's most damaging failure mode).
# Exit 0 = compliant; exit 1 = a pane is parked-idle past the limit; exit 2 = broker unreachable (UNKNOWN).
# This closes the gap the 2026-08-29 adversary panel found: DIRECTIVE #1 was uninstrumented and
# loops-running (decision-row mtime) reported MET while panes sat idle 15-28min.
set -uo pipefail
BROKER="${OBSERVER_TERM_BROKER_URL:-http://127.0.0.1:8912}"
TOK=$(cat "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token" 2>/dev/null)
LOGIN=$(id -un)
export IDLE_MAX="${IDLE_MAX:-900}"
# clones with a live compile right now — a mid-compile pane's screen is static so idle climbs; not a breach
building=$(for p in $(pgrep -u "$LOGIN" -x rustc 2>/dev/null) $(pgrep -u "$LOGIN" -x cargo 2>/dev/null); do
  readlink "/proc/$p/cwd" 2>/dev/null | grep -oE 'sampleproject[0-9]*' | head -1; done 2>/dev/null | sort -u | tr '\n' ' ')
panes=$(curl -s --max-time 4 -H "Authorization: Bearer $TOK" "$BROKER/panes" 2>/dev/null)
[ -z "$panes" ] && { echo "UNKNOWN: broker unreachable"; exit 2; }
printf '%s' "$panes" | IDLE_MAX="$IDLE_MAX" BUILDING="$building" python3 -c "
import json,sys,os
idle_max=int(os.environ['IDLE_MAX']); building=set(os.environ.get('BUILDING','').split())
d=json.load(sys.stdin); ps=d.get('panes',d) if isinstance(d,dict) else d
bad=[]
for p in ps:
    if p.get('role')=='controller' or not p.get('ready') or not p.get('connected') or p.get('paused') or p.get('user_active'): continue
    clone=(p.get('cwd') or '').rstrip('/').split('/')[-1]
    if p.get('idle_for_secs',0)>idle_max and clone not in building:
        bad.append('%s idle=%ss (no build)'%(p.get('label'),p.get('idle_for_secs')))
if bad:
    print('VIOLATED: parked-idle panes past %ds: %s'%(idle_max,'; '.join(bad))); sys.exit(1)
print('OK: no worker pane parked-idle past %ds without a build'%idle_max)
"
