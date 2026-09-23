#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Category-vocabulary selftest — covers BOTH instruments that key on the tick
# category vocabulary: I1 `idle-vs-open-work` and I14 `category-vocabulary`.
#
# Proves I1 goes RED for both of the defects that made it report full coverage
# over panes it had discarded, and proves I14 catches an invented category in the
# decision log (including a mangled variant of a REAL one, which defeats a naive
# equality test while looking correct to a reader).
#
# WHY THIS EXISTS (2026-09-07). I1 reported "6/6 panes evaluable, 0 idle" while two
# headless panes had been dead for 228 minutes with 39 open plan items.
#   Defect A  the idle set was hand-listed as {"done","idle_prompt"}, so a pane
#             stamped `error` — the category tick.md assigns to
#             headless_state=="error", a worker whose last turn died and which
#             nothing will restart — was never considered idle at all.
#   Defect B  a category outside the vocabulary hit a bare `continue` AFTER the
#             pane had been counted in `evaluable`. The denominator therefore
#             claimed "I looked at all six" while the numerator said "none
#             qualified", over input that was thrown away unexamined.
#
# It runs the instrument against FIXTURES it owns end to end, including a stub
# broker on an ephemeral port. It never reads or writes the controller's live
# pane-state.json and never touches the real broker: that file is rewritten every
# tick, so mutating it to force a verdict would both race the controller and edit
# a check's own input, which is the move this whole instrument family exists to
# make unnecessary.
#
# It also runs the PRE-FIX instrument (from origin/main) against the identical
# fixtures, so the evidence is a before/after on the same bytes rather than an
# assertion that the new code looks right.
#
# Usage: bin/nostromo-instrument-category-selftest.sh   (exit 0 = pass, 1 = fail)
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-python3}"
ROOT="${TMPDIR:-/tmp}/nostromo-category-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT/fix" "$ROOT/out" "$ROOT/old"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

cleanup() { [ -n "${SRV_PID:-}" ] && kill "$SRV_PID" 2>/dev/null; }
trap cleanup EXIT

# ---- a stub broker: /panes, bearer-authed, serving whatever we put in panes.json
mkdir -p "$ROOT/term"; echo "selftest-token" > "$ROOT/term/token"
cat > "$ROOT/broker.py" <<'PY'
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
SRC = sys.argv[1]
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/panes"):
            self.send_response(404); self.end_headers(); return
        body = open(SRC, "rb").read()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
srv = HTTPServer(("127.0.0.1", 0), H)
print(srv.server_port, flush=True)
srv.serve_forever()
PY

# ---- fixture writers ---------------------------------------------------------
# $1 = category stamped on the dead pane, $2 = its idle seconds
write_fixture() {
  "$PY" - "$ROOT/fix" "$1" "$2" <<'PY'
import json, sys, pathlib
fix, category, idle = pathlib.Path(sys.argv[1]), sys.argv[2], float(sys.argv[3])
fix.mkdir(parents=True, exist_ok=True)
# two panes: one genuinely working, one stamped with the category under test
(fix / "pane-state.json").write_text(json.dumps({
    "uuid-alive": {"label": "w9alive", "pane_id": "uuid-alive",
                   "last_categories": ["busy_progressing", "busy_progressing"]},
    "uuid-dead":  {"label": "w9dead",  "pane_id": "uuid-dead",
                   "last_categories": ["busy_progressing", category]},
}, indent=1))
(fix / "panes.json").write_text(json.dumps([
    {"label": "w9alive", "pane_id": "uuid-alive", "idle_for_secs": 5.0},
    {"label": "w9dead",  "pane_id": "uuid-dead",  "idle_for_secs": idle},
]))
(fix / "PLAN.md").write_text(
    "# fixture plan\n"
    "- [ ] w9dead: finish the lane item that is demonstrably still open\n"
    "- [ ] w9alive: something else entirely\n"
    "- [x] w9dead: a closed item that must never count\n"
)
PY
}

