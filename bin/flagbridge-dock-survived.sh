#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-dock-survived.sh — the SECOND, INDEPENDENT oracle for one question:
#
#     did the operator's dock actually survive this console restart?
#
# WHY THIS EXISTS. `bin/flagbridge-deploy-check.sh` (w2) answers the same
# question from a snapshot its OWN pre-flight wrote. That is ONE source, and a
# verifier reading the driver's own log is not an independent oracle — yet the
# whole restart authorisation rests on the verdict. This script takes its truth
# from evidence that gate never touches:
#
#   * EXPECTED-DOCK TRUTH COMES FROM THE SHIP, NOT THE CONSOLE. The ship is a
#     NOSTROMO broker; `broker/src/pairing.rs` is what binds a Docking Code to a
#     `client_id` and refuses a second one. We ask the ship which consoles it
#     considers paired (`GET /pairing/clients/active`). We never ask the console
#     being restarted to vouch for itself.
#   * SURVIVAL IS PROVEN FUNCTIONALLY, NOT BY PRESENCE. A row in a JSON list is
#     not a dock — that is the "tested the wrong property" failure this fleet
#     keeps hitting. We require an AUTHENTICATED round-trip that returns REAL
#     DATA which only a surviving pairing record can produce.
#
# THE PROPERTIES, per (ship, client_id) the SHIP says is paired:
#   P1 PRESENT     the ship still holds the pairing: not revoked, not expired.
#   P2 IDENTITY    with --baseline, the ship's active client_id SET is unchanged.
#                  A NEW client_id means the console came back with a fresh
#                  identity and re-paired — the exact regression #366
#                  (`stable_client_id`) exists to prevent, which kills docks on
#                  the SECOND restart while the FIRST still looks fine.
#   P3 FUNCTIONAL  the console returns real data for that ship over the dock
#                  (`/api/ships/<id>/scrollback`, else `/api/ships/<id>`):
#                  HTTP 200 AND a non-empty payload. Unreachable without a
#                  surviving pairing.
#
# NON-VACUITY — asserted BEFORE anything is asserted about the fleet. w2 found
# this exact bug in its own gate: "no ship reports unpaired" passed trivially
# with zero ships. An empty input set here is a LOUD FAILURE, never a pass:
#   G1 at least one ship broker must be reachable
#   G2 the ships must report at least one ACTIVE pairing
#   G3 the console must be reachable and authenticate
# Each guard fails with a NAMED reason and its count.
#
# EXIT: 0 only on proven survival. Non-zero names which ship and which property.
#   0 survived · 2 vacuous (nothing to measure) · 3 console unreachable
#   4 a dock did not survive · 5 usage/config error
#
# SAFETY: read-only. It never restarts, installs, writes to a store, or touches
# /home/reviewer Point it at your OWN rig with your OWN port and NOSTROMO_REVIEW_FLAGBRIDGE_DIR.
# Secrets are passed via env indirection and never printed.
#
# USAGE
#   flagbridge-dock-survived.sh --snapshot /abs/path/baseline.json   # BEFORE restart
#   flagbridge-dock-survived.sh --baseline /abs/path/baseline.json   # AFTER restart
#   flagbridge-dock-survived.sh                                      # AFTER, no baseline
#
# ENV (all optional except the ship list + console credential)
#   FBDS_CONSOLE_URL    console base URL   (default https://127.0.0.1:8930)
#   FBDS_CONSOLE_PASS   console password   (or FBDS_CONSOLE_PASS_FILE)
#   FBDS_SHIPS          space/comma list of ship broker base URLs (SHIP SIDE)
#   FBDS_SHIP_TOKEN     pairing caller-class bearer (or FBDS_SHIP_TOKEN_FILE)
#   FBDS_TIMEOUT        per-request seconds (default 8)
#   FBDS_MIN_BYTES      min payload bytes that count as "real data" (default 1)
set -uo pipefail

