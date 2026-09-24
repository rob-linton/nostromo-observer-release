#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-escalation-lifecycle-proof.sh — prove I10 and the close CLI can FAIL.
#
# I10 went red for months and the red became background noise. Before anyone trusts the new
# green, each of these must be shown to work in the failing direction too:
#
#   an UNATTENDED aged row must FAIL
#   a PROPERLY CLOSED one must NOT
#   a row closed with an EMPTY REASON must FAIL (a closure with no reason closes nothing)
#   ZERO rows is NOT a pass — it means the input dried up or the path moved
#   a CLOSURE MARKER must never be aged as if it were an escalation
#   an earlier instance SUPERSEDED by a later one must not be counted N times
#
# Fixtures only, in a temp dir. The live escalations log is read for a hash and asserted
# byte-identical at the end. Exit codes are captured with $? DIRECTLY — never through a
# pipe, which reports the pipe's status.
#
# Usage: bash /home/reviewer/src/cso-w6/bin/nostromo-escalation-lifecycle-proof.sh

set -uo pipefail

# The tree this script lives in — NOT a hardcoded clone. It was pinned to
# /home/reviewer/src/cso-w6, so every arm graded THAT clone's copy of the
# instrument rather than the committed one. A fix landed on main could not turn
# this proof green, and a green here said nothing about what ships. Found
# 2026-09-07 when three new arms failed against an instrument that passed the
# same fixtures when run directly — the harness was measuring a different
# artifact, which is the defect class this whole family exists to catch.
REPO="${NOSTROMO_PROOF_REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
I10="$REPO/bin/nostromo-instrument-escalation-aging.py"
CLOSE="$REPO/bin/nostromo-escalation-close.py"
LIVE=/home/reviewer/src/nostromo-observer/reports/orchestrator/escalations.jsonl

