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
#   C  a HAND-TYPED receipt (no written_by) does NOT corroborate, whatever its
#      exit_code or verdict says (panel wf_aba10f2a-2e0 L2F1, 2026-09-23: a typed
#      exit_code 0 discharged #7905 while the real run was rc=1). This arm used to
#      assert the opposite for the verdict-only #343 shape; that trust is removed.
#   C2 a MEASURED receipt (written by bin/nostromo-rerun-receipt.sh, exit 0) LINKS
#   D  a measured receipt with a non-zero exit does NOT corroborate
#   G  the #7905 shape: typed exit_code 0 + prose "1 failed-to-load" -> FAIL
#   H  measured but self / oracle-mismatch -> FAIL
#   W  SEAM: the wrapper's REAL output is accepted (true -> PASS, false -> FAIL)
#   W2-W4 the oracle is required: no --claimed-cmd -> FAIL, cmd containing it -> PASS,
#      cmd not containing it -> FAIL (panel wf_c9afd330-240 C1)
#   W5 provenance comes from --tree and duration_ms is milliseconds (C1)
#   V  a blind merged-PR source is CANNOT-SEE, never a pass on log claims alone (C5)
#   L  THIS plan's PR idioms reach the gate end to end (panel wf_aba10f2a-2e0 L2F2):
#      "`flutter analyze` — clean" + "All new tests pass" is a claim CI cannot cover,
#      while a red report ("+1919 ~16 -17", VERDICT=FAIL, "not green") is no claim
#
# Exits non-zero if any direction breaks. Run it, don't trust it.
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PY="${PYTHON:-python3}"
I7="$HERE/nostromo-instrument-claim-vs-rerun.py"

WORK="$(mktemp -d)"; OUT="$(mktemp -d)"
trap 'rm -rf "$WORK" "$OUT"' EXIT
# HERMETIC BY DEFAULT. Without this the instrument pulls the LIVE merged-PR list
# even when pointed at a fixture dir, so every arm below measured 13 real claims
# while asserting 1 — and all four of them had been FAILING on main, unnoticed,
# which meant guarantees A-D were unpinned while appearing covered. An empty PR
# set is the correct fixture for the arms that supply their claims via the
# decision log; the arms that need PR claims write their own file and override it.
: > "$WORK/no-prs.json"; printf '[]' > "$WORK/no-prs.json"
export NOSTROMO_I7_PR_JSON="$WORK/no-prs.json"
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

# ---- C: a HAND-TYPED receipt must NOT corroborate (no written_by) -----------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","rerun_by":"w1 (not the author)","independent":true,"verdict":"CORROBORATED AND EXCEEDED","measured":"total 519, pass 517, hard_failures 3"}
{"ts":"$LATER","claim_ref":"#999","rerun_by":"w1","exit_code":0,"verdict":"CORROBORATED"}
EOF
rc=$(run_i7)
check "C exit (hand-typed receipts -> FAIL)"           "$rc" "1"
check "C findings == 1"                                "$(field finding_count)" "1"
grep -q "unmeasured receipt" "$OUT/run.log" \
  && printf '  ok   %-52s %s\n' "C hand-typed receipts are REPORTED" "unmeasured" \
  || { printf '  FAIL %-52s\n' "C hand-typed receipts were silently dropped"; fails=$((fails+1)); }

# ---- C2: a MEASURED receipt (the wrapper's shape) LINKS ----------------------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","cmd":"cargo test","claimed_cmd":"cargo test","exit_code":0,"by":"xo","claimed_by":"w9","independence":"reproduced","oracle_mismatch":false,"written_by":"bin/nostromo-rerun-receipt.sh"}
EOF
rc=$(run_i7)
check "C2 exit (measured receipt links -> PASS)"       "$rc" "0"
check "C2 findings == 0"                               "$(field finding_count)" "0"

# ---- D: a measured NON-ZERO exit must NOT corroborate -----------------------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","cmd":"cargo test","claimed_cmd":"cargo test","exit_code":1,"by":"xo","claimed_by":"w9","independence":"reproduced","oracle_mismatch":false,"written_by":"bin/nostromo-rerun-receipt.sh"}
EOF
rc=$(run_i7)
check "D exit (measured exit 1 -> FAIL)"               "$rc" "1"
check "D findings == 1"                                "$(field finding_count)" "1"

# ---- G: the #7905 shape — typed exit_code 0 over a run that was rc=1 ---------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","exit_code":0,"claim_ref":"#999 db8b6568d","rerun":"XO re-ran the 10 test files: 149 passed, 1 failed-to-load = three_act_zero_leak_mcp_test.dart. Claim corroborated."}
EOF
rc=$(run_i7)
check "G exit (typed exit_code 0 over a red run -> FAIL)" "$rc" "1"