PY="${PYTHON:-python3}"
TIMEOUT="${FBDS_TIMEOUT:-8}"
MIN_BYTES="${FBDS_MIN_BYTES:-1}"
CONSOLE="${FBDS_CONSOLE_URL:-https://127.0.0.1:8930}"
MODE="verify"; BASELINE=""; SNAPSHOT=""

while [ $# -gt 0 ]; do
  case "$1" in
    --snapshot) MODE="snapshot"; SNAPSHOT="${2:-}"; shift 2 ;;
    --baseline) BASELINE="${2:-}"; shift 2 ;;
    -h|--help)  sed -n '1,60p' "$0"; exit 0 ;;
    *) echo "FATAL: unknown argument '$1'" >&2; exit 5 ;;
  esac
done
[ "$MODE" = "snapshot" ] && [ -z "$SNAPSHOT" ] && { echo "FATAL: --snapshot needs an absolute path" >&2; exit 5; }

# ---- credentials, never echoed ----------------------------------------------
if [ -z "${FBDS_SHIP_TOKEN:-}" ] && [ -n "${FBDS_SHIP_TOKEN_FILE:-}" ] && [ -r "${FBDS_SHIP_TOKEN_FILE}" ]; then
  FBDS_SHIP_TOKEN="$(cat "${FBDS_SHIP_TOKEN_FILE}")"
fi
if [ -z "${FBDS_CONSOLE_PASS:-}" ] && [ -n "${FBDS_CONSOLE_PASS_FILE:-}" ] && [ -r "${FBDS_CONSOLE_PASS_FILE}" ]; then
  FBDS_CONSOLE_PASS="$(cat "${FBDS_CONSOLE_PASS_FILE}")"
fi
SHIPS_RAW="${FBDS_SHIPS:-}"
[ -z "$SHIPS_RAW" ] && { echo "VACUOUS: FBDS_SHIPS is empty — no ship to ask, so nothing can be proven." >&2; exit 2; }
SHIPS="$(echo "$SHIPS_RAW" | tr ',' ' ')"

say()  { printf '%s\n' "$*"; }
fail() { printf 'DOCK-SURVIVED: FAIL — %s\n' "$*" >&2; }

# =============================================================================
# PHASE 1 — SHIP-SIDE TRUTH. The console being restarted is NOT consulted here.
# =============================================================================
say "PHASE 1 — ship-side truth (GET /pairing/clients/active on each ship)"
TRUTH="$(mktemp)"; trap 'rm -f "$TRUTH" "${CJ:-}"' EXIT
: > "$TRUTH"
ships_total=0; ships_reachable=0; pairings=0

for ship in $SHIPS; do
  ships_total=$((ships_total+1))
  body="$(curl -sk --max-time "$TIMEOUT" \
            ${FBDS_SHIP_TOKEN:+-H "Authorization: Bearer ${FBDS_SHIP_TOKEN}"} \
            "${ship%/}/pairing/clients/active" 2>/dev/null)"
  if [ -z "$body" ]; then
    say "  ship $ship — UNREACHABLE or empty response"
    continue
  fi
  # The ship's own identity, so we can match the console's fleet entry EXACTLY.
  # Endpoint strings are NOT a reliable key: the pairing truth comes from the
  # ship's BROKER port while the console records the ship's BRIDGE port, so an
  # endpoint match silently misses and would fall through to a guess.
  iid="$(curl -sk --max-time "$TIMEOUT" "${ship%/}/healthz" 2>/dev/null \
        | "$PY" -c 'import json,sys
try: print(json.load(sys.stdin).get("instance_id") or "")
except Exception: print("")' 2>/dev/null)"
  n="$(env B="$body" S="$ship" I="$iid" "$PY" - "$TRUTH" <<'PY' 2>/dev/null
import json, os, sys
try:
    d = json.loads(os.environ["B"])
except Exception:
    print(-1); raise SystemExit
rows = d.get("clients") if isinstance(d, dict) else d
if not isinstance(rows, list):
    print(-1); raise SystemExit