PASS=0; FAIL=0; SKIP=0
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL + 1)); }
c_skip() { printf '  \033[33mSKIP\033[0m  %s\n' "$1"; SKIP=$((SKIP + 1)); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
LIVE_SHA="$(sha256sum "$LIVE" 2>/dev/null | awk '{print $1}')"

# A fixture reports dir with an escalations.jsonl built from the lines given on stdin.
fixture() {
  local d="$TMP/$1"; shift
  rm -rf "$d"; mkdir -p "$d/instruments"
  cat > "$d/escalations.jsonl"
  printf '%s' "$d"
}

old_ts() { python3 -c "
import datetime,sys
print((datetime.datetime.now().astimezone()-datetime.timedelta(hours=float(sys.argv[1]))).isoformat(timespec='seconds'))
" "$1"; }

# $1 label · $2 dir · $3 expected exit · $4 substring required in output ('' to skip)
run_i10() {
  local label="$1" dir="$2" want="$3" needle="${4:-}" out rc
  out="$TMP/out.txt"
  # These proofs pin the close VOCABULARY and lifecycle, whose `resolved` fixtures cite a PR #999
  # that does not exist. Since C0/C1 (adversary panel wf_0139ed28-138) a resolved close stamped
  # after the cutoffs needs a real, linked artifact, so the proofs run with both cutoffs in the far
  # future (the rules a pre-cutoff close is judged by). The C0/C1 rules have their own RED/GREEN
  # arms in the escalation-aging and close-without-fix selftests.
  NOSTROMO_REPORTS_DIR="$dir" NOSTROMO_INSTRUMENTS_DIR="$dir/instruments" \
  NOSTROMO_I10_BACKING_SINCE=2999-01-01T00:00:00Z NOSTROMO_I8_LINK_SINCE=2999-01-01T00:00:00Z \
    python3 "$I10" > "$out" 2>&1
  rc=$?                                    # measured DIRECTLY
  if [ "$rc" -ne "$want" ]; then
    c_bad "$label — expected exit $want, got $rc"
    sed 's/^/        │ /' "$out" | head -4
    return
  fi
  if [ -n "$needle" ] && [ "$(grep -cF -- "$needle" "$out")" -eq 0 ]; then
    c_bad "$label — exit $rc as expected, but output never says '$needle'"
    sed 's/^/        │ /' "$out" | head -4
    return
  fi
  c_ok "$label -> exit $rc"
  c_info "$(head -1 "$out" | cut -c1-160)"
}

AGED="$(old_ts 9)"
RECENT="$(old_ts 0.2)"

hdr "PROOF 1 — an UNATTENDED aged row must FAIL"
D="$(fixture unattended <<EOF
{"ts":"$AGED","pane_id":"p1","label":"w9","reason":"a_real_problem","screen_excerpt":"something needs attention"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
run_i10 "one aged, unattended row" "$D" 1 "a_real_problem"

hdr "PROOF 2 — a PROPERLY CLOSED row must NOT fail"
D="$(fixture closed <<EOF
{"ts":"$AGED","pane_id":"p1","label":"w9","reason":"a_real_problem","screen_excerpt":"something needs attention"}
{"ts":"$RECENT","label":"resolution","reason":"resolved:a_real_problem","closes":"a_real_problem","state":"resolved","close_reason":"fixed by PR #999, verified on main","by":"w6","closed_at":"$RECENT"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
run_i10 "the same row, properly closed" "$D" 0 ""

hdr "PROOF 3 — a closure with an EMPTY REASON closes nothing"
D="$(fixture emptyreason <<EOF
{"ts":"$AGED","pane_id":"p1","label":"w9","reason":"a_real_problem","screen_excerpt":"something needs attention"}
{"ts":"$RECENT","label":"resolution","reason":"resolved:a_real_problem","closes":"a_real_problem","state":"stood_down","close_reason":"","by":"w6","closed_at":"$RECENT"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
run_i10 "closed with an empty reason" "$D" 1 "a_real_problem"
D="$(fixture blankreason <<EOF
{"ts":"$AGED","pane_id":"p1","label":"w9","reason":"a_real_problem","screen_excerpt":"needs attention"}
{"ts":"$RECENT","label":"resolution","reason":"resolved:a_real_problem","closes":"a_real_problem","state":"stood_down","close_reason":"   ","by":"w6","closed_at":"$RECENT"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
run_i10 "closed with a whitespace-only reason" "$D" 1 "a_real_problem"

hdr "PROOF 3b — a plausible VARIANT of the close vocabulary must be ACCEPTED"
# THE ARM THAT WOULD HAVE CAUGHT IT, and the one most likely to be written backwards.
# Proving the CANONICAL spelling closes is nearly free and proves almost nothing: the
# defect is never that the canonical form was rejected. On 2026-09-07 w3 stood down a
# gate escalation with full cited evidence, writing `reason: "stand_down"` (underscore)
# and pointing at the original from a field named `resolves`. The reader accepted only
# "stand down" and {resolved, resolved_at, resolution}, so a good-faith close was
# invisible over one underscore and two letters, and I10 aged it to 9 hours.
# Each arm below FAILS if the variant is REJECTED.
# Each stand-down carries a close_reason: since #752 a reason-less closure written after
# LEGACY_CLOSE_CUTOFF closes nothing, and since C5 a stand-down (a decision close) must say why
# in >= 40 characters. These arms test the VOCABULARY, not those rules.
D="$(fixture v_underscore <<EOF
{"ts":"$AGED","label":"w9","reason":"gate_measures_wrong_artifact","screen_excerpt":"the gate measures the wrong artifact"}
{"ts":"$RECENT","label":"w9","reason":"stand_down","resolves":"gate_measures_wrong_artifact (raised $AGED)","screen_excerpt":"STAND DOWN - already fixed on origin/main, verified not assumed.","close_reason":"already fixed on origin/main, verified not assumed"}
EOF
)"
run_i10 "reason=stand_down + resolves: (the w3 row, verbatim shape)" "$D" 0

D="$(fixture v_hyphen <<EOF
{"ts":"$AGED","label":"w9","reason":"gate_measures_wrong_artifact","screen_excerpt":"the gate measures the wrong artifact"}
{"ts":"$RECENT","label":"w9","reason":"stand-down","resolves":"gate_measures_wrong_artifact","screen_excerpt":"stand-down, fixed upstream","close_reason":"fixed upstream in the gate's own repo, verified on main"}
EOF
)"
run_i10 "reason=stand-down (hyphen) is accepted" "$D" 0

D="$(fixture v_spaced <<EOF
{"ts":"$AGED","label":"w9","reason":"gate_measures_wrong_artifact","screen_excerpt":"the gate measures the wrong artifact"}
{"ts":"$RECENT","label":"w9","reason":"Stand Down","resolution":"gate_measures_wrong_artifact","screen_excerpt":"Stand Down, fixed upstream","close_reason":"fixed upstream in the gate's own repo, verified on main"}
EOF
)"
run_i10 "reason='Stand Down' + resolution: field is accepted" "$D" 0

# REGRESSION GUARD for a defect introduced BY this fix: a first cut used the stem
# "resolv", and `resolution` is resolu-tion — it does not start with "resolv". That
# silently dropped a field the literal tuple had always covered, and four stand-down
# rows were aged as open escalations. Visible only because the finding count went 1 -> 4.
D="$(fixture v_resolution_field <<EOF
{"ts":"$AGED","label":"w9","reason":"5h_usage_cap","screen_excerpt":"the cap was hit"}
{"ts":"$RECENT","label":"w9","reason":"5h_usage_cap","resolution":"stood_down","screen_excerpt":"STOOD DOWN: the window reset.","close_reason":"the 5h window reset and every lane resumed on its own"}
EOF
)"
run_i10 "field 'resolution' still closes (the resolv/resolu stem trap)" "$D" 0

D="$(fixture v_resolved_at <<EOF
{"ts":"$AGED","label":"w9","reason":"some_condition","screen_excerpt":"a condition"}
{"ts":"$RECENT","label":"w9","reason":"some_condition","resolved_at":"$RECENT","screen_excerpt":"closed out"}
EOF
)"
run_i10 "field 'resolved_at' still closes" "$D" 0

hdr "PROOF 3c — a word that CONTAINS a marker must NOT close it"
# The other half of accepting variants: a bare substring test reads `unresolved` as
# `resolved` and closes an escalation that says the exact opposite. Widening what
# counts as a close is only safe if the boundary is tightened at the same time.
# Asserted on the matcher DIRECTLY, not through a fixture. A same-key later row is
# SUPERSEDED before any marker is consulted, so a fixture can never distinguish
# "the boundary held" from "supersession got there first" — it would pass either
# way, which is a arm that proves nothing.
if python3 - "$I10" <<'PYEOF'
import importlib.util, sys
spec = importlib.util.spec_from_file_location("i10", sys.argv[1])
m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
assert m._has_marker("stand_down", m.RESOLVED_MARKERS), "stand_down must be accepted"
assert m._has_marker("stand-down", m.RESOLVED_MARKERS), "stand-down must be accepted"
assert m._has_marker("STOOD DOWN: fixed", m.RESOLVED_MARKERS), "stood down must be accepted"
assert not m._has_marker("this remains unresolved", m.RESOLVED_MARKERS), \
    "'unresolved' must NOT read as 'resolved'"
assert not m._has_marker("nothing to see", m.RESOLVED_MARKERS), "no marker, no close"
PYEOF
then c_ok "matcher: variants accepted, 'unresolved' rejected"
else c_bad "matcher boundary/variant assertions failed"; fi

hdr "PROOF 4 — ZERO rows is NOT a pass (the input dried up)"
D="$(fixture empty </dev/null)"
run_i10 "an empty escalations log" "$D" 2 "0 escalation rows"
rm -f "$TMP/missing/escalations.jsonl" 2>/dev/null; mkdir -p "$TMP/missing/instruments"
run_i10 "no escalations log at all" "$TMP/missing" 2 ""

hdr "PROOF 5 — a CLOSURE MARKER is never aged as an escalation (the live false positive)"
# The exact shape found in the live log: a closure written under the WORKER's label, which
# the old exclusion (label=="resolution" only) missed, so it was aged as an open row.
# It carries a close_reason: without one this arm has failed since #752 (a reason-less closure
# after LEGACY_CLOSE_CUTOFF closes nothing), which hid the arm's real subject; since C5 a
# stand-down's reason must also be >= 40 characters.
D="$(fixture closuremarker <<EOF
{"ts":"$(old_ts 10)","pane_id":"p1","label":"w3","reason":"lost_bridge_functionality","screen_excerpt":"grid missing"}
{"ts":"$AGED","pane_id":"p1","label":"w3","reason":"resolved:lost_bridge_functionality","screen_excerpt":"STOOD DOWN on w3's verdict","close_reason":"w3 showed the grid was never lost, only collapsed by the fit-to-window pass"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
run_i10 "an aged closure marker under a worker label" "$D" 0 ""

hdr "PROOF 6 — a recurring kind counts ONCE, not once per instance"
D="$(fixture recurring <<EOF
{"ts":"$(old_ts 20)","pane_id":"c","label":"intent-ledger","reason":"ledger_verdict","screen_excerpt":"verdict 1"}
{"ts":"$(old_ts 14)","pane_id":"c","label":"intent-ledger","reason":"ledger_verdict","screen_excerpt":"verdict 2"}
{"ts":"$(old_ts 9)","pane_id":"c","label":"intent-ledger","reason":"ledger_verdict","screen_excerpt":"verdict 3"}
{"ts":"$RECENT","pane_id":"p1","label":"w9","reason":"unrelated_recent","screen_excerpt":"fresh"}
EOF
)"
out="$TMP/rec.txt"
NOSTROMO_REPORTS_DIR="$D" NOSTROMO_INSTRUMENTS_DIR="$D/instruments" python3 "$I10" > "$out" 2>&1
rc=$?
n="$(grep -c '^    - ' "$out")"
if [ "$rc" -eq 1 ] && [ "$n" -eq 1 ]; then
  c_ok "three instances of one live condition -> exit $rc with $n finding, not 3"
  c_info "$(head -1 "$out" | cut -c1-160)"
else
  c_bad "expected exit 1 with exactly 1 finding, got exit $rc with $n"
  sed 's/^/        │ /' "$out" | head -4
fi

hdr "PROOF 7 — the close CLI refuses an unreasoned closure"
cp "$TMP/unattended/escalations.jsonl" "$TMP/cli.jsonl"
before="$(sha256sum "$TMP/cli.jsonl" | awk '{print $1}')"
python3 "$CLOSE" --file "$TMP/cli.jsonl" --match a_real_problem --state stood_down --reason "" > "$TMP/c1.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "empty --reason -> exit $rc (refused)" || c_bad "empty --reason gave exit $rc, expected 2"
python3 "$CLOSE" --file "$TMP/cli.jsonl" --match a_real_problem --state stood_down --reason "ok" > "$TMP/c2.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "a placeholder --reason -> exit $rc (refused)" || c_bad "placeholder --reason gave exit $rc, expected 2"
python3 "$CLOSE" --file "$TMP/cli.jsonl" --match no_such_escalation --state resolved --reason "this does not exist anywhere" > "$TMP/c3.txt" 2>&1
rc=$?
[ "$rc" -eq 1 ] && c_ok "a reason that matches nothing -> exit $rc" || c_bad "no-match gave exit $rc, expected 1"
after="$(sha256sum "$TMP/cli.jsonl" | awk '{print $1}')"
[ "$before" = "$after" ] && c_ok "and none of the refusals wrote anything" || c_bad "a refused close MODIFIED the log"

hdr "PROOF 8 — the CLI closes, and I10 then goes green"
python3 "$CLOSE" --file "$TMP/cli.jsonl" --match a_real_problem --state resolved \
  --reason "fixed in PR #999; verified against main" --by proof > "$TMP/c4.txt" 2>&1
rc=$?
[ "$rc" -eq 0 ] && c_ok "a properly reasoned close -> exit $rc" || { c_bad "close gave exit $rc"; sed 's/^/        │ /' "$TMP/c4.txt" | head -4; }
D="$TMP/cliclosed"; mkdir -p "$D/instruments"; cp "$TMP/cli.jsonl" "$D/escalations.jsonl"
run_i10 "I10 after the CLI closed it" "$D" 0 ""

hdr "PROOF 9 — a NEWER-SHAPE row (id/finding) must be closable by the CLI"
# The live log holds two row shapes. The legacy one is keyed by `reason`; the newer one by
# `id`, with the prose in `finding`. The CLI read only `reason`, so every newer-shape row was
# unclosable by the one tool that closes rows — it exited 1 and offered `''` as an open
# "reason", because an id-shaped row's reason IS the empty string. Measured 2026-09-07 on
# `this-ship-never-docked-to-console`. This arm fails RED against that CLI.
D9="$(fixture newshape <<EOF
{"ts": "$AGED", "id": "ship_never_docked", "severity": "high", "finding": "the console has never paired with this ship", "evidence": "GET /pairing -> clients:[] codes:[]", "owner": "operator", "status": "open"}
EOF
)"
cp "$D9/escalations.jsonl" "$TMP/newshape.jsonl"
before9="$(sha256sum "$TMP/newshape.jsonl" | awk '{print $1}')"

