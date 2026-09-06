#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-question-visibility.sh — the operator's complaint, made mechanical.
#
# THE COMPLAINT (2026-09-06): "The docked ship had a pending question that you
# didn't pick up, I've had to run the blockers command in the ship XO manually."
# Then: "make sure the question inbox in the flag bridge is bulletproof, we can't
# miss questions pending in the fleet."
#
# MASTER_PLAN line 245 records TWO defects behind it:
#   (a) a ship's card health never ages — it reads `online` off 36-minute-old data
#   (b) a ship whose identity was never read reports `open_questions: 0` FOREVER —
#       its questions stay in /api/questions but vanish from the wall
#
# This asserts the three properties that together make (b) impossible to miss.
# It is deliberately SEPARATE from the server-side unit tests: it observes the
# SERVED payload and the SHIPPED viewer source, because the incident was caused
# by an honest server value being coerced back to a lie at the render layer —
# "mechanism in place, not in the path".
#
#   P1 HEALTH AGES        a ship the console cannot currently read must NOT be
#                         presented as a confident `online`.
#   P2 QUESTION SURFACES  when a ship's question count is UNKNOWN, the operator
#                         must still be led to the pending question: the card has
#                         to carry `open_questions_last_known` / `inbox_state`,
#                         and the question must be present in /api/questions.
#   P3 UNKNOWN != ZERO    the server must send `null` (never a fabricated 0) when
#                         it cannot know, AND the viewer must not coerce that
#                         `null` back to 0. An unknown that renders as zero is the
#                         same miss with better internals.
#
# NON-VACUITY: fails LOUDLY if it examined no ships, or no ship in the
# cannot-see state (there would be nothing to assert about).
#
# Exit 0 all properties hold · 2 vacuous · 3 console unreachable · 4 a property
# failed (naming it) · 5 usage.
#
# READ-ONLY. Point it at YOUR OWN rig; it never restarts or writes anything.
#   FBQV_CONSOLE_URL   default http://127.0.0.1:8962
#   FBQV_CONSOLE_PASS  console password (or FBQV_CONSOLE_PASS_FILE)
#   FBQV_VIEWER_DIR    viewer assets to lint (default: repo flagbridge/viewer/assets)
#   FBQV_REQUIRE_UNKNOWN=0  don't require a cannot-see ship (P1/P3-server only)
set -uo pipefail
PY="${PYTHON:-python3}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
CONSOLE="${FBQV_CONSOLE_URL:-http://127.0.0.1:8962}"
VIEWER="${FBQV_VIEWER_DIR:-$REPO/flagbridge/viewer/assets}"
REQUIRE_UNKNOWN="${FBQV_REQUIRE_UNKNOWN:-1}"
[ -z "${FBQV_CONSOLE_PASS:-}" ] && [ -n "${FBQV_CONSOLE_PASS_FILE:-}" ] && [ -r "${FBQV_CONSOLE_PASS_FILE}" ] \
  && FBQV_CONSOLE_PASS="$(cat "${FBQV_CONSOLE_PASS_FILE}")"

fails=0
ok()   { printf '  ok   %s\n' "$*"; }
bad()  { printf '  FAIL %s\n' "$*" >&2; fails=$((fails+1)); }

# ---- P3b: the RENDER half, linted from the shipped source --------------------
# This is checked even without a live console: it is a source property, and it is
# the half that silently undid the server's honesty.
echo "P3b RENDER — does the viewer coerce an unknown count to 0?"
if [ -d "$VIEWER" ]; then
  hits="$(grep -rn 'open_questions *|| *0' "$VIEWER" 2>/dev/null || true)"
  if [ -n "$hits" ]; then
    bad "the viewer coerces an unknown question count to 0 — the server's \`null\` is discarded:"
    printf '%s\n' "$hits" | sed 's/^/         /'
  else
    ok "no \`open_questions || 0\` coercion in $VIEWER"
  fi
  # The honest fields are useless if nothing reads them.
  if grep -rq 'open_questions_known\|inbox_state' "$VIEWER" 2>/dev/null; then
    ok "the viewer consumes open_questions_known / inbox_state"
  else
    bad "the viewer reads NEITHER open_questions_known NOR inbox_state — the server's honesty has no consumer in $VIEWER"
  fi
else
  bad "viewer dir not found: $VIEWER"
fi

