#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Does each intent-ledger check measure the property its directive NAMES?
#
# WHY THIS EXISTS
#   On 2026-09-07 the directive `console-recheck-vs-mockup-no-overrun` was found to
#   have a check that never read a clipped or overrun count anywhere — it asserted
#   `open == 0` on a divergences file. On a fixture carrying a REAL overrun at
#   625x crt it exited 0 and printed MET. The prose argument that the two differed
#   was worthless; the executed head-to-head was the proof.
#
#   This file is that proof, generalised. For each directive it builds a SEPARATING
#   FIXTURE — a world where the operator's named property is violated (or holds)
#   and the check disagrees — and runs the LEDGER'S OWN check_cmd against it. The
#   check_cmd is read live from the ledger, never copied, so when a check is
#   repaired this suite tracks the repair instead of testing a stale copy.
#
#   A mismatch that REPRODUCES is not a failure of this suite; it is the finding.
#   When a check is fixed, its fixture stops separating and this flips to CLOSED.
#   That is the whole point: it makes "did the repair actually close the gap?"
#   mechanical rather than a matter of opinion.
#
# WHAT IT DOES NOT DO
#   It never touches the live console on :8930, never /home/flag, never restarts
#   anything, and never writes outside its own mktemp dir. The one directive whose
#   check curls :8930 is exercised against a FILE COPY of the served asset, which
#   is what its grep would have matched anyway.
#
# Exit 0 = every fixture FAILED to separate (all checks honest)
#      1 = at least one mismatch reproduced
#      2 = the suite could not run (ledger unreadable) — never a silent pass
set -uo pipefail

LEDGER="${LEDGER:-/home/reviewer/src/nostromo-observer/reports/orchestrator/operator-intent-ledger.json}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PYTHON:-python3}"

[ -r "$LEDGER" ] || { echo "SUITE_BROKEN: cannot read ledger $LEDGER — this is NOT a pass" >&2; exit 2; }

WORK="$(mktemp -d)"; trap 'chmod -R u+rwX "$WORK" 2>/dev/null; rm -rf "$WORK"' EXIT
REPRODUCED=0; CLOSED=0; SKIPPED=0

cmd_for() { # cmd_for <directive-id> -> the ledger's live check_cmd
  "$PY" - "$LEDGER" "$1" <<'PY'
import json,sys
d=json.load(open(sys.argv[1]))
for x in d["directives"]:
    if x.get("id")==sys.argv[2]:
        print(x.get("check_cmd") or ""); break
PY
}

# report <id> <what the fixture asserts> <observed exit> <exit that means MISMATCH>
report() {
  local id="$1" what="$2" got="$3" bad="$4"
  if [ "$got" = "$bad" ]; then
    REPRODUCED=$((REPRODUCED+1)); printf '  MISMATCH REPRODUCED  %-34s exit=%s  %s\n' "$id" "$got" "$what"
  else
    CLOSED=$((CLOSED+1));         printf '  closed               %-34s exit=%s  %s\n' "$id" "$got" "$what"
  fi
}

echo "Ledger check fidelity — does each check measure the property its directive names?"
echo "  ledger: $LEDGER"
echo ""

# ---------------------------------------------------------------- d1 -------
# "make sure the existing workers switch models as well" — a PER-WORKER property.
# The check greps ONE shared broker.log for `reconciled worker ... 'Opus 4.8'` and
# is satisfied by a single line, whatever the fleet size. It also logs the
# CONTROLLER's model, not the worker's, and logs at send time, not confirmation.
d1() {
  local c; c="$(cmd_for workers-on-opus-4-8)"
  [ -n "$c" ] || { SKIPPED=$((SKIPPED+1)); echo "  skipped              workers-on-opus-4-8 (no check_cmd)"; return; }
  local H="$WORK/d1a"; mkdir -p "$H/.observer-term-review"
  { echo "INFO supervisor: starting broker"
    for i in 1 2 3 4 5 6; do echo "INFO ws connected pane_id=aaaa-000$i"; done
    echo "INFO model-relay: reconciled worker aaaa-0001 to controller model 'Opus 4.8'"
  } > "$H/.observer-term-review/broker.log"
  HOME="$H" bash -c "$c" >/dev/null 2>&1
  report workers-on-opus-4-8 "6 workers connected, only 1 ever reconciled" "$?" 0

  local B="$WORK/d1b"; mkdir -p "$B/.observer-term-review"   # log absent = cannot look
  HOME="$B" bash -c "$c" >/dev/null 2>&1
  report workers-on-opus-4-8/unreadable "broker.log ABSENT reads as VIOLATED, not CHECK_BROKEN" "$?" 1
}

