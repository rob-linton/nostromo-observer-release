#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-broker-restart-nobuild.sh — restart the RUNNING broker binary in place, without a rebuild.
#
# Uses the exact environment, cwd and log of the running process. The environment is copied
# through a 0600 file, never through argv. For a broker that answers /healthz but has a wedged
# subsystem: after the 2026-09-24 disk-full, the usage poller never finished another cycle
# (04:29-07:07), so autoswap was blind while /healthz, HTTP and /mcp all answered.
# broker/startup.sh rebuilds AFTER it kills, and outside the fleet's cargo lock. On a busy box that
# risks both the OOM killer and a failed build that leaves the broker down. This restart does
# neither. It prefers <cwd>/target/release/nostromo-broker, so a binary built since launch is
# picked up. Panes reconnect on their own, and a bounce rotates every pane id.
#
# USAGE
#   bash bin/nostromo-broker-restart-nobuild.sh                     # same environment as now
#   bash bin/nostromo-broker-restart-nobuild.sh --set KEY=VALUE ... # add or override vars (repeatable)
#   e.g. --set NOSTROMO_CALLSIGN=noded-operator1: the broker reads its callsign from the env
#   (broker/src/identity.rs), so a plain copy of /proc/<pid>/environ can never pick up a new one.
# KEY must match ^[A-Z_][A-Z0-9_]*$; every --set is checked BEFORE the old broker is stopped. A --set
# replaces every existing entry of that KEY. VALUE is printed, except for a KEY containing TOKEN,
# PASS, KEY or SECRET (printed as <redacted>). Do not pass a real secret with --set: argv is visible
# in ps; put it in the broker's own env source instead.
# Exit 0 = /healthz answered within ~10 s; 1 = failed; 2 = usage error (nothing was stopped).
set -uo pipefail

# KEY is a valid environment name.
valid_key() { [[ "$1" =~ ^[A-Z_][A-Z0-9_]*$ ]]; }

# KEY looks like it holds a secret, so its value is never printed.
secret_key() { [[ "$1" == *TOKEN* || "$1" == *PASS* || "$1" == *KEY* || "$1" == *SECRET* ]]; }

# merge_env <in> <out> [KEY=VALUE ...]: copy the NUL-separated environ <in> to <out>, dropping every
# entry whose key a KEY=VALUE overrides, then append the overrides in order (the last --set of a KEY
# wins). Prints one "set KEY=..." line per override. Returns 1 if <in> cannot be read.
merge_env() {
  local in="$1" out="$2" kv k
  shift 2
  local -A over=()
  local order=()
  for kv in "$@"; do
    k="${kv%%=*}"
    [ -n "${over[$k]+x}" ] || order+=("$k")
    over[$k]="${kv#*=}"
  done
  : > "$out" || return 1
  [ -r "$in" ] || return 1
  while IFS= read -r -d '' kv || [ -n "$kv" ]; do
    k="${kv%%=*}"
    [ -n "${over[$k]+x}" ] || printf '%s\0' "$kv" >> "$out"
  done < "$in"
  for k in "${order[@]+"${order[@]}"}"; do
    printf '%s=%s\0' "$k" "${over[$k]}" >> "$out"
    if secret_key "$k"; then echo "set $k=<redacted>"; else echo "set $k=${over[$k]}"; fi
  done
}

# The selftest sources this file for the functions above; it must never reach the restart below.
if [ "${BASH_SOURCE[0]}" != "$0" ]; then
  return 0 2>/dev/null || exit 0
fi

SETS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --set)
      [ $# -ge 2 ] || { echo "--set needs KEY=VALUE" >&2; exit 2; }
      SETS+=("$2"); shift 2 ;;
    --set=*) SETS+=("${1#--set=}"); shift ;;
    -h|--help) sed -n '2,22p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1 (try --help)" >&2; exit 2 ;;
  esac
done
for kv in "${SETS[@]+"${SETS[@]}"}"; do
  [[ "$kv" == *=* ]] || { echo "--set: an argument has no '=' (needs KEY=VALUE; not echoed)" >&2; exit 2; }
  valid_key "${kv%%=*}" || { echo "--set: invalid KEY '${kv%%=*}' (must match ^[A-Z_][A-Z0-9_]*\$)" >&2; exit 2; }
done

OLD=$(pgrep -u "$(id -u)" -x nostromo-broker | head -1) || { echo "no broker running"; exit 1; }
CWD=$(readlink "/proc/$OLD/cwd"); LOG=$(readlink "/proc/$OLD/fd/1")
BIN="$CWD/target/release/nostromo-broker"
[ -x "$BIN" ] || BIN=$(readlink "/proc/$OLD/exe" | sed 's/ (deleted)$//')
[ -x "$BIN" ] || { echo "no binary at $BIN"; exit 1; }
ENVF=$(mktemp "${TMPDIR:-/var/tmp}/broker-env.XXXXXX"); chmod 600 "$ENVF"
if [ "${#SETS[@]}" -eq 0 ]; then
  cat "/proc/$OLD/environ" > "$ENVF" || { rm -f "$ENVF"; echo "cannot read environ"; exit 1; }
else
  merge_env "/proc/$OLD/environ" "$ENVF" "${SETS[@]}" || { rm -f "$ENVF"; echo "cannot read environ"; exit 1; }
fi
BIND=$(tr '\0' '\n' < "$ENVF" | sed -n 's/^BROKER_BIND=//p'); BIND=${BIND:-127.0.0.1:8910}
echo "old pid $OLD bin $BIN cwd $CWD log $LOG bind $BIND"
kill "$OLD"; for i in $(seq 1 30); do kill -0 "$OLD" 2>/dev/null || break; sleep 0.2; done
kill -0 "$OLD" 2>/dev/null && { echo "old broker did not exit"; rm -f "$ENVF"; exit 1; }
setsid -f env -i bash --noprofile --norc -c 'while IFS= read -r -d "" kv; do export "$kv"; done < "$1"; rm -f "$1"; cd "$2" || exit 1; exec "$3" >>"$4" 2>&1' _ "$ENVF" "$CWD" "$BIN" "$LOG"
# A healthz answer alone is not proof the NEW broker is serving (t1705:guard-bounce-left-broker-dead:
# the guard logged "healthz OK after ~0s" at 17:01 and no broker process existed at 17:05). Require a
# new pid that differs from the old one, then let it settle and require the SAME pid to still be alive
# and answering.
for i in $(seq 1 50); do
  NEW=$(pgrep -u "$(id -u)" -x nostromo-broker | head -1)
  if [ -n "$NEW" ] && [ "$NEW" != "$OLD" ] && curl -fsS "http://$BIND/healthz" >/dev/null 2>&1; then
    sleep 3
    if kill -0 "$NEW" 2>/dev/null && [ "$(pgrep -u "$(id -u)" -x nostromo-broker | head -1)" = "$NEW" ] \
       && curl -fsS "http://$BIND/healthz" >/dev/null 2>&1; then
      echo "healthz OK after ~$((i/5))s and still serving 3 s later, new pid $NEW"; exit 0
    fi
    echo "new broker pid $NEW answered once but did not stay up; tail of log:"; tail -5 "$LOG"; exit 1
  fi
  sleep 0.2
done
echo "broker did NOT come up; tail of log:"; tail -5 "$LOG"; exit 1
