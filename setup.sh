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
#     console     893N     8931        8932            8939   (Flag Bridge; reserved)
#
# The console family 893N is RESERVED here so the flagbridge console daemon (H2)
# never collides with these three; setup.sh does not launch it, only records it.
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
#   ./setup.sh --vpn <ip>      this ship's WireGuard IP → BRIDGE_BIND=<ip>:892N
#                              (a non-loopback bind; prompts for BRIDGE_PASS)
#   ./setup.sh --callsign <C>  set NOSTROMO_CALLSIGN (fleet-unique ship name)
#   ./setup.sh -h | --help     this help
#
# The session index may also be forced via the NOSTROMO_SESSION env var. The
# Flag Bridge (S7) rollout vars — NOSTROMO_VPN_ADDR, NOSTROMO_CALLSIGN,
# NOSTROMO_SLACK_OPERATORS, NOSTROMO_FLEET_CHANNELS, NOSTROMO_INFORM_MIRROR,
# BRIDGE_PASS — may also be preset in the environment; setup.sh writes sensible
# per-session defaults + comments for the rest (H14).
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
# H14 Flag Bridge rollout vars — flags override the environment.
VPN_ADDR="${NOSTROMO_VPN_ADDR:-}"
CALLSIGN="${NOSTROMO_CALLSIGN:-}"

usage() { sed -n '2,49p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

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
    --vpn)
      shift
      [ "$#" -gt 0 ] || { echo "setup.sh: --vpn needs an IP address" >&2; exit 2; }
      VPN_ADDR="$1"
      ;;
    --vpn=*)      VPN_ADDR="${1#*=}" ;;
    --callsign)
      shift
      [ "$#" -gt 0 ] || { echo "setup.sh: --callsign needs a value" >&2; exit 2; }
      CALLSIGN="$1"
      ;;
    --callsign=*) CALLSIGN="${1#*=}" ;;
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
CONSOLE_PORT=$((8930 + N))    # console    893N  (Flag Bridge; reserved, not launched here)

# --------------------------------------------------------------------------
# H14 Flag Bridge rollout vars (S7): callsign, VPN addr, bridge bind, BRIDGE_PASS.
# --------------------------------------------------------------------------
hostname_short() {
  hostname -s 2>/dev/null || { hostname 2>/dev/null | cut -d. -f1; } || printf 'ship'
}

# NOSTROMO_CALLSIGN must be fleet-unique (every Slack message + question id is
# keyed on it). A sensible default that is unique per login@host is
# "<LOGIN>-<HOSTSHORT>" uppercased; a real ship renames it (DALLAS, …) and box-kit
# enforces uniqueness for mirrors. Never leave it empty — a callsign-less ship
# refuses ask_operator + mint (§6.1).
CALLSIGN_DERIVED=0
if [ -z "$CALLSIGN" ]; then
  CALLSIGN="$(printf '%s-%s' "$WHO" "$(hostname_short)" | tr '[:lower:]' '[:upper:]' | tr -cs 'A-Z0-9' '-')"
  CALLSIGN="${CALLSIGN%-}"   # strip a trailing dash from the tr squeeze
  CALLSIGN_DERIVED=1
fi

# Bridge bind: loopback by default (safe on a shared host). If a WireGuard IP is
# given (--vpn / NOSTROMO_VPN_ADDR), bind the bridge there — a NON-loopback bind,
# which REQUIRES a BRIDGE_PASS (H14). This is exactly the S7.1 `.env` shape
# (BRIDGE_BIND=<wg-ip>:892N + BRIDGE_PASS).
if [ -n "$VPN_ADDR" ]; then
  BRIDGE_BIND_VALUE="$VPN_ADDR:$BRIDGE_PORT"
  BRIDGE_NONLOOPBACK=1
else
  BRIDGE_BIND_VALUE="127.0.0.1:$BRIDGE_PORT"
  BRIDGE_NONLOOPBACK=0
fi

