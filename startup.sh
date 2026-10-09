#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# startup.sh — bring up the ENTIRE NOSTROMO stack in one command.
#
# Components (in start order):
#   1. nostromo-broker    (broker/startup.sh)                          :8910
#   2. observerd daemon   (nostromo-observer; DAEMON ONLY, no frontend) :8787
#   3. one nostromo-term  (term/startup.sh)
#   4. nostromo-bridge    (bridge/startup.sh)                           :8911
#
# Two modes — flag semantics MATCH term/startup.sh (--restart = kill + relaunch):
#
#   (default, no flags) — FILL THE GAPS (non-destructive).
#       Do NOT tear down anything already running. Only start the components
#       that are NOT currently running. If ANY nostromo-term window is already
#       running, do not launch another one. Use this to top up a partially-up
#       stack (e.g. broker + terms are live but the observerd daemon died)
#       without disturbing the live fleet. (Aliases: --ensure, --no-teardown.)
#
#   --restart — FRESH RESTART.
#       Tear down any already-running instances — killing the term windows AND
#       reaping orphaned headless workers — and restart all four fresh, on the
#       latest binary. Same meaning as `term/startup.sh --restart`.
#       (Before 2026-09-04 these two scripts' flags were OPPOSITE; now aligned.)
#
# Why the observerd daemon matters: it ingests Claude Code hook events AND
# writes the daily prompt-log mirror ($OBSERVER_PROMPT_LOG_DIR, default
# logs/prompts/). If it isn't running, that mirror is silently NOT written —
# which is why `/daily-summary` had to fall back to the orchestration run logs.
#
# The observer FRONTEND (session_observer.app) is intentionally NOT launched —
# only the backend daemon. (Run ./app via flutter separately for the card UI.)
#
# Ordering matters:
#   * broker FIRST — the term and the bridge both attach to it.
#   * term with --no-broker so it uses the running broker instead of bouncing
#     it (a term-driven bounce would reset the broker's pane state).
#   * bridge LAST — it reverse-proxies the live broker, so the broker must
#     already be up.
#
# Component profiles come from repo-root .env (each sub-script re-reads it):
#   OBSERVER_PROFILE / BROKER_PROFILE / TERM_PROFILE / BRIDGE_PROFILE = release|debug
#   (all default to release — lower CPU + memory; cold build ~4-5 min total the
#   first time, seconds after an edit).
#
# Runs on macOS (Apple Silicon) and Linux (x86_64); the platform is detected
# automatically and only affects how the Flutter `term` front-end is built,
# counted and killed. The summary printed at the end shows the correct
# stop-everything line for the platform you are on.
#
# Stop everything (macOS):
#   pkill -x nostromo-broker ; pkill -x nostromo-observer \
#     ; pkill -f 'nostromo-term.app/Contents/MacOS/nostromo-term' \
#     ; pkill -x nostromo-bridge
#
# Stop everything (Linux) — two Linux-only gotchas: use `-x`, NOT `-f` (a `-f`
# match also matches the shell running the pkill and kills the caller), and the
# observer's name is TRUNCATED to 15 chars in /proc/<pid>/comm, which is what
# `-x` compares against — so it is `nostromo-observ`, not `nostromo-observer`:
#   pkill -x nostromo-broker ; pkill -x nostromo-observ \
#     ; pkill -x nostromo-term ; pkill -x nostromo-bridge

set -euo pipefail

# --------------------------------------------------------------------------
# Paths.
# --------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
cd "$REPO_ROOT"

# One OOM-killed build must not stop the whole stack: re-exec under OOMPolicy=continue.
. "$REPO_ROOT/bin/nostromo-oom-scope.sh"; nostromo_oom_scope_reexec "$SCRIPT_DIR/startup.sh" "$@"

ENV_FILE="$REPO_ROOT/.env"
BACKEND_DIR="$REPO_ROOT/backend"
DAEMON_BIN_DEBUG="$BACKEND_DIR/target/debug/nostromo-observer"
DAEMON_BIN_RELEASE="$BACKEND_DIR/target/release/nostromo-observer"

BROKER_STARTUP="$REPO_ROOT/broker/startup.sh"
TERM_STARTUP="$REPO_ROOT/term/startup.sh"
BRIDGE_STARTUP="$REPO_ROOT/bridge/startup.sh"

TERM_BUNDLE_ID="net.ExampleCompany.claudeterminal"   # nostromo-term's macOS bundle id

