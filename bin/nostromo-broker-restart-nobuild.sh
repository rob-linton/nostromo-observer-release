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
# Exit 0 = /healthz answered within ~10 s.
set -uo pipefail
OLD=$(pgrep -u "$(id -u)" -x nostromo-broker | head -1) || { echo "no broker running"; exit 1; }
CWD=$(readlink "/proc/$OLD/cwd"); LOG=$(readlink "/proc/$OLD/fd/1")
BIN="$CWD/target/release/nostromo-broker"
[ -x "$BIN" ] || BIN=$(readlink "/proc/$OLD/exe" | sed 's/ (deleted)$//')
[ -x "$BIN" ] || { echo "no binary at $BIN"; exit 1; }
ENVF=$(mktemp "${TMPDIR:-/var/tmp}/broker-env.XXXXXX"); chmod 600 "$ENVF"
cat "/proc/$OLD/environ" > "$ENVF" || { rm -f "$ENVF"; echo "cannot read environ"; exit 1; }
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
