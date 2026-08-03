#!/usr/bin/env python3
"""Operator directive 2026-08-02: "how long its taking to implement the master plan
and run the 11 step successfully end to end".

OBSERVABLE: operator steps DRIVEN per run, across the run corpus, over time.
COMPLIANT WHEN: all eleven operator steps have been DRIVEN at least once, and the
latest comparable run has not gone backwards on reach.

Exit 0 MET · 1 VIOLATED · 2 CANNOT-TELL.  CANNOT-TELL never shares an exit code with
either of the others: "I could not look" and "nothing is wrong" are different answers
and need different actions.

Usage:  check-driver-reach-increasing.py [--self-test]

## In plain English

Three states have to stay apart here, and the first version of this file kept only
two.  An operator step can be DRIVEN; it can be ATTEMPTED AND BLOCKED by something
outside the step; or it can be NEVER ATTEMPTED.  The old predicate was the whole of

    s = r.get("operator_step")
    if s: steps.add(int(s))

— a step counted the moment any record mentioned it, whatever that record said.  So
run 27's own words, "OPERATOR STEP 6/11 — NOT VERIFIED" and "OPERATOR STEP 10/11 —
NOT DRIVEN", both scored as DRIVEN, and the programme read 5 of 11 when it was 3.

That is the direction that costs.  An over-crediting convergence metric reports the
programme CLOSER to done than it is, and the steps it wrongly credits are precisely
the ones with a named external blocker — the most actionable information in the whole
corpus, made invisible by being scored as finished.

## The three changes, and the measurement behind each

1. PER STEP, BLOCKED WINS — not per record.  Run 23 files FIVE records for step 6:
   two narrating the dispatch, one recording a client-role approval, then "NOT
   VERIFIED", then phase `step-4-not-driven`.  Classifying per RECORD credits step 6
   from the narration; classifying per STEP does not.  This was measured wrong once,
   in the flattering direction, before the per-step unit was adopted — the tell was
   run 23's row looking implausible beside run 27's identical step-6 story, not any
   check noticing.

2. A MISSING driver-audit.ndjson IS "COULD NOT LOOK", NEVER A ZERO.  Five of the nine
   completed runs in the corpus (19, 20, 21, 22, 24) have no driver file at all.  The
   old code scored each as "drove 0" and fed that zero into max(), so a run nobody
   could measure sat in the corpus as evidence of zero reach.  Unmeasurable runs are
   now EXCLUDED and COUNTED OUT LOUD, and if the newest run is the unmeasurable one
   the reach verdict is CANNOT-TELL rather than a number.

3. THE BACKWARDS TEST COMPARES ONLY COMPARABLE RUNS.  Runs 28 and 29 say in their own
   first record "TREATMENT ARM, fleet-side read only" and "SECOND TREATMENT ARM" —
   deliberate single-step experiment arms for the consent-writer fix, not runs that
   tried for eleven and collapsed.  `len(latest) < len(best)` cannot tell a designed
   one-step arm from a regression, so it fired on correct work, and a gate that reds
   on correct work gets switched off.  Comparability is decided STRUCTURALLY — a run
   that recorded exactly one distinct step is not evidence about reach in either
   direction — rather than by matching words in prose, which would have excluded run
   27 too (its own step-1 record says "CONTROL-ARM RESULT").

   This deliberately UNDER-fires: a run that genuinely died after step 1 also stops
   triggering the reach test.  That costs nothing, because non-convergence is still
   caught — the union test reds while any of the eleven remains undriven.

## Two judgement calls, stated rather than buried

A measured VIOLATED outranks CANNOT-TELL.  If the union is short of eleven, that is a
fact established from the runs that COULD be read, and hiding it behind "the newest
run was unreadable" would suppress a known failure.  CANNOT-TELL wins over MET only,
never over a violation already proven.  Same ordering `adh-post-run-adjudicate.sh`
uses.

Blockedness is read from prose, so it can only ever UNDER-credit: a blocked record
whose wording this misses is scored as driven — the old defect, narrowed but not
eliminated — and a driven record that happens to contain the words is scored blocked.
Under-crediting is the safe direction for a convergence metric and is chosen
deliberately.  The `--self-test` pins the classifier against the real run 23 and run
27 bytes so a wording drift shows up as a failing arm rather than as silent optimism.
"""
import glob
import json
import os
import re
import sys
import tempfile

OPERATOR_STEPS = tuple(range(1, 12))
CORPUS_GLOB = "~/src/sampleproject*/adh-clusters/run*/"

# A record declares its own step blocked when it says so.  Checked in the phase token
# AND in the reason prose because either can carry it alone: run 23 seq 5 marks it
# only in the phase (`step-4-not-driven`), run 27 seq 4 marks it in both.
BLOCKED_RE = re.compile(r"NOT[-_ ]?(?:VERIFIED|DRIVEN)")