python3 "$CLOSE" --file "$TMP/newshape.jsonl" --match no_such_identifier_at_all --state resolved   --reason "this identifier is not in the fixture at all" > "$TMP/c9a.txt" 2>&1
rc=$?
[ "$rc" -eq 1 ] && c_ok "an identifier that matches nothing -> exit $rc"                 || c_bad "no-match gave exit $rc, expected 1"

python3 "$CLOSE" --file "$TMP/newshape.jsonl" --match ship_never_docked --state stood_down   --reason "operator directed us to use the already-docked ship instead" --by proof > "$TMP/c9b.txt" 2>&1
rc=$?
if [ "$rc" -eq 0 ]; then
  c_ok "the CLI matched an id-shaped row and closed it -> exit $rc"
else
  c_bad "the CLI could not close an id-shaped row (exit $rc) — it is reading only \`reason\`"
  sed 's/^/        │ /' "$TMP/c9b.txt" | head -5
fi

# The appended row must NAME the id it closes and carry a reason, or I10 will not honour it.
if [ "$(grep -cF '"closes": "ship_never_docked"' "$TMP/newshape.jsonl")" -ge 1 ] \
   && [ "$(grep -cF '"close_reason"' "$TMP/newshape.jsonl")" -ge 1 ]; then
  c_ok "the closure row names the id in \`closes\` and carries \`close_reason\`"
