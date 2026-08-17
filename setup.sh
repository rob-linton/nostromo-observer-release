#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# setup.sh — configure a per-session NOSTROMO instance.
#
# Multiple logged-in users (or multiple clones by one user) can run the FULL
# NOSTROMO stack — broker + observerd + term + bridge — on ONE host. The only
# truly shared resource is the set of TCP ports, so this script writes a
# repo-root `.env` (gitignored) that tags every port with a per-session index,
# derived automatically from the login name:
#
#     operator1 -> session 1     operator7 -> session 7
#     a name with NO trailing digit (reviewer, ubuntu, ci) -> session 1
#
# Port scheme — the LAST digit of every port is the session index N (1-9):
#
#     service     family   session 1   session 2   …   session 9
#     observerd   878N     8781        8782            8789
#     broker      891N     8911        8912            8919
#     bridge      892N     8921        8922            8929
#
# Runtime DIRECTORIES (broker token/logs, observerd db) are isolated
# automatically when sessions are different UNIX users, because each user's
# $HOME differs (~/.observer-term-review, ~/.observer-review). Only the ports collide on a
# shared host — which is exactly what the tagged .env fixes. (For the rarer case
# of ONE user running several clones, the .env also documents optional
# NOSTROMO_REVIEW_OBSERVER_TERM_DIR / OBSERVER_DIR tagging.)
#
# Usage:
#   ./setup.sh                 derive N from the login name; write .env if absent
#   ./setup.sh --session 3     force session index 3 (overrides the login name)
#   ./setup.sh --force         overwrite an existing .env (backs it up first)
#   ./setup.sh --print         print the derived config to stdout; write nothing
#   ./setup.sh -h | --help     this help
#
# The session index may also be forced via the NOSTROMO_SESSION env var.
#
# Portable: pure POSIX-y bash (3.2+, the macOS default) and Linux. No GNU-only
# flags, no `sed -E`, no `readlink -f`.

set -euo pipefail

# --------------------------------------------------------------------------
# Paths.
# --------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$SCRIPT_DIR"
ENV_FILE="$REPO_ROOT/.env"

# --------------------------------------------------------------------------
# Flags.
# --------------------------------------------------------------------------
FORCE=0
PRINT_ONLY=0
SESSION_OVERRIDE="${NOSTROMO_SESSION:-}"

usage() { sed -n '2,44p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --session)
      shift
      [ "$#" -gt 0 ] || { echo "setup.sh: --session needs a value (1-9)" >&2; exit 2; }
      SESSION_OVERRIDE="$1"
      ;;
    --session=*) SESSION_OVERRIDE="${1#*=}" ;;
    --force|-f)  FORCE=1 ;;
    --print|-n)  PRINT_ONLY=1 ;;
    -h|--help)   usage; exit 0 ;;
    *) echo "setup.sh: unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done

# --------------------------------------------------------------------------
# Derive the session index N (1-9).
# --------------------------------------------------------------------------
login_name() {
  # `id -un` is the portable "effective login name" on macOS + Linux; whoami
  # is the fallback. LOGNAME/USER are last-resort (can be stale under `su`).
  id -un 2>/dev/null || whoami 2>/dev/null || printf '%s' "${LOGNAME:-${USER:-user}}"
}

# Extract the trailing run of digits from a string using only bash pattern
# expansion (no sed/grep, so it behaves identically on macOS bash 3.2).
#   ${s##*[!0-9]}  strips the longest prefix that ENDS in a non-digit, leaving:
#     - the trailing digits          "operator1"  -> "1"
#     - "" if the string ends in a non-digit   "reviewer" / "7up" -> ""
#     - the whole string if it is all digits    "8" -> "8"
trailing_digits() {
  printf '%s' "${1##*[!0-9]}"
}

WHO="$(login_name)"

if [ -n "$SESSION_OVERRIDE" ]; then
  N="$SESSION_OVERRIDE"
  SOURCE="override"
