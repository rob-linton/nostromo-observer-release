#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-adh-run-owner-recorded.sh — the ADH run OWNER must be recorded where the loop reads it.
#
# WHY (2026-08-01, adversary panel run 4, critic finding — MAJOR).
# The operator, at 2026-07-31T23:58:54Z, in caps with five question marks:
#   "OMG, how could you forget that sd3 was the owner of the adh run????? You selected it!!"
# The panel found that ZERO of the ledger's directives encoded it — the anti-drift instrument had
# never ingested the operator's most emphatic recent correction, because the ledger ingests intent
# the orchestrator generates or relays and routes genuine operator corrections into prose digests.
# Prose is exactly what the ledger's own header says lets a stale conclusion survive.
#
# The failure it guards: ownership was reconstructed from recent activity (a proxy) instead of read
# from the record, after a compaction dropped the standing assignment. Cost: two operator-performed
# restarts and ~90 minutes. MASTER_PLAN.md line ~199 held the answer the whole time.
set -uo pipefail
MP="/Users/reviewer/src/nostromo-observer/MASTER_PLAN.md"
# ORCHESTRATOR_STATUS.md is the loop's authoritative recovery-memory of the fleet (CLAUDE.md: "the
# orchestrator's memory of the fleet"; the fatal-context recovery kickstarter reads it FIRST). The
# current MASTER_PLAN is a lean "current plan only" doc that no longer carries lane blocks, so
# ownership is recorded in the STATUS file — that is where the loop actually reads it back after a
# compaction, which is the exact failure mode this check guards. Read it as the primary source.
ST="/Users/reviewer/src/nostromo-observer/ORCHESTRATOR_STATUS.md"
[ -f "$MP" ] || { echo "MASTER_PLAN.md absent — cannot verify ownership is recorded"; exit 2; }

# Non-vacuity: at least one of the two record files must exist and be non-trivial, else we are
# grepping a stub. (Historical bug fixed 2026-08-06 per adversary panel: `grep -c ... || echo 0`
# double-emitted "0\n0" on zero matches — grep -c ALREADY prints "0" AND exits 1 — so the `[ 0\n0
# -ge 3 ]` test threw "integer expression expected" → permanent CHECK_BROKEN. grep -c always writes
# a clean count; strip any stray non-digits and default empty→0, never chain `|| echo`.)
SRC_LINES=$(cat "$MP" "$ST" 2>/dev/null | wc -l | tr -d ' ')
SRC_LINES=${SRC_LINES//[^0-9]/}; SRC_LINES=${SRC_LINES:-0}
[ "$SRC_LINES" -ge 10 ] || { echo "record files too small (${SRC_LINES} lines) — not the real record"; exit 2; }

# The ADH run owner must be NAMED where the loop reads it, not merely mentioned in prose.
# Read the explicit STATUS ownership line FIRST ("ADH run owner: sampleprojectN"), then the plan's
# ownership section, then the legacy lane format. (Previously MASTER_PLAN-only, which is why it went
# CHECK_BROKEN once the plan dropped the lane block — the owner now lives in the STATUS file.)
OWNER=$(grep -nE '^ADH run owner: *sampleproject[0-9]?' "$ST" 2>/dev/null | head -1)
[ -n "$OWNER" ] || OWNER=$(grep -nE '^sampleproject[0-9]? owns ADH runs.*latest scored: run [0-9]+' "$MP" | head -1)
if [ -z "$OWNER" ]; then
  OWNER=$(grep -nE '^- \*\*sampleproject[0-9]? —.*(run-[0-9]+ driver|ADH run owner|run owner|launcher hold)' "$MP" | head -1)
fi
if [ -z "$OWNER" ]; then
  echo "NO line names the ADH run owner — the loop would have to infer it from activity again"
  exit 1
fi

# "A LANE LINE NAMES AN OWNER" AND "THE CURRENT RUN'S OWNER IS RECORDED" ARE DIFFERENT FACTS,
# and collapsing them is the failure this check was written after: ownership reconstructed
# from stale information instead of read from the record. So the run the line names is
# compared against an oracle this file does not maintain — the run directories on disk.
# MEASURED 2026-08-02: the line read "run-10 driver" while the corpus stood at run 29, and
# this check reported a clean pass on a record nineteen runs out of date.
LATEST=$(ls -d "$HOME"/src/sampleproject*/adh-clusters/run[0-9]* 2>/dev/null \
           | sed 's/.*run//' | sort -n | tail -1)
# Prefer "latest scored: run NN" (ownership section, space form); fall back to "run-NN" (lane).
NAMED=$(printf '%s' "$OWNER" | grep -oE 'latest scored: run [0-9]+' | grep -oE '[0-9]+$' | head -1)
[ -n "$NAMED" ] || NAMED=$(printf '%s' "$OWNER" | grep -oE 'run-[0-9]+' | head -1 | sed 's/run-//')
case "${NAMED:-x}${LATEST:-x}" in
  *[!0-9]*) ;;                                   # one of them is not a plain number — skip
  *) if [ "$NAMED" -lt "$LATEST" ]; then
       echo "CANNOT TELL: ownership IS recorded, but for run $NAMED while the corpus is at run $LATEST."
       echo "  A line nineteen runs old cannot tell you who owns the CURRENT run, and reading it"
       echo "  as current is how ownership got reconstructed from stale information last time."
       echo "  ${OWNER%%:*}: $(printf '%s' "$OWNER" | cut -d: -f2- | cut -c1-90)"
       exit 2
     fi ;;
esac
echo "run owner recorded: ${OWNER%%:*}: $(printf '%s' "$OWNER" | cut -d: -f2- | cut -c1-90)"
exit 0
