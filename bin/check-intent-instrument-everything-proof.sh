#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-intent-instrument-everything-proof.sh — prove the instrument-everything check can
# fail, in each way it is supposed to, BEFORE anyone trusts a green from it.
#
# Everything runs against FIXTURE roll-ups in a temp dir. The live roll-up and the live
# ledger are read for a hash only and never written; the harness asserts they are
# byte-identical at the end.
#
# Exit codes are measured with `$?` DIRECTLY after the command. Never through a pipe —
# `cmd | tail` reports tail's status, which has burned this fleet before.
#
# Usage: bash /home/reviewer/src/cso-w6/bin/check-intent-instrument-everything-proof.sh

set -uo pipefail

REPO=/home/reviewer/src/cso-w6
CHECK="$REPO/bin/check-intent-instrument-everything.py"
LIVE_ROLLUP=/home/reviewer/src/nostromo-observer/reports/orchestrator/instruments/rollup.json
LIVE_LEDGER=/home/reviewer/src/nostromo-observer/reports/orchestrator/operator-intent-ledger.json

# The check_cmd as it stands in the ledger today, verbatim, so the contrast is measured
# rather than described.
OLD_CHECK_PY='import json,os,time,sys;p=os.environ["FIXTURE"];assert os.path.exists(p),"no rollup";assert time.time()-os.path.getmtime(p)<1800,"rollup stale";v=json.load(open(p));assert len(v.get("instruments",[]))==10,"not all 10 instruments";assert not v.get("failing"),v.get("failing");assert not v.get("vacuous"),v.get("vacuous")'

PASS=0; FAIL=0
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL + 1)); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

LIVE_ROLLUP_SHA="$(sha256sum "$LIVE_ROLLUP" 2>/dev/null | awk '{print $1}')"
LIVE_LEDGER_SHA="$(sha256sum "$LIVE_LEDGER" 2>/dev/null | awk '{print $1}')"

# Build a fixture roll-up: $1 file, $2 how many instruments, $3 how many of them fail,
# $4 how many are vacuous.
make_rollup() {
  python3 - "$1" "$2" "$3" "$4" <<'PY'
import json, sys
path, n, nfail, nvac = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4])
inst = []
for i in range(1, n + 1):
    if i <= nfail:
        st = "fail"
    elif i <= nfail + nvac:
        st = "vacuous"
    else:
        st = "pass"
    inst.append({"id": f"I{i}", "instrument": f"fixture-{i}", "status": st,
                 "checked": 1, "vacuous_kind": "", "detail": "fixture"})
json.dump({"ts": "fixture", "expected_total": n, "complete": True, "total": n,
           "passing": n - nfail - nvac, "failing": nfail, "vacuous": nvac,
           "missing": 0, "ok": nfail == 0 and nvac == 0, "instruments": inst},
          open(path, "w"))
PY
}

# A fixture runner whose REGISTRY declares $2 instruments.
make_registry() {
  { echo 'REGISTRY=('
    for i in $(seq 1 "$2"); do echo "  \"I$i|fixture-$i|local\""; done
    echo ')'
  } > "$1"
}

# $1 label · $2 rollup · $3 registry · $4 expected exit · $5 substring the output must contain
expect() {
  local label="$1" roll="$2" reg="$3" want="$4" needle="$5" out rc
  out="$TMP/out.txt"
  python3 "$CHECK" --rollup "$roll" --registry "$reg" > "$out" 2>&1
  rc=$?                                   # measured DIRECTLY, never through a pipe
  if [ "$rc" -ne "$want" ]; then
    c_bad "$label — expected exit $want, got $rc"
    sed 's/^/        │ /' "$out" | head -6
    return
  fi
  if [ -n "$needle" ] && [ "$(grep -cF -- "$needle" "$out")" -eq 0 ]; then
    c_bad "$label — exit $rc as expected, but the output never says '$needle'"
    sed 's/^/        │ /' "$out" | head -6
    return
  fi
  c_ok "$label -> exit $rc"
  c_info "$(head -2 "$out" | tr '\n' ' ' | cut -c1-150)"
}

hdr "PROOF 1 — instrumenting MORE must not break the check (defect 1)"
make_rollup "$TMP/r14.json" 14 0 0
make_registry "$TMP/reg14.sh" 14
expect "14 instruments, all passing" "$TMP/r14.json" "$TMP/reg14.sh" 0 "MET"
make_rollup "$TMP/r15.json" 15 0 0
make_registry "$TMP/reg15.sh" 15
expect "15 instruments (one MORE added), all passing" "$TMP/r15.json" "$TMP/reg15.sh" 0 "MET"
# The contrast, measured: the check as it stands today breaks on exactly that.
FIXTURE="$TMP/r15.json" python3 -c "$OLD_CHECK_PY" > "$TMP/old.txt" 2>&1
old_rc=$?
if [ "$old_rc" -ne 0 ] && [ "$(grep -c 'not all 10 instruments' "$TMP/old.txt")" -ge 1 ]; then
  c_ok "and the CURRENT ledger check breaks on the same fixture (exit $old_rc)"
  c_info "it says: $(grep -m1 AssertionError "$TMP/old.txt")"
