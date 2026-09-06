#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# broker-autoswap-persistence-proof.sh — prove account auto-swap actually SURVIVES a broker
# restart, in BOTH directions.
#
# PR #435 made `POST /usage/autoswap` write the setting to usage-config.json. A green from a
# unit test on the helper is not the property the operator cares about; the property is "I set
# it, the process died, it came back the way I left it". So this drives a REAL broker over its
# REAL HTTP surface, kills it, starts it again, and asks it.
#
# BOTH DIRECTIONS IS THE POINT. A setting that is ON after every restart is not persistence, it
# is a new default — and it would pass a one-direction test perfectly. So OFF must survive too,
# and a third direction pins the baseline: with no setting written at all, the broker must come
# up OFF, or "OFF survived" would be true for the wrong reason.
#
# Entirely private: own port, own NOSTROMO_REVIEW_OBSERVER_TERM_DIR under a mktemp -d, own binary. It never
# touches ~/.observer-term-review, never any live broker, and asserts so at the end.
#
# Exit codes are captured with $? DIRECTLY, never through a pipe.
#
# Usage: bash /home/reviewer/src/cso-w6/bin/broker-autoswap-persistence-proof.sh

set -uo pipefail

REPO=/home/reviewer/src/cso-w6
BIN="${BROKER_BIN:-$REPO/broker/target/debug/nostromo-broker}"

# Pick a free port. Both of this repo's proof scripts used to hardcode one, which collides on
# a box where several lanes share a login — cso-w5 and cso-w6 both run as the same user, and
# a stray process on the default port made this script report "broker would not start", a
# failure that reads like a code fault and is not one.
pick_port() {
  local start="$1" p
  for p in $(seq "$start" $((start + 40))); do
    if [ "$(ss -ltn 2>/dev/null | grep -c ":$p ")" -eq 0 ]; then printf '%s' "$p"; return 0; fi
  done
  printf '%s' "$start"   # nothing free in range; let the bind fail loudly rather than guess
}

PORT="${PROOF_PORT:-$(pick_port 8916)}"
REPO_WSCLIENT="$REPO/bin/lib/ws-send-frame.py"
URL="http://127.0.0.1:$PORT"

PASS=0; FAIL=0
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL + 1)); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

DIR="$(mktemp -d)"
LIVE_HOME_DIR="$HOME/.observer-term-review"
LIVE_SHA_BEFORE="$(sha256sum "$LIVE_HOME_DIR/usage-config.json" 2>/dev/null | awk '{print $1}')"
BROKER_PID=""

cleanup() {
  [ -n "$BROKER_PID" ] && kill "$BROKER_PID" 2>/dev/null
  wait "$BROKER_PID" 2>/dev/null
  rm -rf "$DIR"
}
trap cleanup EXIT

# Start the private broker; block until it answers. Returns non-zero if it never comes up.
start_broker() {
  local extra_env="${1:-}"
  env -u NOSTROMO_USAGE_AUTOSWAP \
      NOSTROMO_REVIEW_OBSERVER_TERM_DIR="$DIR" BROKER_BIND="127.0.0.1:$PORT" \
      $extra_env "$BIN" > "$DIR/broker.log" 2>&1 &
  BROKER_PID=$!
  local i
  for i in $(seq 1 60); do
    if [ "$(curl -sS -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null)" = "200" ]; then
      return 0
    fi
    kill -0 "$BROKER_PID" 2>/dev/null || { echo "broker died on start:"; tail -5 "$DIR/broker.log"; return 1; }
    sleep 0.5
  done
  return 1
}

stop_broker() {
  local old="$BROKER_PID"
  kill "$BROKER_PID" 2>/dev/null
  wait "$BROKER_PID" 2>/dev/null
  BROKER_PID=""
  # NON-VACUITY: the process must actually be gone, or "it survived a restart" is measuring a
  # broker that never restarted.
  if kill -0 "$old" 2>/dev/null; then
    c_bad "broker pid $old is still alive after stop — the restart did not happen"
    return 1
  fi
  return 0
}

