#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-no-shell-step-driver.sh — the operator's "NEVER A SCRIPT" directive, measured properly.
#
# WHY THIS REPLACES THE OLD CHECK (2026-08-01, adversary panel run 4).
# The previous check_cmd counted any >40KB .sh under scripts/ whose text matched the bare regex
# `step[-_ ]?[0-9]` — which matches COMMENTS in unrelated scripts. The verifier proved it directly:
# delete BOTH ADH shell drivers and it STILL exits 1, on 3 residual matches in pre-push-gates.sh,
# spike-multi-rack.sh and provision-bare-metal.sh. The directive was therefore structurally
# incapable of ever reading MET — it would re-stamp VIOLATED forever regardless of compliance, AND
# would fail to register the genuine fix when it landed. A gate that cannot go green cannot tell
# you that you succeeded, which makes it exactly as useless as one that cannot go red.
#
# So this keys on the CONSEQUENCE the operator actually forbade — a shell path that DRIVES the run
# steps, and is REACHABLE — rather than on text that merely mentions steps. Two named observables:
#   1. the shell step-driver file itself exists on origin/main
#   2. the launcher still has a branch that invokes it
# Both are named, so a NEW driver appearing under a different filename is still caught by (2).
set -uo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
C="${ADH_CLONE:-$(dirname "$R")/sampleproject3}"
git -C "$C" fetch -q origin 2>/dev/null || { echo "fetch failed — UNKNOWN, not a pass"; exit 2; }
SHA=$(git -C "$C" rev-parse --short origin/main 2>/dev/null) || { echo "no origin/main"; exit 2; }

# NON-VACUITY: the markdown run sheet must exist and be substantial, else we are measuring a repo
# in a state where the question does not apply and must not report compliance.
MD=$(git -C "$C" show origin/main:.nostromo-review-agent/commands/adh-run-sheet.md 2>/dev/null | wc -c | tr -d ' ')
[ "${MD:-0}" -gt 2000 ] || { echo "VACUOUS: markdown run sheet <2KB on origin/main — nothing to compare against"; exit 2; }

FAIL=0
# (1) the shell step-driver, by name.
if git -C "$C" cat-file -e "origin/main:scripts/adh-run-sheet.sh" 2>/dev/null; then
  L=$(git -C "$C" show origin/main:scripts/adh-run-sheet.sh | wc -l | tr -d ' ')
  echo "PRESENT: scripts/adh-run-sheet.sh ($L lines) still on origin/main $SHA"
  FAIL=1
fi
# (2) the launcher branch that reaches a shell sheet — catches a renamed driver too.
#
# NON-VACUITY ON THIS OBSERVABLE SPECIFICALLY. `|| true` plus `[ -n "$LAUNCH" ] &&` used to
# make an unreadable launcher SKIP this half in silence, so the check could report full
# compliance having tested only observable (1). The floor above covers the markdown sheet,
# not this file — and "the launcher is missing or renamed" is precisely the state under
# which a NEW shell driver would be least visible. Half a premise examined is not a pass.
LAUNCH=$(git -C "$C" show origin/main:scripts/spike-adh-cluster-evidence.sh 2>/dev/null || true)
if [ -z "$LAUNCH" ]; then
  echo "VACUOUS: scripts/spike-adh-cluster-evidence.sh unreadable on origin/main $SHA —"
  echo "  observable (2) could not be evaluated, so compliance cannot be reported from (1) alone"
  exit 2
fi
if printf '%s' "$LAUNCH" | grep -qE 'ADH_RUN_SHEET'; then
  N=$(printf '%s' "$LAUNCH" | grep -cE 'ADH_RUN_SHEET')
  echo "REACHABLE: the launcher still references ADH_RUN_SHEET ($N sites) — the shell path can still be invoked"
  FAIL=1
fi
[ "$FAIL" -eq 1 ] && { echo "  Operator 2026-07-30: \"NEVER A SCRIPT ... I clearly said model in the loop\""; exit 1; }
echo "no shell step-driver on origin/main $SHA, and the launcher has no shell-sheet branch"
exit 0