else
  c_bad "the closure row does not name the id it closes — I10 cannot pair it"
fi

# Non-vacuity: the write must have actually changed bytes. An unmutated file reports
# identically to a real pass, which is how a proof convinces itself it worked.
after9="$(sha256sum "$TMP/newshape.jsonl" | awk '{print $1}')"
[ "$before9" != "$after9" ] && c_ok "and the close actually wrote bytes" \
                            || c_bad "the log is byte-identical — nothing was written"

# END TO END, gated on a MECHANICAL CAPABILITY probe rather than an assumption. I10 can only
# honour this closure if its `_key` treats `id` as the escalation KIND; otherwise an
# id-shaped row keys as ("","") and the closure — which indexes under the id — pairs with
# nothing. A first cut probed "does I10 REPORT an open id-shaped row", which passes on an
# instrument that cannot key it (it reports the row as `(no label)`), so the gate opened on
# a tree that could never grade green. The capability actually shows in the finding's
# `label`: an instrument that keys by `id` names the row; a blind one prints `(no label)`.
# Probe THAT, and the arm starts grading by itself the moment the reader is fixed.
PROBE="$(fixture newshapeprobe <<EOF
{"ts": "$AGED", "id": "ship_never_docked", "severity": "high", "finding": "the console has never paired with this ship", "owner": "operator", "status": "open"}
EOF
)"
NOSTROMO_REPORTS_DIR="$PROBE" NOSTROMO_INSTRUMENTS_DIR="$PROBE/instruments" \
  python3 "$I10" > "$TMP/probe.txt" 2>&1