tok() { cat "$DIR/token"; }

# The broker's own answer for the current setting.
read_autoswap() {
  curl -sS -H "Authorization: Bearer $(tok)" "$URL/usage" 2>/dev/null \
    | python3 -c 'import json,sys
try: print(str(json.load(sys.stdin).get("autoswap")).lower())
except Exception: print("UNREADABLE")'
}

# The value on disk, independent of the running process.
file_autoswap() {
  python3 -c '
import json,sys
try:
    d=json.load(open(sys.argv[1]))
except FileNotFoundError: print("NOFILE"); raise SystemExit
except Exception as e: print("BADJSON"); raise SystemExit
print("ABSENT" if "autoswap" not in d else str(d["autoswap"]).lower())' "$DIR/usage-config.json"
}

set_autoswap() {
  curl -sS -X POST "$URL/usage/autoswap" -H "Authorization: Bearer $(tok)" \
    -H 'content-type: application/json' -d "{\"enabled\":$1}" 2>/dev/null
}

# ---- the core assertion: set it, bounce the process, ask again ---------------
# $1 the value to set (true|false) · $2 a label
survives_restart() {
  local want="$1" label="$2" out got fromfile persisted

  out="$(set_autoswap "$want")"
  persisted="$(printf '%s' "$out" | python3 -c 'import json,sys
try: d=json.load(sys.stdin); print(str(d.get("persisted")).lower())
except Exception: print("UNREADABLE")')"
  if [ "$persisted" != "true" ]; then
    c_bad "$label — the broker reported persisted=$persisted (it says it did NOT write it)"
    c_info "response: $(printf '%s' "$out" | head -c 200)"
    return 1
  fi

  fromfile="$(file_autoswap)"
  if [ "$fromfile" != "$want" ]; then
    c_bad "$label — usage-config.json holds '$fromfile', expected '$want'; nothing reached disk"
    return 1
  fi

  got="$(read_autoswap)"
  if [ "$got" != "$want" ]; then
    c_bad "$label — the RUNNING broker reports '$got' immediately after being set to '$want'"
    return 1
  fi

  stop_broker || return 1
  start_broker || { c_bad "$label — the broker did not come back up"; return 1; }

  got="$(read_autoswap)"
  if [ "$got" = "$want" ]; then
    c_ok "$label — set to $want, process killed and restarted, came back $got"
    return 0
  fi
  c_bad "$label — set to $want, but after a real restart the broker reports '$got'"
  c_info "usage-config.json on disk says: $(file_autoswap)"
  return 1
}


# ---- the term's own path: a real WebSocket SetAutoSwap frame -----------------
# The ACCOUNTS panel does NOT call the HTTP route; tapping AUTO/MANUAL sends a `set_auto_swap`
# frame over the pane's WebSocket. Testing the HTTP route and calling that "the toggle works"
# would be measuring the wrong subject -- the two were different code paths, and only one of
# them wrote to disk. So this speaks RFC6455 directly: no npm `ws` module is installed, node's
# built-in WebSocket cannot set an Authorization header, and the WS route sits behind the
# bearer middleware.
ws_set_autoswap() { # $1 pane_id | $2 true|false
  python3 "$REPO_WSCLIENT" "$1" "$2" "$PORT" "$(tok)"
}

register_pane() { # $1 label | $2 role
  curl -sS -X POST "$URL/panes/register" -H "Authorization: Bearer $(tok)" \
    -H 'content-type: application/json' \
    -d "{\"label\":\"$1\",\"cwd\":\"/tmp\",\"cols\":80,\"rows\":24,\"role\":\"$2\"}" 2>/dev/null \
    | python3 -c 'import json,sys
try: print(json.load(sys.stdin)["pane_id"])
except Exception: print("")'
}

