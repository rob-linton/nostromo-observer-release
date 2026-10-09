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
#     runs `flutter run` for the host platform (-d macos | -d linux) in the
#     FOREGROUND so the console stays open —
#     press `r` to hot-reload, `R` to hot-restart (needed for const/logo
#     changes), `q` to quit. This is the loop to use while iterating on the UI.
#   * Sources repo-root .env if present.
#   * Builds RELEASE by default (TERM_PROFILE=debug for a debug build). A
#     release term uses ~⅓ the memory and less CPU than a debug one; the build
#     is ~1 min cold, ~15 s after an edit (M3 Pro, 2026-09-23).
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

# One OOM-killed build must not stop the whole stack: re-exec under OOMPolicy=continue.
. "$REPO_ROOT/bin/nostromo-oom-scope.sh"; nostromo_oom_scope_reexec "$SCRIPT_DIR/startup.sh" "$@"

ENV_FILE="$REPO_ROOT/.env"

# --------------------------------------------------------------------------
# Platform detection.
#
# The term is a Flutter DESKTOP app with two targets: macOS (term/macos, an
# .app bundle) and Linux (term/linux, a GTK binary in a bundle/ dir). Pick the
# flutter device, build output layout and process-matching style to match the
# host. Everything below refers to these variables instead of hardcoding a
# platform.
#
#   TERM_BIN_*        absolute path to the launchable executable
#   TERM_FLUTTER_DEV  `flutter run -d <dev>` / `flutter build <target>`
#   TERM_PGREP_OPT    how to match a running term (see the warning below)
#
# WARNING (Linux): use `pgrep -x` / `pkill -x`, NEVER `-f`. A `-f` match tests
# the whole command line, so `pkill -f nostromo-term` also matches the shell
# running that very command — it kills the caller mid-script. Exact-name
# matching is safe because the Linux binary is literally named nostromo-term
# (set via BINARY_NAME in term/linux/CMakeLists.txt). macOS keeps `-f` because
# there the match target is a distinctive .app executable PATH, not a bare name.
# --------------------------------------------------------------------------
case "$(uname -s)" in
  Darwin)
    TERM_OS="macos"
    TERM_FLUTTER_DEV="macos"
    TERM_BUNDLE_DEBUG="$TERM_DIR/build/macos/Build/Products/Debug/nostromo-term.app"
    TERM_BUNDLE_RELEASE="$TERM_DIR/build/macos/Build/Products/Release/nostromo-term.app"
    TERM_BIN_DEBUG="$TERM_BUNDLE_DEBUG/Contents/MacOS/nostromo-term"
    TERM_BIN_RELEASE="$TERM_BUNDLE_RELEASE/Contents/MacOS/nostromo-term"
    TERM_PROC_PATTERN="nostromo-term.app/Contents/MacOS/nostromo-term"
    TERM_PGREP_OPT="-f"
    ;;
  Linux)
    TERM_OS="linux"
    TERM_FLUTTER_DEV="linux"
    # `flutter build linux` emits build/linux/<arch>/<mode>/bundle. The arch
    # segment is the HOST arch (x64 on amd64, arm64 on aarch64), so derive it
    # rather than hardcoding — this is what lets the same script serve an
    # amd64 workstation and an arm64 box.
    case "$(uname -m)" in
      x86_64|amd64)  TERM_LINUX_ARCH="x64"   ;;
      aarch64|arm64) TERM_LINUX_ARCH="arm64" ;;
      *)
        echo "unsupported Linux arch: $(uname -m) (expected x86_64 or aarch64)" >&2
        exit 1
        ;;
    esac
    TERM_BUNDLE_DEBUG="$TERM_DIR/build/linux/$TERM_LINUX_ARCH/debug/bundle"
    TERM_BUNDLE_RELEASE="$TERM_DIR/build/linux/$TERM_LINUX_ARCH/release/bundle"
    TERM_BIN_DEBUG="$TERM_BUNDLE_DEBUG/nostromo-term"
    TERM_BIN_RELEASE="$TERM_BUNDLE_RELEASE/nostromo-term"
    TERM_PROC_PATTERN="nostromo-term"
    TERM_PGREP_OPT="-x"
    ;;
  *)
    echo "unsupported platform: $(uname -s) (expected Darwin or Linux)" >&2
    exit 1
    ;;
esac

# Scope process matching to OUR effective uid. On a shared multi-user host a
# bare `pgrep`/`pkill`/`ps` matches every user's processes, so the term COUNT
# would tally other operators' windows (the kernel already blocks a non-root
# kill from crossing users, so no cross-user kill ever lands — but the count is
# wrong). Numeric euid, matched by both pgrep/pkill (-u) and ps (-u) below.
MY_UID="$(id -u)"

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
: "${TERM_PROFILE:=release}"   # release | debug