start_broker() {
  cleanup
  # Remove the port file FIRST. Without this the wait loop below sees the PREVIOUS
  # case's still-non-empty file, breaks immediately, and hands back a port whose
  # server has just been killed — an intermittent "connection refused" that looks
  # like the instrument failing when it is the harness racing itself.
  rm -f "$ROOT/port"
  "$PY" "$ROOT/broker.py" "$ROOT/fix/panes.json" > "$ROOT/port" 2>/dev/null &
  SRV_PID=$!
  for _ in $(seq 1 100); do [ -s "$ROOT/port" ] && break; sleep 0.1; done
  PORT="$(cat "$ROOT/port" 2>/dev/null)"
  [ -n "$PORT" ] || { echo "FAIL  stub broker never bound"; exit 1; }
  # Prove it actually answers before any case depends on it, so a real instrument
  # failure can never be confused with a harness that is not up yet.
  for _ in $(seq 1 50); do
    curl -fsS --max-time 1 "http://127.0.0.1:$PORT/panes" >/dev/null 2>&1 && return 0
    sleep 0.1
  done
  echo "FAIL  stub broker bound on $PORT but never answered"; exit 1
}

# run <script> -> prints "exit|detail", verdict JSON left at $ROOT/out/<slug>.json
run_i1() {
  rm -f "$ROOT/out/idle-vs-open-work.json"
  env NOSTROMO_REPORTS_DIR="$ROOT/fix" \
      NOSTROMO_INSTRUMENTS_DIR="$ROOT/out" \
      NOSTROMO_MASTER_PLAN="$ROOT/fix/PLAN.md" \
      OBSERVER_TERM_BROKER_URL="http://127.0.0.1:$PORT" \
      NOSTROMO_REVIEW_OBSERVER_TERM_DIR="$ROOT/term" \
      NOSTROMO_TICK_SKILL="${TICK_SKILL_OVERRIDE:-$REPO/.nostromo-review-agent/commands/tick.md}" \
      "$PY" "$1" >"$ROOT/out/run.log" 2>&1
  echo "$?"
}
detail() { "$PY" -c "import json;print(json.load(open('$ROOT/out/idle-vs-open-work.json'))['detail'])" 2>/dev/null; }
kinds()  { "$PY" -c "import json;print(','.join(f.get('kind','?') for f in json.load(open('$ROOT/out/idle-vs-open-work.json'))['findings']))" 2>/dev/null; }
# grep the verdict FILE, never `cat file | grep -q`: under pipefail that pipe fails whenever grep -q
# exits on its first match while cat is still writing (cat then dies of SIGPIPE, 141). On this box's
# uutils cat it did so 38 times in 300 on a 2.8 KB verdict, which failed a random "named" arm.
blob_has() { grep -q "$@" "$ROOT/out/idle-vs-open-work.json" 2>/dev/null; }

NEW="$REPO/bin/nostromo-instrument-idle-vs-open-work.py"

# ---- the PRE-FIX instrument, for a same-bytes before/after -------------------
# PINNED to the commit before the fix, deliberately NOT origin/main: once the fix
# merges, origin/main IS the fix and the comparison would flip from proof to noise
# (it did, immediately after #421 landed). A pin keeps the evidence reproducible
# for as long as the history exists. Override with NOSTROMO_I1_PREFIX_REF.
PREFIX_REF="${NOSTROMO_I1_PREFIX_REF:-d2fadb9^}"
OLD=""
if git -C "$REPO" show "$PREFIX_REF:bin/nostromo-instrument-idle-vs-open-work.py" \
     > "$ROOT/old/nostromo-instrument-idle-vs-open-work.py" 2>/dev/null \
   && git -C "$REPO" show "$PREFIX_REF:bin/nostromo-instrument-lib.py" \
     > "$ROOT/old/nostromo-instrument-lib.py" 2>/dev/null; then
  # Teeth: confirm the pin really is the PRE-fix code. A pin that silently drifted
  # onto a fixed copy would report "before/after did not flip" and read as a
  # regression in the fix, when the only thing wrong is the ref.
  if grep -qF 'IDLE_CATEGORIES = {"done", "idle_prompt"}' \
       "$ROOT/old/nostromo-instrument-idle-vs-open-work.py"; then
    OLD="$ROOT/old/nostromo-instrument-idle-vs-open-work.py"
  else
    echo "NOTE  $PREFIX_REF does not carry the pre-fix code — before/after skipped"
  fi