printf '\n\033[1m=== AUTO-SWAP PERSISTENCE, PROVEN ACROSS A REAL RESTART ===\033[0m\n'
printf '        binary: %s\n' "$BIN"
printf '        dir:    %s (private)\n' "$DIR"
printf '        port:   %s (private)\n\n' "$PORT"

if [ ! -x "$BIN" ]; then
  printf '  \033[31mCHECK_BROKEN\033[0m  no broker binary at %s — build it first\n' "$BIN"
  exit 2
fi

hdr "BASELINE — with nothing ever written, the broker must come up OFF"
# Without this, "OFF survived a restart" is satisfied by a broker that is simply always off,
# and direction 2 would prove nothing.
start_broker || { c_bad "the broker would not start at all"; exit 2; }
base="$(read_autoswap)"
basefile="$(file_autoswap)"
if [ "$base" = "false" ] && [ "$basefile" = "NOFILE" ]; then
  c_ok "fresh dir, no usage-config.json — broker reports autoswap=false"
else
  c_bad "expected a fresh broker to report false with no config file; got autoswap=$base, file=$basefile"
fi

hdr "DIRECTION 1 — ON must survive a restart"
survives_restart true "ON"

hdr "DIRECTION 2 — OFF must survive a restart (else it is a new default, not persistence)"
survives_restart false "OFF"

hdr "DIRECTION 3 — ON again, to prove direction 2 was not just the default reasserting itself"
survives_restart true "ON (second time)"

hdr "DIRECTION 4 — the write is a surgical merge, not an overwrite"
# An operator's usage-config.json is hand-authored. If persisting the toggle silently dropped
# their tuned fields, the fix would cost more than the bug.
stop_broker
python3 - "$DIR/usage-config.json" <<'PY'
import json,sys
p=sys.argv[1]
d=json.load(open(p))
d["_comment"]="operator-authored, must survive"
d["swap_threshold_pct"]=77.5
d["prefer_last_emails"]=["keep@example.com"]
json.dump(d,open(p,"w"),indent=2)
PY
start_broker || c_bad "broker did not restart for direction 4"
set_autoswap false > /dev/null
kept="$(python3 -c '
import json,sys
d=json.load(open(sys.argv[1]))
ok = d.get("_comment")=="operator-authored, must survive" and d.get("swap_threshold_pct")==77.5 \
     and d.get("prefer_last_emails")==["keep@example.com"] and d.get("autoswap") is False
print("yes" if ok else "no")' "$DIR/usage-config.json")"
if [ "$kept" = "yes" ]; then
  c_ok "operator keys (_comment, swap_threshold_pct, prefer_last_emails) survived the write"
else
  c_bad "the write clobbered operator-authored keys"
  c_info "$(head -c 300 "$DIR/usage-config.json")"
fi

hdr "DIRECTION 5 — an explicit persisted value must beat a conflicting env default"
# The whole bug was a start-time default silently overwriting an operator's runtime choice.
# NOSTROMO_USAGE_AUTOSWAP is documented as setting only the DEFAULT; prove it.
set_autoswap true > /dev/null
stop_broker
start_broker "NOSTROMO_USAGE_AUTOSWAP=0" || c_bad "broker did not restart for direction 5"
got="$(read_autoswap)"
if [ "$got" = "true" ]; then
  c_ok "persisted true survived a restart under NOSTROMO_USAGE_AUTOSWAP=0 — env is only a default"
else
  c_bad "env clobbered the explicit setting: NOSTROMO_USAGE_AUTOSWAP=0 turned a persisted true into '$got'"
fi

hdr "DIRECTION 6 — a HAND-WRITTEN key is honoured (the live-ship remediation path)"
# The live deployment runs a pre-#435 binary, so nothing it does will ever write the key. The
# only way its next restart preserves the operator's choice is if the key is placed by hand.
# That is only safe if a hand-written file is read exactly like a broker-written one.
stop_broker
rm -f "$DIR/usage-config.json"
cat > "$DIR/usage-config.json" <<'JSON'
{
  "_comment": "hand-authored by the operator, as the live ship's file is",
  "swap_threshold_pct": 88.0,
  "autoswap": true
}
JSON
start_broker || c_bad "broker did not restart for direction 6"
got="$(read_autoswap)"
if [ "$got" = "true" ]; then
  c_ok "a hand-written \"autoswap\": true is read as ON at startup — the remediation works"
