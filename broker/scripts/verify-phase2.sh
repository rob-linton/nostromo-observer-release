#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Walks the Phase 2 verification steps: lists panes, checks ready, fetches
# screen, fetches scrollback, tries input on ready vs not-ready, tests pause.
set -euo pipefail

TOKEN="$(cat ~/.observer-term-review/token)"
BASE="${BROKER_BASE:-http://127.0.0.1:8910}"
H=(-H "Authorization: Bearer $TOKEN")

say() { printf "\n===== %s =====\n" "$*"; }

say "1. panes (workers only)"
curl -fsS "${H[@]}" "$BASE/panes?role=worker" | python3 -m json.tool

WID=$(curl -fsS "${H[@]}" "$BASE/panes?role=worker" | python3 -c "
import sys,json
arr=json.load(sys.stdin)
print(arr[0]['pane_id']) if arr else print('')
")
if [ -z "$WID" ]; then
  echo "no worker pane registered yet — click 'Spawn worker' in term window first."
  exit 1
fi
echo "using worker pane: $WID"

say "2. ready / paused / user_active state"
curl -fsS "${H[@]}" "$BASE/panes/$WID" | python3 -c "
import sys,json
p=json.load(sys.stdin)
for k in ['ready','paused','user_active','connected','idle_for_secs','cols','rows','dropped_output_frames']:
    print(f'  {k} = {p[k]}')"

say "3. last 5 scrollback lines"
curl -fsS "${H[@]}" "$BASE/panes/$WID/scrollback?lines=5" | python3 -c "
import sys,json
p=json.load(sys.stdin)
print(f'  total_lines_available = {p[\"total_lines_available\"]}')
print('  --- last 5 ---')
print(p['text'])
print('  ------------')"

say "4. send input 'echo hello-from-broker' (only works if ready=true)"
RESP=$(curl -s -w "\n__HTTP__%{http_code}" "${H[@]}" -H 'content-type: application/json' \
  -X POST -d '{"text":"echo hello-from-broker","press_enter":true}' "$BASE/panes/$WID/input")
echo "$RESP"

say "5. toggle pause via API (server-side), expect title bar ⏸ in term"
curl -fsS "${H[@]}" -H 'content-type: application/json' \
  -X POST -d '{"paused":true,"reason":"verification step"}' "$BASE/panes/$WID/paused" | python3 -m json.tool

echo "  --- now try input while paused, expect 403 paused ---"
curl -s -w "\nHTTP %{http_code}\n" "${H[@]}" -H 'content-type: application/json' \
  -X POST -d '{"text":"x"}' "$BASE/panes/$WID/input"

say "6. unpause"
curl -fsS "${H[@]}" -H 'content-type: application/json' \
  -X POST -d '{"paused":false}' "$BASE/panes/$WID/paused" | python3 -m json.tool

say "7. audit log tail (last 6 rows)"
tail -6 ~/.observer-term-review/audit-*.jsonl 2>/dev/null