def classify_record(rec):
    """(in_phase, in_reason) — whether this record declares its step blocked."""
    return (bool(BLOCKED_RE.search((rec.get("phase") or "").upper())),
            bool(BLOCKED_RE.search((rec.get("reason") or "").upper())))


def classify_driver_file(lines):
    """Per-STEP classification, blocked-wins.

    Returns a dict with `driven`, `blocked`, `recorded`, and two counters that are
    surfaced rather than dropped: `split` (records whose phase and reason disagree
    about blockedness — a rising split is how this classifier would drift out of step
    with how drivers actually write) and `out_of_range` (an operator_step outside
    1..=11, which the Rust writer refuses at source but a RELAYED marker never passed
    through).
    """
    per, split, out_of_range = {}, 0, 0
    for line in lines:
        if not line.strip().startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        step = rec.get("operator_step")
        if not step:
            continue
        try:
            step = int(step)
        except (TypeError, ValueError):
            out_of_range += 1
            continue
        if step not in OPERATOR_STEPS:
            out_of_range += 1
            continue
        in_phase, in_reason = classify_record(rec)
        if in_phase != in_reason:
            split += 1
        per.setdefault(step, []).append(in_phase or in_reason)
    recorded = set(per)
    driven = {s for s, flags in per.items() if not any(flags)}
    return {"driven": driven, "blocked": recorded - driven, "recorded": recorded,
            "split": split, "out_of_range": out_of_range}


def _unmeasurable(name, why):
    return {"name": name, "measurable": False, "why": why, "driven": set(),
            "blocked": set(), "recorded": set(), "split": 0, "out_of_range": 0}


def load_corpus(pattern=CORPUS_GLOB):
    """Completed runs, oldest first, each classified or marked unmeasurable."""
    runs = []
    for d in sorted(glob.glob(os.path.expanduser(pattern)),
                    key=lambda x: int(re.sub(r"\D", "", os.path.basename(x.rstrip("/"))) or 0)):
        ap = os.path.join(d, "audit.ndjson")
        if not os.path.exists(ap):
            continue
        try:
            if "run_end" not in open(ap, errors="ignore").read():
                continue
        except OSError:
            continue
        name = os.path.basename(d.rstrip("/"))
        dp = os.path.join(d, "driver-audit.ndjson")
        if not os.path.exists(dp):
            runs.append(_unmeasurable(name, "no driver-audit.ndjson"))
            continue
        try:
            with open(dp, errors="ignore") as fh:
                cls = classify_driver_file(fh)
        except OSError as e:
            runs.append(_unmeasurable(name, f"driver-audit.ndjson unreadable: {e}"))
            continue
        cls.update({"name": name, "measurable": True, "why": ""})
        runs.append(cls)
    return runs


def reach_verdict(runs):
    """('MET'|'VIOLATED'|'CANNOT-TELL', why) for the not-going-backwards half.

    An unmeasurable run NEVER becomes a zero here: it is excluded from the pool the
    best prior is drawn from, and if it is the newest run the answer is CANNOT-TELL.
    """
    if not runs:
        return "CANNOT-TELL", "no completed runs"
    latest = runs[-1]
    priors = [r for r in runs[:-1] if r["measurable"] and len(r["recorded"]) > 1]
    if not latest["measurable"]:
        return ("CANNOT-TELL",
                f"the newest completed run ({latest['name']}) has no driver record to "
                f"read — its reach is UNMEASURED, not zero")
    if len(latest["recorded"]) <= 1:
        return ("CANNOT-TELL",
                f"{latest['name']} recorded {len(latest['recorded'])} step(s); a "
                f"single-step run is not evidence about reach in either direction, so "
                f"it is not compared")
    if not priors:
        return "CANNOT-TELL", "no comparable prior run (none recorded more than one step)"
    best = max(priors, key=lambda r: len(r["driven"]))
    if len(latest["driven"]) < len(best["driven"]):
        return ("VIOLATED",
                f"{best['name']} drove {len(best['driven'])} {sorted(best['driven'])}, "
                f"{latest['name']} drove {len(latest['driven'])} {sorted(latest['driven'])}")
    return ("MET",
            f"{latest['name']} drove {len(latest['driven'])} {sorted(latest['driven'])} "
            f"vs best comparable prior {best['name']} at {len(best['driven'])}")


