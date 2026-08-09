#!/usr/bin/env python3
"""Which of the operator's eleven steps has the ADH ever actually DRIVEN?

Directive (operator, 2026-08-02 01:55): "I need to get the ADH done, because
verification cannot start until the ADH is completed. The entire verification
process is now blocked because ADH is not finished and verified."

WHY THIS FILE EXISTS — it replaces a check that was a LIE.
The ledger entry for this directive carried, as its check_cmd, the literal
    echo 'VIOLATED: 0 of steps 5-11 ever driven in 22 runs'; exit 1
That measures nothing. It re-asserted a hardcoded conclusion every hour with an
authoritative exit code, and by 2026-08-02 the conclusion was FALSE: run 23
drove operator step 6. A gate that reports a stored conclusion instead of
running a measurement cannot notice progress OR regression -- it is the exact
"prose survives re-stamping while the measurement never re-runs" defect this
programme keeps rediscovering, committed inside the check for the operator's
most urgent directive.

TWO FILES, NOT ONE. Driver-authored step markers live in driver-audit.ndjson,
NOT in audit.ndjson. sampleproject5 found its adjudicator was handed
    NDJSON="${ART_DIR}/audit.ndjson"
only, so the scoreboard structurally could not see that the driver reached step
6 -- and the orchestrator made the identical mistake reading the same artifact.
Two independent readers fooled by one split file is a defect in the artifact's
shape, so this check reads EVERY audit file in the directory.

Exit 0  every one of steps 1..11 has been driven in a single run
Exit 1  at least one step has never been driven (the real state today)
Exit 2  CANNOT TELL -- no artifact directories, or none carrying an audit file
"""
import glob
import os
import json
import re
import sys

# THE OPERATOR'S ELEVEN -- NOT the run sheet's own step-N phases. They are
# DIFFERENT NUMBERINGS and conflating them is a false green on the definition of
# done. Measured: adh-evidence-1785388330 carries phase step-1..step-11 and ZERO
# operator-step markers, yet bin/adh-best-artifact.sh reports it as "steps=11"
# and three ledger checks rank artifacts on that axis. run23 carries phase
# step-[1,2,4] while driving OPERATOR steps [1,6] -- the two do not even overlap.
STEP_RE = re.compile(r"OPERATOR STEP\s+(\d+)\s*/\s*11")
AUDIT_GLOB = "*audit*.ndjson"

# TWO CORPORA, AND EVERY GATE BEFORE THIS ONE SAW ONLY ONE OF THEM.
# Runs land in BOTH ~/src/sampleproject*/adh-clusters/<run>/ and
# ~/src/sampleproject*/dist/adh-evidence-<epoch>/, and the two are not mirrors:
# measured 2026-08-02, adh-clusters held run20..run23 (10:02-12:53) with NO
# counterpart under dist, whose newest was 08:05. Three ledger checks glob only
# dist/adh-evidence-*, so the four most important runs of the day -- including
# the ONLY run that has ever driven an operator step -- were invisible to them.
# The first version of THIS file globbed only adh-clusters, i.e. the same bug
# mirrored. Scan both.
ROOTS = [
    os.path.expanduser("~/src/sampleproject*/adh-clusters/*"),
    os.path.expanduser("~/src/sampleproject*/dist/adh-evidence-*"),
]
ALL_STEPS = set(range(1, 12))


# A record that DISCLAIMS its own step. Checked against the phase field and the
# marker's own sentence, because run23 disclaims in both places at once.
DISCLAIM_RE = re.compile(
    r"not[-_ ]?verified|not[-_ ]?driven|NOT VERIFIED|NOT DRIVEN|"
    r"\bfailed\b|\bskipped\b|could not|cannot complete|must never be recorded|"
    # A step whose command exited non-zero, was refused, or halted mid-run was
    # NOT driven to completion — count it ATTEMPTED, never DRIVEN. Added
    # 2026-08-03 after the adversary panel proved run30/evidence-1785696169
    # credited HALTED/refused steps 5/7/11 as driven, inflating the operator's
    # single success metric (the 11-step artifact) 3->6 — the Aug-2 false-green
    # class, recurring in the very checker whose docstring says it "replaces a
    # check that was a LIE".
    r"\brefused\b|\bhalt(?:ed|ing)?\b|rc\s*=\s*[1-9]|exit status is [1-9]|"
    r"nothing was formed|part[-_ ]?rolled|\bpart-roll",
    re.I,
)


def steps_in(artifact_dir):
    """Operator steps in this artifact, split by POLARITY.

    Returns (driven, attempted, files). A marker only counts as DRIVEN when
    neither its phase nor its own reason text disclaims it.
    """
    driven, attempted, files = set(), set(), []
    for path in sorted(glob.glob(os.path.join(artifact_dir, AUDIT_GLOB))):
        files.append(os.path.basename(path))
        with open(path, errors="ignore") as fh:
            for line in fh:
                if "OPERATOR STEP" not in line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    rec = {}
                phase = str(rec.get("phase") or "")
                reason = str(rec.get("reason") or line)
                for m in STEP_RE.finditer(reason):
                    n = int(m.group(1))
                    if not (1 <= n <= 11):
                        continue
                    # The sentence the marker sits in, not the whole record.
                    # Widened 240->700 (2026-08-03): "ROLL HALTED" (+425) and
                    # "Nothing was formed" (+632) sat beyond the old window, so
                    # a step's own halt text escaped the disclaim scan.
                    tail = reason[m.end():m.end() + 700]
                    if DISCLAIM_RE.search(phase) or DISCLAIM_RE.search(tail):
                        attempted.add(n)
                    else:
                        driven.add(n)
    # A step disclaimed anywhere is not driven, even if another record claims it.
    return driven - attempted, attempted, files


def main():
    per_run, attempts, scanned = {}, {}, 0
    for d in sorted(set(sum((glob.glob(r) for r in ROOTS), []))):
        if not os.path.isdir(d):
            continue
        driven, attempted, files = steps_in(d)
        if not files:
            continue          # a run dir with no audit file tells us nothing
        scanned += 1
        per_run[d] = driven
        if attempted:
            attempts[d] = attempted

    # Non-vacuity floor: an empty scan must never read as a pass OR a fail.
    if scanned == 0:
        print("CANNOT TELL: no artifact directory carries an audit file -- "
              "nothing to measure. This is not a pass and not a failure.")
        return 2

    union = set().union(*per_run.values()) if per_run else set()
    complete = [d for d, s in per_run.items() if s >= ALL_STEPS]

    print(f"scanned {scanned} artifact(s) carrying an audit file")
    for d in sorted(set(per_run) | set(attempts)):
        dv, at = per_run.get(d, set()), attempts.get(d, set())
        if dv or at:
            bits = []
            if dv:
                bits.append(f"DROVE {sorted(dv)}")
            if at:
                bits.append(f"ATTEMPTED-BUT-DISCLAIMED {sorted(at)}")
            print(f"  {os.path.basename(d):28s} " + "  ".join(bits))
    driven_any = sorted(union)
    never = sorted(ALL_STEPS - union)
    print(f"UNION of steps ever driven, across all runs: {driven_any or 'none'}")

    if complete:
        print(f"MET: {len(complete)} run(s) drove all eleven: "
              f"{[os.path.basename(d) for d in complete]}")
        return 0

    print(f"VIOLATED: no single run has driven all eleven. "
          f"NEVER driven in any run: {never}")
    print("  Verification cannot start until this reads MET -- the operator's "
          "whole verification programme is gated behind it.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
