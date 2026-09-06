#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-mint-divergence-proof.sh — prove the mint check can FAIL.
#
# `flagbridge-first-deploy-rig.sh printed-mint` extracts the mint command from the deploy
# script's OWN printed output and runs that text verbatim, so the printed instruction and
# the runnable one cannot drift apart unnoticed. That is only worth anything if the check
# actually goes red when they DO drift — a guard that cannot fail is the defect class this
# programme has hit repeatedly.
#
# So: mutate the PRINTED TEXT, one divergence class at a time, and require exit 1 each
# time. Every mutation is verified to have LANDED before its result is trusted (a sed that
# silently matched nothing would read exactly like a real "still passes"), and the file is
# restored and verified byte-identical afterwards.
#
# Touches only this repo's own script and its private rig. Never /home/flag, never the live
# service, no systemctl on the system unit.
#
# Usage: bash /home/reviewer/src/cso-w6/bin/flagbridge-mint-divergence-proof.sh

set -uo pipefail

REPO=/home/reviewer/src/cso-w6
DEPLOY="$REPO/bin/flagbridge-first-deploy.sh"
RIG="$REPO/bin/flagbridge-first-deploy-rig.sh"
BEFORE_SHA="$(sha256sum "$DEPLOY" | awk '{print $1}')"

PASS=0
FAIL=0
c_ok()  { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS + 1)); }
c_bad() { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL + 1)); }
c_info(){ printf '        %s\n' "$1"; }

restore() {
  python3 - "$DEPLOY" "$1" "$2" <<'PY'
import sys
p, new, old = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
if new in s:
    open(p, 'w').write(s.replace(new, old, 1))
PY
}

# $1 label  $2 the exact text to replace  $3 what to replace it with
mutate_and_expect_red() {
  local label="$1" old="$2" new="$3"

  python3 - "$DEPLOY" "$old" "$new" <<'PY'
import sys
p, old, new = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(p).read()
if old not in s:
    sys.exit(f"ANCHOR NOT FOUND: {old!r}")
open(p, 'w').write(s.replace(old, new, 1))
PY
  if [ $? -ne 0 ]; then
    c_bad "$label — could not apply the mutation; its result would be meaningless"
    return
  fi

  # NON-VACUITY: the mutation must actually be in the file. A mutation that did not land
  # reads identically to "the check still passes", which is the trap this whole script is
  # about.
  if [ "$(grep -cF -- "$new" "$DEPLOY")" -eq 0 ]; then
    c_bad "$label — the mutation did NOT land in the file; result discarded"
    restore "$new" "$old"
    return
  fi
  if [ "$(sha256sum "$DEPLOY" | awk '{print $1}')" = "$BEFORE_SHA" ]; then
    c_bad "$label — the file is byte-identical to the original; the mutation did not land"
    restore "$new" "$old"
    return
  fi

  local rc
  timeout 900 bash "$RIG" printed-mint > /tmp/divergence-$$.log 2>&1
  rc=$?
  restore "$new" "$old"

  if [ "$(sha256sum "$DEPLOY" | awk '{print $1}')" != "$BEFORE_SHA" ]; then
    c_bad "$label — RESTORE FAILED, the script is left mutated. Stopping."
    exit 2
  fi

  if [ "$rc" -ne 0 ]; then
    local why
    why="$(sed 's/\x1b\[[0-9;]*m//g' /tmp/divergence-$$.log | grep -m1 '  FAIL' | sed 's/^ *FAIL *//')"
    c_ok "$label -> RED (exit $rc)"
    c_info "caught by: ${why:-<no FAIL line captured>}"
  else
    c_bad "$label -> STILL GREEN (exit 0) — the check does not detect this divergence"
  fi
  rm -f /tmp/divergence-$$.log
}

printf '\n\033[1m=== PROVING THE MINT CHECK CAN FAIL ===\033[0m\n'
printf '        deploy script: %s\n' "$DEPLOY"
printf '        baseline sha:  %.12s\n\n' "$BEFORE_SHA"

# The divergence classes that would actually happen: a route that 404s, a wrong flag, a
# body the route rejects, and a printed line that inlines the secret instead of reading it.
mutate_and_expect_red "a route that 404s (/pairing/keys -> /pairing/key)" \
  '$SHIP_BROKER/pairing/keys' '$SHIP_BROKER/pairing/key'

mutate_and_expect_red "a wrong flag (-X POST -> -X GET)" \
  'curl -sS -X POST $SHIP_BROKER/pairing/keys' \
  'curl -sS -X GET $SHIP_BROKER/pairing/keys'

mutate_and_expect_red "a body the route rejects (scope -> scopes)" \
  "-d '{\"scope\":\"control\",\"label\":\"flag-console\",\"minted_via\":\"cli\"}'" \
  "-d '{\"scopes\":\"control\",\"label\":\"flag-console\",\"minted_via\":\"cli\"}'"

mutate_and_expect_red "a printed line that INLINES the token instead of reading the file" \
  '-H "Authorization: Bearer \$(cat $SHIP_MINT_TOKEN)"' \
  '-H "Authorization: invalid"'

printf '\n---- divergence proof: %d proven-red, %d not ----\n' "$PASS" "$FAIL"
if [ "$(sha256sum "$DEPLOY" | awk '{print $1}')" = "$BEFORE_SHA" ]; then
  printf 'the deploy script is byte-identical to where it started (%.12s)\n' "$BEFORE_SHA"
else
  printf '\033[31mWARNING: the deploy script is NOT restored\033[0m\n'; exit 2
fi
[ "$FAIL" -eq 0 ] || exit 1
exit 0
