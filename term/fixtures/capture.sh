#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# capture.sh — capture a worker pane's current screen as a /test-tick fixture.
#
# Usage:
#   ./term/fixtures/capture.sh                      # picks the first ready worker
#   ./term/fixtures/capture.sh <label>              # picks by label
#   ./term/fixtures/capture.sh <label> <category>   # also names the file
#
# Files land in term/fixtures/screens/ with the naming
# `<category>-<NNN>.txt` so /test-tick can read the expected category from
# the filename prefix.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIXTURE_DIR="$SCRIPT_DIR/screens"
mkdir -p "$FIXTURE_DIR"

TOK="$(cat ~/.observer-term-review/token 2>/dev/null || true)"
[ -n "$TOK" ] || { echo "no broker token at ~/.observer-term-review/token" >&2; exit 2; }
BASE="${BROKER_BASE:-http://127.0.0.1:8910}"

LABEL="${1:-}"
CATEGORY="${2:-unclear}"

# Validate category — anything goes for ad-hoc capture, but encourage
# the standard set.
case "$CATEGORY" in
  idle_prompt|permission_prompt|error|busy_progressing|busy_stuck|drifting|done|unclear) ;;
  *) echo "warning: '$CATEGORY' is not a standard category. Standard: idle_prompt permission_prompt error busy_progressing busy_stuck drifting done unclear." >&2 ;;
esac

PID=""
if [ -z "$LABEL" ]; then
  PID=$(curl -fsS -H "Authorization: Bearer $TOK" "$BASE/panes?role=worker" | python3 -c "
import sys,json
arr=json.load(sys.stdin)
arr=[p for p in arr if p['ready'] and p['connected']]
print(arr[0]['pane_id']) if arr else print('')")
else
  PID=$(curl -fsS -H "Authorization: Bearer $TOK" "$BASE/panes?role=all" | python3 -c "
import sys,json,os
label=os.environ['LBL']
arr=[p for p in json.load(sys.stdin) if p['label']==label]
print(arr[0]['pane_id']) if arr else print('')" LBL="$LABEL")
fi
[ -n "$PID" ] || { echo "no matching pane found" >&2; exit 1; }

# Next sequence number for this category.
N=1
while [ -f "$FIXTURE_DIR/${CATEGORY}-$(printf %03d "$N").txt" ]; do
  N=$((N+1))
done
OUT="$FIXTURE_DIR/${CATEGORY}-$(printf %03d "$N").txt"

curl -fsS -H "Authorization: Bearer $TOK" "$BASE/panes/$PID/screen" \
  | python3 -c "import sys,json; sys.stdout.write(json.load(sys.stdin)['text'])" \
  > "$OUT"

echo "captured pane $PID → $OUT"
echo "rename if the category was wrong; /test-tick reads the filename prefix."