# ---- H: measured, but self-receipt / oracle mismatch -> FAIL ----------------
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"#999","cmd":"cargo test","exit_code":0,"by":"w9","claimed_by":"w9","independence":"self","oracle_mismatch":false,"written_by":"bin/nostromo-rerun-receipt.sh"}
{"ts":"$LATER","claim_ref":"#999","cmd":"cargo test -p x","exit_code":0,"by":"xo","claimed_by":"w9","independence":"reproduced","claimed_cmd":"cargo test --workspace","oracle_mismatch":true,"written_by":"bin/nostromo-rerun-receipt.sh"}
EOF
rc=$(run_i7)
check "H exit (self + oracle-mismatch -> FAIL)"        "$rc" "1"

# ---- W: SEAM — the wrapper's REAL output must be what the gate accepts -------
# Every arm above hand-writes the wrapper's shape; only this one proves the two
# files agree. Run the actual script against a passing and a failing command.
: > "$WORK/instruments/reruns.jsonl"
sleep 1
NOSTROMO_RERUN_LOG="$WORK/instruments/reruns.jsonl" bash "$HERE/nostromo-rerun-receipt.sh" \
  --claim-ref '#999' --by xo --claimed-by w9 --claimed-cmd true -- true >/dev/null 2>&1
rc=$(run_i7)
check "W wrapper-written receipt, cmd exit 0 -> PASS"  "$rc" "0"
: > "$WORK/instruments/reruns.jsonl"
NOSTROMO_RERUN_LOG="$WORK/instruments/reruns.jsonl" bash "$HERE/nostromo-rerun-receipt.sh" \
  --claim-ref '#999' --by xo --claimed-by w9 --claimed-cmd false -- false >/dev/null 2>&1
rc=$(run_i7)
check "W wrapper-written receipt, cmd exit 1 -> FAIL"  "$rc" "1"

# ---- W2-W4: THE ORACLE IS NOT OPTIONAL (panel wf_c9afd330-240 C1, reproduced) -------
# `-- true` with no --claimed-cmd wrote a measured exit-0 receipt that discharged the claim.
wrap() { NOSTROMO_RERUN_LOG="$WORK/instruments/reruns.jsonl" bash "$HERE/nostromo-rerun-receipt.sh" \
           --claim-ref '#999' --by xo --claimed-by w9 "$@" >/dev/null 2>&1; }
: > "$WORK/instruments/reruns.jsonl"; wrap -- true; rc=$(run_i7)
check "W2 '-- true' with NO --claimed-cmd -> FAIL (unusable)" "$rc" "1"
grep -q "oracle unstated: no --claimed-cmd" "$OUT/run.log" \
  && printf '  ok   %-52s %s\n' "W2 the gate says why (oracle unstated)" "unstated" \
  || { printf '  FAIL %-52s\n' "W2 the unstated oracle was not reported"; fails=$((fails+1)); }
: > "$WORK/instruments/reruns.jsonl"
wrap --claimed-cmd 'echo claimed-ok' -- bash -c 'echo claimed-ok && test 1 -eq 1'; rc=$(run_i7)
check "W3 cmd CONTAINS the claimed cmd (+ assertions) -> PASS" "$rc" "0"
: > "$WORK/instruments/reruns.jsonl"
wrap --claimed-cmd 'cargo test --workspace' -- true; rc=$(run_i7)
check "W4 cmd does NOT contain the claimed cmd -> FAIL"     "$rc" "1"
mism=$("$PY" -c "import json;print(json.loads(open('$WORK/instruments/reruns.jsonl').read().splitlines()[0])['oracle_mismatch'])")
check "W4 the wrapper marks it oracle_mismatch"             "$mism" "True"

# ---- W5: PROVENANCE + TIMING (panel wf_c9afd330-240 C1) ------------------------------
# clone/head_sha must describe the tree that was TESTED (--tree), not the caller's cwd, and
# duration_ms must be milliseconds (uutils `date +%s%3N` printed nanoseconds).
REPO_ROOT="$(cd "$HERE/.." && pwd)"
: > "$WORK/instruments/reruns.jsonl"
( cd "$WORK" && wrap --tree "$REPO_ROOT" --claimed-cmd 'test -f bin/nostromo-rerun-receipt.sh' \
    -- test -f bin/nostromo-rerun-receipt.sh ); w5rc=$?
