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
#   * With --run (attached dev mode): kills every running term instance, then
#     runs `flutter run -d macos` in the FOREGROUND so the console stays open —
#     press `r` to hot-reload, `R` to hot-restart (needed for const/logo
#     changes), `q` to quit. This is the loop to use while iterating on the UI.
#   * Sources repo-root .env if present.
#   * Builds debug by default; TERM_PROFILE=release for the optimized build.
#     (--run is always debug — hot reload requires the debug runtime.)
#   * Launches the .app binary directly (not via `open`) so it inherits this
#     shell's PATH — required for `claude` to be found when spawned in the pty.
#     (--run inherits PATH the same way: the app is a child of `flutter run`.)
#
# Usage:
#   ./term/startup.sh             # bounce broker, then add another window (default)
#   ./term/startup.sh --restart   # bounce broker, kill all term windows, launch one fresh
#   ./term/startup.sh --run       # bounce broker, kill all term windows, attached flutter run (r/R/q)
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
APP_BUNDLE_DEBUG="$TERM_DIR/build/macos/Build/Products/Debug/nostromo-term.app"
APP_BUNDLE_RELEASE="$TERM_DIR/build/macos/Build/Products/Release/nostromo-term.app"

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
RUN_ATTACHED=0
for arg in "$@"; do
  case "$arg" in
    --restart)   RESTART=1 ;;
    --add)       RESTART=0 ;;        # alias for the default; here for clarity
    --run|--attach|--dev)
      RUN_ATTACHED=1 ;;              # foreground `flutter run` with hot reload
    --no-broker) BOUNCE_BROKER=0 ;;  # leave the running broker untouched
    -h|--help)
      sed -n '2,32p' "$SCRIPT_DIR/startup.sh"
      exit 0
      ;;
    *)
      echo "unknown flag: $arg (use --restart, --run, --add or --no-broker)" >&2
      exit 2
      ;;
  esac
done

# --run is an attached restart: it always replaces the running window(s) so the
# foreground console drives a single fresh instance.
if [ "$RUN_ATTACHED" = "1" ]; then
  RESTART=1
fi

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

# The controller pane spawns `claude` in THIS observer repo (where CLAUDE.md and
# the slash commands live). The term app reads OBSERVER_REPO_ROOT to find it;
# export it so both the `flutter run` dev path and the direct .app launch below
# inherit the real repo root instead of a hardcoded path.
export OBSERVER_REPO_ROOT="$REPO_ROOT"

if ! command -v claude >/dev/null 2>&1; then
  echo "warning: 'claude' not found on PATH; pty spawns will fail." >&2
  echo "         PATH=$PATH" >&2
fi

# --------------------------------------------------------------------------
# Optionally kill existing term instances (only if --restart).
# --------------------------------------------------------------------------
RUNNING_BEFORE=$(pgrep -fc "nostromo-term.app/Contents/MacOS/nostromo-term" 2>/dev/null || echo 0)
if [ "$RESTART" = "1" ] && [ "$RUNNING_BEFORE" -gt 0 ]; then
  echo "--restart: killing $RUNNING_BEFORE existing term instance(s)…"
  pkill -f "nostromo-term.app/Contents/MacOS/nostromo-term" 2>/dev/null || true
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
# Attached dev mode: foreground `flutter run` with hot reload (r / R / q).
# Replaces this shell via exec so the keystrokes reach flutter directly.
# Always debug — hot reload requires the debug runtime. PATH is already
# exported above, and the launched app is a child of `flutter run`, so the
# pty child still finds `claude`.
# --------------------------------------------------------------------------
if [ "$RUN_ATTACHED" = "1" ]; then
  echo
  echo "==> attached dev mode: flutter run -d macos (debug)"
  echo "    r = hot reload   R = hot restart (use this for logo/const changes)   q = quit"
  echo
  exec flutter run -d macos --debug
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
BIN="$APP_BUNDLE/Contents/MacOS/nostromo-term"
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
  echo "stop:  pkill -f 'nostromo-term.app/Contents/MacOS/nostromo-term'"
else
  echo "term exited immediately. check Console.app for crash logs." >&2
  exit 1
fi