def evaluate(runs):
    """(exit_code, report_lines). Split from main() so the self-test can drive it."""
    out = []
    for r in runs:
        if not r["measurable"]:
            out.append(f"  {r['name']:8} CANNOT TELL — {r['why']} "
                       f"(EXCLUDED; not scored as zero)")
        else:
            out.append(f"  {r['name']:8} DRIVEN={sorted(r['driven'])} "
                       f"BLOCKED={sorted(r['blocked'])} recorded={sorted(r['recorded'])}")
    measurable = [r for r in runs if r["measurable"]]
    unmeasurable = [r for r in runs if not r["measurable"]]
    out.append("")

    # NON-VACUITY. Fewer than two MEASURABLE runs is CANNOT-TELL, never a pass — and
    # the count that matters is measurable runs, not directories on disk.
    if len(measurable) < 2:
        out.append(f"CANNOT TELL: only {len(measurable)} measurable run(s) of "
                   f"{len(runs)} completed — nothing to compare")
        return 2, out

    driven_u, blocked_u = set(), set()
    for r in measurable:
        driven_u |= r["driven"]
        blocked_u |= r["blocked"]
    blocked_u -= driven_u
    never = set(OPERATOR_STEPS) - driven_u - blocked_u

    out.append(f"completed runs: {len(runs)} ({len(measurable)} measurable, "
               f"{len(unmeasurable)} could not be read)")
    out.append(f"  DRIVEN at least once       : {sorted(driven_u)} — {len(driven_u)} of 11")
    out.append(f"  ATTEMPTED AND BLOCKED only : {sorted(blocked_u)} — {len(blocked_u)} of 11")
    out.append(f"  NEVER ATTEMPTED            : {sorted(never)} — {len(never)} of 11")
    split = sum(r["split"] for r in measurable)
    oor = sum(r["out_of_range"] for r in measurable)
    if split:
        out.append(f"  note: {split} record(s) where phase and reason disagree about "
                   f"blockedness — the classifier may be drifting from how drivers write")
    if oor:
        out.append(f"  note: {oor} record(s) carried an operator_step outside 1..=11 and "
                   f"were dropped rather than widening the denominator")

    verdict, why = reach_verdict(runs)
    out.append(f"  reach vs best comparable prior: {verdict} — {why}")
    out.append("")

    # ORDER IS LOAD-BEARING. A measured violation outranks "could not look";
    # CANNOT-TELL outranks MET only.
    if len(driven_u) < len(OPERATOR_STEPS):
        undone = sorted(set(OPERATOR_STEPS) - driven_u)
        out.append(f"VIOLATED: {len(undone)} of 11 operator steps have never been "
                   f"DRIVEN {undone}")
        if blocked_u:
            out.append(f"          of those, {sorted(blocked_u)} were ATTEMPTED AND "
                       f"BLOCKED — a different engineering fact from never attempted, "
                       f"and the only one with a cause already named")
        return 1, out
    if verdict == "VIOLATED":
        out.append(f"VIOLATED: driver reach went BACKWARDS — {why}. "
                   f"The programme is not converging on 11/11.")
        return 1, out
    if verdict == "CANNOT-TELL":
        out.append(f"CANNOT TELL: all eleven steps have been driven, but the reach "
                   f"comparison could not be made — {why}")
        return 2, out
    out.append("MET: all eleven operator steps have been DRIVEN and reach is not regressing")
    return 0, out


# ─── self-test ────────────────────────────────────────────────────────────────────
# RED-FIRST, against the REAL run 23 and run 27 bytes. The arms that matter are the
# two that a broken fix would also satisfy: the BASELINE (a healthy record must still
# classify as DRIVEN — without it, a classifier that marked everything blocked would
# also shrink the union and look like a fix) and the CONTROL (per-record vs per-step).

def _find(name):
    for d in glob.glob(os.path.expanduser(f"~/src/sampleproject*/adh-clusters/{name}/")):
        p = os.path.join(d, "driver-audit.ndjson")
        if os.path.exists(p):
            return p
    return None


def _mkrun(root, name, records):
    d = os.path.join(root, name)
    os.makedirs(d)
    with open(os.path.join(d, "audit.ndjson"), "w") as fh:
        fh.write('{"phase":"run_end"}\n')
    if records is not None:
        with open(os.path.join(d, "driver-audit.ndjson"), "w") as fh:
            for r in records:
                fh.write(json.dumps(r) + "\n")


def _note(step, phase, reason=""):
    return {"stream": "note", "operator_step": step, "phase": phase, "reason": reason}