# --------------------------------------------------------------------------
# Platform detection.
#
# The stack runs on macOS (Apple Silicon) and Linux (x86_64). The three Rust
# daemons are byte-for-byte portable, so ONLY the Flutter `term` front-end
# differs: macOS ships an .app bundle launched via its Contents/MacOS path,
# Linux ships a plain ELF binary in a `bundle/` directory. Everything that
# names, counts or kills a term process therefore goes through the variables
# and helpers set here rather than hardcoding either layout.
#
# NOTE the kill/count style difference. On macOS the executable path is
# distinctive enough for `pgrep -f`. On Linux `pgrep -f nostromo-term` also
# matches the command line of any SHELL that merely mentions the string —
# including this script and the very command doing the pkill — so a `-f` match
# there self-terminates the caller. Linux uses exact-name matching (`-x`),
# which is unambiguous because the binary really is named `nostromo-term`.
# --------------------------------------------------------------------------
case "$(uname -s)" in
  Darwin)
    OBSERVER_OS="macos"
    TERM_PROC_PATTERN="nostromo-term.app/Contents/MacOS/nostromo-term"
    TERM_PGREP_OPT="-f"
    ;;
  Linux)
    OBSERVER_OS="linux"
    TERM_PROC_PATTERN="nostromo-term"
    TERM_PGREP_OPT="-x"
    ;;
  *)
    echo "unsupported platform: $(uname -s) (expected Darwin or Linux)" >&2
    exit 1
    ;;
esac

# --------------------------------------------------------------------------
# .env loader — safe, explicit, no `set -a` tricks. Same shape as sub-scripts.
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

# --------------------------------------------------------------------------
# Flags — semantics MATCH term/startup.sh (aligned 2026-09-04; the two were
# opposite, a footgun).  TEARDOWN=0 (default): FILL THE GAPS / non-destructive.
# --restart => 1: FRESH RESTART (kill + relaunch everything), same as
# `term/startup.sh --restart`.  --ensure / --no-teardown are explicit aliases for
# the default (kept for back-compat).
# --------------------------------------------------------------------------
TEARDOWN=0
show_help() { sed -n '2,45p' "${BASH_SOURCE[0]}"; }
for arg in "$@"; do
  case "$arg" in
    --restart) TEARDOWN=1 ;;
    --ensure|--no-teardown|--add) TEARDOWN=0 ;;
    -h|--help) show_help; exit 0 ;;
    *) echo "unknown flag: $arg (use --restart, --ensure, or -h)" >&2; exit 2 ;;
  esac
done

load_env "$ENV_FILE"

# --------------------------------------------------------------------------
# observerd daemon defaults. Env vars (or .env) override.
# --------------------------------------------------------------------------
: "${OBSERVER_BIND:=127.0.0.1:8787}"
: "${OBSERVER_DIR:=$HOME/.observer}"
: "${OBSERVER_LOG:=$OBSERVER_DIR/logs/daemon.log}"
: "${OBSERVER_PROFILE:=release}"    # release | debug
: "${OBSERVER_PROMPT_LOG_DIR:=$REPO_ROOT/logs/prompts}"
# RUST_LOG for the daemon is applied INLINE on its command below, not exported,
# so it can't leak into the broker/term/bridge sub-scripts (whose own defaults
# would otherwise be overridden by an inherited value).
: "${OBSERVER_RUST_LOG:=info,observerd=debug}"
# Broker + bridge binds are consumed by their own sub-scripts; mirror the
# defaults here only so the final summary reports the ACTUAL session ports
# (set per session in .env by setup.sh) instead of a hardcoded 8910/8911.
: "${BROKER_BIND:=127.0.0.1:8910}"
: "${BRIDGE_BIND:=0.0.0.0:8911}"
: "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:=$HOME/.observer-term}"

export OBSERVER_BIND OBSERVER_DIR OBSERVER_PROMPT_LOG_DIR NOSTROMO_REVIEW_OBSERVER_TERM_DIR

# Render a "host:port" bind as a loopback-reachable display URL (a wildcard or
# empty host is reached on 127.0.0.1).
bind_url() {
  local host="${1%:*}" port="${1##*:}"
  case "$host" in 0.0.0.0|''|'::'|'[::]'|'*') host="127.0.0.1" ;; esac
  echo "http://$host:$port"
}

HEALTH_URL="http://$OBSERVER_BIND/healthz"
mkdir -p "$(dirname "$OBSERVER_LOG")"

if [ "$TEARDOWN" = "1" ]; then
  echo "mode: FRESH RESTART (--restart: tear down running instances, restart all fresh)"
else
  echo "mode: FILL THE GAPS (default: leave running services alone, start only what's missing)"
fi