# --------------------------------------------------------------------------
# Claude Code terminal renderer — force `tui: "default"` in ~/.nostromo-review-agent/settings.json.
#
# Claude Code's `fullscreen` renderer emits output that xterm.dart (the term's
# embedded terminal) CANNOT mouse-select, so text selection / copy silently
# fails in the term; `default` selects fine. The renderer is persisted in
# settings.json and read at each `claude` launch, so making `default` the
# guaranteed default here (a file edit, NOT a per-session `/tui default` inject —
# a real renderer switch restarts+resumes the session) fixes copy for every pane
# this term spawns, and self-heals if anything ever flips it back to
# fullscreen. Load/dump JSON so hooks/statusLine and every other key survive;
# back up before changing; idempotent (only writes when the value differs).
# Never fails startup. See the nostromo-stack skill (Renderer.md).
# --------------------------------------------------------------------------
ensure_tui_default() {
  command -v python3 >/dev/null 2>&1 || {
    echo "[startup] python3 not found — skipping tui=default check" >&2; return 0; }
  python3 - "$HOME/.nostromo-review-agent/settings.json" <<'PY' || true
import json, os, shutil, sys, time
p = sys.argv[1]
try:
    with open(p) as f:
        d = json.load(f)
    existed = True
except FileNotFoundError:
    d, existed = {}, False
except Exception as e:
    print(f"[startup] WARN: can't parse {p} ({e}); leaving it untouched", file=sys.stderr)
    sys.exit(0)
if d.get("tui") == "default":
    print("[startup] claude renderer already tui=default")
    sys.exit(0)
old = d.get("tui", "<absent>")
if existed:
    bak = f"{p}.bak.{int(time.time())}"
    shutil.copy2(p, bak)
    print(f"[startup] backed up settings.json -> {os.path.basename(bak)}")
else:
    os.makedirs(os.path.dirname(p), exist_ok=True)
d["tui"] = "default"
with open(p, "w") as f:
    json.dump(d, f, indent=2)
    f.write("\n")
print(f"[startup] set claude renderer tui: {old} -> default (fullscreen breaks term copy)")
PY
}
ensure_tui_default

# --------------------------------------------------------------------------
# Session-aware broker URL (multi-instance support — see repo-root setup.sh).
#
# The term connects to the broker at OBSERVER_TERM_BROKER_URL and, for the
# controller pane, injects it (+ NOSTROMO_BROKER_MCP_URL) into the pty env so
# `.mcp.json` resolves THIS session's broker port rather than a hardcoded 8910.
# Derive it from BROKER_BIND (which .env sets per session) unless explicitly set.
# A wildcard / empty bind host is reached over loopback.
# --------------------------------------------------------------------------
: "${BROKER_BIND:=127.0.0.1:8910}"
_broker_host="${BROKER_BIND%:*}"
_broker_port="${BROKER_BIND##*:}"
case "$_broker_host" in
  0.0.0.0|''|'::'|'[::]'|'*') _broker_host="127.0.0.1" ;;
esac
: "${OBSERVER_TERM_BROKER_URL:=http://$_broker_host:$_broker_port}"
export OBSERVER_TERM_BROKER_URL
# Pass the broker runtime dir through to the term (token + recent.json live here)
# when a per-session instance overrides it; harmless when unset.
[ -n "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-}" ] && export NOSTROMO_REVIEW_OBSERVER_TERM_DIR
echo "term → broker at $OBSERVER_TERM_BROKER_URL"

# Make sure the pty child can find `claude`. Prepend common bin dirs that
# launchd/Finder (macOS) or a desktop launcher (Linux) doesn't include by
# default. Non-existent dirs are skipped, so the macOS-only Homebrew paths are
# simply ignored on Linux and vice versa.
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

# A4 (NOSTROMO v3): the first term window boots straight into a controller pane
# instead of the launch screen (no Spawn-controller / pick-dir / Spawn-worker
# dance). Default on; opt out with OBSERVER_TERM_AUTOSTART=0 in repo-root .env.
# The term strips this var from Ctrl+Shift+T child windows and skips the
# autostart when the broker already has a controller, so only one starts.
: "${OBSERVER_TERM_AUTOSTART:=controller}"
export OBSERVER_TERM_AUTOSTART

if ! command -v claude >/dev/null 2>&1; then
  echo "warning: 'claude' not found on PATH; pty spawns will fail." >&2
  echo "         PATH=$PATH" >&2
fi

# --------------------------------------------------------------------------
# Optionally kill existing term instances (only if --restart).
# --------------------------------------------------------------------------
# Count live term processes. On Linux, exclude ZOMBIES: spawning a term from
# another term (Ctrl+Shift+T) detach-double-forks, leaving the intermediate as
# "[nostromo-term] <defunct>" in its parent's table until that parent exits, so
# a plain pgrep over-reports live windows (measured: 2 windows counted as 3).
if [ "$TERM_OS" = "linux" ]; then
  # Own-uid live windows only. `ps` unions its selectors, so `-u "$MY_UID" -C
  # pattern` would OR (over-select) — select by uid, then match comm exactly in
  # awk and drop zombies. (comm truncates to 15 chars; "nostromo-term" is 13.)
  RUNNING_BEFORE=$(ps -u "$MY_UID" -o stat=,comm= 2>/dev/null \
    | awk -v p="$TERM_PROC_PATTERN" '$2==p && $1 !~ /^Z/' | wc -l | tr -d ' ')