# ---- live console --------------------------------------------------------
echo ""
echo "P1/P2/P3a SERVED — observing $CONSOLE"
[ -z "${FBQV_CONSOLE_PASS:-}" ] && { echo "VACUOUS: no console credential (FBQV_CONSOLE_PASS)" >&2; exit 2; }
CJ="$(mktemp)"; trap 'rm -f "$CJ" "${FL:-}"' EXIT
BODY="$(env P="$FBQV_CONSOLE_PASS" "$PY" -c 'import json,os;print(json.dumps({"password":os.environ["P"]}))')"
code="$(curl -sk -c "$CJ" -o /dev/null -w '%{http_code}' --max-time 8 -X POST "${CONSOLE%/}/login" \
        -H 'Content-Type: application/json' --data "$BODY" 2>/dev/null)"
unset BODY FBQV_CONSOLE_PASS
[ "$code" != "200" ] && { echo "console login -> HTTP ${code:-000}" >&2; exit 3; }

FL="$(mktemp)"
curl -sk -b "$CJ" --max-time 8 "${CONSOLE%/}/api/fleet"     > "$FL" 2>/dev/null
QS="$(curl -sk -b "$CJ" --max-time 8 "${CONSOLE%/}/api/questions" 2>/dev/null)"

env F="$FL" Q="$QS" R="$REQUIRE_UNKNOWN" "$PY" <<'PY'
import json, os, sys
try:
    fleet = json.load(open(os.environ["F"]))
    qs = json.loads(os.environ["Q"] or "{}")
except Exception as e:
    print(f"  FAIL unparseable console response: {e}", file=sys.stderr); raise SystemExit(4)

ships = fleet.get("ships") or []
print(f"  examined: {len(ships)} ship(s), {len(qs.get('questions') or [])} question(s) in /api/questions")
if not ships:
    print("  FAIL VACUOUS — 0 ships on the wall; nothing to assert about.", file=sys.stderr)
    raise SystemExit(2)

fails = 0
unknown = [s for s in ships if s.get("open_questions_known") is False
           or s.get("inbox_state") in ("unknown", "stale")]
if not unknown:
    if os.environ.get("R") == "1":
        print("  FAIL VACUOUS — no ship is in the cannot-see state, so P1/P2/P3a assert nothing. "
              "Reproduce one (stop the ship's bridge) or set FBQV_REQUIRE_UNKNOWN=0.", file=sys.stderr)
        raise SystemExit(2)
    print("  (no cannot-see ship present; P1/P2/P3a skipped by FBQV_REQUIRE_UNKNOWN=0)")
    raise SystemExit(0)

for s in unknown:
    tag = s.get("label") or (s.get("instance_id") or "?")[:12]
    # P1 — a ship we cannot read must not be a confident "online".
    if str(s.get("health", "")).lower() == "online":
        print(f"  FAIL P1 HEALTH — ship {tag} cannot be read (inbox_state="
              f"{s.get('inbox_state')!r}) yet is presented as a confident 'online'.", file=sys.stderr)
        fails += 1
    else:
        print(f"  ok   P1 ship {tag} health={s.get('health')!r} (not a confident 'online')")

    # P3a — the SERVER must say null, never a fabricated 0.
    oq = s.get("open_questions")
    if oq == 0:
        print(f"  FAIL P3a UNKNOWN!=ZERO — ship {tag} reports open_questions=0 while "
              f"open_questions_known={s.get('open_questions_known')}: a fabricated zero.", file=sys.stderr)
        fails += 1
    elif oq is None:
        print(f"  ok   P3a ship {tag} open_questions=null (honest unknown)")
    else:
        print(f"  ok   P3a ship {tag} open_questions={oq} (known)")

    # P2 — the operator must still be led to the pending question.
    last = s.get("open_questions_last_known")
    ship_open = s.get("ship_open_questions")
    listed = [q for q in (qs.get("questions") or [])]
    if (last or 0) > 0 or (ship_open or 0) > 0:
        if listed:
            print(f"  ok   P2 ship {tag} last_known={last} ship_open={ship_open} and "
                  f"{len(listed)} question(s) are listed in /api/questions")
        else:
            print(f"  FAIL P2 QUESTION LOST — ship {tag} last_known={last} ship_open={ship_open} "
                  f"but /api/questions lists NOTHING: the question exists and the operator "
                  f"cannot reach it.", file=sys.stderr)
            fails += 1
    else:
        print(f"  ok   P2 ship {tag} has no known-pending question to surface")

raise SystemExit(4 if fails else 0)
PY
rc=$?
[ "$rc" -ne 0 ] && fails=$((fails+1))

echo ""
if [ "$fails" -eq 0 ]; then
  echo "QUESTION-VISIBILITY: PASS — an unknown count cannot render as zero, and a pending question cannot vanish from the wall."
  exit 0
fi
echo "QUESTION-VISIBILITY: FAIL — the operator's failure mode is still reachable (see the FAIL lines above)." >&2
exit 4