else
  echo "NOTE  $PREFIX_REF unavailable (shallow clone?) — before/after skipped"
fi

# ============================================================ CASE 1: junk stamp
# A category the controller invented. Must be NAMED and must FAIL.
write_fixture "cap_killed_turn" 12000
start_broker
rc="$(run_i1 "$NEW")"
d="$(detail)"; k="$(kinds)"
if [ "$rc" = 1 ] && printf '%s' "$k" | grep -q unknown_category; then
  ok "junk category -> FAIL (exit 1), finding kinds: $k"
else bad "junk category -> exit $rc kinds='$k' detail='$d'"; fi
if blob_has -F 'cap_killed_turn'; then
  ok "the invented category is NAMED in the verdict"
else bad "verdict does not name the invented category"; fi
if printf '%s' "$d" | grep -q 'off-vocabulary'; then
  ok "detail line reports the off-vocabulary count, not bare coverage"
else bad "detail line still claims coverage: $d"; fi
if [ -n "$OLD" ]; then
  rco="$(run_i1 "$OLD")"; do_="$(detail)"
  if [ "$rco" = 0 ]; then ok "PRE-FIX passed the same bytes: \"$do_\""
  else bad "pre-fix did not pass (exit $rco) — before/after is not a clean flip"; fi
fi

# ============================================================ CASE 2: dead pane
# A VALID category (`error`) on a pane the broker says has been dead for hours.
write_fixture "error" 13682
start_broker
rc="$(run_i1 "$NEW")"
d="$(detail)"; k="$(kinds)"
if [ "$rc" = 1 ] && printf '%s' "$k" | grep -q idle_with_open_work; then
  ok "dead pane stamped 'error' -> FAIL (exit 1), kinds: $k"
else bad "dead 'error' pane -> exit $rc kinds='$k' detail='$d'"; fi
if blob_has '"idle_min": 228'; then
  ok "the finding carries the broker's real idleness (228 min)"
else bad "finding lacks the measured idle time"; fi
if [ -n "$OLD" ]; then
  rco="$(run_i1 "$OLD")"; do_="$(detail)"
  if [ "$rco" = 0 ]; then ok "PRE-FIX passed the same dead pane: \"$do_\""
  else bad "pre-fix did not pass (exit $rco)"; fi
fi

# ============================================================ CASE 3: true green
# Nothing wrong: the pane is working and barely idle. Must PASS, or the two cases
# above prove nothing (a check that always fails is not a check).
write_fixture "busy_progressing" 30
start_broker
rc="$(run_i1 "$NEW")"
if [ "$rc" = 0 ]; then ok "healthy fleet -> PASS (exit 0): $(detail)"
else bad "healthy fleet -> exit $rc: $(detail)"; fi

# ============================================================ CASE 4: closed items
# `done` on a long-idle pane whose items are all CLOSED is a genuine pass
# (DIRECTIVE #0) — the instrument must not fire merely on idleness.
write_fixture "done" 13682
"$PY" -c "
import pathlib
p=pathlib.Path('$ROOT/fix/PLAN.md')
p.write_text('# fixture plan\n- [x] w9dead: everything of mine is finished\n- [ ] w9alive: not mine\n')
"
start_broker
rc="$(run_i1 "$NEW")"
if [ "$rc" = 0 ]; then ok "idle but all own items closed -> PASS (correct, DIRECTIVE #0)"
else bad "fired on a pane with no open items of its own -> exit $rc: $(detail)"; fi