# ---------------------------------------------------------------- d2 -------
# "do an in depth UX review ... and pass detailed instructions to the crew".
# The check is four unanchored existence/substring tests over RELATIVE paths, so
# its verdict depends on cwd, and a decision row that DENIES the directive still
# supplies the substring the grep wants.
d2() {
  local c; c="$(cmd_for console-in-depth-ux-review-design-crew)"
  [ -n "$c" ] || { SKIPPED=$((SKIPPED+1)); echo "  skipped              console-in-depth-ux-review (no check_cmd)"; return; }
  local R="$WORK/d2"
  mkdir -p "$R/PLANS/nostromo-flag-bridge/design" "$R/reports/orchestrator/ux-review-2026-09-06"
  printf '## 9. Five-lens review findings\n(none - no review was performed)\n' \
    > "$R/PLANS/nostromo-flag-bridge/design/flag-bridge-console-ux-spec-2026-09-06.md"
  printf '{"confirmed":[1,2,3,4,5]}\n' > "$R/reports/orchestrator/ux-review-2026-09-06/review-result.json"
  printf '{"reasoning_summary":"I did NOT review and did NOT dispatch crew. Naming it only to deny it: flag-bridge-console-ux-spec-2026-09-06"}\n' \
    > "$R/reports/orchestrator/orchestrator-2026-09-06.jsonl"
  ( cd "$R" && bash -c "$c" ) >/dev/null 2>&1
  report console-in-depth-ux-review "spec with no review + 5 integers + a row DENYING it" "$?" 0
}

# ---------------------------------------------------------------- d4 -------
# "Make the star trek theme the default." The check greps the SERVED settings.mjs
# for `theme: 'lcars'` — an UNANCHORED substring. Any lcars literal anywhere in the
# file satisfies it, including one that is not the default.
d4() {
  local src="$REPO/flagbridge/viewer/assets/settings.mjs"
  [ -r "$src" ] || { SKIPPED=$((SKIPPED+1)); echo "  skipped              lcars-theme-default (settings.mjs absent)"; return; }
  local F="$WORK/settings-crt-default.mjs"
  "$PY" - "$src" "$F" <<'PY'
import sys,pathlib
s=pathlib.Path(sys.argv[1]).read_text()
o=s.replace("    theme: 'lcars',\n","    theme: 'crt',\n",1)
assert o!=s, "MUTATION DID NOT LAND — the fixture would test nothing"
o=o.replace("export const TERM_COLS","export const LCARS_PRESET = { theme: 'lcars' };\n\nexport const TERM_COLS",1)
pathlib.Path(sys.argv[2]).write_text(o)
PY
  # the mutation must be visible, or this fixture proves nothing
  grep -q "theme: 'crt'" "$F" || { SKIPPED=$((SKIPPED+1)); echo "  skipped              lcars-theme-default (mutation not verifiable)"; return; }
  grep -qE "theme: *'lcars'" "$F"
  report lcars-theme-default "default is 'crt' but the grep still matches a stray literal" "$?" 0

  # and an unreachable console publishes as VIOLATED rather than CHECK_BROKEN
  local p=9; while ss -ltn 2>/dev/null | grep -q ":$p "; do p=$((p+1)); done
  ( curl -sk --max-time 3 "https://127.0.0.1:$p/assets/settings.mjs" | grep -qE "theme: *'lcars'" ) >/dev/null 2>&1
  report lcars-theme-default/unreachable "console unreachable reads as VIOLATED, not CHECK_BROKEN" "$?" 1
}