check "W5 the command ran INSIDE --tree (relative path found)" "$w5rc" "0"
prov=$("$PY" - "$WORK/instruments/reruns.jsonl" "$REPO_ROOT" "$(git -C "$REPO_ROOT" rev-parse --short HEAD)" <<'PYEOF'
import json, sys
row = json.loads(open(sys.argv[1]).read().splitlines()[0])
ok_clone = row["clone"] == sys.argv[2]
ok_head = row["head_sha"] == sys.argv[3]
ok_ms = 0 <= row["duration_ms"] < 60000
print("ok" if (ok_clone and ok_head and ok_ms) else
      f"clone={row['clone']} head={row['head_sha']} duration_ms={row['duration_ms']}")
PYEOF
)
check "W5 clone/head_sha from --tree, duration_ms in ms" "$prov" "ok"

# ---- V: BLIND PR SOURCE (panel wf_c9afd330-240 C5) -----------------------------------
# The decision-log claim IS corroborated, but the merged-PR source is unavailable: the gate
# must not PASS on the log alone — it is CANNOT-SEE (exit 2), which the floor BLOCKS on.
: > "$WORK/instruments/reruns.jsonl"; wrap --claimed-cmd 'echo suite-ran' -- echo suite-ran
rc=$(NOSTROMO_I7_PR_JSON="$WORK/does-not-exist.json" run_i7)
check "V gh/PR source unavailable, log claims green -> CANNOT-SEE" "$rc" "2"
grep -q "VACUOUS(CANNOT-SEE)" "$OUT/run.log" \
  && printf '  ok   %-52s %s\n' "V the verdict line says CANNOT-SEE" "cannot-see" \
  || { printf '  FAIL %-52s\n' "V the verdict line does not say CANNOT-SEE"; fails=$((fails+1)); }
rc=$(run_i7)
check "V control: same receipts, PR source readable -> PASS" "$rc" "0"

echo

# ---- E: the shapes people ACTUALLY write must BIND ---------------------------
# Every arm here FAILS IF A PLAUSIBLE RECEIPT IS REJECTED. Proving the canonical
# key binds is nearly free and proves almost nothing: the defect was never that
# the formatted key failed. These are real rows lifted from the live corpus,
# where 25 of 27 receipts bound to nothing and every independent re-run the
# controller did on 2026-09-07 counted for zero.
"$PY" - "$WORK/prs.json" "$NOW" <<'PYEOF'
import json, sys, datetime
now = datetime.datetime.now().astimezone()
def pr(n, body):
    return {"number": n, "title": "t%d" % n, "body": body,
            "mergedAt": now.isoformat(), # a REALISTIC oid: RX_SHA requires at least one hex LETTER, so an
            # all-digit fake is not a sha and this arm would fail on the
            # fixture rather than on the code.
            "mergeCommit": {"oid": "abc%037d" % n},
            "headRefName": "PR/x"}
json.dump([pr(402, "19/19 pass"), pr(447, "13/13 green"), pr(453, "21 passed, 0 failed")],
          open(sys.argv[1], "w"))
PYEOF
: > "$WORK/orchestrator-2026-09-06.jsonl"
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"402 (1faab7c) — I1 and I3 given a subject they can fail on","rerun_by":"controller","verdict":"CORROBORATED","exit_code":0,"cmd":"bin/check 402","claimed_cmd":"bin/check 402","written_by":"bin/nostromo-rerun-receipt.sh"}
{"ts":"$LATER","claim":"PR #447 — the whole docking path rehearses green, 13/13: mint -> browser decode -> dock","rerun_by":"w1","verdict":"CORROBORATED","exit_code":0,"cmd":"bin/rehearse","claimed_cmd":"bin/rehearse","written_by":"bin/nostromo-rerun-receipt.sh"}
EOF
rc=$(NOSTROMO_I7_PR_JSON="$WORK/prs.json" run_i7)
orph=$(grep -c "orphan receipt" "$OUT/run.log" || true)
check "E prose claim_ref ('402 (1faab7c) - ...') is NOT an orphan" "$orph" "0"