# ============================================================ CASE 5: no vocabulary
# The vocabulary itself unreadable must be VACUOUS (exit 2): with no vocabulary,
# "unrecognised" cannot be distinguished from "working".
write_fixture "error" 13682
start_broker
rc="$(TICK_SKILL_OVERRIDE="$ROOT/no-such-tick.md" run_i1 "$NEW")"
if [ "$rc" = 2 ]; then ok "unreadable vocabulary -> VACUOUS (exit 2)"
else bad "unreadable vocabulary -> exit $rc (expected 2)"; fi
# Do NOT let that override leak into the cases below. `VAR=x rc=$(...)` is a plain
# assignment, not a command prefix, so it would persist for the rest of the script
# and every later case would go vacuous on a missing tick.md — passing or failing
# for a reason that has nothing to do with what it claims to test.
unset TICK_SKILL_OVERRIDE
if [ -z "${TICK_SKILL_OVERRIDE:-}" ]
then ok "vocabulary override did not leak into later cases"
else bad "TICK_SKILL_OVERRIDE leaked"; fi

# ================================================== I14: the vocabulary guard
# NOSTROMO_I14_UNDER_TEST points the I14 arms at another copy of the instrument (e.g. the
# origin/main one, saved beside a copy of nostromo-instrument-lib.py) for a same-bytes
# before/after. Default: this tree's.
I14="${NOSTROMO_I14_UNDER_TEST:-$REPO/bin/nostromo-instrument-category-vocabulary.py}"
LOGDIR="$ROOT/vocab"; mkdir -p "$LOGDIR"
NOW="$($PY -c 'import datetime;print(datetime.datetime.now(datetime.timezone.utc).isoformat())')"

# A fixture row must be a VALID row, or every arm built on it reports the fixture's
# own defects. `master_plan_sha` is mandatory per tick.md, so it belongs here: when
# the provenance assertion was added, the green control went red on its own fixture
# rather than on anything under test.
write_log() {  # $@ = category values, one row each
  : > "$LOGDIR/orchestrator-2026-09-07.jsonl"
  for c in "$@"; do
    "$PY" -c "
import json,sys
print(json.dumps({'ts':'$NOW','tick':'t1','pane_id':'p1','label':'w9',
                  'category':sys.argv[1],'action':'none',
                  'master_plan_sha':'0123456789ab','screen_hash':'abcdef0123456789',
                  'reasoning_summary':'fixture'}))" "$c" >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
  done
}

# write_rows '<json patch>' ... — one row per patch, each merged over a VALID row.
write_rows() {
  : > "$LOGDIR/orchestrator-2026-09-07.jsonl"
  for patch in "$@"; do
    "$PY" -c "
import json,sys
row={'ts':'$NOW','tick':'t1','pane_id':'p1','label':'w9','category':'idle_prompt',
     'action':'none','tick_bias_applied':'none','master_plan_sha':'0123456789ab',
     'screen_hash':'abcdef0123456789','reasoning_summary':'fixture'}
patch=json.loads(sys.argv[1])
for k,v in patch.items():
    if v is None: row.pop(k,None)      # None means ABSENT
    else: row[k]=v
print(json.dumps(row))" "$patch" >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
  done
}
i14_has() { grep -qF "$1" "$ROOT/out/category-vocabulary.json" 2>/dev/null; }
run_i14() {
  rm -f "$ROOT/out/category-vocabulary.json"
  env NOSTROMO_REPORTS_DIR="$LOGDIR" NOSTROMO_INSTRUMENTS_DIR="$ROOT/out" \
      NOSTROMO_TICK_SKILL="${TICK_SKILL_OVERRIDE:-$REPO/.nostromo-review-agent/commands/tick.md}" \
      "$PY" "$I14" >"$ROOT/out/i14.log" 2>&1
  echo "$?"
}
v_detail() { "$PY" -c "import json;print(json.load(open('$ROOT/out/category-vocabulary.json'))['detail'])" 2>/dev/null; }

# green control FIRST: a check that always fails proves nothing
write_log idle_prompt 'done' busy_progressing error
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "I14 all-valid log -> PASS (exit 0)"
else bad "I14 flagged a valid log -> exit $rc: $(v_detail)"; fi

write_log idle_prompt cap_killed_turn 'done'
rc="$(run_i14)"
if [ "$rc" = 1 ] && grep -qF 'cap_killed_turn' "$ROOT/out/category-vocabulary.json"; then
  ok "I14 invented category -> FAIL, named: $(v_detail)"
else bad "I14 missed the invented category -> exit $rc: $(v_detail)"; fi

