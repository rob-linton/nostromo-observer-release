#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# startup.sh — build and launch the NOSTROMO Remote Bridge.
#
#   * Kills any already-running bridge instance (single-instance daemon).
#   * Sources repo-root .env if present.
#   * Builds the Rust binary (debug by default; release with BRIDGE_PROFILE=release).
#   * Launches in the background; waits for /healthz.
#
# SAFETY: this script ONLY touches `nostromo-bridge`. It never kills, bounces,
# or rebuilds the broker — the live fleet is completely undisturbed. Re-running
# is safe and idempotent; the old bridge is replaced cleanly.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BRIDGE_DIR="$SCRIPT_DIR"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$BRIDGE_DIR"

ENV_FILE="$REPO_ROOT/.env"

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

# Repo-root .env first (shared config), then a bridge-local .env if present
# (bridge-specific overrides like BRIDGE_USER / BRIDGE_PASS — gitignored).
load_env "$ENV_FILE"
load_env "$BRIDGE_DIR/.env"

: "${BRIDGE_PROFILE:=debug}"
: "${BRIDGE_BIND:=127.0.0.1:8911}"  # loopback default; expose via a WG IP + BRIDGE_PASS
: "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:=$HOME/.observer-term}"
: "${BRIDGE_LOG:=$NOSTROMO_REVIEW_OBSERVER_TERM_DIR/bridge.log}"
: "${RUST_LOG:=info,bridge=debug}"

# The bridge reverse-proxies the live broker. For multi-instance support, derive
# the broker location from BROKER_BIND (set per session in .env) when BROKER_HTTP
# / BROKER_WS aren't given explicitly, so the bridge proxies THIS session's broker
# port rather than the 8910 default baked into bridge/src/main.rs. A wildcard /
# empty bind host is reached over loopback.
: "${BROKER_BIND:=127.0.0.1:8910}"
_bhost="${BROKER_BIND%:*}"
_bport="${BROKER_BIND##*:}"
case "$_bhost" in
  0.0.0.0|''|'::'|'[::]'|'*') _bhost="127.0.0.1" ;;
esac
: "${BROKER_HTTP:=http://$_bhost:$_bport}"
: "${BROKER_WS:=ws://$_bhost:$_bport}"

export BRIDGE_BIND RUST_LOG BROKER_HTTP BROKER_WS
# Pass through optional knobs if set (creds, secure cookie).
export BRIDGE_USER BRIDGE_PASS BRIDGE_SECURE_COOKIE 2>/dev/null || true

mkdir -p "$(dirname "$BRIDGE_LOG")" "$NOSTROMO_REVIEW_OBSERVER_TERM_DIR"

# Scope to our own euid: the kernel already blocks a non-root cross-user kill,
# but `-u "$(id -u)"` makes it explicit so a shared host can never even attempt
# to signal another operator's bridge.
echo "killing existing bridge instance…"
pkill -u "$(id -u)" -x nostromo-bridge 2>/dev/null || true
sleep 0.3

case "$BRIDGE_PROFILE" in
  release)
    echo "building bridge (release)…"
    cargo build --release --quiet
    BIN="$BRIDGE_DIR/target/release/nostromo-bridge"
    ;;
  debug|*)
    echo "building bridge (debug)…"
    cargo build --quiet
    BIN="$BRIDGE_DIR/target/debug/nostromo-bridge"
    ;;
esac

[ -x "$BIN" ] || { echo "bridge binary not built at $BIN" >&2; exit 1; }

echo "starting bridge: $BIN (bind $BRIDGE_BIND)"
nohup "$BIN" >>"$BRIDGE_LOG" 2>&1 &
BRIDGE_PID=$!
disown $BRIDGE_PID 2>/dev/null || true

# /healthz is served ON THE BIND ADDRESS. Probe 127.0.0.1 only when the bridge
# is bound to a wildcard — with a SPECIFIC bind host (e.g. a WireGuard IP such
# as BRIDGE_BIND=192.0.2.101:8911) the socket does NOT listen on loopback, so
# probing 127.0.0.1 reports a false failure for a perfectly healthy bridge and
# this script exits 1 after having successfully started it.
PORT="${BRIDGE_BIND##*:}"
BIND_HOST="${BRIDGE_BIND%:*}"
case "$BIND_HOST" in
  0.0.0.0|''|'::'|'[::]'|'*') HEALTH_HOST="127.0.0.1" ;;
  *)                          HEALTH_HOST="$BIND_HOST" ;;
esac
HEALTH_URL="http://$HEALTH_HOST:$PORT/healthz"
echo -n "waiting for $HEALTH_URL "
for _ in $(seq 1 20); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then echo "ok"; break; fi
  echo -n "."
  sleep 0.25
  if ! kill -0 "$BRIDGE_PID" 2>/dev/null; then
    echo " x"
    echo "bridge exited before /healthz. last log lines:" >&2
    tail -20 "$BRIDGE_LOG" >&2 || true
    exit 1
  fi
done

if ! curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  echo " x"
  echo "bridge not responding after 5s. last log lines:" >&2
  tail -20 "$BRIDGE_LOG" >&2 || true
  exit 1
fi

echo
echo "NOSTROMO bridge is up."
echo "  pid    : $BRIDGE_PID"
echo "  bind   : $BRIDGE_BIND   (reach over WireGuard at http://<wg-ip>:$PORT/)"
echo "  log    : $BRIDGE_LOG"
echo "  login  : user=${BRIDGE_USER:-captain}  (password from .env)"
echo
echo "stop:  pkill -x nostromo-bridge"
