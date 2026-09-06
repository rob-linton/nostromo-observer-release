#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Fleet source for the instruments (OP-16): dump the console's `/api/fleet` JSON
# to stdout, and NOTHING else.
#
# WHY THIS EXISTS SEPARATELY FROM THE POLLER
#   `reports/orchestrator/fleet-inbox-poll.sh` (OP-15 B8) already logs in and reads
#   the console, but it INTERPRETS: it prints a line contract (`ok <iid> health=…`)
#   that deliberately drops most of the card. I11 needs a field the poller never
#   emits — `label` — so folding the poller in the way I6 does is impossible.
#   Rather than edit the controller's untracked runtime script, this dumps the raw
#   payload and lets each instrument pick its own fields. Read-only, always.
#
# CONTRACT (mirrors the poller's, so the instruments can treat both the same way)
#   exit 0 -> stdout is the raw `/api/fleet` JSON, nothing else
#   exit 2 -> stdout is a single line containing "UNKNOWN"; the fleet CANNOT BE READ.
#             Never print an empty JSON object on failure: a fabricated `{}` would
#             read downstream as "a fleet with no ships", which is the precise lie
#             OP-16 exists to stop.
#
# The password is never printed, never placed on a command line, and is unset as
# soon as the login body is built.
set -uo pipefail

BASE="${FLAGBRIDGE_GATE_URL:-https://127.0.0.1:8930}"
PASS="${FLAGBRIDGE_PASS:-$(sudo -n cat /home/reviewer/.nostromo-flag-review/env 2>/dev/null | sed -n 's/^[[:space:]]*\(export[[:space:]]\+\)\?FLAGBRIDGE_PASS=//p' | tr -d '"'"'"'' | head -1)}"
[ -z "$PASS" ] && { echo "FLEET: cannot read credential — UNKNOWN, not zero"; exit 2; }

CJ=$(mktemp) || { echo "FLEET: mktemp failed — UNKNOWN, not zero"; exit 2; }
trap 'rm -f "$CJ"' EXIT

BODY=$(env P="$PASS" python3 -c "import json,os;print(json.dumps({'password':os.environ['P']}))") || {
  echo "FLEET: cannot build login body — UNKNOWN, not zero"; exit 2; }
unset PASS

code=$(curl -sk -c "$CJ" -o /dev/null -w "%{http_code}" --max-time 8 \
  -X POST "$BASE/login" -H 'Content-Type: application/json' --data "$BODY" 2>/dev/null)
[ "$code" != "200" ] && { echo "FLEET: login -> ${code:-000} — UNKNOWN, not zero"; exit 2; }

F=$(curl -sk -b "$CJ" --max-time 8 "$BASE/api/fleet" 2>/dev/null)
[ -z "$F" ] && { echo "FLEET: empty /api/fleet response — UNKNOWN, not zero"; exit 2; }

# Validate it parses HERE, so a truncated/HTML body fails loudly as UNKNOWN rather
# than reaching an instrument as an unparseable blob it has to guess about.
env F="$F" python3 -c '
import json,os,sys
try: json.loads(os.environ["F"])
except Exception as e:
    print("FLEET: unparseable /api/fleet — UNKNOWN, not zero:",e); sys.exit(2)
' || exit 2

printf '%s\n' "$F"
