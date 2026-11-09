#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-broker-restart-nobuild-selftest.sh — prove the --set env merge in
# bin/nostromo-broker-restart-nobuild.sh against a FAKE environ file.
#
# It never starts, stops or signals a broker. The functions are sourced (the script returns before
# its restart when sourced), and the argument checks run the script with a PATH shim `pgrep` that
# records the call and reports no broker, so even a valid --set ends at "no broker running".
#
#   M1  an override replaces the copied entry, a new KEY is appended, every other entry is
#       byte-identical (values with '=', spaces and a newline included)
#   M2  the last --set of a KEY wins, and a KEY present twice in environ is replaced once
#   M3  a secret-looking KEY (TOKEN, PASS, KEY, SECRET) prints <redacted>, never its value
#   M4  an unreadable environ returns 1
#   A1  an invalid KEY or a --set without '=' exits 2 before pgrep runs; the value is not echoed
#   A2  a valid --set gets past the checks (pgrep shim reached, no broker, exit 1)
#   A3  no --set: the plain-copy path is unchanged (pgrep reached, exit 1)
#
#   bash bin/nostromo-broker-restart-nobuild-selftest.sh [path/to/nostromo-broker-restart-nobuild.sh]
# Exit 0 = all pass, 1 = a check failed.
set -uo pipefail
SUT="${1:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nostromo-broker-restart-nobuild.sh}"
T="$(mktemp -d "${TMPDIR:-/tmp}/restart-nobuild-selftest.XXXXXX")"
trap 'rm -rf "$T"' EXIT
fails=0; checks=0
check() {  # name, then a command that must succeed
  local name="$1"; shift
  checks=$((checks + 1))
  if "$@"; then echo "PASS  $name"; else echo "FAIL  $name"; fails=$((fails + 1)); fi
}

# Sourcing a copy WITHOUT the source guard would run the real restart: refuse it.
grep -qF 'if [ "${BASH_SOURCE[0]}" != "$0" ]; then' "$SUT" \
  || { echo "FAIL  $SUT has no source guard; refusing to source it (it would restart the broker)"; exit 1; }
# shellcheck source=/dev/null
source "$SUT" || { echo "FAIL  cannot source $SUT"; exit 1; }
declare -F merge_env >/dev/null || { echo "FAIL  no merge_env in $SUT"; exit 1; }

nl=$'\n'
printf '%s\0' "HOME=/home/dev" "BROKER_BIND=127.0.0.1:8910" "NOSTROMO_CALLSIGN=OLD-SIGN" \
  "WEIRD=a=b c${nl}d" "PATH=/usr/bin:/bin" > "$T/environ"
printf '%s' "LAST=no-trailing-nul" >> "$T/environ"

entries() { tr '\0' '\n' < "$1"; }

merge_env "$T/environ" "$T/out1" NOSTROMO_CALLSIGN=noded-operator1 NEW_VAR=x > "$T/msg1"
printf '%s\0' "HOME=/home/dev" "BROKER_BIND=127.0.0.1:8910" "WEIRD=a=b c${nl}d" "PATH=/usr/bin:/bin" \
  "LAST=no-trailing-nul" "NOSTROMO_CALLSIGN=noded-operator1" "NEW_VAR=x" > "$T/want1"
check "M1 override replaces, new KEY appended, others byte-identical" cmp -s "$T/out1" "$T/want1"
check "M1 exactly one NOSTROMO_CALLSIGN entry" \
  test "$(entries "$T/out1" | grep -c '^NOSTROMO_CALLSIGN=')" = 1
check "M1 the set line names the callsign" grep -qx 'set NOSTROMO_CALLSIGN=noded-operator1' "$T/msg1"

printf '%s\0' "A=1" "DUP=first" "DUP=second" > "$T/environ2"
merge_env "$T/environ2" "$T/out2" DUP=x DUP=final > /dev/null
printf '%s\0' "A=1" "DUP=final" > "$T/want2"
check "M2 last --set wins, duplicate environ entries replaced once" cmp -s "$T/out2" "$T/want2"

merge_env "$T/environ" "$T/out3" GH_TOKEN=s3cr3t-tok DB_PASSWORD=pw-val API_KEY=k-val MY_SECRET=sv \
  NOSTROMO_CALLSIGN=SIGN > "$T/msg3"
check "M3 secret-looking values never printed" bash -c '! grep -qE "s3cr3t-tok|pw-val|k-val|=sv$" "$1"' _ "$T/msg3"
check "M3 four <redacted> lines, the callsign in clear" \
  bash -c '[ "$(grep -c "=<redacted>$" "$1")" = 4 ] && grep -qx "set NOSTROMO_CALLSIGN=SIGN" "$1"' _ "$T/msg3"
check "M3 the secret values still reach the merged environ" grep -qa 's3cr3t-tok' "$T/out3"

merge_env "$T/missing" "$T/out4" A=1 >/dev/null; rc=$?
check "M4 unreadable environ returns 1" test "$rc" = 1

# ---- argument checks: a PATH shim pgrep records the call and reports no broker
mkdir -p "$T/shim"
printf '#!/usr/bin/env bash\necho called >> "%s/pgrep.calls"\nexit 1\n' "$T" > "$T/shim/pgrep"
chmod 755 "$T/shim/pgrep"
run() { rm -f "$T/pgrep.calls"; PATH="$T/shim:$PATH" bash "$SUT" "$@" > "$T/run.out" 2>&1; echo $? > "$T/run.rc"; }
run --set bad-key=1
check "A1 invalid KEY exits 2 before pgrep" bash -c '[ "$(cat "$1/run.rc")" = 2 ] && [ ! -e "$1/pgrep.calls" ]' _ "$T"
run --set 1ABC=1
check "A1 KEY starting with a digit exits 2" test "$(cat "$T/run.rc")" = 2
run --set NOEQUALS_hunter2
check "A1 --set without '=' exits 2 and does not echo the argument" \
  bash -c '[ "$(cat "$1/run.rc")" = 2 ] && ! grep -q hunter2 "$1/run.out" && [ ! -e "$1/pgrep.calls" ]' _ "$T"
run --set
check "A1 --set with no argument exits 2" test "$(cat "$T/run.rc")" = 2
run --set NOSTROMO_CALLSIGN=noded-operator1 --set=OTHER=2
check "A2 valid --set passes the checks and stops at pgrep (no broker), exit 1" \
  bash -c '[ "$(cat "$1/run.rc")" = 1 ] && [ -e "$1/pgrep.calls" ] && grep -q "no broker running" "$1/run.out"' _ "$T"
run
check "A3 no --set: pgrep reached, exit 1" bash -c '[ "$(cat "$1/run.rc")" = 1 ] && [ -e "$1/pgrep.calls" ]' _ "$T"

echo "selftest: $([ "$fails" = 0 ] && echo PASS || echo FAIL) ($((checks - fails))/$checks)"
[ "$fails" = 0 ]