probe_rc=$?
# Read the VERDICT FILE, not stdout: the shared lib prints each finding cut to 220 chars, which
# ends inside `close_with`, before `label` — so a stdout grep skipped this arm on every tree,
# and the arm it gated is the one that would have caught an id-keyed row no close could reach.
if [ "$probe_rc" -eq 1 ] && [ "$(grep -cF '"label": "ship_never_docked"' "$PROBE/instruments/escalation-aging.json")" -ge 1 ]; then
  D9C="$TMP/newshapeclosed"; mkdir -p "$D9C/instruments"; cp "$TMP/newshape.jsonl" "$D9C/escalations.jsonl"
  run_i10 "I10 honours the CLI's close of an id-shaped row" "$D9C" 0 ""
else
  c_skip "I10 in this tree does not key rows by \`id\` — the end-to-end arm cannot be graded here"
  c_info "it reported the open id-shaped row as \`(no label)\` (exit $probe_rc), so its \`_key\`"
  c_info "still returns (\"\",\"\") for the newer shape and a closure naming the id pairs with"
  c_info "nothing. THE CLI HALF ABOVE IS PROVEN; the reader half needs \`_key\` to accept \`id\`."
  c_info "This arm grades itself automatically once that lands — it is gated, not disabled."
fi

hdr "PROOF 10 — id-shaped rows must not SILENCE each other"
# The defect this arm exists for, measured on the live log 2026-09-07: every id-shaped row
# keyed as ("",""), so they all shared ONE bucket. `resolution_of` scans later rows in the
# SAME group for a resolved-marker, and the aging pass reports per group — so ANY newer
# id-shaped row aged out every older one. Twelve distinct OPEN findings sat in that bucket
# and I10 reported ZERO, three of them CRITICAL and open 6.3 hours.
#
# The instrument got QUIETER the busier the log became, which is the worst possible
# direction for an alarm. These arms fail RED against a reader whose `_key` ignores `id`.
AGED10="$(old_ts 9)"; FRESH10="$(old_ts 0.1)"

