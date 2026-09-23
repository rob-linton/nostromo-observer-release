#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-outside-guard-selftest.sh — prove the outside-session guard's frozen-usage decision.
# Runs the guard in --dry-run against synthetic usage JSON (NOSTROMO_USAGE_JSON_FILE) with a
# throwaway state dir, so it never restarts the real broker. The disk step runs in DRY mode.
#   A  every logged-in account stale > 30 min      -> "DRY would restart the broker"
#   B  one logged-in account fresh                 -> no restart line
#   C  a needs_login account never counts as fresh or stale: the others decide
#   D  a bounce inside the cooldown                -> "bounce SKIPPED"
#   E  the helper reports an error                 -> "could not measure", no restart
#   F  the guard exits 0 in every case
# Exit 0 = all pass, 1 = a check failed.
set -uo pipefail
G="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nostromo-outside-guard.sh"
[ -f "$G" ] || { echo "selftest: no guard at $G"; exit 1; }
F="$(mktemp -d "${TMPDIR:-/var/tmp}/outside-guard-selftest.XXXXXX")" || exit 1
trap 'rm -rf "$F"' EXIT
fail=0; n=0

acct() { printf '{"email":"%s","state":"%s","measured_age_min":%s}' "$1" "$2" "$3"; }
run() {  # $1 = case dir, $2 = usage json
  mkdir -p "$F/$1"; printf '%s' "$2" > "$F/$1/usage.json"
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
check() {  # $1 id, $2 case, $3 present|absent, $4 text
  n=$((n+1))
  if grep -qF -- "$4" "$F/$2/outside-guard.log" 2>/dev/null; then got=present; else got=absent; fi
  rc=$(cat "$F/$2/rc")
  if [ "$got" = "$3" ] && [ "$rc" = 0 ]; then echo "PASS $1 ($3: $4)"
  else echo "FAIL $1 (expected $3, got $got, rc=$rc: $4)"; fail=1; fi
}

run a "{\"accounts\":[$(acct x fresh 45),$(acct y fresh 40)]}"
check A a present "DRY would restart the broker"
run b "{\"accounts\":[$(acct x fresh 45),$(acct y fresh 1.2)]}"
check B b absent "restart the broker"
run c "{\"accounts\":[$(acct x fresh 1.0),$(acct z needs_login 2600)]}"
check C1 c absent "restart the broker"
run c2 "{\"accounts\":[$(acct x fresh 50),$(acct z needs_login 0.1)]}"
check C2 c2 present "DRY would restart the broker"
mkdir -p "$F/d"; date +%s > "$F/d/.outside-guard-last-bounce"
run d "{\"accounts\":[$(acct x fresh 45)]}"
check D d present "bounce SKIPPED"
run e '{"error":"could not read broker /usage","accounts":[]}'
check E e present "could not measure"

echo "selftest: $([ $fail = 0 ] && echo PASS || echo FAIL) ($n checks)"
exit $fail
