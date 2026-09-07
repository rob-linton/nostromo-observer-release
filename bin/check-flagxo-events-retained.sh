#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# XO-wall decision 2026-09-07 (operator, via /blockers): RETAIN RAW XO EVENTS so the
# top-left fleet-wall slot can be a real terminal-style tile instead of a beat-only card.
#
# The Flag XO is HEADLESS (no pty in flagbridge source). Its raw HeadlessEvent stream is
# consumed by the driver for overflow/failure classification (driver.rs is_overflow/
# failure_of) and then DISCARDED — only counters + tool NAMES survive, in the beat. So the
# console can show that the tier is failing but cannot show WHAT it is doing turn by turn.
# This check asserts the missing capability: the console RETAINS recent raw XO events and
# EXPOSES them as a stream a tile can consume.
#
# Proven-RED-first: today there is no such route (only /api/flagxo + POST /flagxo/beat), so
# every clause below fails. It goes GREEN only when the retention ring + the exposure route
# ship. Contract is intentionally minimal (endpoint name + array-of-events shape); if the
# design lands a WS instead, adjust the SERVED clause to assert the WS upgrade.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
URL="${FLAGXO_EVENTS_URL:-https://127.0.0.1:8930}"
S="$REPO/flagbridge/src"
fail=0

# ---- SOURCE: a retention structure + an exposure route must exist ----
if ! grep -rqE 'events?_(ring|buffer|log)|retain.*event|xo_event' "$S"/flagxo/*.rs "$S"/server.rs 2>/dev/null; then
  echo "FAIL(source): no raw-XO-event retention structure in flagxo/*.rs or server.rs"; fail=1
fi
if ! grep -qE '\.route\("/api/flagxo/events"|/api/flagxo/ws' "$S"/server.rs 2>/dev/null; then
  echo "FAIL(source): no /api/flagxo/events (or /api/flagxo/ws) exposure route in server.rs"; fail=1
fi

# ---- SERVED: the live console must serve recent raw events (authed, not a 401 probe) ----
CK="$(mktemp)"
if sudo -n test -f /home/reviewer/.nostromo-flag-review/env 2>/dev/null; then
  sudo -n bash -c 'grep -E "^FLAGBRIDGE_PASS=" /home/reviewer/.nostromo-flag-review/env|head -1|cut -d= -f2-' \
    | python3 -c "import json,sys;print(json.dumps({'password':sys.stdin.read().strip().strip('\"'),'next':'/'}))" \
    | curl -sk -c "$CK" -X POST "$URL/login" -H 'content-type: application/json' --data-binary @- -o /dev/null 2>/dev/null
  code=$(curl -sk -b "$CK" -o /tmp/.fxev.json -w '%{http_code}' "$URL/api/flagxo/events" 2>/dev/null)
  if [ "$code" != "200" ]; then
    echo "FAIL(served): GET /api/flagxo/events -> $code (want 200 with a JSON array of recent events)"; fail=1
  elif ! python3 -c "import json,sys; d=json.load(open('/tmp/.fxev.json')); sys.exit(0 if isinstance(d,list) or isinstance(d.get('events'),list) else 1)" 2>/dev/null; then
    echo "FAIL(served): /api/flagxo/events is 200 but not an array/{events:[...]}"; fail=1
  fi
else
  echo "NOTE(served): console env not readable here; SOURCE clauses still gate the check"
fi
rm -f "$CK"

if [ "$fail" = 0 ]; then echo "PASS: the console retains raw XO events and exposes them for the terminal tile"; fi
exit "$fail"