else
  c_bad "a hand-written \"autoswap\": true was NOT honoured; broker reports '$got'"
fi

hdr "DIRECTION 7 - the ACCOUNTS panel's own path must persist too"
# PR #435 taught `POST /usage/autoswap` to persist and left the WS handler alone. The panel is
# the path with a button on it, so the toggle the operator actually uses was the unpersisted
# one. This drives a real `set_auto_swap` frame, not the HTTP route.
stop_broker
rm -f "$DIR/usage-config.json"
start_broker || c_bad "broker did not restart for direction 7"
PANE="$(register_pane proof-xo controller)"
if [ -z "$PANE" ]; then
  c_bad "could not register a controller pane - direction 7 proved nothing"
else
  sent="$(ws_set_autoswap "$PANE" true)"
  if [ "$sent" != "SENT" ]; then
    c_bad "the WebSocket frame was not delivered: $sent"
  else
    sleep 1
    onfile="$(file_autoswap)"; live="$(read_autoswap)"
    if [ "$live" != "true" ]; then
      c_bad "the WS frame did not even take effect at runtime (broker reports '$live')"
    elif [ "$onfile" != "true" ]; then
      c_bad "the ACCOUNTS-panel path set autoswap at runtime but wrote '$onfile' to disk - it reverts on restart"
    else
      stop_broker
      start_broker || c_bad "broker did not come back for direction 7"
      after="$(read_autoswap)"
      if [ "$after" = "true" ]; then
        c_ok "a real set_auto_swap WS frame persisted and survived a restart"
      else
        c_bad "the WS-set value did not survive a restart (broker reports '$after')"
      fi
    fi
  fi
fi

hdr "DIRECTION 8 - a WORKER pane must not be able to flip failover"
# The guard that makes direction 7 safe: only a controller may change the mode. Persisting the
# WS path must not also persist a worker's frame, or one worker could durably set fleet policy.
stop_broker
rm -f "$DIR/usage-config.json"
start_broker || c_bad "broker did not restart for direction 8"
WPANE="$(register_pane proof-crew worker)"
if [ -z "$WPANE" ]; then
  c_bad "could not register a worker pane - direction 8 proved nothing"
else
  ws_set_autoswap "$WPANE" true > /dev/null
  sleep 1
  wlive="$(read_autoswap)"; wfile="$(file_autoswap)"
  if [ "$wlive" = "false" ] && [ "$wfile" = "NOFILE" ]; then
    c_ok "a worker's set_auto_swap was ignored - nothing set, nothing written"
  else
    c_bad "a WORKER pane changed failover policy: runtime='$wlive', on disk='$wfile'"
  fi
fi

hdr "NOTHING LIVE WAS TOUCHED"
LIVE_SHA_AFTER="$(sha256sum "$LIVE_HOME_DIR/usage-config.json" 2>/dev/null | awk '{print $1}')"
if [ "$LIVE_SHA_BEFORE" = "$LIVE_SHA_AFTER" ]; then
  c_ok "$LIVE_HOME_DIR/usage-config.json is unchanged (${LIVE_SHA_BEFORE:-absent both before and after})"
else
  c_bad "$LIVE_HOME_DIR/usage-config.json CHANGED during this run"
fi
n_in_dir="$(find "$DIR" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')"
if [ "$n_in_dir" -ge 3 ]; then
  c_ok "the private dir holds $n_in_dir files — the broker really used it, not \$HOME"
else
  c_bad "the private dir holds only $n_in_dir file(s); the broker may not have used it"
fi

printf '\n---- autoswap persistence proof: %d passed, %d failed ----\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
