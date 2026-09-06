#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-restart-preflight.sh — run this BEFORE restarting a ship's broker to
# revive its Fleet Inbox.
#
# ============================================================================
# WHAT A RESTART WILL AND WILL NOT FIX  (read this before you restart anything)
# ============================================================================
#
# A restart WILL:
#   * revive `ask_operator` — but ONLY if the ship's .env carries a non-empty
#     NOSTROMO_CALLSIGN. `broker/src/identity.rs::callsign()` reads that variable
#     from the PROCESS ENV, which is fixed at exec, and `questions.rs::ask`
#     refuses an empty callsign outright with `callsign-required`. Proven live on
#     two brokers built from ONE binary, differing only in their env:
#         no NOSTROMO_CALLSIGN  -> {"ok":false,"error":"callsign-required"}
#         NOSTROMO_CALLSIGN set -> {"ok":true,"id":"RIGSHIP-q1"}
#   * (once the console is also on a build with PR #365) let a stale ship read
#     `degraded` instead of a confident `online`.
#
# A restart will NOT:
#   * help AT ALL if the ship's .env has no NOSTROMO_CALLSIGN. Then it is a
#     `setup.sh` run first, not a restart — and telling you WHICH case you are in
#     before you restart and find the inbox still dark is this script's whole job.
#
# ONE FIX DOES BOTH — do not do two.
#   Put NOSTROMO_CALLSIGN in the ship's .env and restart its broker and you get
#   BOTH: `ask_operator` works AND the ship gets NAMED on the wall. The console's
#   label is `callsign -> nickname -> None` (`server.rs::ship_label`), and that
#   callsign is the ship's OWN reported identity, refreshed from the stream frame
#   (`server.rs:2229`). `identified = label.is_some() && (roster non-empty ||
#   summary present)`, so for a ship that has already reported a summary the label
#   is the only missing conjunct.
#
#   A console NICKNAME is NOT a required second step, and it costs more than it
#   looks. There is no rename endpoint (only GET/DELETE on `/api/ships/:id`), so
#   setting one means RE-DOCKING through the DOCK screen with a valid Docking
#   Code — an artifact you may not have. And once a callsign lands it OVERRIDES
#   the nickname anyway, because ship_label prefers it. Use a nickname only for a
#   ship you cannot restart or whose .env you cannot edit.
#
#   LEGACY-BRIDGE CAVEAT: identity is embedded in the roster envelope only by the
#   NEW bridge ("absent on the legacy bridge", `flagbridge/src/wire.rs:43-45`). On
#   a legacy bridge the console learns identity at DOCK time only — the 5 s health
#   poll calls `adapter.identity()` purely as a liveness probe and DISCARDS the
#   result (`server.rs:2169-2173`). So if you restart with a callsign set and the
#   wall STILL reads UNIDENTIFIED, that is this case: restart the CONSOLE, which
#   replays the docks. No Docking Code needed.
#
# ============================================================================
# THE RULE THIS SCRIPT ENFORCES
# ============================================================================
# "I could not check" must NEVER render as "checked and fine". A ship whose .env
# cannot be read (a different unix user, a different box, a missing path) is
# reported UNKNOWN and exits non-zero — it is never counted as ready. This is the
# same inversion that made a console we could not log into read as a console with
# nothing to report.
#
# Usage:
#   bin/nostromo-restart-preflight.sh                    # discover clones on this box
#   bin/nostromo-restart-preflight.sh --repo /path/to/clone [--repo ...]
#   bin/nostromo-restart-preflight.sh --json             # machine-readable
#   bin/nostromo-restart-preflight.sh --probe            # also ask the RUNNING broker
#                                                        # what callsign it actually has
#
# SEAM (agreed with cso-w6, 2026-09-07). This is deliberately a STANDALONE script
# and not a step inside `bin/flagbridge-first-deploy.sh`, because that script runs
# on the CONSOLE box while this check is about the SHIP's `.env` — and a ship can
# be a different host entirely (e.g. `192.0.2.101:8921`). Folding it in would work
# only for the co-located case and silently no-op for the real one, which is the
# same "looked fine because I could not look" inversion this script exists to
# prevent. w6's mint block is where the operator is already told to go do
# something ON the ship, so pointing at this from there is the right seam:
#     bash bin/nostromo-restart-preflight.sh --repo <ship-clone> || true
# It composes exactly like w6 already composes w2's gate (an env knob + a
# subprocess call), so adopting it is a one-line change in w6's file, not a merge.
#
# Exit codes (a superset of "did it work", deliberately distinguishable):
#   0  every checked ship is READY to restart (non-empty callsign in .env)
#   1  at least one ship is BLOCKED (.env readable, callsign missing/empty)
#   2  at least one ship is UNKNOWN (.env could NOT be read) — loudest, because
#      an unverifiable ship must not be mistaken for a verified one
#   5  usage error
# UNKNOWN outranks BLOCKED: a definite problem you can see is safer than one you
# cannot.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SELF_REPO="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-python3}"