D10="$(fixture silence <<EOF
{"ts": "$AGED10", "id": "ancient_finding", "finding": "open for nine hours", "severity": "critical", "status": "open"}
{"ts": "$FRESH10", "id": "unrelated_recent_finding", "finding": "filed six minutes ago", "severity": "high", "status": "open"}
EOF
)"
run_i10 "an aged finding is still seen beside a RECENT unrelated one" "$D10" 1 "ancient_finding"

# And N distinct aged findings must be N findings, not one. A single grouped line lets
# eleven of twelve vanish behind whichever one the instrument happened to name.
D10B="$(fixture silence_many <<EOF
{"ts": "$AGED10", "id": "finding_alpha", "finding": "a", "severity": "critical", "status": "open"}
{"ts": "$AGED10", "id": "finding_bravo", "finding": "b", "severity": "critical", "status": "open"}
{"ts": "$AGED10", "id": "finding_charlie", "finding": "c", "severity": "critical", "status": "open"}
EOF
)"
NOSTROMO_REPORTS_DIR="$D10B" NOSTROMO_INSTRUMENTS_DIR="$D10B/instruments"   python3 "$I10" > "$TMP/many.txt" 2>&1
rc=$?
n_named=$(grep -oE '"label": "finding_(alpha|bravo|charlie)"' "$TMP/many.txt" | sort -u | wc -l)
if [ "$rc" -eq 1 ] && [ "$n_named" -eq 3 ]; then
  c_ok "three distinct aged findings are named individually -> exit $rc, 3 named"