else
  c_bad "the current ledger check did NOT break as expected (exit $old_rc) — the contrast is unproven"
fi

hdr "PROOF 2 — a FAILING instrument is reported, and named (defect 2)"
make_rollup "$TMP/rfail.json" 14 1 0
expect "one instrument failing" "$TMP/rfail.json" "$TMP/reg14.sh" 1 "I1"
expect "…and it says FAILING" "$TMP/rfail.json" "$TMP/reg14.sh" 1 "FAILING"

hdr "PROOF 3 — a VACUOUS instrument is reported, and named (defect 2)"
make_rollup "$TMP/rvac.json" 14 0 1
expect "one instrument vacuous" "$TMP/rvac.json" "$TMP/reg14.sh" 1 "VACUOUS"
expect "…and it names the instrument" "$TMP/rvac.json" "$TMP/reg14.sh" 1 "I1"

hdr "PROOF 4 — a check that CANNOT evaluate exits 2, not 1 (defect 4)"
printf '{ this is not json' > "$TMP/corrupt.json"
expect "a corrupt roll-up" "$TMP/corrupt.json" "$TMP/reg14.sh" 2 "CHECK_BROKEN"
expect "a roll-up that does not exist" "$TMP/nope.json" "$TMP/reg14.sh" 2 "CHECK_BROKEN"
printf '{"ts":"x"}' > "$TMP/noinst.json"
expect "a roll-up with no instruments list" "$TMP/noinst.json" "$TMP/reg14.sh" 2 "CHECK_BROKEN"
printf '[]' > "$TMP/arr.json"
expect "a roll-up that is an array, not an object" "$TMP/arr.json" "$TMP/reg14.sh" 2 "CHECK_BROKEN"

hdr "EXTRA — conditions that are violations, not crashes"
make_rollup "$TMP/rstale.json" 14 0 0
touch -d '2 hours ago' "$TMP/rstale.json"
expect "a stale roll-up is VIOLATED (not broken)" "$TMP/rstale.json" "$TMP/reg14.sh" 1 "not running"
make_rollup "$TMP/rshort.json" 11 0 0
expect "fewer instruments than the registry declares" "$TMP/rshort.json" "$TMP/reg14.sh" 1 "produced no verdict"

hdr "EXTRA — every condition is evaluated, not just the first (defect 2)"
make_rollup "$TMP/rboth.json" 11 2 1
touch -d '2 hours ago' "$TMP/rboth.json"
out="$TMP/multi.txt"
python3 "$CHECK" --rollup "$TMP/rboth.json" --registry "$TMP/reg14.sh" > "$out" 2>&1
rc=$?
n_findings="$(grep -c '^  - ' "$out")"
if [ "$rc" -eq 1 ] && [ "$n_findings" -ge 4 ]; then
  c_ok "a roll-up wrong in four ways reports all four (exit $rc, $n_findings findings)"
  sed -n 's/^  - /        · /p' "$out"
else
  c_bad "expected exit 1 with >=4 findings, got exit $rc with $n_findings"
  sed 's/^/        │ /' "$out" | head -8
fi

hdr "EXTRA — no traceback ever reaches the ledger (defect 3)"
tb=0
for f in "$TMP/corrupt.json" "$TMP/nope.json" "$TMP/noinst.json" "$TMP/arr.json" "$TMP/rboth.json"; do
  python3 "$CHECK" --rollup "$f" --registry "$TMP/reg14.sh" > "$TMP/tb.txt" 2>&1
  if [ "$(grep -c 'Traceback' "$TMP/tb.txt")" -ge 1 ]; then tb=$((tb + 1)); fi
done
[ "$tb" -eq 0 ] \
  && c_ok "none of the 5 failure paths printed a Traceback" \
  || c_bad "$tb failure path(s) printed a Traceback — the ledger would record that as the reason"

hdr "LIVE ARTEFACTS UNTOUCHED"
now_roll="$(sha256sum "$LIVE_ROLLUP" 2>/dev/null | awk '{print $1}')"
now_ledg="$(sha256sum "$LIVE_LEDGER" 2>/dev/null | awk '{print $1}')"
[ "$now_roll" = "$LIVE_ROLLUP_SHA" ] \
  && c_ok "the live roll-up is byte-identical (${LIVE_ROLLUP_SHA:0:12})" \
  || c_bad "the live roll-up CHANGED during this run"
[ "$now_ledg" = "$LIVE_LEDGER_SHA" ] \
  && c_ok "the live ledger is byte-identical (${LIVE_LEDGER_SHA:0:12})" \
  || c_bad "the live ledger CHANGED during this run"

printf '\n---- proof: %d passed, %d failed ----\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
