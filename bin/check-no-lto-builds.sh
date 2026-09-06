#!/usr/bin/env bash
# check-no-lto-builds.sh
# Verifies the operator's VERBATIM standing order (2026-06-26, re-emphasised 2026-08-29):
#   "DO NOT DO LTO BUILDS. only ever do a full LTO build when I specifically ask for it."
# Observable: no running release build uses thin/fat LTO. The release default is
#   CARGO_PROFILE_RELEASE_LTO=off (--no-lto); thin/fat is opt-in ONLY on an explicit operator ask.
# Exit 0 = compliant (no thin/fat LTO build running). Exit 1 = VIOLATED (a build is using thin/fat LTO).
# Best-effort: no builds running -> compliant (nothing to violate).
set -uo pipefail
LOGIN=$(id -un)
rc=0
for p in $(pgrep -u "$LOGIN" -x cargo 2>/dev/null) $(pgrep -u "$LOGIN" -x rustc 2>/dev/null); do
  [ -r "/proc/$p/environ" ] || continue   # pid may have exited between pgrep and read
  v=$(tr '\0' '\n' < "/proc/$p/environ" 2>/dev/null | grep -iE '^CARGO_PROFILE_RELEASE_LTO=' | head -1)
  case "${v#*=}" in
    thin|fat|true|1) echo "VIOLATED: pid $p CARGO_PROFILE_RELEASE_LTO=${v#*=} (thin/fat LTO build in progress)"; rc=1 ;;
  esac
done
if [ "$rc" -eq 0 ]; then
  echo "OK: no thin/fat LTO builds running (standing order 2026-06-26 respected)"
fi
exit "$rc"
