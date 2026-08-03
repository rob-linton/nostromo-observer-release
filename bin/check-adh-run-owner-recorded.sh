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
[ -f "$MP" ] || { echo "MASTER_PLAN.md absent — cannot verify ownership is recorded"; exit 2; }

# Non-vacuity: the file must actually contain a lane block, else we are grepping a stub.
LANES=$(grep -cE '^- \*\*sampleproject[0-9]? —' "$MP" 2>/dev/null || echo 0)
[ "${LANES:-0}" -ge 3 ] || { echo "only ${LANES:-0} lane entries in MASTER_PLAN — too few to be the real lane block"; exit 2; }

# The ADH run owner must be NAMED against a lane, not merely mentioned somewhere in the prose.
#
# THE PATTERN WAS DATE-BOMBED. `run-1[0-9] driver` matches runs 10-19 ONLY, so it went blind
# the moment the corpus reached run 20 — and, worse, kept reporting a clean pass off whatever
# run-1x line happened to survive. Widened to any run number.
OWNER=$(grep -nE '^- \*\*sampleproject[0-9]? —.*(run-[0-9]+ driver|ADH run owner|run owner|launcher hold)' "$MP" | head -1)
if [ -z "$OWNER" ]; then
  echo "NO lane line names the ADH run owner — the loop would have to infer it from activity again"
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
NAMED=$(printf '%s' "$OWNER" | grep -oE 'run-[0-9]+' | head -1 | sed 's/run-//')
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