# Resolve BRIDGE_PASS for a non-loopback bind: prompt interactively (a real tty,
# not --print), else write a REQUIRED placeholder + warn. A loopback bind needs
# none.
BRIDGE_PASS_VALUE="${BRIDGE_PASS:-}"
BRIDGE_PASS_COMMENTED=1
if [ "$BRIDGE_NONLOOPBACK" = "1" ]; then
  if [ -z "$BRIDGE_PASS_VALUE" ] && [ "$PRINT_ONLY" != "1" ] && [ -t 0 ]; then
    printf 'setup.sh: BRIDGE_BIND is non-loopback (%s) — a BRIDGE_PASS is required.\n' "$BRIDGE_BIND_VALUE" >&2
    printf '  BRIDGE_PASS (input hidden): ' >&2
    read -rs BRIDGE_PASS_VALUE || BRIDGE_PASS_VALUE=""
    printf '\n' >&2
  fi
  if [ -n "$BRIDGE_PASS_VALUE" ]; then
    BRIDGE_PASS_COMMENTED=0
  else
    BRIDGE_PASS_COMMENTED=1   # left as a REQUIRED placeholder; warned below
  fi
fi

# Render-ready BRIDGE_USER / BRIDGE_PASS lines for the .env heredoc.
if [ "$BRIDGE_NONLOOPBACK" = "1" ]; then
  BRIDGE_USER_LINE="BRIDGE_USER=captain"
  if [ "$BRIDGE_PASS_COMMENTED" = "0" ]; then
    BRIDGE_PASS_LINE="BRIDGE_PASS=$BRIDGE_PASS_VALUE"
  else
    BRIDGE_PASS_LINE="# BRIDGE_PASS=   # REQUIRED for this non-loopback bind — set before starting the bridge"
  fi
else
  BRIDGE_USER_LINE="# BRIDGE_USER=captain"
  BRIDGE_PASS_LINE="# BRIDGE_PASS=change-me-before-exposing"
fi

# Render-ready NOSTROMO_VPN_ADDR line: an active value when known, else a
# commented placeholder (the broker enumerates interfaces when it is unset).
if [ -n "$VPN_ADDR" ]; then
  VPN_ADDR_LINE="NOSTROMO_VPN_ADDR=$VPN_ADDR"
else
  VPN_ADDR_LINE="# NOSTROMO_VPN_ADDR=10.0.0.N"
fi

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

# ---- Bridge (optional remote viewer / Flag Bridge transport) -------------
# Bound to LOOPBACK by default — safest on a shared multi-user host. To reach
# it remotely (e.g. over WireGuard), set BRIDGE_BIND to your WG IP:892N AND a
# strong BRIDGE_PASS (re-run: ./setup.sh --vpn <wg-ip> --force, which prompts).
# A non-loopback bind WITHOUT a BRIDGE_PASS must never be started.
BRIDGE_BIND=$BRIDGE_BIND_VALUE
$BRIDGE_USER_LINE
$BRIDGE_PASS_LINE
# BRIDGE_SECURE_COOKIE=1        # only if you front the bridge with HTTPS

# ---- Console (Flag Bridge) — reserved port family 893N -------------------
# The flagbridge console daemon (H2) is NOT launched by setup.sh; its port is
# reserved here so it never collides with the three services above.
# NOSTROMO_CONSOLE_BIND=127.0.0.1:$CONSOLE_PORT

# ---- Flag Bridge fleet vars (S7 rollout; H14) ----------------------------
# NOSTROMO_CALLSIGN — this ship's name. REQUIRED and FLEET-UNIQUE: every Slack
# message and question id is keyed on it, and a ship that sees its own callsign
# used by another instance alerts and refuses Slack answers (§6.1). The default
# below is derived from <login>-<host> (unique per box); rename it to a real
# ship name, but never share one across ships (box-kit refuses to copy a callsign).
NOSTROMO_CALLSIGN=$CALLSIGN

# NOSTROMO_VPN_ADDR — this ship's WireGuard IP, used at mint time to build the
# Docking Code endpoint. If unset, the broker enumerates interfaces and refuses
# when zero or several WG-range addresses are found. Set it to be explicit.
$VPN_ADDR_LINE

