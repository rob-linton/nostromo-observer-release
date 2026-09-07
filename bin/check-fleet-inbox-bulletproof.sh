#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-06 (terminal, mid-super-tick 22:33):
#   "make sure the question inbox in the flag bridge is bulletproof, we cant miss questions
#    pending in the fleet"
#
# The ledger's `fleet-inbox-bulletproof` observable read CHECK_BROKEN for hours. It was not
# buggy and the inbox was not broken — it was STARVED, for two compounding reasons, and the
# second one is why nobody could see the first:
#
#  1. its glob was bound to ONE pane's private clone:
#         /home/reviewer/src/cso-w3/reports/orchestrator/flagbridge-gate-*/verdict.json
#     Measured 2026-09-07 13:40 — that glob's newest verdict was 77.7 min old (stale, so
#     CHECK_BROKEN on age) while a sibling clone had produced one 3.6 min earlier. Fresh
#     evidence existed the whole time; the reader was looking in one place for it.
#  2. the newest verdict it COULD see had `inbox.failing == ["binary_under_test_is_current"]`
#     — a STALE BUILD, not an inbox defect. Rebuilding and re-running the gate returned
#     8 checked / 8 passing / 0 failing.
#
# So the directive's real state was MET and was unknowable. This script is the observable as a
# script, in the house bin/check-*.sh form every other MET row already uses — the inline
# python one-liner it replaces was the anomaly, and an unreadable check is an unmaintained one.
#
# EXIT  0 MET · 1 VIOLATED (a real inbox property failed) · 2 CHECK_BROKEN (no/stale evidence)
# A stale green is not a green: refusing on age is CORRECT and is preserved.
set -uo pipefail

GLOB="${NOSTROMO_GATE_GLOB:-/home/reviewer/src/*/reports/orchestrator/flagbridge-gate-*/verdict.json}"
MAX_AGE_MIN="${NOSTROMO_GATE_MAX_AGE_MIN:-60}"

python3 - "$GLOB" "$MAX_AGE_MIN" <<'PYEOF'
import glob, json, os, sys, time

pattern, max_age = sys.argv[1], float(sys.argv[2])
files = sorted(glob.glob(pattern), key=os.path.getmtime)

# NON-VACUITY, three ways. Each of these would otherwise be a silent pass-by-absence: no
# verdict at all, a verdict with no inbox group, or an inbox group that checked NOTHING.
if not files:
    print(f"CHECK_BROKEN: no gate verdict matches {pattern} — run bin/flagbridge-gate.sh")
    sys.exit(2)

newest = files[-1]
age_min = (time.time() - os.path.getmtime(newest)) / 60.0
# PROVENANCE IN THE VERDICT. Today's lesson twice over: a green that does not say which
# artifact it measured cannot be distinguished from a green about the wrong one.
print(f"measured: {newest}")
print(f"          {age_min:.1f} min old (limit {max_age:.0f}); {len(files)} verdict(s) visible to this glob")

if age_min > max_age:
    print(f"CHECK_BROKEN: STALE EVIDENCE — newest inbox verdict is {age_min:.0f} min old; "
          f"cannot prove LIVE compliance. Re-run: bin/flagbridge-gate.sh")
    sys.exit(2)

try:
    verdict = json.load(open(newest))
except Exception as e:
    print(f"CHECK_BROKEN: {newest} is not readable JSON ({e})")
    sys.exit(2)

inbox = verdict.get("inbox")
if not inbox:
    print(f"CHECK_BROKEN: {newest} carries no 'inbox' group — the gate ran but did not measure "
          f"the thing this directive is about")
    sys.exit(2)

checked = inbox.get("checked") or 0
failing = inbox.get("failing") or []
passing = inbox.get("passing") or []
if checked <= 0:
    print(f"CHECK_BROKEN: inbox.checked == {checked} — the gate's inbox group measured nothing, "
          f"so zero failures proves nothing")
    sys.exit(2)

print(f"          inbox.checked={checked} passing={len(passing)} failing={len(failing)}")

if failing:
    # A STALE BUILD IS NOT AN INBOX DEFECT, and conflating them is how this directive spent
    # hours looking violated. Name it distinctly so the reader fixes the right thing.
    if list(failing) == ["binary_under_test_is_current"]:
        print("CHECK_BROKEN: the ONLY failing row is `binary_under_test_is_current` — the gate "
              "graded a STALE BINARY, so this says nothing about the inbox. "
              "Rebuild and re-run: (cd flagbridge && cargo build -j4 --bin nostromo-flagbridge) "
              "&& bin/flagbridge-gate.sh")
        sys.exit(2)
    print(f"VIOLATED: inbox properties failing: {', '.join(failing)}")
    sys.exit(1)

for p in passing:
    print(f"    ok  {p}")
print(f"PASS: the Fleet Inbox holds all {checked} bulletproof properties, on evidence "
      f"{age_min:.1f} min old")
sys.exit(0)
PYEOF
