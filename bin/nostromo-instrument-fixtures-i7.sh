#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Behavioural fixtures for I7 claim-vs-rerun (OP-16). Proves BOTH directions of
# the two 2026-09-06 defects, so neither can regress silently:
#
#   A  the quoted/negated suppressor FIRES on the real watchdog row
#      ("...so 'wait for CI green' is a vacuous instruction...")
#   B  and does NOT fire on a genuine "tests green" claim
#      (over-suppressing a real claim is worse than the odd false positive)
#   C  a receipt with NO exit_code but an explicit CORROBORATED verdict LINKS
#      (the real #343 receipt shape — requiring exit_code rejected it)
#   D  a receipt whose stated verdict is REFUTED does NOT corroborate
#
# Exits non-zero if any direction breaks. Run it, don't trust it.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"
I7="$HERE/nostromo-instrument-claim-vs-rerun.py"

WORK="$(mktemp -d)"; OUT="$(mktemp -d)"
trap 'rm -rf "$WORK" "$OUT"' EXIT
NOW="$($PY -c 'import datetime;print(datetime.datetime.now().astimezone().isoformat(timespec="seconds"))')"
LATER="$($PY -c 'import datetime;print((datetime.datetime.now().astimezone()+datetime.timedelta(minutes=5)).isoformat(timespec="seconds"))')"

run_i7() { # run_i7 -> prints the verdict json path; echoes exit code to stdout var
  env NOSTROMO_REPORTS_DIR="$WORK" NOSTROMO_INSTRUMENTS_DIR="$OUT" \
      "$PY" "$I7" >"$OUT/run.log" 2>&1
  echo $?
}
field() { "$PY" -c "import json,sys;print(json.load(open('$OUT/claim-vs-rerun.json')).get(sys.argv[1],''))" "$1"; }

fails=0
check() { # check <label> <actual> <expected>
  if [ "$2" = "$3" ]; then printf '  ok   %-52s %s\n' "$1" "$2"
  else printf '  FAIL %-52s got=%s want=%s\n' "$1" "$2" "$3"; fails=$((fails+1)); fi
}

echo "I7 FIXTURES"

# ---- A + B: suppressor fires on the quoted/negated row, not on a real claim --
cat > "$WORK/orchestrator-2026-09-06.jsonl" <<EOF
{"ts":"$NOW","label":"watchdog","category":"none","action":"none","reasoning_summary":"this repo has NO CI (.github/workflows absent, merged PRs carry 0 checks), so 'wait for CI green' is a vacuous instruction I had been giving workers."}
{"ts":"$NOW","label":"w9","category":"done","action":"none","reasoning_summary":"landed #999 abc1234 — tests green, merging now"}
EOF
mkdir -p "$WORK/instruments"; : > "$WORK/instruments/reruns.jsonl"
rc=$(run_i7)
check "A+B exit (1 real claim uncorroborated -> FAIL)" "$rc" "1"
check "A+B checked == 1 (only the genuine claim)"      "$(field checked)" "1"
grep -q "suppressed \[ci green (quoted)\]" "$OUT/run.log" \
  && printf '  ok   %-52s %s\n' "A suppressor fired on the watchdog row" "quoted" \
  || { printf '  FAIL %-52s\n' "A suppressor did NOT fire on the watchdog row"; fails=$((fails+1)); }
# Parse the JSON rather than grepping it — the verdict escapes its quotes.
kept=$("$PY" -c "
import json
d=json.load(open('$OUT/claim-vs-rerun.json'))
print('yes' if any('tests green' in str(f.get('claim','')) for f in d.get('findings',[])) else 'no')")
check "B genuine 'tests green' survived suppression" "$kept" "yes"

# ---- C: receipt with NO exit_code + CORROBORATED verdict must LINK -----------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","rerun_by":"w1 (not the author)","independent":true,"verdict":"CORROBORATED AND EXCEEDED","measured":"total 519, pass 517, hard_failures 3"}
EOF
rc=$(run_i7)
check "C exit (receipt links -> PASS)"                 "$rc" "0"
check "C findings == 0"                                "$(field finding_count)" "0"

# ---- D: a REFUTED verdict must NOT corroborate -------------------------------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","rerun_by":"w1","independent":true,"verdict":"REFUTED — could not reproduce","measured":"total 519, pass 400"}
EOF
rc=$(run_i7)
check "D exit (refuted receipt -> FAIL)"               "$rc" "1"
check "D findings == 1"                                "$(field finding_count)" "1"

echo
if [ "$fails" -eq 0 ]; then echo "I7 FIXTURES PASSED (4 directions)"; exit 0; fi
echo "I7 FIXTURES FAILED: $fails"; exit 1
