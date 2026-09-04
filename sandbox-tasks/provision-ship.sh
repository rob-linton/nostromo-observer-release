#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# provision-ship.sh — give THIS box a unique NOSTROMO ship identity (H14 / S7.3).
#
# A mirror ship MUST have a UNIQUE hostname, machine-id AND callsign (S7.3): the
# broker re-derives instance_id = UUIDv5(machine-id ‖ login) every start, and a
# ship that sees its own callsign used by another instance alerts and refuses
# Slack answers (§6.1). This script:
#   1. prompts for a fleet-unique CALLSIGN and REFUSES to copy one,
#   2. prompts for the WireGuard VPN address + bridge bind,
#   3. flags a duplicated hostname / machine-id and guides (or applies) a fix,
#   4. writes the ship's .env by delegating to the repo's setup.sh (no
#      duplication — setup.sh owns the .env shape, incl. the BRIDGE_PASS prompt).
#
# Usage:
#   bash provision-ship.sh                          fully interactive
#   bash provision-ship.sh --callsign DALLAS --vpn 192.0.2.101
#   bash provision-ship.sh --from-callsign SULACO   refuse to reuse the source's
#   bash provision-ship.sh --dry-run                preview only; change nothing
#   bash provision-ship.sh --apply                  actually set hostname/machine-id
#   bash provision-ship.sh -h | --help
#
# Safe by default: hostname + machine-id changes are PREVIEWED (the exact command
# is printed) unless --apply is given and you confirm. --dry-run changes nothing
# at all (no .env write either).
set -euo pipefail

KIT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
REPO_ROOT="$(cd "$KIT/.." && pwd)"
SETUP_SH="$REPO_ROOT/setup.sh"

CALLSIGN=""
FROM_CALLSIGN=""
VPN_ADDR=""
NEW_HOSTNAME=""
DRY_RUN=0
APPLY=0

log()  { printf '\033[01;32m[provision-ship]\033[0m %s\n' "$*"; }
warn() { printf '\033[01;33m[provision-ship] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[01;31m[provision-ship] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }
usage() { sed -n '2,32p' "$(readlink -f "$0")" | sed 's/^# \{0,1\}//'; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --callsign)      shift; [ "$#" -gt 0 ] || die "--callsign needs a value"; CALLSIGN="$1" ;;
    --callsign=*)    CALLSIGN="${1#*=}" ;;
    --from-callsign) shift; [ "$#" -gt 0 ] || die "--from-callsign needs a value"; FROM_CALLSIGN="$1" ;;
    --from-callsign=*) FROM_CALLSIGN="${1#*=}" ;;
    --vpn)           shift; [ "$#" -gt 0 ] || die "--vpn needs a value"; VPN_ADDR="$1" ;;
    --vpn=*)         VPN_ADDR="${1#*=}" ;;
    --hostname)      shift; [ "$#" -gt 0 ] || die "--hostname needs a value"; NEW_HOSTNAME="$1" ;;
    --hostname=*)    NEW_HOSTNAME="${1#*=}" ;;
    --dry-run|-n)    DRY_RUN=1 ;;
    --apply)         APPLY=1 ;;
    -h|--help)       usage; exit 0 ;;
    *) die "unknown argument: $1 (see --help)" ;;
  esac
  shift
done

ask() { # ask <prompt> — read one line from the tty (empty if no tty)
  local reply=""
  if [ -t 0 ] || [ -e /dev/tty ]; then
    printf '  %s ▸ ' "$1" >&2
    read -r reply </dev/tty 2>/dev/null || reply=""
  fi
  printf '%s' "$reply"
}

norm_callsign() { printf '%s' "$1" | tr '[:lower:]' '[:upper:]' | tr -cs 'A-Z0-9' '-' | sed 's/-$//'; }

# --------------------------------------------------------------------------
# 1. Callsign — fleet-unique; refuse to copy.
# --------------------------------------------------------------------------
[ -n "$CALLSIGN" ] || CALLSIGN="$(ask 'Fleet-unique CALLSIGN (a ship name, e.g. DALLAS)')"
CALLSIGN="$(norm_callsign "$CALLSIGN")"
[ -n "$CALLSIGN" ] || die "a CALLSIGN is required — a callsign-less ship refuses ask_operator and mint (§6.1)."
if [ -n "$FROM_CALLSIGN" ] && [ "$CALLSIGN" = "$(norm_callsign "$FROM_CALLSIGN")" ]; then
  die "refusing to copy the source ship's callsign '$CALLSIGN' — every ship MUST be fleet-unique (S7.3). Pick a fresh one."