else
  DIGITS="$(trailing_digits "$WHO")"
  if [ -z "$DIGITS" ]; then
    N=1
    SOURCE="login '$WHO' has no trailing digit -> default session 1"
  else
    # 10# forces base-10 so a value like 08 isn't parsed as invalid octal.
    N=$((10#$DIGITS))
    SOURCE="login '$WHO' -> session $N"
  fi
fi

# Validate: the last-digit port scheme has room for sessions 1-9 only.
case "$N" in
  ''|*[!0-9]*)
    echo "setup.sh: session index '$N' is not a number (1-9)." >&2
    exit 2 ;;
esac
if [ "$N" -lt 1 ] || [ "$N" -gt 9 ]; then
  cat >&2 <<EOF
setup.sh: derived session index $N is outside 1-9.
The last-digit port scheme (878N / 891N / 892N) only has room for sessions 1-9.
Pick one explicitly:  ./setup.sh --session <1-9>   (or set NOSTROMO_SESSION=<1-9>)
EOF
  exit 2
fi

# --------------------------------------------------------------------------
# Compute the session-tagged ports.
# --------------------------------------------------------------------------
OBSERVER_PORT=$((8780 + N))   # observerd  878N
BROKER_PORT=$((8910 + N))     # broker     891N
BRIDGE_PORT=$((8920 + N))     # bridge     892N

# --------------------------------------------------------------------------
# Render the .env body.
# --------------------------------------------------------------------------
render_env() {
  cat <<EOF
# ==========================================================================
# NOSTROMO per-session config  —  session $N  ($SOURCE)
# Generated by ./setup.sh on $(date '+%Y-%m-%d %H:%M:%S%z'). Gitignored; edit freely.
#
# This file lets THIS session's stack coexist with other logged-in sessions on
# the same host. Every port's last digit is the session index N=$N. Re-run
# ./setup.sh --force to regenerate (a backup is kept).
#
#   service     port        process
#   observerd   $OBSERVER_PORT        nostromo-observer  (hook telemetry daemon)
#   broker      $BROKER_PORT        nostromo-broker    (pty broker + MCP)
#   bridge      $BRIDGE_PORT        nostromo-bridge    (optional remote viewer)
# ==========================================================================

# Session index (informational; the ports below are what actually isolate us).
NOSTROMO_SESSION=$N

# ---- Ports (the shared-host collision surface) ---------------------------
# observerd daemon bind (localhost only — no auth; do NOT widen the host).
OBSERVER_BIND=127.0.0.1:$OBSERVER_PORT

# pty broker bind. Bearer-auth'd; localhost only.
BROKER_BIND=127.0.0.1:$BROKER_PORT

# Where the bridge reverse-proxies to — THIS session's broker. (term/startup.sh
# and bridge/startup.sh also derive these from BROKER_BIND, so they're optional,
# but set explicitly here for clarity.)
BROKER_HTTP=http://127.0.0.1:$BROKER_PORT
BROKER_WS=ws://127.0.0.1:$BROKER_PORT

# The URL the term connects to and injects into the controller pane (so
# .mcp.json resolves THIS broker). Derived from BROKER_BIND if left unset.
OBSERVER_TERM_BROKER_URL=http://127.0.0.1:$BROKER_PORT

# ---- Bridge (optional remote viewer) -------------------------------------
# Bound to LOOPBACK by default — safest on a shared multi-user host. To reach
# it remotely (e.g. over WireGuard), change the host to 0.0.0.0 or your WG IP
# AND set strong BRIDGE_USER / BRIDGE_PASS below first.
BRIDGE_BIND=127.0.0.1:$BRIDGE_PORT
# BRIDGE_USER=captain
# BRIDGE_PASS=change-me-before-exposing
# BRIDGE_SECURE_COOKIE=1        # only if you front the bridge with HTTPS

# ---- Build profiles (debug | release) ------------------------------------
# OBSERVER_PROFILE=debug
# BROKER_PROFILE=debug
# TERM_PROFILE=debug
# BRIDGE_PROFILE=debug

# ---- Runtime directories -------------------------------------------------
# DIFFERENT unix users are already isolated: each \$HOME gives its own
# ~/.observer-term-review (broker token/logs/bus/audit) and ~/.observer-review (observerd db).
# The defaults below are commented because the code already uses them.
#
# ONLY uncomment (and tag with -$N) if ONE user runs SEVERAL clones and wants
# fully separate runtime state. NOTE: the orchestrator slash-commands reference
# ~/.observer-term-review/... literally, so a tagged NOSTROMO_REVIEW_OBSERVER_TERM_DIR needs those read
# via \$NOSTROMO_REVIEW_OBSERVER_TERM_DIR too — see CLAUDE.md "Parallel multi-session instances".
# NOSTROMO_REVIEW_OBSERVER_TERM_DIR=\$HOME/.observer-term-$N
# OBSERVER_DIR=\$HOME/.observer-$N

# ---- Misc ----------------------------------------------------------------
# OBSERVER_PROMPT_LOG_DIR=<repo>/logs/prompts   # in-clone; already per-session
# OBSERVER_RUST_LOG=info,observerd=debug
# OBSERVER_TERM_ULTRACODE=0                      # disable the /effort ultracode inject
EOF
}

# --------------------------------------------------------------------------
# Emit.
# --------------------------------------------------------------------------
if [ "$PRINT_ONLY" = "1" ]; then
  render_env
  exit 0
fi

if [ -f "$ENV_FILE" ] && [ "$FORCE" != "1" ]; then
  echo "setup.sh: $ENV_FILE already exists — leaving it untouched." >&2
  echo "          Re-run with --force to regenerate (a backup is kept), or" >&2
  echo "          --print to see what session $N would configure." >&2
  exit 0
fi

if [ -f "$ENV_FILE" ]; then
  BACKUP="$ENV_FILE.bak.$(date '+%Y%m%d-%H%M%S')"
  cp "$ENV_FILE" "$BACKUP"
  echo "setup.sh: backed up existing .env -> $BACKUP"
fi

render_env > "$ENV_FILE"

echo "setup.sh: wrote $ENV_FILE for session $N"
echo "  observerd : 127.0.0.1:$OBSERVER_PORT"
echo "  broker    : 127.0.0.1:$BROKER_PORT   (MCP at /mcp)"
echo "  bridge    : 127.0.0.1:$BRIDGE_PORT   (loopback; edit BRIDGE_BIND to expose)"
echo
echo "next steps:"
echo "  1. (observerd only) install this session's hooks so they POST to :$OBSERVER_PORT —"
echo "       ( set -a; . \"$ENV_FILE\"; set +a; cd backend && cargo run -- install-hooks )"
echo "  2. bring up the stack:   ./startup.sh"
echo "  3. spawn a controller from the term launch screen, then /orchestrate."