out = 0
with open(sys.argv[1], "a") as fh:
    for c in rows:
        if not isinstance(c, dict):
            continue
        cid = c.get("client_id")
        if not cid:
            continue
        fh.write(json.dumps({"ship": os.environ["S"], "client_id": cid,
                             "instance_id": os.environ.get("I") or "",
                             "scope": c.get("scope"), "label": c.get("label"),
                             "expires_at": c.get("expires_at")}) + "\n")
        out += 1
print(out)
PY
)"
  if [ "${n:--1}" -lt 0 ] 2>/dev/null; then
    say "  ship $ship — response was not a parseable pairing list"
    continue
  fi
  ships_reachable=$((ships_reachable+1)); pairings=$((pairings+n))
  say "  ship $ship — reachable, $n active pairing(s)"
done

# ---- G1 / G2: the non-vacuity guards, asserted before any fleet claim --------
say "  examined: ships_configured=$ships_total ships_reachable=$ships_reachable active_pairings=$pairings"
if [ "$ships_reachable" -eq 0 ]; then
  fail "VACUOUS — 0 of $ships_total ship broker(s) were reachable. Nothing was measured, so nothing survived-or-not. (G1)"
  exit 2
fi
if [ "$pairings" -eq 0 ]; then
  fail "VACUOUS — $ships_reachable ship(s) reachable but 0 report an ACTIVE pairing. There is no dock to prove survived; a pass here would be the empty-fleet bug. (G2)"
  exit 2
fi

# ---- snapshot mode: record the ship-side truth and stop ----------------------
if [ "$MODE" = "snapshot" ]; then
  "$PY" - "$TRUTH" "$SNAPSHOT" <<'PY'
import json, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
json.dump({"captured": True, "count": len(rows), "pairings": rows},
          open(sys.argv[2], "w"), indent=1)
PY
  say "SNAPSHOT written: $SNAPSHOT ($pairings pairing(s)) — re-run with --baseline after the restart."
  exit 0
fi

# =============================================================================
# PHASE 2 — FUNCTIONAL PROOF. Real data over the dock, not presence in a list.
# =============================================================================
say ""
say "PHASE 2 — functional proof (authenticated round-trip returning real data)"

# ---- G3: the console must answer and authenticate ---------------------------
CJ="$(mktemp)"
if [ -z "${FBDS_CONSOLE_PASS:-}" ]; then
  fail "no console credential (FBDS_CONSOLE_PASS / _FILE) — cannot perform the authenticated round-trip. (G3)"
  exit 3
fi
LOGIN_BODY="$(env P="$FBDS_CONSOLE_PASS" "$PY" -c 'import json,os;print(json.dumps({"password":os.environ["P"]}))')"
code="$(curl -sk -c "$CJ" -o /dev/null -w '%{http_code}' --max-time "$TIMEOUT" \
        -X POST "${CONSOLE%/}/login" -H 'Content-Type: application/json' --data "$LOGIN_BODY" 2>/dev/null)"
unset LOGIN_BODY FBDS_CONSOLE_PASS
if [ "$code" != "200" ]; then
  fail "console $CONSOLE login -> HTTP ${code:-000}. Cannot prove any dock functional. (G3)"
  exit 3
fi
say "  console $CONSOLE — authenticated"

FLEET="$(curl -sk -b "$CJ" --max-time "$TIMEOUT" "${CONSOLE%/}/api/fleet" 2>/dev/null)"
if [ -z "$FLEET" ]; then
  fail "console returned no /api/fleet body. (G3)"
  exit 3
fi

# ---- P2 IDENTITY: compare the ship-side client_id SET against the baseline ---
identity_fail=0
if [ -n "$BASELINE" ]; then
  if [ ! -r "$BASELINE" ]; then
    fail "--baseline '$BASELINE' is not readable — refusing to skip the identity check silently."
    exit 5
  fi
  ident="$(env T="$TRUTH" B="$BASELINE" "$PY" <<'PY'
import json, os
now = {(r["ship"], r["client_id"]) for r in
       (json.loads(l) for l in open(os.environ["T"]) if l.strip())}