# a REAL category with an arrow glued on: looks right, defeats equality
write_log idle_prompt 'busy_stuck→redirected'
rc="$(run_i14)"
if [ "$rc" = 1 ] && grep -qF 'busy_stuck' "$ROOT/out/category-vocabulary.json"; then
  ok "I14 mangled variant of a real category -> FAIL (not silently accepted)"
else bad "I14 accepted a mangled category -> exit $rc: $(v_detail)"; fi

# ---- the 2026-09-07 t347 tick: THREE violations, one field each -------------
# Only `category` had a check. `action` had none, and `master_plan_sha` was
# absent on every row of that tick. A row stamped with an invented action drops
# out of any action-based analysis while still counting toward its denominators
# — the same defect that made this instrument necessary, one field over.

write_rows '{"action":"hold"}' '{"action":"none"}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "off_vocabulary_action"'; then
  ok "I14 off-vocabulary ACTION -> FAIL, named: $(v_detail)"
else bad "I14 missed the invented action -> exit $rc: $(v_detail)"; fi

# GENERICITY: the vocabularies are read from the contract, not hardcoded. If
# `action` had been special-cased, this second field would be just as unguarded
# as `action` was — the gap re-created rather than closed.
write_rows '{"tick_bias_applied":"invented-bias"}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "off_vocabulary_tick_bias_applied"'; then
  ok "I14 off-vocabulary TICK_BIAS_APPLIED -> FAIL (vocabularies are generic)"
else bad "I14 missed tick_bias_applied -> exit $rc: $(v_detail)"; fi

# PROVENANCE: absent and empty are DIFFERENT defects and must report differently.
write_rows '{"master_plan_sha":null}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "provenance_absent"'; then
  ok "I14 master_plan_sha ABSENT -> FAIL (provenance_absent)"
else bad "I14 missed an absent master_plan_sha -> exit $rc: $(v_detail)"; fi

# The dangerous one: `""` satisfies any `field in row` test.
write_rows '{"master_plan_sha":""}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "provenance_empty"'; then
  ok "I14 master_plan_sha EMPTY -> FAIL (provenance_empty, distinct kind)"
else bad "I14 missed an EMPTY master_plan_sha -> exit $rc: $(v_detail)"; fi

# ...and prove the two are not collapsed into one verdict.
write_rows '{"master_plan_sha":null}'
run_i14 >/dev/null
if i14_has '"kind": "provenance_empty"'; then
  bad "absent row reported as EMPTY — the two defects are collapsed"
else ok "absent is NOT reported as empty (the distinction is real)"; fi

# screen_hash is CONDITIONAL — "present whenever a screen was read" — so absence
# is legitimate and emptiness is not. A check that flagged both would fire on 90
# legitimate rows in the live log and be switched off.
write_rows '{"screen_hash":""}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"field": "screen_hash"'; then
  ok "I14 EMPTY screen_hash -> FAIL"
else bad "I14 missed an empty screen_hash -> exit $rc: $(v_detail)"; fi

write_rows '{"screen_hash":null}'
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "MUST-NOT-FLAG: absent screen_hash is legitimate"
else bad "I14 flagged an absent screen_hash -> exit $rc: $(v_detail)"; fi

# A row that is valid in every field must PASS, or none of the above proves anything.
write_rows '{}' '{"action":"send_input"}' '{"category":"done","action":"escalate"}'
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "fully valid rows -> PASS: $(v_detail)"
else bad "I14 flagged a fully valid row -> exit $rc: $(v_detail)"; fi

# GLUED FIELDS — the 2026-08-09 defect, both shapes. 0 across all 1858 live rows,
# so this is preventive; the arm exists so it stays that way.
write_rows '{"label":"4d7ba0a6-dc2c-4835-a81d-120493baafc3 w3"}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "glued_field"'; then
  ok "I14 glued pane_id+label (uuid in label) -> FAIL"
else bad "I14 missed a glued label -> exit $rc: $(v_detail)"; fi

write_rows '{"pane_id":"01a07700-5e33-76f2-8109-9385d67c940f-w3"}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "glued_field"'; then
  ok "I14 glued the other way (uuid+suffix in pane_id) -> FAIL"
