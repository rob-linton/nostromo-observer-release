#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Prove auto-swap survives a broker restart — in BOTH directions, on BOTH paths.
#
# THE BUG (2026-09-07). `POST /usage/autoswap` set only the runtime AtomicBool.
# `state.rs` seeds that atomic from `usage_config.autoswap_default`, which
# `usage.rs` hardcodes to false and nothing ever wrote. So every broker restart
# silently reverted auto-swap to off: no warning, no log line the operator would
# see, and the account failover they had just authorised was quietly gone. It was
# found only because a restart forced the ordering question — enabling it BEFORE
# the restart instead of after would have wiped it immediately.
#
# THE PROPERTY, and it is one command to check: set it, restart, read it back.
# A test that only proved "on stays on" would be satisfied by hardcoding true, so
# this also proves off stays off, and that an absent setting still defaults off.
#
# SAFETY. Everything runs on a PRIVATE broker instance:
#   * its own port (never 891N, where the fleet lives),
#   * its own NOSTROMO_REVIEW_OBSERVER_TERM_DIR, so the operator's real usage-config.json —
#     which carries hand-tuned prefer_last_emails — is never read or written,
#   * NOSTROMO_USAGE_ENABLED=0 and a temp CLAUDE_CONFIG_DIR, so the usage poller
#     never starts and no code path can reach the real credentials file. An
#     account swap fired from a test instance would move the live fleet's login.
# It never restarts, signals, or POSTs to the live broker.
#
# Usage: bin/check-autoswap-durable.sh [--bin <path>]   (exit 0 = pass, 1 = fail)
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
BIN="$REPO/broker/target/debug/nostromo-broker"
[ "${1:-}" = "--bin" ] && BIN="${2:?--bin needs a path}"

ROOT="${TMPDIR:-/tmp}/nostromo-autoswap-proof-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT/term" "$ROOT/claude"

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

PORT="${AUTOSWAP_PROOF_PORT:-$(pick_port 8951)}"
BASE="http://127.0.0.1:$PORT"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

expect_autoswap() {  # $1 = want (True|False), $2 = label
  local got; got="$(read_autoswap)"
  if [ "$got" = "$1" ]; then ok "$2"; else bad "$2 :: read '$got', expected '$1'"; fi
}

[ -x "$BIN" ] || { echo "FAIL  no broker binary at $BIN (cargo build first)"; exit 1; }

# Refuse to run against a port that already has something on it — a proof that
# silently talked to somebody else's broker would be worse than no proof.
if curl -sf --max-time 2 "$BASE/healthz" >/dev/null 2>&1; then
  echo "FAIL  something is ALREADY listening on $PORT — refusing to run"; exit 1
fi
case "$PORT" in 891*) echo "FAIL  $PORT is the fleet broker range — refusing"; exit 1;; esac

BROKER_PID=""
stop_broker() {
  [ -n "$BROKER_PID" ] || return 0
  kill "$BROKER_PID" 2>/dev/null
  for _ in $(seq 1 50); do kill -0 "$BROKER_PID" 2>/dev/null || break; sleep 0.1; done
  kill -9 "$BROKER_PID" 2>/dev/null
  wait "$BROKER_PID" 2>/dev/null
  BROKER_PID=""
}
trap stop_broker EXIT