REPOS=()
JSON=0
PROBE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --repo)   shift; [ $# -gt 0 ] || { echo "FATAL: --repo needs a path" >&2; exit 5; }; REPOS+=("$1") ;;
    --repo=*) REPOS+=("${1#*=}") ;;
    --json)   JSON=1 ;;
    --probe)  PROBE=1 ;;
    -h|--help) sed -n '1,84p' "$0"; exit 0 ;;
    *) echo "FATAL: unknown argument '$1'" >&2; exit 5 ;;
  esac
  shift
done

# ---- discovery ---------------------------------------------------------------
# Default: every NOSTROMO clone under /home/*/src that has actually been
# CONFIGURED as a ship — i.e. it has a `.env`. A clone with no `.env` at all was
# never `setup.sh`-run; it is a dev clone, not a ship, and reporting it UNKNOWN
# would be crying wolf. An UNKNOWN nobody believes is worth exactly as much as a
# check that cannot fail, so the noisy ones are listed separately as SKIPPED and
# do not touch the exit code.
#
# A clone whose `.env` EXISTS but cannot be read (another unix user) IS still
# discovered and IS reported UNKNOWN — that is the case this script exists for.
#
# An explicit --repo is ALWAYS reported, because there the caller has asserted
# "this is a ship", and a missing .env on a ship is a real finding.
SKIPPED=()
DISCOVERED=0
if [ ${#REPOS[@]} -eq 0 ]; then
  DISCOVERED=1
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    if [ -e "$d/.env" ]; then REPOS+=("$d"); else SKIPPED+=("$d"); fi
  done < <(
    for c in /home/*/src/*/; do
      c="${c%/}"
      [ -f "$c/setup.sh" ] && [ -e "$c/broker/Cargo.toml" ] && echo "$c"
    done 2>/dev/null
  )
  if [ ${#REPOS[@]} -eq 0 ]; then
    echo "PREFLIGHT: found no CONFIGURED ship (no clone under /home/*/src has a .env)." >&2
    echo "  This is NOT a pass — it means there was nothing here to check." >&2
    echo "  Pass --repo <path> explicitly, or run this ON the ship you intend to restart." >&2
    exit 2
  fi
fi

# ---- probe the RUNNING broker (optional) --------------------------------------
# The whole failure mode is ".env is correct but the RUNNING process predates it",
# so comparing the two is the actual diagnostic: it says whether a restart is
# needed at all, or whether it would change nothing.
probe_live_callsign() { # probe_live_callsign <repo> -> prints callsign | "" | "?"
  local repo="$1" bind token url
  [ "$PROBE" = "1" ] || { echo "?"; return; }
  bind="$("$PY" - "$repo/.env" <<'PY' 2>/dev/null
import sys,os,re
p=sys.argv[1]
v=""
try:
    for raw in open(p,encoding="utf-8",errors="replace"):
        raw=raw.strip()
        if raw.startswith("export "): raw=raw[7:]
        if raw.startswith("#") or "=" not in raw: continue
        k,_,val=raw.partition("=")
        if k.strip()=="BROKER_BIND":
            val=val.strip()
            if len(val)>1 and val[0]==val[-1] and val[0] in "\"'": val=val[1:-1]
            v=val.strip()
except Exception: pass
print(v)
PY
)"
  [ -n "$bind" ] || { echo "?"; return; }
  token="${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token"
  [ -r "$token" ] || { echo "?"; return; }
  url="http://${bind}/identity"
  "$PY" - "$url" "$(cat "$token" 2>/dev/null)" <<'PY' 2>/dev/null || echo "?"
import sys,json,urllib.request
url,tok=sys.argv[1],sys.argv[2]
try:
    r=urllib.request.Request(url,headers={"Authorization":f"Bearer {tok}"})
    with urllib.request.urlopen(r,timeout=5) as resp:
        d=json.load(resp)
    c=d.get("callsign")
    print("" if c is None else str(c))
except Exception:
    print("?")
PY
}

# ---- the check ---------------------------------------------------------------
# Parsed with the SAME semantics broker/startup.sh + identity.rs::callsign() use:
#   * an optional leading `export `
#   * surrounding single or double quotes stripped
#   * the value TRIMMED, and a whitespace-only value counted as EMPTY
#   * LAST assignment wins (the loader exports each line in order)
# Matching those exactly matters: a naive `grep -c '^NOSTROMO_CALLSIGN=.\+'` would
# pass a line like `NOSTROMO_CALLSIGN="   "`, which the broker treats as absent.
check_repo() { # -> "<status>|<callsign>|<detail>"
  local repo="$1" envf="$repo/.env"
  if [ ! -e "$envf" ]; then
    echo "UNKNOWN||no .env at $envf — cannot tell whether a restart would help"
    return
  fi
  if [ ! -r "$envf" ]; then
    echo "UNKNOWN||.env exists but is NOT READABLE by $(id -un) (owner: $(stat -c '%U' "$envf" 2>/dev/null || echo '?')) — run this ON that ship, or as that login"
    return
  fi
  "$PY" - "$envf" <<'PY'
import sys
path=sys.argv[1]
val=None            # None = key never seen; "" = seen but empty
try:
    for raw in open(path,encoding="utf-8",errors="replace"):
        raw=raw.rstrip("\r\n").strip()
        if raw.startswith("export "): raw=raw[7:]
        if not raw or raw.startswith("#") or "=" not in raw: continue
        k,_,v=raw.partition("=")
        if k.strip()!="NOSTROMO_CALLSIGN": continue
        v=v.strip()
        if len(v)>1 and v[0]==v[-1] and v[0] in "\"'": v=v[1:-1]
        val=v.strip()          # LAST assignment wins, mirroring the .env loader
except Exception as e:
    print(f"UNKNOWN||.env could not be parsed ({e}) — UNKNOWN, not fine"); sys.exit(0)
if val is None:
    print("BLOCKED||no NOSTROMO_CALLSIGN line at all (an .env predating the S7 fleet vars)")
elif val=="":
    print("BLOCKED||NOSTROMO_CALLSIGN is present but EMPTY — identity.rs trims and treats it as absent")
else:
    print(f"READY|{val}|non-empty callsign; a restart will pick this up")
PY
}

# ---- run ---------------------------------------------------------------------
ready=0; blocked=0; unknown=0
rows_json=""

for repo in "${REPOS[@]}"; do
  res="$(check_repo "$repo")"
  status="${res%%|*}"; rest="${res#*|}"
  callsign="${rest%%|*}"; detail="${rest#*|}"
  live="$(probe_live_callsign "$repo")"

  case "$status" in
    READY)   ready=$((ready+1)) ;;
    BLOCKED) blocked=$((blocked+1)) ;;
    *)       unknown=$((unknown+1)) ;;
  esac

  # The comparison that actually decides whether to restart.
  verdict=""
  if [ "$status" = "READY" ]; then
    if [ "$live" = "?" ]; then
      verdict="restart WILL set callsign=$callsign (running broker not probed)"
    elif [ -z "$live" ]; then
      verdict="RESTART NEEDED — .env has $callsign but the RUNNING broker has NO callsign"
    elif [ "$live" = "$callsign" ]; then
      verdict="already live as $live — a restart is NOT needed for the inbox"
    else
      verdict="running broker says '$live' but .env says '$callsign' — restart adopts .env"
    fi
  fi

  if [ "$JSON" = "1" ]; then
    rows_json="$rows_json$("$PY" - "$repo" "$status" "$callsign" "$detail" "$live" "$verdict" <<'PY'