else bad "I14 missed a glued pane_id -> exit $rc: $(v_detail)"; fi

# MUST-NOT-FLAG: pane_id='controller' is legitimate on 18 live rows. A rule that
# demanded a uuid would fire on every one and be switched off.
write_rows '{"pane_id":"controller","label":"controller"}'
rc="$(run_i14)"
if i14_has '"kind": "glued_field"'; then
  bad "I14 flagged pane_id='controller' as glued — that rule would cry wolf"
else ok "MUST-NOT-FLAG: pane_id='controller' is not a glued field"; fi

# The CONTRACT itself unreadable is VACUOUS: with no contract every value is
# trivially valid, which is a manufactured pass.
write_rows '{"action":"hold"}'
rc="$(TICK_SKILL_OVERRIDE="$ROOT/no-such-tick.md" run_i14)"
if [ "$rc" = 2 ]; then ok "unreadable row contract -> VACUOUS (exit 2)"
else bad "unreadable contract -> exit $rc (expected 2)"; fi

# ---- CORRECTION ROWS (adversary panel wf_41fb94dc-5f6 critic #10) ------------
# The decision log is append-only, so a known-bad row can only be discharged by a
# LATER correction row naming it. Without that, two live bad rows held I14 red for
# 24 h and a NEW violation could not change its exit status. Each arm below states
# the exit it expects; the discharge arms FAIL against an I14 without the rule.
append_raw() {  # $1 = one JSON line, appended verbatim (no merge over a valid row)
  printf '%s\n' "$1" >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
}
corr() {  # $1 ts named, $2 pane named, $3 reason
  "$PY" -c "
import json,sys
print(json.dumps({'row_type':'correction','ts':'$NOW','corrects':{'ts':sys.argv[1],'pane_id':sys.argv[2]},
                  'reason':sys.argv[3]}))" "$1" "$2" "$3"
}
GOODR="screen_hash was blank because this tick read no screen for that pane"

write_rows '{"screen_hash":""}'
append_raw "$(corr "$NOW" p1 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 0 ] && v_detail | grep -q 'discharged by correction rows'; then
  ok "CORR: a later correction row discharges the bad row -> PASS, counted: $(v_detail)"
else bad "CORR: correction did not discharge -> exit $rc: $(v_detail)"; fi

write_rows '{"screen_hash":""}'
append_raw "$(corr "$NOW" p1 "blank hash")"
rc="$(run_i14)"
if [ "$rc" = 1 ] && v_detail | grep -q 'correction row(s) not honoured'; then
  ok "CORR-NV: a correction with a reason under 20 chars discharges nothing -> FAIL, and says so"
else bad "CORR-NV: short-reason correction -> exit $rc: $(v_detail)"; fi

write_rows '{"screen_hash":""}'
append_raw "$(corr "$NOW" p2 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 1 ]; then ok "CORR-NV: a correction naming ANOTHER pane discharges nothing -> FAIL"
else bad "CORR-NV: wrong-pane correction -> exit $rc: $(v_detail)"; fi

: > "$LOGDIR/orchestrator-2026-09-07.jsonl"
append_raw "$(corr "$NOW" p1 "$GOODR")"
"$PY" -c "
import json;print(json.dumps({'ts':'$NOW','tick':'t1','pane_id':'p1','label':'w9','category':'idle_prompt',
  'action':'none','tick_bias_applied':'none','master_plan_sha':'0123456789ab','screen_hash':'',
  'reasoning_summary':'fixture'}))" >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
rc="$(run_i14)"
if [ "$rc" = 1 ]; then ok "CORR-NV: a correction written BEFORE the row it names discharges nothing -> FAIL"
else bad "CORR-NV: earlier correction -> exit $rc: $(v_detail)"; fi

# The point of the rule: a corrected old row must no longer mask a NEW violation.
write_rows '{"screen_hash":""}' '{"pane_id":"p2","label":"w8","action":"hold"}'
append_raw "$(corr "$NOW" p1 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "off_vocabulary_action"' && ! i14_has '"kind": "provenance_empty"' \
   && v_detail | grep -q 'discharged by correction rows'; then
  ok "CORR: corrected row discharged, the NEW violation still FAILs on its own: $(v_detail)"