# --------------------------------------------------------------------------
# Helpers.
# --------------------------------------------------------------------------
# Linux stores only the first 15 chars of a process name in /proc/<pid>/comm
# (TASK_COMM_LEN = 16, NUL included), and that truncated value is what
# `pgrep -x` / `pkill -x` compare against. `nostromo-observer` is 17 chars, so
# an exact match on the FULL name silently never matches on Linux — pgrep even
# warns "pattern that searches for process name longer than 15 characters will
# result in zero matches". Left unhandled this is a live bug, not cosmetic:
# teardown would fail to kill the daemon and the restart would then fail to
# bind :8787. Verified: /proc/<pid>/comm == "nostromo-observ".
#
# macOS has no such limit, so this is a no-op there. The other three binaries
# (nostromo-broker / nostromo-bridge = 15, nostromo-term = 13) are unaffected.
proc_name() {
  if [ "$OBSERVER_OS" = "linux" ]; then printf '%.15s' "$1"; else printf '%s' "$1"; fi
}

# Scope every process match to OUR effective uid. On a shared multi-user host
# (several logged-in operators each running a full stack — see setup.sh) a bare
# `pgrep`/`pkill` matches ALL users' processes. The kernel already stops a
# non-root `pkill` from SIGNALLING another user's process, so a cross-user kill
# never actually lands — but the COUNT is still wrong (it tallies other users'
# terms), and worse, `proc_up` in fill-the-gaps mode (the default) would see
# another operator's daemon on a DIFFERENT port and wrongly conclude ours is
# already up, so we'd
# skip starting it. `-u "$MY_UID"` makes both the count and the kill see only
# our own processes. (Numeric euid, so no name-resolution edge cases.)
MY_UID="$(id -u)"

proc_up()   { pgrep -u "$MY_UID" -x "$(proc_name "$1")" >/dev/null 2>&1; }
proc_kill() { pkill  -u "$MY_UID" -x "$(proc_name "$1")" 2>/dev/null || true; }

# Count REAL term windows the way the operator sees them.
#
# macOS: app instances that Launch Services has registered (i.e. have a live
# UI). A bare `pgrep -f` on the executable path OVERCOUNTS — when a term window
# is closed the process can linger as a windowless "husk" that keeps the same
# executable path (seen: 5 live windows + 5 three-day-old husks = pgrep reports
# 10). Launch Services drops husks, so lsappinfo counts only the real windows.
#
# Linux: no Launch Services, but there IS an analogous over-count. Spawning a
# term from another term (Ctrl+Shift+T) uses a detached double-fork, whose
# intermediate process is left as a ZOMBIE ("[nostromo-term] <defunct>") in the
# parent's process table until that parent exits. A plain pgrep counts those
# zombies as live windows — measured: 2 real windows reported as 3. Filter on
# process state so only live processes count.
term_count() {
  if [ "$OBSERVER_OS" = "macos" ] && command -v lsappinfo >/dev/null 2>&1; then
    local n
    n=$(lsappinfo list 2>/dev/null | grep -c "$TERM_BUNDLE_ID" || true)
    echo "${n:-0}"
  elif [ "$OBSERVER_OS" = "linux" ]; then
    # Own-uid live windows only. NOTE: `ps` treats multiple selectors as a
    # UNION, so `ps -u "$MY_UID" -C "$TERM_PROC_PATTERN"` would OR the two and
    # over-select — select by uid alone, then match the comm exactly in awk and
    # drop zombies (comm is truncated to 15 chars, but "nostromo-term" is 13).
    ps -u "$MY_UID" -o stat=,comm= 2>/dev/null \
      | awk -v p="$TERM_PROC_PATTERN" '$2==p && $1 !~ /^Z/' | wc -l | tr -d ' '
  else
    pgrep -u "$MY_UID" "$TERM_PGREP_OPT" "$TERM_PROC_PATTERN" 2>/dev/null | wc -l | tr -d ' '
  fi
}

# Build + start + wait-for-/healthz the observerd daemon. Does NOT kill first;
# the caller decides whether a teardown is needed.
start_observerd_daemon() {
  case "$OBSERVER_PROFILE" in
    release)
      echo "building backend (release)…"
      (cd "$BACKEND_DIR" && cargo build --release --quiet)
      DAEMON_BIN="$DAEMON_BIN_RELEASE"
      ;;
    debug|*)
      echo "building backend (debug)…"
      (cd "$BACKEND_DIR" && cargo build --quiet)
      DAEMON_BIN="$DAEMON_BIN_DEBUG"
      ;;
  esac
  [ -x "$DAEMON_BIN" ] || { echo "nostromo-observer binary not built at $DAEMON_BIN" >&2; exit 1; }

  echo "starting daemon: $DAEMON_BIN serve --bind $OBSERVER_BIND"
  echo "  OBSERVER_DIR            = $OBSERVER_DIR"
  echo "  OBSERVER_PROMPT_LOG_DIR = $OBSERVER_PROMPT_LOG_DIR"
  echo "  log                     = $OBSERVER_LOG"

  # nohup + disown so the daemon survives this shell exit. RUST_LOG scoped inline.
  RUST_LOG="$OBSERVER_RUST_LOG" nohup "$DAEMON_BIN" serve --bind "$OBSERVER_BIND" \
    >>"$OBSERVER_LOG" 2>&1 &
  local pid=$!
  disown "$pid" 2>/dev/null || true

  echo -n "waiting for $HEALTH_URL "
  for _ in $(seq 1 40); do
    if curl -fsS "$HEALTH_URL" >/dev/null 2>&1; then echo "✓"; return 0; fi
    echo -n "."
    sleep 0.25
    if ! kill -0 "$pid" 2>/dev/null; then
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
}