# $1 (optional) = value for NOSTROMO_USAGE_AUTOSWAP; unset means "not in the env".
# Deliberately NOT a `${VAR:-}` prefix before the binary: an unquoted scalar in
# command position is not treated as an assignment, so bash tries to EXECUTE
# "NOSTROMO_USAGE_AUTOSWAP=0" and the broker never starts. Same family as the
# zsh word-splitting trap in CLAUDE.md — build the command explicitly.
start_broker() {
  if [ $# -ge 1 ]; then
    env BROKER_BIND="127.0.0.1:$PORT" NOSTROMO_REVIEW_OBSERVER_TERM_DIR="$ROOT/term" \
        CLAUDE_CONFIG_DIR="$ROOT/claude" NOSTROMO_USAGE_ENABLED=0 \
        NOSTROMO_USAGE_AUTOSWAP="$1" \
        "$BIN" >>"$ROOT/broker.log" 2>&1 &
  else
    env BROKER_BIND="127.0.0.1:$PORT" NOSTROMO_REVIEW_OBSERVER_TERM_DIR="$ROOT/term" \
        CLAUDE_CONFIG_DIR="$ROOT/claude" NOSTROMO_USAGE_ENABLED=0 \
        "$BIN" >>"$ROOT/broker.log" 2>&1 &
  fi
  BROKER_PID=$!
  for _ in $(seq 1 100); do
    curl -sf --max-time 1 "$BASE/healthz" >/dev/null 2>&1 && return 0
    kill -0 "$BROKER_PID" 2>/dev/null || { echo "broker died; log:"; tail -5 "$ROOT/broker.log"; return 1; }
    sleep 0.1
  done
  echo "broker never became healthy; log:"; tail -5 "$ROOT/broker.log"; return 1
}

tok() { cat "$ROOT/term/token"; }
read_autoswap() {
  curl -sf --max-time 5 -H "Authorization: Bearer $(tok)" "$BASE/usage" \
    | python3 -c "import json,sys; print(json.load(sys.stdin).get('autoswap'))" 2>/dev/null
}
set_autoswap() {
  curl -sf --max-time 5 -X POST -H "Authorization: Bearer $(tok)" \
    -H 'Content-Type: application/json' -d "{\"enabled\":$1}" "$BASE/usage/autoswap"
}

# ---------------------------------------------------------------- baseline
start_broker || { echo "FAIL  broker would not start"; exit 1; }
expect_autoswap False "fresh install: autoswap starts OFF"

# ------------------------------------------------- RED half 1: setting ABSENT
# No POST at all. A restart must leave it off. If this said True, the check would
# be passing in both directions and measuring nothing.
stop_broker; start_broker || exit 1
expect_autoswap False "RED: no setting written -> restart leaves it OFF"

# --------------------------------------------------- THE PROPERTY: ON survives
R="$(set_autoswap true)"
# `grep -q` exits the instant it matches, so under `pipefail` the producer can take SIGPIPE
# and the pipeline reports 141 — on a MATCH. Count instead; the status is then grep's alone.
if [ "$(printf '%s' "$R" | grep -c '"persisted":true')" -ge 1 ]
then ok "POST reports persisted:true ($(printf '%s' "$R" | head -c 90))"
else bad "POST did not report persisted:true: $R"; fi
expect_autoswap True "runtime toggle took effect immediately"
if [ "$(grep -c '"autoswap": true' "$ROOT/term/usage-config.json" 2>/dev/null)" -ge 1 ]
then ok "durable file records it: $(tr -d '\n ' < "$ROOT/term/usage-config.json")"
else bad "usage-config.json does not record autoswap:true"; fi

stop_broker; start_broker || exit 1
if [ "$(read_autoswap)" = "True" ]; then
  ok "*** set -> RESTART -> still ON (the whole property) ***"
else
  bad "*** set -> RESTART -> came back $(read_autoswap): STILL NOT DURABLE ***"
fi

# ------------------------------------------- RED half 2: OFF survives too
# Proves the fix is not just "always true". An operator who turns failover OFF
# must not have a default turn it back on at the next restart.
set_autoswap false >/dev/null
stop_broker; start_broker || exit 1
expect_autoswap False "RED: cleared -> restart leaves it OFF"

# ------------------- the path with an actual BUTTON on it: the WS frame
# Everything above drives `POST /usage/autoswap`. Nothing in term/ or bridge/ calls that
# route: tapping AUTO/MANUAL in the ACCOUNTS panel sends a `set_auto_swap` WebSocket frame
# (bus_sidebar.dart -> broker_client.dart -> ws.rs). So this file could go fully green while
# the only toggle a human can reach was entirely non-durable — which is exactly what
# happened, and why it shipped. Measure the subject, not its neighbour.
stop_broker
rm -f "$ROOT/term/usage-config.json"
start_broker || exit 1
WS_PANE="$(curl -sf --max-time 5 -X POST -H "Authorization: Bearer $(tok)" \
  -H 'Content-Type: application/json' \
  -d '{"label":"autoswap-proof-xo","cwd":"/tmp","cols":80,"rows":24,"role":"controller"}' \
  "$BASE/panes/register" \
  | python3 -c "import json,sys
try: print(json.load(sys.stdin)['pane_id'])
except Exception: print('')")"
if [ -z "$WS_PANE" ]; then
  bad "could not register a controller pane — the WS half proved nothing"
else
  WS_SENT="$(python3 "$REPO/bin/lib/ws-send-frame.py" "$WS_PANE" true "$PORT" "$(tok)")"
  if [ "$WS_SENT" != "SENT" ]; then
    bad "the set_auto_swap frame was not delivered: $WS_SENT"
  else
    sleep 1
    expect_autoswap True "ACCOUNTS-panel frame took effect at runtime"
    if [ "$(grep -c '"autoswap": true' "$ROOT/term/usage-config.json" 2>/dev/null)" -ge 1 ]
    then ok "ACCOUNTS-panel frame reached disk"
    else bad "ACCOUNTS-panel frame set autoswap at runtime but wrote nothing — it reverts on restart"; fi
    stop_broker; start_broker || exit 1
    if [ "$(read_autoswap)" = "True" ]
    then ok "*** panel toggle -> RESTART -> still ON (the property, on the path humans use) ***"
    else bad "*** panel toggle -> RESTART -> came back $(read_autoswap): NOT DURABLE ***"; fi
  fi
fi

# a WORKER pane must not be able to change fleet failover policy
stop_broker
rm -f "$ROOT/term/usage-config.json"
start_broker || exit 1
W_PANE="$(curl -sf --max-time 5 -X POST -H "Authorization: Bearer $(tok)" \
  -H 'Content-Type: application/json' \
  -d '{"label":"autoswap-proof-crew","cwd":"/tmp","cols":80,"rows":24,"role":"worker"}' \
  "$BASE/panes/register" \
  | python3 -c "import json,sys
try: print(json.load(sys.stdin)['pane_id'])
except Exception: print('')")"
if [ -z "$W_PANE" ]; then
  bad "could not register a worker pane — the guard half proved nothing"
else
  python3 "$REPO/bin/lib/ws-send-frame.py" "$W_PANE" true "$PORT" "$(tok)" >/dev/null
  sleep 1
  if [ "$(read_autoswap)" = "False" ] && [ ! -f "$ROOT/term/usage-config.json" ]
  then ok "RED: a worker's set_auto_swap is ignored — nothing set, nothing written"
  else bad "a WORKER pane changed failover policy (runtime=$(read_autoswap))"; fi
fi

# --------------------------- explicit setting must beat an env/file DEFAULT
# The precedence that stops a `.env` line silently overwriting a runtime choice.
set_autoswap true >/dev/null
stop_broker
start_broker 0 || exit 1
expect_autoswap True "explicit ON beats NOSTROMO_USAGE_AUTOSWAP=0 (POST not silently overwritten)"

# ...and with NO explicit setting, the env default is what decides.
stop_broker
rm -f "$ROOT/term/usage-config.json"
start_broker 1 || exit 1
expect_autoswap True "env default applies when nothing explicit is set"

# -------------------- the operator's own file must not be clobbered by any of it
LIVE="$HOME/.observer-term-review/usage-config.json"
if [ -f "$LIVE" ] && [ "$(grep -c prefer_last_emails "$LIVE")" -ge 1 ]; then
  ok "operator's live usage-config.json untouched (prefer_last_emails intact)"
fi

stop_broker
echo "---- pass=$PASS fail=$FAIL"
[ "$FAIL" = 0 ]