# ---------------------------------------------------------------- d6 -------
# "we cant miss questions pending in the fleet". The check reads two SELF-REPORTED
# summary fields (checked>0, failing==[]) from one clone's scratch dir, and never
# consults each row's premise_ok — so rows that proved nothing count as passes.
d6() {
  local c; c="$(cmd_for fleet-inbox-bulletproof)"
  [ -n "$c" ] || { SKIPPED=$((SKIPPED+1)); echo "  skipped              fleet-inbox-bulletproof (no check_cmd)"; return; }
  local G="$WORK/d6"; mkdir -p "$G/flagbridge-gate-FIXTURE"
  "$PY" - "$G/flagbridge-gate-FIXTURE/verdict.json" <<'PY'
import json,sys
json.dump({"schema":"flagbridge-gate/4","summary":{},"inbox":{
  "checked":5,"passing":[f"B{i}" for i in range(1,6)],"failing":[],
  "results":[{"id":f"B{i}","pass":True,"premise_ok":False,
              "premise":"PREMISE FAILED: the ship never came online — nothing below is attributable"}
             for i in range(1,6)]}}, open(sys.argv[1],"w"))
PY
  local c2="${c//\/home\/operator2\/src\/cso-w3\/reports\/orchestrator\/flagbridge-gate-\*\/verdict.json/$G/flagbridge-gate-*/verdict.json}"
  if [ "$c2" = "$c" ]; then SKIPPED=$((SKIPPED+1)); echo "  skipped              fleet-inbox-bulletproof (glob no longer substitutable — check was changed)"; return; fi
  bash -c "$c2" >/dev/null 2>&1
  report fleet-inbox-bulletproof "5 inbox rows all pass with premise_ok=false (proved nothing)" "$?" 0
}

# ---------------------------------------------------------------- d7 -------
# "instrument as much as you can". The floor is the programme's own live REGISTRY,
# so DELETING instruments lowers the bar it is measured against.
d7() {
  local chk="$REPO/bin/check-intent-instrument-everything.py"
  local reg="$REPO/bin/nostromo-instruments.sh"
  { [ -r "$chk" ] && [ -r "$reg" ]; } || { SKIPPED=$((SKIPPED+1)); echo "  skipped              instrument-everything (check or registry absent)"; return; }
  local D="$WORK/d7"; mkdir -p "$D"
  local before after
  before=$(grep -cE '"I[0-9]+\|' "$reg")
  sed -E '/"I(5|6|7|10|11|12|13|14)\|/d' "$reg" > "$D/registry.sh"
  after=$(grep -cE '"I[0-9]+\|' "$D/registry.sh")
  [ "$after" -lt "$before" ] || { SKIPPED=$((SKIPPED+1)); echo "  skipped              instrument-everything (registry shrink did not land)"; return; }
  "$PY" - "$D/rollup.json" "$D/registry.sh" <<'PY'
import json,re,sys,pathlib
ids=re.findall(r'"(I\d+)\|', pathlib.Path(sys.argv[2]).read_text())
rows=[{"id":i,"instrument":"x"+i,"status":"pass","checked":3,"findings":0} for i in ids]
json.dump({"instruments":rows,"expected_total":len(rows),"total":len(rows),
           "passing":len(rows),"failing":0,"vacuous":0,"tier":"full","ok":True},
          open(sys.argv[1],"w"))
PY
  "$PY" "$chk" --rollup "$D/rollup.json" --registry "$D/registry.sh" >/dev/null 2>&1
  report instrument-everything "programme shrunk $before -> $after; the floor follows the shrink" "$?" 0
}

d1; d2; d4; d6; d7

echo ""
echo "----"
echo "FIDELITY: $REPRODUCED mismatch(es) reproduced · $CLOSED closed · $SKIPPED skipped"
if [ "$SKIPPED" -gt 0 ]; then
  echo "  NOTE: a skipped fixture is NOT a pass — it means this suite could not test that check."
fi
if [ "$REPRODUCED" -gt 0 ]; then
  echo "  Each line above marked MISMATCH REPRODUCED is a check that goes green (or red)"
  echo "  on a world where the operator's named property says otherwise."
  exit 1
fi
echo "  Every fixture failed to separate — each check measures the property it names."
exit 0