else
  RUNNING_BEFORE=$(pgrep -u "$MY_UID" "${TERM_PGREP_OPT}c" "$TERM_PROC_PATTERN" 2>/dev/null || echo 0)
fi
if [ "$RESTART" = "1" ] && [ "$RUNNING_BEFORE" -gt 0 ]; then
  echo "--restart: killing $RUNNING_BEFORE existing term instance(s)…"
  pkill -u "$MY_UID" "$TERM_PGREP_OPT" "$TERM_PROC_PATTERN" 2>/dev/null || true
  # Wait for the terms to ACTUALLY exit before we bounce the broker below. A
  # Flutter app takes a beat to die on SIGTERM, and a still-dying term reconnects
  # to the FRESH broker once more and leaves a ghost (disconnected) pane
  # registration that clutters the roster until the 5-min purge. Poll up to ~4s,
  # then SIGKILL any survivor so no term outlives this point.
  for _i in $(seq 1 20); do
    pgrep -u "$MY_UID" "$TERM_PGREP_OPT" "$TERM_PROC_PATTERN" >/dev/null 2>&1 || break
    sleep 0.2
  done
  pkill -KILL -u "$MY_UID" "$TERM_PGREP_OPT" "$TERM_PROC_PATTERN" 2>/dev/null || true
  sleep 0.2
fi
# Whenever we replace the fleet (--restart), reap orphaned headless worker
# `claude` processes the killed terms left behind: a pkill'd term never runs its
# Dart dispose() → _headless.stop(), and a pty-less child gets no kernel SIGHUP,
# so the setsid'd `claude` survives as an orphan. Marker-scoped to OUR OWN
# workers only (never another login's / the host's other claude). This is what
# makes a restart actually kill the zombies. Run it AFTER the term kill (so the
# workers are freshly orphaned) and independent of whether any term was running,
# since orphans can outlive their terms.
if [ "$RESTART" = "1" ]; then
  REAPER="$REPO_ROOT/bin/reap-orphan-workers.sh"
  if [ -x "$REAPER" ]; then
    echo "--restart: reaping orphaned headless workers…"
    bash "$REAPER" || true
  fi
fi
if [ "$RESTART" != "1" ] && [ "$RUNNING_BEFORE" -gt 0 ]; then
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
  echo "==> attached dev mode: flutter run -d $TERM_FLUTTER_DEV (debug)"
  echo "    r = hot reload   R = hot restart (use this for logo/const changes)   q = quit"
  echo
  exec flutter run -d "$TERM_FLUTTER_DEV" --debug
fi

# --------------------------------------------------------------------------
# Build the app bundle.
# --------------------------------------------------------------------------
# Builds for the host platform and echoes the bundle dir (stdout) — build
# chatter goes to stderr so it doesn't pollute the captured value.
#
# A FAILED build must abort the launch. `set -e` does not apply inside the
# `$(…)` below, so without the explicit `return 1` a failed `flutter build`
# fell through to the echo, the bundle-exists check passed on the PREVIOUS
# build, and the stale app launched silently (e.g. a controller that still
# injected the retired `/effort ultracode` after a pull).
choose_app_bundle() {
  local mode bundle
  case "$TERM_PROFILE" in
    release) mode=release; bundle="$TERM_BUNDLE_RELEASE" ;;
    debug|*) mode=debug;   bundle="$TERM_BUNDLE_DEBUG"   ;;
  esac
  echo "building term ($TERM_OS, $mode)…" >&2
  if ! flutter build "$TERM_FLUTTER_DEV" "--$mode" >/dev/null; then
    echo "term build FAILED ($mode) — not launching the previous build." >&2
    echo "  re-run to see the error: (cd term && flutter build $TERM_FLUTTER_DEV --$mode)" >&2
    return 1
  fi
  echo "$bundle"
}

APP_BUNDLE="$(choose_app_bundle)" || exit 1
[ -d "$APP_BUNDLE" ] || { echo "term bundle not found at $APP_BUNDLE" >&2; exit 1; }

# --------------------------------------------------------------------------
# Launch the binary directly so it inherits this shell's env (PATH).
# On macOS `open <app>` would route through launchd, which strips our PATH; on
# Linux the bundle's binary is already the thing to exec. Either way the pty
# child inherits the PATH resolved above, which is how `claude` is found.
# --------------------------------------------------------------------------
case "$TERM_PROFILE" in
  release) BIN="$TERM_BIN_RELEASE" ;;
  debug|*) BIN="$TERM_BIN_DEBUG"   ;;
esac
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
  echo "stop:  pkill $TERM_PGREP_OPT '$TERM_PROC_PATTERN'"
else
  if [ "$TERM_OS" = "macos" ]; then
    echo "term exited immediately. check Console.app for crash logs." >&2
  else
    echo "term exited immediately. run it in the foreground to see why:" >&2
    echo "  $BIN" >&2
    echo "(a GUI app needs a display — check DISPLAY / WAYLAND_DISPLAY is set)" >&2
  fi
  exit 1
fi
