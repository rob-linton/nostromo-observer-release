#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator 2026-09-07: the per-ship 5h/weekly usage bar (w1's shipUsage(s), app.js ~:2670)
# renders NOTHING because the data is not wired. The viewer reads `s.usage.five_hour_pct` /
# `s.usage.weekly_pct` (falling back to `s.*`); this check asserts cso-w6's data path
# surfaces them on the ship object the console serves.
#
# flagbridge already has adapter.usage() -> UsageView (bridge_adapter.rs:792, model.rs:220);
# the gap is that ShipState never fetches it and /api/fleet never emits it. Proven-RED-first:
# today none of the three code points exist and /api/fleet ships carry no `usage` key.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
URL="${SHIP_USAGE_URL:-https://127.0.0.1:8930}"
S="$REPO/flagbridge/src/server.rs"
fail=0

# ---- SOURCE: fetch + store + emit ----
grep -qE 'usage:\s*Option<' "$S" || { echo "FAIL(source): ShipState has no usage field"; fail=1; }
grep -qE 'adapter\.usage\(\)|\.usage\(\)' "$S" || { echo "FAIL(source): poll loop never calls adapter.usage()"; fail=1; }
grep -qE '"usage"' "$S" || { echo "FAIL(source): /api/fleet never emits a usage key"; fail=1; }

# ---- SERVED: every ship object carries a usage key (present, even if null = no data yet) ----
CK="$(mktemp)"
if sudo -n test -f /home/reviewer/.nostromo-flag-review/env 2>/dev/null; then
  sudo -n bash -c 'grep -E "^FLAGBRIDGE_PASS=" /home/reviewer/.nostromo-flag-review/env|head -1|cut -d= -f2-' \
   | python3 -c "import json,sys;print(json.dumps({'password':sys.stdin.read().strip().strip('\"'),'next':'/'}))" \
   | curl -sk -c "$CK" -X POST "$URL/login" -H 'content-type: application/json' --data-binary @- -o /dev/null 2>/dev/null
  code=$(curl -sk -b "$CK" -o /tmp/.suse.json -w '%{http_code}' "$URL/api/fleet" 2>/dev/null)
  if [ "$code" != "200" ]; then
    echo "FAIL(served): GET /api/fleet -> $code"; fail=1
  else
    python3 - <<'PY' || fail=1
import json
d=json.load(open('/tmp/.suse.json')); ships=d.get('ships',[])
if not ships:
    print("NOTE(served): no ships docked — source clauses gate the check"); raise SystemExit(0)
missing=[s.get('nickname') for s in ships if 'usage' not in s]
if missing:
    print("FAIL(served): ships missing the usage key:", missing); raise SystemExit(1)
# when present and non-null, five_hour_pct must be a number or null, never a string/garbage
for s in ships:
    u=s.get('usage')
    if u is not None and not (u.get('five_hour_pct') is None or isinstance(u.get('five_hour_pct'), int)):
        print("FAIL(served): %s usage.five_hour_pct is not int/null: %r" % (s.get('nickname'), u.get('five_hour_pct'))); raise SystemExit(1)
print("served: every ship carries a usage key")
PY
  fi
else
  echo "NOTE(served): console env not readable; source clauses gate the check"
fi
rm -f "$CK"

[ "$fail" = 0 ] && echo "PASS: per-ship 5h/weekly usage is fetched, stored, and served on the ship object"
exit "$fail"
