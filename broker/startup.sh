#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# startup.sh — build and launch the orchestrator-v2 broker.
#
#   * Kills any already-running broker instances.
#   * Sources repo-root .env if present.
#   * Builds the Rust binary (release by default; debug with BROKER_PROFILE=debug).
#   * Launches in the background; tails the log path on success.
#
# Re-running is safe; old instances are killed first.

set -euo pipefail

# --------------------------------------------------------------------------
# Paths.
# --------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BROKER_DIR="$SCRIPT_DIR"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$BROKER_DIR"

# One OOM-killed build must not stop the whole stack: re-exec under OOMPolicy=continue.
. "$REPO_ROOT/bin/nostromo-oom-scope.sh"; nostromo_oom_scope_reexec "$SCRIPT_DIR/startup.sh" "$@"

ENV_FILE="$REPO_ROOT/.env"

# --------------------------------------------------------------------------
# .env loader — same shape as the repo-root startup.sh.
# --------------------------------------------------------------------------
load_env() {
  local file="$1"
  [ -f "$file" ] || return 0
  echo "loading env: $file"
  while IFS= read -r raw || [ -n "$raw" ]; do
    raw="${raw%$'\r'}"
    case "$raw" in
      '' | \#* ) continue ;;
      'export '* ) raw="${raw#export }" ;;
    esac
    case "$raw" in
      *=* ) ;;
      *  ) continue ;;
    esac
    local key="${raw%%=*}"
    local val="${raw#*=}"
    case "$val" in
      \"*\") val="${val#\"}"; val="${val%\"}" ;;
      \'*\') val="${val#\'}"; val="${val%\'}" ;;
    esac
    case "$key" in
      [A-Za-z_][A-Za-z0-9_]* ) export "$key=$val" ;;
    esac
  done < "$file"
}

load_env "$ENV_FILE"

# The broker reads NOSTROMO_CALLSIGN from its process environment, fixed at start (broker/src/identity.rs).
# Without it ask_operator answers callsign-required and the XO's questions spool and expire (22 Nov 2026: a
# --restart on a clone with no .env dropped the callsign that had been set by hand two days earlier).
_cs="${NOSTROMO_CALLSIGN:-}"
if [ -z "${_cs// /}" ]; then
  echo "WARNING: NOSTROMO_CALLSIGN is not set (no such line in $ENV_FILE): ask_operator will answer callsign-required and questions to the operator will spool. Add NOSTROMO_CALLSIGN=<SHIP> to $ENV_FILE and restart the broker." >&2
fi

# --------------------------------------------------------------------------
# Defaults.
# --------------------------------------------------------------------------
: "${BROKER_PROFILE:=release}"
: "${BROKER_BIND:=127.0.0.1:8910}"
# NOSTROMO_REVIEW_OBSERVER_TERM_DIR holds the broker token, logs, bus + audit jsonl. Honored by
# the broker binary (state.rs) AND the term (auth.dart / recent_paths.dart), so
# a per-session instance can isolate its runtime state. Defaults per-user.
: "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:=$HOME/.observer-term}"
: "${BROKER_LOG:=$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/broker.log}"
: "${RUST_LOG:=info,broker=debug}"

export BROKER_BIND NOSTROMO_REVIEW_OBSERVER_TERM_DIR RUST_LOG

mkdir -p "$(dirname "$BROKER_LOG")" "$NOSTROMO_REVIEW_OBSERVER_TERM_DIR"

# --------------------------------------------------------------------------
# Kill any existing broker.
# --------------------------------------------------------------------------
# Scope to our own euid: on a shared multi-user host the kernel already blocks
# a non-root kill from crossing users, but `-u "$(id -u)"` makes that explicit
# so this can never even attempt to signal another operator's broker.
echo "killing existing broker instances…"
pkill -u "$(id -u)" -x nostromo-broker 2>/dev/null || true
pkill -u "$(id -u)" -x broker 2>/dev/null || true   # legacy name (pre-rename); harmless once gone
sleep 0.3

# --------------------------------------------------------------------------
# Build.
# --------------------------------------------------------------------------
case "$BROKER_PROFILE" in
  release)
    echo "building broker (release)…"
    cargo build --release --quiet
    BIN="$BROKER_DIR/target/release/nostromo-broker"
    ;;
  debug|*)
    echo "building broker (debug)…"
    cargo build --quiet
    BIN="$BROKER_DIR/target/debug/nostromo-broker"
    ;;
esac

[ -x "$BIN" ] || { echo "broker binary not built at $BIN" >&2; exit 1; }

# --------------------------------------------------------------------------
# Start.
# --------------------------------------------------------------------------
echo "starting broker: $BIN (bind $BROKER_BIND)"
nohup "$BIN" >>"$BROKER_LOG" 2>&1 &
BROKER_PID=$!
disown $BROKER_PID 2>/dev/null || true

# Wait for /healthz (max 5 s).
HEALTH_URL="http://$BROKER_BIND/healthz"
echo -n "waiting for $HEALTH_URL "
for _ in $(seq 1 20); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    echo "✓"
    break
  fi
  echo -n "."
  sleep 0.25
  if ! kill -0 "$BROKER_PID" 2>/dev/null; then
    echo " ✗"
    echo "broker exited before /healthz came up. last log lines:" >&2
    tail -20 "$BROKER_LOG" >&2 || true
    exit 1
  fi
done

if ! curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  echo " ✗"
  echo "broker not responding after 5s. last log lines:" >&2
  tail -20 "$BROKER_LOG" >&2 || true
  exit 1
fi

echo
echo "broker is up."
echo "  pid       : $BROKER_PID"
echo "  bind      : $BROKER_BIND"
echo "  log       : $BROKER_LOG"
echo "  token     : $NOSTROMO_REVIEW_OBSERVER_TERM_DIR/token"
echo "  health    : $HEALTH_URL"
echo
echo "stop:  pkill -x nostromo-broker"
