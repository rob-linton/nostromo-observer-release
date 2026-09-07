#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/check-flagxo-driver-current.sh — is the RUNNING nostromo-flagxo driver the current build?
#
# WHY THIS EXISTS, separately from check-deploy-current.sh:
#   check-deploy-current proves the CONSOLE is current by finding origin/main's newest
#   flagbridge/viewer/ bytes embedded in the installed binary AND in the TLS-served page.
#   The Flag XO DRIVER serves no page and embeds no viewer, so that content oracle does not
#   apply to it. What we CAN prove deterministically about the driver, from the box, is:
#
#     (a) the RUNNING service process is executing the INSTALLED binary
#         (sha256(/proc/<MainPID>/exe) == sha256(the installed file)) — i.e. the last restart
#         actually picked up the last install, not a stale process still on the old bytes; and
#     (b) (deploy-confirm only) the installed binary IS the one just built from origin/main
#         (sha256(installed) == sha256(FLAGXO_BUILT)) — i.e. the install landed the build.
#
#   (a)+(b) together prove the running driver is byte-for-byte origin/main@<the sha we built>.
#   The *currency of that sha vs origin/main flagxo-source* is tracked by the auto-deploy's
#   flagxo state file (advanced only after this gate passes) and asserted by the I22 instrument
#   — the same split the console uses (state-file drift for "behind", content gate for "landed").
#
# Modes:
#   deploy-confirm : FLAGXO_BUILT=<freshly built binary> set  -> asserts (a) AND (b).
#   liveness       : FLAGXO_BUILT unset                       -> asserts (a) only.
#
# Env:
#   FLAGXO_BIN    installed driver path      (default /usr/local/bin/nostromo-flagxo)
#   FLAGXO_UNIT   the systemd service        (default nostromo-flagxo.service)
#   FLAGXO_BUILT  a just-built binary to match the install against (optional; enables mode b)
#
# Exit: 0 PASS · 1 FAIL (a real staleness) · 2 CHECK_BROKEN (could not evaluate — vacuous).
# Reading /proc/<pid>/exe of a process owned by User=flagxo needs sudo -n; a box without it
# yields CHECK_BROKEN, never a false PASS.
set -uo pipefail

FLAGXO_BIN="${FLAGXO_BIN:-/usr/local/bin/nostromo-flagxo}"
FLAGXO_UNIT="${FLAGXO_UNIT:-nostromo-flagxo.service}"

fail()   { echo "FAIL: $*"; exit 1; }
broken() { echo "CHECK_BROKEN: $*"; exit 2; }

sha_of() { sudo -n sha256sum "$1" 2>/dev/null | cut -d' ' -f1; }

[ -x "$FLAGXO_BIN" ] || broken "installed driver $FLAGXO_BIN is missing or not executable"
inst_sha="$(sudo -n sha256sum "$FLAGXO_BIN" 2>/dev/null | cut -d' ' -f1)"
[ -n "$inst_sha" ] || broken "cannot sha256 $FLAGXO_BIN (sudo -n?)"

# (a) the running service process is the installed binary.
pid="$(systemctl show "$FLAGXO_UNIT" -p MainPID --value 2>/dev/null)"
[ -n "$pid" ] && [ "$pid" != "0" ] || fail "$FLAGXO_UNIT has no running MainPID — the driver is down"
run_sha="$(sha_of "/proc/$pid/exe")"
[ -n "$run_sha" ] || broken "cannot read /proc/$pid/exe (need sudo -n to sha the flagxo-owned process)"
[ "$run_sha" = "$inst_sha" ] \
  || fail "running process (${run_sha:0:16}…) != installed binary (${inst_sha:0:16}…) — the restart did not pick up the install"

# (b) deploy-confirm: the installed binary is the freshly-built one.
if [ -n "${FLAGXO_BUILT:-}" ]; then
  [ -x "$FLAGXO_BUILT" ] || broken "FLAGXO_BUILT=$FLAGXO_BUILT is missing or not executable"
  built_sha="$(sha256sum "$FLAGXO_BUILT" 2>/dev/null | cut -d' ' -f1)"
  [ -n "$built_sha" ] || broken "cannot sha256 FLAGXO_BUILT=$FLAGXO_BUILT"
  [ "$built_sha" = "$inst_sha" ] \
    || fail "installed (${inst_sha:0:16}…) != freshly built (${built_sha:0:16}…) — install did not land the build"
  echo "PASS: installed==built==running (${inst_sha:0:16}…)"
  exit 0
fi

echo "PASS: running==installed (${inst_sha:0:16}…)"
exit 0