base = json.load(open(os.environ["B"]))
was = {(r["ship"], r["client_id"]) for r in base.get("pairings", [])}
lost, gained = sorted(was - now), sorted(now - was)
if lost or gained:
    for s, c in lost:
        print(f"LOST\t{s}\t{c}")
    for s, c in gained:
        print(f"NEW\t{s}\t{c}")
else:
    print("SAME")
PY
)"
  if [ "$ident" != "SAME" ]; then
    identity_fail=1
    say "  P2 IDENTITY — CHANGED across the restart:"
    printf '%s\n' "$ident" | while IFS=$'\t' read -r kind s c; do
      [ -z "${kind:-}" ] && continue
      if [ "$kind" = "LOST" ]; then
        fail "P2 IDENTITY — ship $s LOST pairing client_id=$c across the restart (its dock is gone)."
      else
        fail "P2 IDENTITY — ship $s shows a NEW client_id=$c: the console came back with a FRESH identity and re-paired. This is the stable_client_id regression (#366) — the FIRST restart can look fine while the SECOND kills every dock."
      fi
    done
  else
    say "  P2 IDENTITY — ship-side client_id set UNCHANGED across the restart"
  fi
else
  say "  P2 IDENTITY — skipped (no --baseline given; run --snapshot before the restart for this check)"
fi

# ---- P1 + P3 per expected pairing -------------------------------------------
checked=0; failed=0
while IFS= read -r line; do
  [ -z "$line" ] && continue
  ship="$( env L="$line" "$PY" -c 'import json,os;print(json.loads(os.environ["L"])["ship"])')"
  cid="$(  env L="$line" "$PY" -c 'import json,os;print(json.loads(os.environ["L"])["client_id"])')"
  checked=$((checked+1))

  # P1 PRESENT — the ship listed it as ACTIVE (already filtered by the broker on
  # !revoked && expires_at > now), and it carries a real expiry.
  exp="$(env L="$line" "$PY" -c 'import json,os;print(json.loads(os.environ["L"]).get("expires_at") or 0)')"
  if [ "${exp:-0}" = "0" ]; then
    fail "P1 PRESENT — ship $ship client_id=$cid has no expiry: not a live pairing record."
    failed=$((failed+1)); continue
  fi

  # Map this ship to the console's ship entry BY INSTANCE_ID (exact). Endpoints
  # differ between the two sides (broker port vs bridge port), so matching on
  # them would silently miss and then guess.
  want_iid="$(env L="$line" "$PY" -c 'import json,os;print(json.loads(os.environ["L"]).get("instance_id") or "")')"
  sid="$(env F="$FLEET" I="$want_iid" "$PY" <<'PY'
import json, os
try:
    f = json.loads(os.environ["F"])
except Exception:
    print(""); raise SystemExit
want = os.environ.get("I") or ""
for s in (f.get("ships") or []):
    iid = s.get("instance_id")
    if iid and want and iid == want:
        print(iid); raise SystemExit
print("")
PY
)"
  if [ -z "$sid" ]; then
    fail "P3 FUNCTIONAL — ship $ship (client_id=$cid) is paired ship-side but the console lists NO matching ship: the dock did not come back."
    failed=$((failed+1)); continue
  fi

  # P3 FUNCTIONAL — real data over the dock. Scrollback first (real pty bytes);
  # fall back to the ship detail. Presence in a list is explicitly NOT accepted.
  ok=0; why=""
  for path in "/api/ships/$sid/scrollback" "/api/ships/$sid"; do
    resp="$(curl -sk -b "$CJ" --max-time "$TIMEOUT" -w '\n%{http_code}' "${CONSOLE%/}$path" 2>/dev/null)"
    hc="$(printf '%s' "$resp" | tail -n1)"
    payload="$(printf '%s' "$resp" | sed '$d')"
    if [ "$hc" != "200" ]; then why="$path -> HTTP ${hc:-000}"; continue; fi
    real="$(env P="$payload" M="$MIN_BYTES" "$PY" <<'PY'
