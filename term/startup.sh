#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# startup.sh — (re)start the broker, then build and launch the term app.
#
#   * BROKER FIRST: by default this kills, rebuilds and restarts the broker
#     (via broker/startup.sh) before launching the term, so the term always
#     connects to a fresh broker on the latest binary. Skip with --no-broker.
#   * By default ADDITIVE for the term app: each invocation builds (if stale)
#     and launches a NEW term window, leaving existing windows intact. This is
#     how you spawn multiple workers / a controller alongside.
#       NOTE: the broker is a singleton — bouncing it disconnects every
#       already-running term pane (they auto-reconnect on WS, but the broker's
#       in-memory pane state resets). When adding a window to a live session you
#       usually want `--no-broker` so you don't disturb the running panes.
#   * With --restart: kills every running term instance first, then launches
#     one fresh. Use this after pulling new code, when you want everyone on
#     the latest binary.
#   * Sources repo-root .env if present.
#   * Builds debug by default; TERM_PROFILE=release for the optimized build.
#   * Launches the .app binary directly (not via `open`) so it inherits this
#     shell's PATH — required for `claude` to be found when spawned in the pty.
#
# Usage:
#   ./term/startup.sh             # bounce broker, then add another window (default)
#   ./term/startup.sh --restart   # bounce broker, kill all term windows, launch one fresh
#   ./term/startup.sh --no-broker # leave the running broker alone; just add a window

set -euo pipefail

# --------------------------------------------------------------------------
# Paths.
# --------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TERM_DIR="$SCRIPT_DIR"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$TERM_DIR"

ENV_FILE="$REPO_ROOT/.env"
APP_BUNDLE_DEBUG="$TERM_DIR/build/macos/Build/Products/Debug/claudeterminal.app"
APP_BUNDLE_RELEASE="$TERM_DIR/build/macos/Build/Products/Release/claudeterminal.app"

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

# --------------------------------------------------------------------------
# Flags.
# --------------------------------------------------------------------------
RESTART=0
BOUNCE_BROKER=1
for arg in "$@"; do
  case "$arg" in
    --restart)   RESTART=1 ;;
    --add)       RESTART=0 ;;        # alias for the default; here for clarity
    --no-broker) BOUNCE_BROKER=0 ;;  # leave the running broker untouched
    -h|--help)
      sed -n '2,26p' "$SCRIPT_DIR/startup.sh"
      exit 0
      ;;
    *)
      echo "unknown flag: $arg (use --restart, --add or --no-broker)" >&2
      exit 2
      ;;
  esac
done

# --------------------------------------------------------------------------
# Defaults.
# --------------------------------------------------------------------------
: "${TERM_PROFILE:=debug}"   # debug | release

# Make sure the pty child can find `claude`. Prepend common bin dirs that
# launchd/Finder doesn't include by default.
for extra in "$HOME/.local/bin" "/opt/homebrew/bin" "/usr/local/bin"; do
  case ":$PATH:" in
    *":$extra:"*) ;;
    *) [ -d "$extra" ] && PATH="$extra:$PATH" ;;
  esac
done
export PATH

if ! command -v claude >/dev/null 2>&1; then
  echo "warning: 'claude' not found on PATH; pty spawns will fail." >&2
  echo "         PATH=$PATH" >&2
fi

# --------------------------------------------------------------------------
# Optionally kill existing term instances (only if --restart).
# --------------------------------------------------------------------------
RUNNING_BEFORE=$(pgrep -fc "claudeterminal.app/Contents/MacOS/claudeterminal" 2>/dev/null || echo 0)
if [ "$RESTART" = "1" ] && [ "$RUNNING_BEFORE" -gt 0 ]; then
  echo "--restart: killing $RUNNING_BEFORE existing term instance(s)…"
  pkill -f "claudeterminal.app/Contents/MacOS/claudeterminal" 2>/dev/null || true
  sleep 0.3
elif [ "$RUNNING_BEFORE" -gt 0 ]; then
  echo "$RUNNING_BEFORE term instance(s) already running — spawning one more (use --restart to replace)."
fi

# --------------------------------------------------------------------------
# Kill, build and restart the broker (default; skip with --no-broker).
# Delegates to broker/startup.sh, which already does kill -> build ->
# start -> wait-for-/healthz. The term connects to the fresh broker below.
# --------------------------------------------------------------------------
BROKER_STARTUP="$REPO_ROOT/broker/startup.sh"
if [ "$BOUNCE_BROKER" = "1" ]; then
  if [ -x "$BROKER_STARTUP" ] || [ -f "$BROKER_STARTUP" ]; then
    echo "==> restarting broker (kill + build + start) via broker/startup.sh…"
    bash "$BROKER_STARTUP"
    echo "==> broker ready; continuing with term."
  else
    echo "warning: $BROKER_STARTUP not found; skipping broker restart." >&2
  fi
else
  echo "--no-broker: leaving the running broker untouched."
fi

# --------------------------------------------------------------------------
# Build the app bundle.
# --------------------------------------------------------------------------
choose_app_bundle() {
  case "$TERM_PROFILE" in
    release)
      echo "building term (release)…" >&2
      flutter build macos --release >/dev/null
      echo "$APP_BUNDLE_RELEASE"
      ;;
    debug|*)
      echo "building term (debug)…" >&2
      flutter build macos --debug >/dev/null
      echo "$APP_BUNDLE_DEBUG"
      ;;
  esac
}

APP_BUNDLE="$(choose_app_bundle)"
[ -d "$APP_BUNDLE" ] || { echo "term .app not found at $APP_BUNDLE" >&2; exit 1; }

# --------------------------------------------------------------------------
# Launch the binary directly so it inherits this shell's env (PATH).
# `open <app>` would route through launchd, which strips our PATH.
# --------------------------------------------------------------------------
BIN="$APP_BUNDLE/Contents/MacOS/claudeterminal"
[ -x "$BIN" ] || { echo "term binary not executable at $BIN" >&2; exit 1; }

echo "launching $BIN"
nohup "$BIN" >/dev/null 2>&1 &
TERM_PID=$!
disown $TERM_PID 2>/dev/null || true

sleep 0.5
if kill -0 "$TERM_PID" 2>/dev/null; then
  echo
  echo "term is up."
  echo "  pid       : $TERM_PID"
  echo "  bundle    : $APP_BUNDLE"
  echo "  PATH      : $PATH"
  echo
  echo "stop:  pkill -f 'claudeterminal.app/Contents/MacOS/claudeterminal'"
else
  echo "term exited immediately. check Console.app for crash logs." >&2
  exit 1
fi