else bad "CORR: new violation beside a corrected row -> exit $rc: $(v_detail)"; fi

# A correction written to the second, without the offset, still names the row.
write_rows '{"screen_hash":""}'
append_raw "$(corr "${NOW:0:19}" w9 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "CORR: a seconds-precision ts naming the row by label discharges it"
else bad "CORR: seconds-precision correction -> exit $rc: $(v_detail)"; fi

# The shape the controller already appends in the live log: a full decision row with
# row_type=correction, corrects_row_ts, its OWN pane_id, and the why in reasoning_summary.
write_rows '{"screen_hash":""}'
"$PY" -c "
import json;print(json.dumps({'ts':'$NOW','tick':'t2','pane_id':'p1','label':'w9','category':'idle_prompt',
  'action':'none','tick_bias_applied':'none','master_plan_sha':'0123456789ab','screen_read':False,
  'row_type':'correction','corrects_row_ts':'$NOW',
  'reasoning_summary':'Correction, appended rather than edited: that row read no screen'}))" \
  >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
rc="$(run_i14)"
if [ "$rc" = 0 ] && v_detail | grep -q 'discharged by correction rows'; then
  ok "CORR: the controller's existing correction shape (corrects_row_ts + own pane_id) is honoured"
else bad "CORR: live correction shape -> exit $rc: $(v_detail)"; fi

# The live shape: two panes' rows at one ts. One correction discharges only its own row.
write_rows '{"screen_hash":""}' '{"pane_id":"p2","label":"w8","screen_hash":""}'
append_raw "$(corr "$NOW" p1 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 1 ]; then ok "CORR-NV: two bad rows, one correction -> still FAIL (the other row is uncorrected)"
else bad "CORR-NV: one of two corrected -> exit $rc: $(v_detail)"; fi
append_raw "$(corr "$NOW" p2 "$GOODR")"
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "CORR: both rows corrected -> PASS: $(v_detail)"
else bad "CORR: both corrected -> exit $rc: $(v_detail)"; fi

# rows present but none categorised: unmeasurable, must be VACUOUS not green
: > "$LOGDIR/orchestrator-2026-09-07.jsonl"
"$PY" -c "
import json;print(json.dumps({'ts':'$NOW','tick':'t1','action':'none'}))" \
  >> "$LOGDIR/orchestrator-2026-09-07.jsonl"
rc="$(run_i14)"
if [ "$rc" = 2 ]; then ok "I14 rows with no category -> VACUOUS (exit 2), not a pass"
else bad "I14 uncategorised log -> exit $rc (expected 2)"; fi

# SCREEN-DELTA WITHOUT A SCREEN (panel wf_82abaae7-689 V7): a row claiming a screen delta
# must carry the screen hash it compared. RED first, then two GREEN controls.
write_rows '{"screen_delta_from_last":true,"screen_hash":null}'
rc="$(run_i14)"
if [ "$rc" = 1 ] && i14_has '"kind": "provenance_without_screen_hash"'; then
  ok "I14 screen_delta_from_last=true with NO screen_hash -> FAIL (provenance_without_screen_hash)"
else bad "I14 missed a screen-delta claim with no screen hash -> exit $rc: $(v_detail)"; fi

write_rows '{"screen_delta_from_last":true}'
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "I14 screen_delta_from_last=true WITH a screen_hash -> PASS"
else bad "I14 flagged a screen-delta claim that carries its hash -> exit $rc: $(v_detail)"; fi

write_rows '{"screen_delta_from_last":false,"screen_hash":null,"screen_read":false}'
rc="$(run_i14)"
if [ "$rc" = 0 ]; then ok "I14 headless row (screen_read=false, no delta claim, no hash) -> PASS"
else bad "I14 flagged an honest headless row -> exit $rc: $(v_detail)"; fi

echo "---- pass=$PASS fail=$FAIL"
[ "$FAIL" = 0 ]