import json,sys
repo,status,callsign,detail,live,verdict=sys.argv[1:7]
print(json.dumps({"repo":repo,"status":status,
                  "env_callsign":callsign or None,
                  "live_callsign":(None if live in("?","") else live),
                  "live_probed": live!="?",
                  "detail":detail,"verdict":verdict or None}))
PY
),"
  else
    case "$status" in
      READY)   mark="READY  " ;;
      BLOCKED) mark="BLOCKED" ;;
      *)       mark="UNKNOWN" ;;
    esac
    printf '%s  %s\n' "$mark" "$repo"
    printf '         %s\n' "$detail"
    [ -n "$verdict" ] && printf '         -> %s\n' "$verdict"
  fi
done

if [ "$JSON" = "1" ]; then
  printf '{"ready":%d,"blocked":%d,"unknown":%d,"ships":[%s]}\n' \
    "$ready" "$blocked" "$unknown" "${rows_json%,}"
else
  echo "----"
  echo "PREFLIGHT: $ready ready · $blocked blocked · $unknown UNKNOWN (could not check)"
  if [ ${#SKIPPED[@]} -gt 0 ]; then
    echo ""
    echo "SKIPPED (not configured ships — no .env, so never setup.sh-run):"
    for s in "${SKIPPED[@]}"; do echo "    $s"; done
    echo "  Listed, not counted. If one of these IS a ship, pass it with --repo."
  fi
  if [ "$DISCOVERED" = "1" ]; then
    echo ""
    echo "SCOPE — discovery only sees clones this login ($(id -un)) can traverse."
    echo "  Ships on OTHER logins or OTHER boxes are invisible from here and are NOT"
    echo "  covered by this run. A clean result above says nothing about them."
  fi
  if [ "$blocked" -gt 0 ]; then
    echo ""
    echo "BLOCKED — a restart will NOT revive the inbox on these ships. Fix first, ON the ship:"
    echo "    ./setup.sh --callsign <SHIP> --force"
    echo "  (--force regenerates an existing .env and backs it up; the callsign must be"
    echo "   FLEET-UNIQUE. setup.sh derives <LOGIN>-<HOST> if you omit --callsign.)"
    echo "  THEN restart the broker."
  fi
  if [ "$unknown" -gt 0 ]; then
    echo ""
    echo "UNKNOWN — these ships were NOT checked. This is NOT a pass. Their .env is on"
    echo "  another login or another box, so nothing here says whether their restart will"
    echo "  work. Run this preflight ON each of those ships (or as that login) before"
    echo "  restarting them."
  fi
  echo ""
  echo "REMEMBER — a restart picks up NOSTROMO_CALLSIGN from .env, and that ALONE both"
  echo "  revives ask_operator AND names the ship on the wall (the label prefers the"
  echo "  ship's own callsign over any console nickname). You do NOT need to add a"
  echo "  nickname as well. A nickname is only for a ship you cannot restart, and it"
  echo "  needs a valid Docking Code — there is no rename endpoint."
  echo "  If you restart with a callsign set and the wall still reads UNIDENTIFIED,"
  echo "  that is the legacy-bridge case: restart the CONSOLE (no Docking Code needed)."
fi

# UNKNOWN outranks BLOCKED — an unverifiable ship is the more dangerous state.
[ "$unknown" -gt 0 ] && exit 2
[ "$blocked" -gt 0 ] && exit 1
exit 0