else
  c_bad "three distinct aged findings collapsed (exit $rc, only $n_named named by id)"
  sed 's/^/        │ /' "$TMP/many.txt" | head -4
fi

# The remedy must be USABLE. `--match ''` matches nothing, so an alarm that fires with it
# is only marginally better than one that cannot fire.
if [ "$(grep -cE "match 'finding_(alpha|bravo|charlie)'" "$TMP/many.txt")" -ge 1 ]; then
  c_ok "and each finding carries a \`--match\` that names the row"
else
  c_bad "the emitted remedy does not name the row — \`--match ''\` matches nothing"
fi

hdr "PROOF 11 — operator questions and criticals close only as operator_gated on a recorded OD"
# #846 made escalation-aging refuse a stand-down of a critical escalation or of an operator
# question (`opq:` id), and name operator_gated as the close to use. The CLI accepted only
# resolved | superseded | stood_down, so an aged operator question had no CLI close at all,
# and the CLI still wrote the stand-downs the gate refuses (tick-1905:close-cli-no-operator-gated).
PLAN11="$TMP/plan11.md"; printf '# plan\n| OD-99 | rotate the lab token | operator |\n' > "$PLAN11"
D11="$(fixture opq <<EOF
{"ts": "$AGED", "id": "opq:Q99-rotate", "severity": "high", "label": "operator", "reason": "OD-99: rotate the lab token"}
{"ts": "$AGED", "id": "crit_outage", "severity": "critical", "label": "fleet", "reason": "outage"}
EOF
)"
cp "$D11/escalations.jsonl" "$TMP/opq.jsonl"
b11="$(sha256sum "$TMP/opq.jsonl" | awk '{print $1}')"
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match opq:Q99-rotate --state stood_down \
  --reason "waiting on the operator, nothing any lane can do about this one" > "$TMP/c11a.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "a stand-down of an operator question -> exit $rc (refused)" || c_bad "opq stand-down gave exit $rc, expected 2"
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match crit_outage --state stood_down \
  --reason "a deliberate decision not to act on this outage right now, see status" > "$TMP/c11b.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "a stand-down of a critical -> exit $rc (refused)" || c_bad "critical stand-down gave exit $rc, expected 2"
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match opq:Q99-rotate --state operator_gated \
  --reason "waiting on the operator decision, which only the operator can give; no OD cited here" > "$TMP/c11c.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "operator_gated citing no OD -> exit $rc (refused)" || c_bad "operator_gated without an OD gave exit $rc, expected 2"
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match opq:Q99-rotate --state operator_gated \
  --reason "waiting on the operator: OD-42 is not in the plan, so this must be refused" > "$TMP/c11d.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "operator_gated citing an OD the plan lacks -> exit $rc (refused)" || c_bad "operator_gated with an unknown OD gave exit $rc, expected 2"
a11="$(sha256sum "$TMP/opq.jsonl" | awk '{print $1}')"
[ "$b11" = "$a11" ] && c_ok "and none of the refusals wrote anything" || c_bad "a refused close MODIFIED the log"
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match opq:Q99-rotate --state operator_gated \
  --reason "waiting on the operator: OD-99 in the plan records the token rotation as an operator action" --by proof > "$TMP/c11e.txt" 2>&1
