#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# startup.sh — start the Claude Code Session Observer (daemon + Flutter app).
#
#   * Kills any already-running nostromo-observer / session_observer processes.
#   * Sources .env (at repo root) if present — any KEY=VALUE there becomes an
#     exported env var.
#   * Builds the backend and Flutter app in debug if they haven't been built.
#   * Starts the daemon in the background, waits for /healthz, then opens the
#     Flutter .app.
#   * Logs daemon stdout/stderr to $OBSERVER_LOG (default ~/.observer-review/logs/daemon.log).
#
# Exit non-zero on failure. Safe to re-run at any time.

set -euo pipefail

# --------------------------------------------------------------------------
# Paths.
# --------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
cd "$REPO_ROOT"

ENV_FILE="$REPO_ROOT/.env"
BACKEND_DIR="$REPO_ROOT/backend"
APP_DIR="$REPO_ROOT/app"
DAEMON_BIN_DEBUG="$BACKEND_DIR/target/debug/nostromo-observer"
DAEMON_BIN_RELEASE="$BACKEND_DIR/target/release/nostromo-observer"
APP_BUNDLE_DEBUG="$APP_DIR/build/macos/Build/Products/Debug/session_observer.app"
APP_BUNDLE_RELEASE="$APP_DIR/build/macos/Build/Products/Release/session_observer.app"

# --------------------------------------------------------------------------
# .env loader — safe, explicit, no `set -a` tricks. Strips inline `#` comments,
# ignores blank lines, tolerates unquoted or quoted values.
# --------------------------------------------------------------------------
load_env() {
  local file="$1"
  [ -f "$file" ] || return 0
  echo "loading env: $file"
  while IFS= read -r raw || [ -n "$raw" ]; do
    # Strip trailing CR (Windows-ish line endings).
    raw="${raw%$'\r'}"
    # Skip comments / blanks.
    case "$raw" in
      '' | \#* ) continue ;;
      'export '* ) raw="${raw#export }" ;;
    esac
    # Must contain '='.
    case "$raw" in
      *=* ) ;;
      *  ) continue ;;
    esac
    local key="${raw%%=*}"
    local val="${raw#*=}"
    # Trim surrounding single or double quotes.
    case "$val" in
      \"*\") val="${val#\"}"; val="${val%\"}" ;;
      \'*\') val="${val#\'}"; val="${val%\'}" ;;
    esac
    # Reject weird keys (must start with letter/underscore).
    case "$key" in
      [A-Za-z_][A-Za-z0-9_]* ) export "$key=$val" ;;
    esac
  done < "$file"
}

load_env "$ENV_FILE"

# --------------------------------------------------------------------------
# Defaults. Env vars override.
# --------------------------------------------------------------------------
: "${OBSERVER_BIND:=127.0.0.1:8787}"
: "${OBSERVER_DIR:=$HOME/.observer}"
: "${OBSERVER_LOG:=$OBSERVER_DIR/logs/daemon.log}"
: "${OBSERVER_PROFILE:=debug}"    # debug | release
# Daily-rolled prompt log lives inside the repo so the user can commit days
# of history selectively. Override by exporting OBSERVER_PROMPT_LOG_DIR
# before running this script, or unsetting it after to disable.
: "${OBSERVER_PROMPT_LOG_DIR:=$REPO_ROOT/logs/prompts}"
: "${RUST_LOG:=info,observerd=debug}"

export OBSERVER_BIND OBSERVER_DIR OBSERVER_PROMPT_LOG_DIR RUST_LOG

mkdir -p "$(dirname "$OBSERVER_LOG")"

# --------------------------------------------------------------------------
# Stop any existing instances. Best-effort; don't fail the script if pkill
# has nothing to kill (exit 1 from pkill means "no processes matched").
# --------------------------------------------------------------------------
echo "killing existing nostromo-observer / session_observer instances…"
pkill -x nostromo-observer 2>/dev/null || true
pkill -x observerd         2>/dev/null || true  # legacy pre-rename binary
pkill -x session_observer  2>/dev/null || true
# Give the OS a moment to release the TCP port + reap children.
sleep 0.3

# --------------------------------------------------------------------------
# Ensure the backend is built. Prefer whatever profile OBSERVER_PROFILE asks
# for; fall back to the other profile's binary if present.
# --------------------------------------------------------------------------
choose_daemon_bin() {
  case "$OBSERVER_PROFILE" in
    release)
      echo "building backend (release)…" >&2
      (cd "$BACKEND_DIR" && cargo build --release --quiet)
      echo "$DAEMON_BIN_RELEASE"
      ;;
    debug|*)
      echo "building backend (debug)…" >&2
      (cd "$BACKEND_DIR" && cargo build --quiet)
      echo "$DAEMON_BIN_DEBUG"
      ;;
  esac
}

DAEMON_BIN="$(choose_daemon_bin)"
[ -x "$DAEMON_BIN" ] || { echo "nostromo-observer binary not built at $DAEMON_BIN" >&2; exit 1; }

# --------------------------------------------------------------------------
# Ensure the app bundle is built. Prefer debug unless release exists newer.
# --------------------------------------------------------------------------
choose_app_bundle() {
  case "$OBSERVER_PROFILE" in
    release)
      echo "building Flutter app (release)…" >&2
      (cd "$APP_DIR" && flutter build macos --release >/dev/null)
      echo "$APP_BUNDLE_RELEASE"
      ;;
    debug|*)
      echo "building Flutter app (debug)…" >&2
      (cd "$APP_DIR" && flutter build macos --debug >/dev/null)
      echo "$APP_BUNDLE_DEBUG"
      ;;
  esac
}

APP_BUNDLE="$(choose_app_bundle)"
[ -d "$APP_BUNDLE" ] || { echo "app bundle not found at $APP_BUNDLE" >&2; exit 1; }

# --------------------------------------------------------------------------
# Start the daemon.
# --------------------------------------------------------------------------
echo "starting daemon: $DAEMON_BIN serve --bind $OBSERVER_BIND"
echo "  OBSERVER_DIR = $OBSERVER_DIR"
echo "  log          = $OBSERVER_LOG"

# nohup + disown so the daemon survives this shell exit.
nohup "$DAEMON_BIN" serve --bind "$OBSERVER_BIND" \
  >>"$OBSERVER_LOG" 2>&1 &
DAEMON_PID=$!
disown $DAEMON_PID 2>/dev/null || true

# Wait for /healthz (max 10 s).
HEALTH_URL="http://$OBSERVER_BIND/healthz"
echo -n "waiting for $HEALTH_URL "
for i in $(seq 1 40); do
  if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
    echo "✓"
    break
  fi
  echo -n "."
  sleep 0.25
  if ! kill -0 "$DAEMON_PID" 2>/dev/null; then
    echo " ✗"
    echo "daemon exited before /healthz came up. last log lines:" >&2
    tail -20 "$OBSERVER_LOG" >&2 || true
    exit 1
  fi
done

if ! curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then
  echo " ✗"
  echo "daemon not responding after 10s. last log lines:" >&2
  tail -20 "$OBSERVER_LOG" >&2 || true
  exit 1
fi

# --------------------------------------------------------------------------
# Start the Flutter app.
# --------------------------------------------------------------------------
echo "opening $APP_BUNDLE"
open "$APP_BUNDLE"

echo
echo "Claude Code Session Observer is up."
echo "  daemon PID   : $DAEMON_PID"
echo "  daemon log   : $OBSERVER_LOG"
echo "  health       : $HEALTH_URL"
echo "  app bundle   : $APP_BUNDLE"
echo
echo "stop everything:  pkill -x nostromo-observer ; pkill -x session_observer"