fi
warn "confirm '$CALLSIGN' is used by NO other ship — a duplicate makes both ships alert and refuse Slack answers (§6.1)."

# --------------------------------------------------------------------------
# 2. VPN address (bridge bind is derived by setup.sh as <vpn>:892N).
# --------------------------------------------------------------------------
[ -n "$VPN_ADDR" ] || VPN_ADDR="$(ask 'WireGuard VPN address for this ship (e.g. 192.0.2.101; blank = loopback bridge)')"

# --------------------------------------------------------------------------
# 3. Hostname + machine-id uniqueness (S7.3). Guided by default, applied with
#    --apply (+ confirm). A freshly-cloned VM usually SHARES the source's
#    machine-id, which would collide instance_id across the fleet.
# --------------------------------------------------------------------------
CUR_HOST="$(hostname 2>/dev/null || echo unknown)"
MID_FILE="/etc/machine-id"; [ -f "$MID_FILE" ] || MID_FILE="/var/lib/dbus/machine-id"
CUR_MID="$( [ -r "$MID_FILE" ] && cat "$MID_FILE" 2>/dev/null || echo unknown )"
log "current hostname : $CUR_HOST"
log "current machine-id: $CUR_MID  ($MID_FILE)"

apply_or_show() { # apply_or_show <description> <command...>
  local desc="$1"; shift
  if [ "$DRY_RUN" = "1" ]; then
    log "[dry-run] would $desc:  $*"
    return 0
  fi
  if [ "$APPLY" = "1" ]; then
    local ok; ok="$(ask "$desc — run now? (needs sudo) [y/N]")"
    case "$ok" in
      y|Y|yes) log "running: $*"; "$@" || warn "'$*' failed — run it by hand"; ;;
      *) warn "skipped — run it yourself:  $*" ;;
    esac
  else
    warn "to $desc, run (needs sudo):  $*"
  fi
}

# Hostname: set a unique one if asked or if it's an obvious clone of the source.
if [ -z "$NEW_HOSTNAME" ] && [ "$DRY_RUN" != "1" ] && [ "$APPLY" = "1" ]; then
  NEW_HOSTNAME="$(ask "new unique hostname (blank = keep '$CUR_HOST')")"
fi
if [ -n "$NEW_HOSTNAME" ] && [ "$NEW_HOSTNAME" != "$CUR_HOST" ]; then
  apply_or_show "set hostname to '$NEW_HOSTNAME'" sudo hostnamectl set-hostname "$NEW_HOSTNAME"
fi

# Machine-id: regenerate so instance_id is unique (the load-bearing S7.3 fix).
warn "if this box was CLONED, its machine-id is shared with the source → instance_id collides fleet-wide."
apply_or_show "regenerate a unique machine-id" \
  sudo sh -c 'rm -f /etc/machine-id && systemd-machine-id-setup'

# --------------------------------------------------------------------------
# 4. Write the ship .env (delegate to setup.sh — it owns the .env + BRIDGE_PASS).
# --------------------------------------------------------------------------
set -- --callsign "$CALLSIGN" --force
[ -n "$VPN_ADDR" ] && set -- "$@" --vpn "$VPN_ADDR"

if [ "$DRY_RUN" = "1" ]; then
  if [ -x "$SETUP_SH" ]; then
    log "[dry-run] ship .env preview (setup.sh --print):"
    PRINT_ARGS=(--print --callsign "$CALLSIGN")
    [ -n "$VPN_ADDR" ] && PRINT_ARGS+=(--vpn "$VPN_ADDR")
    "$SETUP_SH" "${PRINT_ARGS[@]}" || warn "setup.sh --print failed"
  else
    warn "[dry-run] setup.sh not found at $SETUP_SH — on the real box, run it in the repo clone."
  fi
  log "[dry-run] complete — nothing changed."
  exit 0
fi

if [ -x "$SETUP_SH" ]; then
  log "writing ship .env via setup.sh $*"
  ( cd "$REPO_ROOT" && ./setup.sh "$@" )
else
  die "setup.sh not found at $SETUP_SH — clone the repo on this box, then re-run, or run setup.sh there:
  ./setup.sh --callsign $CALLSIGN ${VPN_ADDR:+--vpn $VPN_ADDR} --force"
fi

log "ship identity provisioned: callsign=$CALLSIGN vpn=${VPN_ADDR:-<loopback>} host=$(hostname)"
log "verify uniqueness across the fleet: no two ships share a callsign, hostname or machine-id (S7.3)."
