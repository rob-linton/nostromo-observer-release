#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-slack-mirror-fresh.sh — verify the -inform mirror is being posted (H19/§9.6.2).
#
# The controller mirrors its activity to the -inform channel every tick. If that stops
# (a wedged loop, a broken Slack path), the operator loses visibility. This joins the
# watchdog set: it reads the ACTIVE-mode inform channel via the broker's GET /slack/raw
# and checks that the newest 🛰️ (NOSTROMO-authored) post is recent. Mode-aware:
# #nostromo-fleet-inform when NOSTROMO_FLEET_CHANNELS=1, else nostromo-$LOGIN-inform.
#
# Exit 0 = fresh (or Slack/broker unavailable — never a false alarm); 1 = STALE.
# Usage: check-slack-mirror-fresh.sh [max_age_secs]   (default 1800 = 30 min)
set -euo pipefail

MAX_AGE="${1:-1800}"
LOGIN="$(id -un)"
TOKEN_FILE="${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token"

if [ "${NOSTROMO_FLEET_CHANNELS:-0}" = "1" ]; then
  CHANNEL="#nostromo-fleet-inform"
else
  CHANNEL="nostromo-${LOGIN}-inform"
fi

# Broker base URL (session-aware): OBSERVER_TERM_BROKER_URL, else BROKER_BIND's port.
BASE="${OBSERVER_TERM_BROKER_URL:-}"
if [ -z "$BASE" ]; then
  PORT="${BROKER_BIND##*:}"
  BASE="http://127.0.0.1:${PORT:-8910}"
fi

if [ ! -r "$TOKEN_FILE" ]; then
  echo "check-slack-mirror-fresh: no broker token ($TOKEN_FILE) — skipping (OK)"
  exit 0
fi
TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"

# Fetch recent messages; on any failure, do NOT false-alarm.
RESP="$(curl -fsS -H "Host: 127.0.0.1" -H "Authorization: Bearer ${TOKEN}" \
  "${BASE}/slack/raw?channel=$(python3 -c 'import urllib.parse,sys;print(urllib.parse.quote(sys.argv[1]))' "$CHANNEL")" 2>/dev/null || true)"
if [ -z "$RESP" ]; then
  echo "check-slack-mirror-fresh: broker/Slack unreachable — skipping (OK)"
  exit 0
fi

# Newest 🛰️-authored post's ts vs now (the mirror leads every post with 🛰️).
# Pass RESP via env, not stdin, so the -c script isn't the stdin the pipe would be.
NEWEST_TS="$(RESP="$RESP" python3 -c '
import json, os
try:
    d = json.loads(os.environ.get("RESP", ""))
except Exception:
    print(""); raise SystemExit
if not d.get("ok"):
    print(""); raise SystemExit
own = [m for m in (d.get("messages") or []) if (m.get("text") or "").lstrip().startswith("\U0042B7F1")]
print(own[-1]["ts"] if own else "")
')"

if [ -z "$NEWEST_TS" ]; then
  echo "check-slack-mirror-fresh: no 🛰️ mirror post found in ${CHANNEL} — STALE"
  exit 1
fi

NOW="$(date +%s)"
AGE="$(python3 -c 'import sys;print(int(float(sys.argv[1])-float(sys.argv[2])))' "$NOW" "$NEWEST_TS")"
if [ "$AGE" -gt "$MAX_AGE" ]; then
  echo "check-slack-mirror-fresh: last mirror post ${AGE}s ago (> ${MAX_AGE}s) in ${CHANNEL} — STALE"
  exit 1
fi
echo "check-slack-mirror-fresh: OK — last mirror post ${AGE}s ago in ${CHANNEL}"
exit 0
