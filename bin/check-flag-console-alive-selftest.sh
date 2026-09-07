#!/usr/bin/env bash
# Selftest for bin/check-flag-console-alive.sh — proves the probe DISCRIMINATES.
#
# A liveness probe that answered the same regardless of the heartbeat would look identical
# on a live console and a dead one, and be worthless on the day it matters. §9.8 requires
# the RED-then-GREEN pair explicitly: the probe must go 1 on a stale/absent heartbeat and 0
# on a fresh one. This stands up a throwaway state dir, writes chosen heartbeat contents,
# and asserts the probe's exit code is what each case demands.
#
# It mutates NOTHING outside a per-user temp dir. No repo file, no service, no binary.
#
# Usage: bin/check-flag-console-alive-selftest.sh   (0 = the probe discriminates, 1 = it does not)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROBE="$HERE/check-flag-console-alive.sh"
ROOT="${TMPDIR:-/tmp}/nostromo-alive-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT"
trap 'rm -rf "$ROOT"' EXIT
HB="$ROOT/console-heartbeat"
WINDOW=90
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

[ -x "$PROBE" ] || { echo "FATAL: $PROBE missing or not executable"; exit 2; }

now_ms() { echo $(( $(date +%s) * 1000 )); }

# Run the probe against $HB with the fixed window; return its exit code, capture its line.
run() {
  local out rc
  out="$(FLAG_CONSOLE_HEARTBEAT="$HB" FLAG_CONSOLE_MAX_AGE_SECS="$WINDOW" "$PROBE" 2>&1)"; rc=$?
  printf '        %s\n' "$out"
  return "$rc"
}
# expect <wanted-rc> <label>
expect() {
  local want="$1" label="$2" rc
  run; rc=$?
  if [ "$rc" -eq "$want" ]; then ok "$label (exit $rc)"; else bad "$label — expected exit $want, got $rc"; fi
}

# --- RED arms: the probe MUST exit 1 ---------------------------------------------------
rm -f "$HB"
expect 1 "absent heartbeat -> STALE"

echo "$(( $(now_ms) - 999000 ))" > "$HB"          # 999 s old
expect 1 "999s-old heartbeat -> STALE"

echo "$(( $(now_ms) - (WINDOW + 10) * 1000 ))" > "$HB"   # just OUTSIDE the window
expect 1 "heartbeat just past the window -> STALE"

printf 'not-a-timestamp\n' > "$HB"
expect 1 "garbage heartbeat -> STALE"

echo "$(( $(now_ms) + 600000 ))" > "$HB"          # 600 s in the future
expect 1 "future heartbeat (clock skew) -> STALE"

# --- GREEN arms: the probe MUST exit 0 -------------------------------------------------
now_ms > "$HB"                                     # fresh, now
expect 0 "fresh heartbeat (now) -> ALIVE"

echo "$(( $(now_ms) - (WINDOW - 10) * 1000 ))" > "$HB"   # just INSIDE the window
expect 0 "heartbeat just inside the window -> ALIVE"

echo
if [ "$FAIL" -eq 0 ]; then
  echo "SELFTEST PASS: $PASS/$PASS arms — check-flag-console-alive.sh discriminates fresh vs stale/absent"
  exit 0
else
  echo "SELFTEST FAIL: $FAIL of $((PASS+FAIL)) arms wrong — the probe does not discriminate correctly"
  exit 1
fi