rc=$?
[ "$rc" -eq 0 ] && c_ok "operator_gated citing a recorded OD -> exit $rc (written)" || { c_bad "operator_gated with OD-99 gave exit $rc"; sed 's/^/        │ /' "$TMP/c11e.txt" | head -4; }
NOSTROMO_MASTER_PLAN="$PLAN11" python3 "$CLOSE" --file "$TMP/opq.jsonl" --match crit_outage --state operator_gated \
  --reason "waiting on the operator: OD-99 in the plan records the decision this outage waits on" --by proof > "$TMP/c11f.txt" 2>&1
rc=$?
[ "$rc" -eq 2 ] && c_ok "operator_gated on a CRITICAL -> exit $rc (refused, panel5dfb:C5/C9)" || c_bad "operator_gated on a critical gave exit $rc, expected 2"
D11c="$TMP/opqclosed"; mkdir -p "$D11c/instruments"; cp "$TMP/opq.jsonl" "$D11c/escalations.jsonl"
NOSTROMO_MASTER_PLAN="$PLAN11" run_i10 "I10 honours the high operator question's operator_gated close; the critical stays open" "$D11c" 1 "crit_outage"
# A hand-written operator_gated close of the critical, past the cutoff, must NOT be honoured by I10 itself.
D11d="$TMP/critgated"; mkdir -p "$D11d/instruments"; cp "$TMP/opq.jsonl" "$D11d/escalations.jsonl"
NOWTS="$(old_ts 0)"
printf '%s\n' "{\"ts\": \"$NOWTS\", \"label\": \"resolution\", \"reason\": \"resolved:crit_outage\", \"closes\": \"crit_outage\", \"state\": \"operator_gated\", \"close_reason\": \"waiting on the operator: OD-99 in the plan records the decision this outage waits on\", \"by\": \"proof\", \"closed_at\": \"$NOWTS\", \"closes_n\": 1}" >> "$D11d/escalations.jsonl"
NOSTROMO_MASTER_PLAN="$PLAN11" run_i10 "I10 does not honour a hand-written operator_gated close of a critical" "$D11d" 1 "crit_outage"

hdr "PROOF 12 — an operator question re-filed as -rN ages from its FIRST filing"
# Re-filing Q under opq:Q-r2 after standing the first one down reset the clock (panel5dfb:C4/C6).
OLD12="$(old_ts 5)"; NEW12="$(old_ts 0.2)"
D12="$(fixture refile <<EOF
{"ts": "$OLD12", "id": "opq:Q77-decide", "severity": "high", "label": "operator", "reason": "OD-77: decide the thing"}
{"ts": "$OLD12", "label": "resolution", "reason": "resolved:opq:Q77-decide", "closes": "opq:Q77-decide", "state": "stood_down", "close_reason": "surfaced to the operator in the terminal and listed as an operator item; awaiting the operator", "by": "proof", "closed_at": "$OLD12", "closes_n": 1}
{"ts": "$NEW12", "id": "opq:Q77-decide-r2", "severity": "high", "label": "operator", "reason": "OD-77: decide the thing (re-filed)"}
EOF
)"
run_i10 "a -r2 re-file of a 5 h old high operator question is aged from the first filing" "$D12" 1 "opq:Q77-decide-r2"


hdr "LIVE LOG UNTOUCHED"
now="$(sha256sum "$LIVE" 2>/dev/null | awk '{print $1}')"
[ "$now" = "$LIVE_SHA" ] \
  && c_ok "the live escalations log is byte-identical (${LIVE_SHA:0:12})" \
  || c_bad "the live escalations log CHANGED during this run"

printf '\n---- lifecycle proof: %d passed, %d failed, %d skipped ----\n' "$PASS" "$FAIL" "$SKIP"
[ "$SKIP" -eq 0 ] || printf '     (a SKIP is an arm that could not be graded in this tree — read it, do not ignore it)\n'
[ "$FAIL" -eq 0 ] || exit 1
exit 0