# ==========================================================================
# Step 1 / 4 — nostromo-broker.
# ==========================================================================
echo
echo "==> [1/4] nostromo-broker"
[ -f "$BROKER_STARTUP" ] || { echo "broker startup script not found at $BROKER_STARTUP" >&2; exit 1; }
if [ "$TEARDOWN" = "1" ]; then
  bash "$BROKER_STARTUP"                       # kills + rebuilds + restarts
elif proc_up nostromo-broker; then
  echo "broker already running — leaving it untouched."
else
  echo "broker not running — starting it."
  bash "$BROKER_STARTUP"
fi

# ==========================================================================
# Step 2 / 4 — observerd daemon (DAEMON ONLY, no frontend).
# ==========================================================================
echo
echo "==> [2/4] observerd daemon (nostromo-observer; frontend NOT started)"
if [ "$TEARDOWN" = "1" ]; then
  echo "killing existing nostromo-observer instances…"
  proc_kill nostromo-observer
  proc_kill observerd                             # legacy pre-rename binary
  sleep 0.3
  start_observerd_daemon
elif proc_up nostromo-observer; then
  echo "observerd already running — leaving it untouched."
else
  echo "observerd not running — starting it."
  start_observerd_daemon
fi

# ==========================================================================
# Step 3 / 4 — one nostromo-term. Always --no-broker so the broker started in
# step 1 is left untouched (no double-bounce).
# ==========================================================================
echo
echo "==> [3/4] nostromo-term (broker left as-is)"
[ -f "$TERM_STARTUP" ] || { echo "term startup script not found at $TERM_STARTUP" >&2; exit 1; }
if [ "$TEARDOWN" = "1" ]; then
  # Kill any stray term windows, launch exactly ONE fresh.
  bash "$TERM_STARTUP" --no-broker --restart
else
  TC="$(term_count)"
  if [ "${TC:-0}" -gt 0 ]; then
    echo "$TC term window(s) already running — NOT launching another."
  else
    echo "no term windows running — launching one."
    bash "$TERM_STARTUP" --no-broker            # additive: launches exactly one
  fi
fi

# ==========================================================================
# Step 4 / 4 — nostromo-bridge (standalone sidecar; reverse-proxies the broker).
# ==========================================================================
echo
echo "==> [4/4] nostromo-bridge"
[ -f "$BRIDGE_STARTUP" ] || { echo "bridge startup script not found at $BRIDGE_STARTUP" >&2; exit 1; }
if [ "$TEARDOWN" = "1" ]; then
  bash "$BRIDGE_STARTUP"                        # kills + rebuilds + restarts
elif proc_up nostromo-bridge; then
  echo "bridge already running — leaving it untouched."
else
  echo "bridge not running — starting it."
  bash "$BRIDGE_STARTUP"
fi

# ==========================================================================
# Summary.
# ==========================================================================
echo
echo "=========================================================================="
echo "NOSTROMO stack ready.   (session runtime dir: $NOSTROMO_REVIEW_OBSERVER_TERM_DIR)"
echo "  broker    : $(bind_url "$BROKER_BIND")   (nostromo-broker)"
echo "  observerd : $HEALTH_URL   (nostromo-observer; daemon only)"
echo "              prompt log -> $OBSERVER_PROMPT_LOG_DIR"
echo "              daemon log -> $OBSERVER_LOG"
echo "  term      : $(term_count) window(s) running"
echo "  bridge    : $(bind_url "$BRIDGE_BIND")   (nostromo-bridge)"
echo
echo "stop everything:"
echo "  pkill -x nostromo-broker ; pkill -x $(proc_name nostromo-observer) \\"
echo "    ; pkill $TERM_PGREP_OPT '$TERM_PROC_PATTERN' \\"
echo "    ; pkill -x nostromo-bridge"
echo "=========================================================================="