def _selftest():
    results = []

    def arm(label, got, want):
        ok = got == want
        results.append((ok, label, got, want))
        print(f"  {'PASS' if ok else 'FAIL'}  {label}")
        if not ok:
            print(f"          got  {got!r}\n          want {want!r}")

    r27, r23 = _find("run27"), _find("run23")
    if not r27 or not r23:
        # NON-VACUITY ON THE SELF-TEST ITSELF. Its whole value is being pinned to real
        # bytes; without them it must refuse, not quietly pass on synthetic data.
        print("CANNOT TELL: run27/run23 driver bytes not on this machine — the arms "
              "that pin this classifier to reality could not run")
        return 2

    with open(r27, errors="ignore") as fh:
        c27 = classify_driver_file(fh)
    with open(r23, errors="ignore") as fh:
        c23 = classify_driver_file(fh)

    # RED: the defect, reproduced from the same bytes with the OLD predicate.
    old27 = set()
    for line in open(r27, errors="ignore"):
        if line.strip().startswith("{"):
            s = json.loads(line).get("operator_step")
            if s:
                old27.add(int(s))
    arm("RED  old predicate over run27 credits the blocked steps", sorted(old27),
        [1, 2, 3, 6, 10])
    arm("GREEN run27 DRIVEN excludes them", sorted(c27["driven"]), [1, 2, 3])
    arm("GREEN run27 BLOCKED names them", sorted(c27["blocked"]), [6, 10])

    # BASELINE — healthy input must still pass. Without this arm, "everything is
    # blocked" would satisfy the two arms above.
    arm("BASELINE run27 step 1 is DRIVEN", 1 in c27["driven"], True)
    arm("BASELINE run23 step 1 is DRIVEN", 1 in c23["driven"], True)

    # CONTROL — per-STEP, not per-record. Run 23 files 5 records for step 6, two of
    # them narration that carries no blocked wording.
    arm("CONTROL run23 step 6 is BLOCKED despite 2 clean narration records",
        (sorted(c23["driven"]), sorted(c23["blocked"])), ([1], [6]))

    # Both signal sources are consulted, each alone.
    arm("phase-only blocked signal is honoured",
        sorted(classify_driver_file([json.dumps(_note(4, "step-9-not-driven"))])["blocked"]), [4])
    arm("reason-only blocked signal is honoured",
        sorted(classify_driver_file([json.dumps(_note(5, "step-9", "STEP 5/11 — NOT VERIFIED"))])["blocked"]),
        [5])
    arm("an ordinary record is not swept up as blocked",
        sorted(classify_driver_file([json.dumps(_note(7, "step-9", "drove it, read the value"))])["driven"]),
        [7])
    arm("out-of-range operator_step is dropped and counted, not scored",
        classify_driver_file([json.dumps(_note(17, "step-17"))])["out_of_range"], 1)

    # Exit contract, on synthetic corpora.
    full = [_note(n, f"step-{n}") for n in OPERATOR_STEPS]
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", full)
        _mkrun(t, "run2", full)
        arm("EXIT all eleven driven, no regression -> 0",
            evaluate(load_corpus(t + "/run*/"))[0], 0)
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", [_note(1, "step-1"), _note(2, "step-2")])
        _mkrun(t, "run2", [_note(1, "step-1"), _note(2, "step-2")])
        arm("EXIT union short of eleven -> 1", evaluate(load_corpus(t + "/run*/"))[0], 1)
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", full)
        _mkrun(t, "run2", full)
        _mkrun(t, "run3", None)                      # newest run unmeasurable
        code, lines = evaluate(load_corpus(t + "/run*/"))
        arm("EXIT newest run unreadable -> 2, never MET", code, 2)
        arm("EXIT and it says UNMEASURED, not zero",
            any("UNMEASURED, not zero" in l for l in lines), True)
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", full)
        _mkrun(t, "run2", None)
        arm("EXIT fewer than two measurable runs -> 2",
            evaluate(load_corpus(t + "/run*/"))[0], 2)

    # THE DEFECT THIS REPLACES: an unmeasurable run must never be the `best prior`
    # that a later run is judged against, because zero is not a measurement.
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", None)
        _mkrun(t, "run2", full)
        _mkrun(t, "run3", full)
        arm("EXIT an unreadable run does not enter the best-prior pool",
            evaluate(load_corpus(t + "/run*/"))[0], 0)

    # A declared single-step arm must not read as a regression.
    with tempfile.TemporaryDirectory() as t:
        _mkrun(t, "run1", full)
        _mkrun(t, "run2", [_note(1, "step-1", "TREATMENT ARM, fleet-side read only")])
        arm("EXIT a single-step arm is CANNOT-TELL on reach, not VIOLATED",
            reach_verdict(load_corpus(t + "/run*/"))[0], "CANNOT-TELL")

    passed = sum(1 for ok, *_ in results if ok)
    # Floor on the harness: an arm list that shrank silently is a self-test that
    # stopped testing. RAISE THIS when you add arms — it caught its own author on the
    # first run, asserting 18 against 17 written, which is the only kind of evidence
    # that a hand-maintained count is worth keeping.
    if len(results) < 17:
        print(f"\nCANNOT TELL: only {len(results)} arms ran; the harness has lost arms")
        return 2
    print(f"\n{passed}/{len(results)} arms passed")
    return 0 if passed == len(results) else 1


def main():
    if "--self-test" in sys.argv[1:]:
        return _selftest()
    code, lines = evaluate(load_corpus())
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