# NOSTROMO_SLACK_OPERATORS — comma-separated Slack USER ids of the operator(s)
# (e.g. review-actor-2). The broker uses this as the operator allowlist when
# ~/.observer-term-review/slack-operators.json is ABSENT (each id gets answer+plan
# scope), so it can mechanically tell an operator reply from a bot (R-3.1) — a
# bot is NEVER the operator. Hand-authoring that JSON file OVERRIDES this env var
# (it is the authoritative source; use it for per-ship scopes). Leave empty until
# you have the id(s).
NOSTROMO_SLACK_OPERATORS=${NOSTROMO_SLACK_OPERATORS:-}

# NOSTROMO_FLEET_CHANNELS — 0 = per-login channels nostromo-<login>-{inform,ask,
# plan} (default, pre-migration); 1 = the four fixed fleet channels
# #nostromo-fleet-{inform,ask,plan} + #nostromo-bus (after the S7 migration).
NOSTROMO_FLEET_CHANNELS=${NOSTROMO_FLEET_CHANNELS:-0}

# NOSTROMO_INFORM_MIRROR — full = mirror the whole controller activity to
# -inform (default); headline = only material headlines (for ships with a paired
# console, so the console is the live view and Slack stays terse).
NOSTROMO_INFORM_MIRROR=${NOSTROMO_INFORM_MIRROR:-full}

# ---- Build profiles (release | debug; all default to release) ------------
# OBSERVER_PROFILE=release
# BROKER_PROFILE=release
# TERM_PROFILE=release
# BRIDGE_PROFILE=release

# ---- Runtime directories -------------------------------------------------
# DIFFERENT unix users are already isolated: each \$HOME gives its own
# ~/.observer-term-review (broker token/logs/bus/audit) and ~/.observer-review (observerd db).
# The defaults below are commented because the code already uses them.
#
# ONLY uncomment (and tag with -$N) if ONE user runs SEVERAL clones and wants
# fully separate runtime state. NOTE: the orchestrator slash-commands reference
# ~/.observer-term-review/... literally, so a tagged NOSTROMO_REVIEW_OBSERVER_TERM_DIR needs those read
# via \$NOSTROMO_REVIEW_OBSERVER_TERM_DIR too — see .nostromo-review-agent/skills/nostromo-stack/MultiInstance.md.
# NOSTROMO_REVIEW_OBSERVER_TERM_DIR=\$HOME/.observer-term-$N
# OBSERVER_DIR=\$HOME/.observer-$N

# ---- Misc ----------------------------------------------------------------
# OBSERVER_PROMPT_LOG_DIR=<repo>/logs/prompts   # in-clone; already per-session
# OBSERVER_RUST_LOG=info,observerd=debug
# OBSERVER_TERM_EFFORT=xhigh                     # spawn --effort: low|medium|high|xhigh|max (default xhigh); 0/off/none/default = no flag
#                                                # (legacy OBSERVER_TERM_ULTRACODE=0 still honoured when this is unset)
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
echo "  bridge    : $BRIDGE_BIND_VALUE   $( [ "$BRIDGE_NONLOOPBACK" = "1" ] && echo '(WireGuard bind — needs BRIDGE_PASS)' || echo '(loopback; --vpn to expose)' )"
echo "  console   : 127.0.0.1:$CONSOLE_PORT   (Flag Bridge; reserved, not launched)"
echo "  callsign  : $CALLSIGN$( [ "$CALLSIGN_DERIVED" = "1" ] && echo '   (derived default — rename to a fleet-unique ship name)' )"
if [ "$BRIDGE_NONLOOPBACK" = "1" ] && [ "$BRIDGE_PASS_COMMENTED" = "1" ]; then
  echo "  ⚠ BRIDGE_PASS is REQUIRED for the non-loopback bind $BRIDGE_BIND_VALUE — set it in .env before starting the bridge." >&2
fi
echo
echo "next steps:"
echo "  1. (observerd only) install this session's hooks so they POST to :$OBSERVER_PORT —"
echo "       ( set -a; . \"$ENV_FILE\"; set +a; cd backend && cargo run -- install-hooks )"
echo "  2. bring up the stack:   ./startup.sh"
echo "  3. spawn a controller from the term launch screen, then /orchestrate."