import json, os
p = os.environ["P"]; m = int(os.environ["M"] or 1)
try:
    d = json.loads(p)
except Exception:
    print(1 if len(p.strip()) >= m else 0); raise SystemExit
# Real data means CONTENT, not an empty envelope: any non-empty string/list in
# the body counts; an empty object/list/"" does not.
def size(x):
    if isinstance(x, str):  return len(x.strip())
    if isinstance(x, (list, dict)): return sum(size(v) for v in (x.values() if isinstance(x, dict) else x)) + len(x)
    if x is None: return 0
    return 1
print(1 if size(d) >= m else 0)
PY
)"
    if [ "$real" = "1" ]; then ok=1; why="$path"; break; fi
    why="$path -> 200 but empty payload (presence, not survival)"
  done

  if [ "$ok" = "1" ]; then
    say "  ok   ship $ship client_id=$cid — P1 present, P3 real data via $why"
  else
    fail "P3 FUNCTIONAL — ship $ship client_id=$cid: no real data over the dock ($why). Presence in a list is not survival."
    failed=$((failed+1))
  fi
done < "$TRUTH"

# =============================================================================
# VERDICT
# =============================================================================
# ---- P4 ORPHANS ------------------------------------------------------------
# A console holds exactly ONE identity per ship, so a ship listing several ACTIVE
# pairings is holding stale rows — most often the pre-first-deploy console, whose
# credential died with its process. Measured on the rig: after a first deploy the
# ship listed 3 active pairings and only 1 was live.
#
# This matters because P3 proves the SHIP's dock is functional, NOT that every
# listed client_id is live: one working console makes every row on that ship look
# healthy. Saying "all 3 pairings survived" would be false. Reported, not fatal
# by default (it is hygiene, not a broken dock) — FBDS_STRICT_ORPHANS=1 to fail.
orphan_note=""
while IFS= read -r sline; do
  [ -z "$sline" ] && continue
  cnt="$(grep -c "\"ship\": \"$sline\"" "$TRUTH" 2>/dev/null || echo 0)"
  if [ "${cnt:-0}" -gt 1 ]; then
    orphan_note="${orphan_note}  P4 ORPHANS — ship $sline lists $cnt ACTIVE pairings; a console holds ONE identity per ship, so $((cnt-1)) are probably stale (e.g. the pre-first-deploy console). P3 proves the ship's dock works, not that every client_id is live. Revoke the stale rows: DELETE <ship>/pairing/clients/<client_id>."$'\n'
  fi
done < <("$PY" -c '
import json,sys
seen=[]
for l in open(sys.argv[1]):
    l=l.strip()
    if not l: continue
    s=json.loads(l)["ship"]
    if s not in seen: seen.append(s)
print("\n".join(seen))' "$TRUTH")

say ""
if [ -n "$orphan_note" ]; then
  printf '%s' "$orphan_note"
  if [ "${FBDS_STRICT_ORPHANS:-0}" = "1" ]; then
    failed=$((failed+1))
  fi
fi
say "examined: $checked expected pairing(s) from $ships_reachable reachable ship(s)"
if [ "$checked" -eq 0 ]; then
  fail "VACUOUS — 0 pairings examined in phase 2 despite $pairings ship-side. (G2)"
  exit 2
fi
if [ "$identity_fail" -ne 0 ] || [ "$failed" -ne 0 ]; then
  say "DOCK-SURVIVED: FAIL — $failed of $checked pairing(s) failed$([ "$identity_fail" -ne 0 ] && echo ", plus an IDENTITY change")."
  exit 4
fi
# Wording matters: P3 proves the SHIP's dock serves real data. It does NOT prove
# every listed client_id is a live console (see P4), so this no longer claims it.
say "DOCK-SURVIVED: PASS — every ship with a ship-side pairing serves real data over its dock ($checked pairing(s) across $ships_reachable ship(s) checked)."
exit 0
