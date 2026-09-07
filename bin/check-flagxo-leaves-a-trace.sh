#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator question 2026-09-07: "It would be good to see what it is doing in real time."
# The Flag XO's process can be perfectly healthy while producing NO observable output — which is
# exactly the tested-green-but-not-runtime-live class. Its one write tool is write_fleet_status,
# and its cadence is /fleet-tick every 30 min (driver.rs:18 FLEET_TICK_MS = 30*60*1000).
# So: if the unit has been up longer than two fleet-ticks, FLEET_STATUS.md must exist and be fresh.
# CORRECTED 2026-09-07 (w2's diagnosis): write_fleet_status is an MCP tool served by the CONSOLE
# (flagxo/mcp.rs:236 -> mod.rs:527), whose dir is $HOME/.nostromo-flag-review for user `flag`. The flagxo
# HOME is a path the code never writes. Probing it made this check RED for the wrong reason — and it
# would have STAYED red after a real fix. The wrong-subject class, inside the check written to catch it.
H=/home/reviewer/.nostromo-flag-review
fail=0
if ! systemctl is-active --quiet nostromo-flagxo 2>/dev/null; then
  echo "SKIP: nostromo-flagxo is not active on this host"; exit 0
fi
# ActiveEnterTimestampMonotonic is microseconds since BOOT, not since the unit started —
# using it reported 145h for a unit that had been up 20.7h. Use the wall-clock stamp.
# ONE source for uptime: the wall-clock stamp. The monotonic fallback that used to sit
# here counted from BOOT and reported 145h for a unit up 20.7h. It was then kept as a
# fallback UNDERNEATH the wall-clock parse, where it could still fire: with both the
# monotonic value and the boot parse unavailable it computes `now - 0 - 0`, i.e. the raw
# epoch, and claims ~490000 hours of uptime. A fallback that can only ever be wrong is not
# resilience — if the stamp cannot be read, say so and stop.
wall=$(systemctl show nostromo-flagxo -p ActiveEnterTimestamp --value 2>/dev/null | sed 's/ [A-Z]\{3,4\}$//')
w=0
[ -n "$wall" ] && w=$(date -d "$wall" +%s 2>/dev/null || echo 0)
if [ "${w:-0}" -le 0 ]; then
  echo "CHECK_BROKEN: could not read ActiveEnterTimestamp for nostromo-flagxo — uptime is unmeasurable, which is not a pass"
  exit 2
fi
up_s=$(( $(date +%s) - w ))
if [ "$up_s" -lt 3900 ]; then
  echo "PASS (young): unit up ${up_s}s, less than two fleet-ticks — nothing owed yet"; exit 0
fi
if ! sudo -n test -f "$H/FLEET_STATUS.md" 2>/dev/null; then
  echo "FAIL: unit up $((up_s/3600))h but $H/FLEET_STATUS.md does not exist — the Flag XO has run ~$((up_s/1800)) fleet-ticks and left no trace"
  fail=1
else
  age=$(( $(date +%s) - $(sudo -n stat -c %Y "$H/FLEET_STATUS.md" 2>/dev/null || echo 0) ))
  if [ "$age" -gt 5400 ]; then
    echo "FAIL: FLEET_STATUS.md is $((age/60)) min stale (fleet-tick is 30 min)"; fail=1
  else
    echo "PASS: FLEET_STATUS.md written $((age/60)) min ago"
  fi
fi
exit "$fail"