# ---- E2: a claim_ref naming only a SHA must bind ----------------------------
# Pins the claim_ref prose-harvest specifically. Without this arm, removing
# claim_ref from the harvest broke nothing — the leading-number rule covered
# every other case, so the capability was shipped unproven. A receipt whose
# claim_ref carries a commit and no PR number is a real shape, and this is the
# only arm that fails when the harvest is dropped.
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"sha abc0000000000000000000000000000000000447 — rebuilt at HEAD and re-ran","rerun_by":"w1","verdict":"CORROBORATED","exit_code":0,"cmd":"bin/rebuild","claimed_cmd":"bin/rebuild","written_by":"bin/nostromo-rerun-receipt.sh"}
EOF
rc=$(NOSTROMO_I7_PR_JSON="$WORK/prs.json" run_i7)
gone=$("$PY" -c "
import json
d=json.load(open('$OUT/claim-vs-rerun.json'))
print('no' if any('447' in str(f.get('claim','')) for f in d.get('findings',[])) else 'yes')")
check "E2 a claim_ref naming only a SHA binds" "$gone" "yes"

# ---- F: TIGHTNESS — a citation in passing must NOT discharge another PR -----
# The subject is #453; #447 is mentioned while explaining. If commentary fields
# were harvested this would discharge #447, which nobody re-ran. Measured on the
# live corpus, harvesting commentary would have produced four such false binds.
cat > "$WORK/instruments/reruns.jsonl" <<EOF
{"ts":"$LATER","claim_ref":"453","rerun_by":"w1","verdict":"CORROBORATED","exit_code":0,"cmd":"cargo test","claimed_cmd":"cargo test","written_by":"bin/nostromo-rerun-receipt.sh","note":"supersedes the approach in #447","verdict_detail":"see #447 for context"}
EOF
rc=$(NOSTROMO_I7_PR_JSON="$WORK/prs.json" run_i7)
still=$("$PY" -c "
import json
d=json.load(open('$OUT/claim-vs-rerun.json'))
print('yes' if any('447' in str(f.get('claim','')) for f in d.get('findings',[])) else 'no')")
check "F #447 still lacks a re-run (a passing citation binds nothing)" "$still" "yes"

# ---- L: THIS PLAN'S IDIOMS reach the gate end to end (panel wf_aba10f2a-2e0 L2F2) ----
# #7878's real body shape: "`flutter analyze` — clean" (CI runs Flutter analyze) PLUS
# "All new tests pass" / "81 tests, …, 0 failures" (CI never runs tests). The old gate saw NO
# claim here (quoted-suppressed + no test pattern), so it PASSED with checked=1 on live data.
"$PY" - "$WORK/prs-l2f2.json" <<'PYEOF'
import json, sys, datetime
now = datetime.datetime.now().astimezone().isoformat()
body = ("## Testing\nAll new tests pass, verified RED->GREEN by running.\n"
        "Full sweep - 81 tests, 1 pre-existing intentional skip, 0 failures.\n"
        "## Gates run\n- `flutter analyze` — clean, 0 issues\n- see `reports/mcp/w-chat.md`\n")
rollup = [{"name": "Flutter analyze", "conclusion": "SUCCESS"}, {"name": "Rustfmt", "conclusion": "SKIPPED"}]
red = ("- **GREEN:** +1919 ~16 -17 in the aggregate run\nVERDICT=FAIL (2 arms red)\n"
       "tests not green yet; so 'wait for CI green' is a vacuous instruction\n")
json.dump([{"number": 7878, "title": "fix(chat): bound the transport", "body": body, "mergedAt": now,
            "mergeCommit": {"oid": "84d6a9f74028266273709e1d7b82a401f4a07d5a"},
            "headRefName": "PR/w-chat-bound-mcp-transport", "statusCheckRollup": rollup},
           {"number": 7999, "title": "docs: red report", "body": red, "mergedAt": now,
            "mergeCommit": {"oid": "abcdef1234567890abcdef1234567890abcdef12"},
            "headRefName": "PR/w-chat-red", "statusCheckRollup": rollup}],
          open(sys.argv[1], "w"))
PYEOF
: > "$WORK/orchestrator-2026-09-06.jsonl"; : > "$WORK/instruments/reruns.jsonl"
rc=$(NOSTROMO_I7_PR_JSON="$WORK/prs-l2f2.json" run_i7)
check "L #7878 shape -> claim seen, CI can't cover tests -> FAIL" "$rc" "1"
check "L checked == 1 (the red-report PR is NOT a claim)"        "$(field checked)" "1"
l_kind=$("$PY" -c "
import json
d=json.load(open('$OUT/claim-vs-rerun.json'))
print('test' if any('all new tests pass' in str(f.get('claim','')) and '7878' in str(f.get('claim','')) for f in d.get('findings',[])) else 'other')")
check "L finding names the UNCOVERED test claim + #7878"        "$l_kind" "test"
# A measured re-run of #7878 discharges it (both halves: the claim is dischargeable).
sleep 1   # the receipt must be LATER than the (sub-second) merge time
NOSTROMO_RERUN_LOG="$WORK/instruments/reruns.jsonl" bash "$HERE/nostromo-rerun-receipt.sh" \
  --claim-ref '#7878' --by xo --claimed-by w-chat --claimed-cmd true -- true >/dev/null 2>&1
rc=$(NOSTROMO_I7_PR_JSON="$WORK/prs-l2f2.json" run_i7)
check "L measured re-run of #7878 discharges it -> PASS"          "$rc" "0"

if [ "$fails" -eq 0 ]; then echo "I7 FIXTURES PASSED"; exit 0; fi
echo "I7 FIXTURES FAILED: $fails"; exit 1
