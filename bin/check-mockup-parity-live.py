#!/usr/bin/env python3
"""Directive `console-recheck-vs-mockup-no-overrun` — is it actually met RIGHT NOW?

Operator, 2026-09-06 19:28:
    "Now check it again and compare it to the mock up and see how they compare
     this time. Make sure labels don't over run edges. Text isn't cut off."

That is TWO properties, and the previous version of this check measured only one
of them — the wrong one for the name it carries.

WHAT WAS WRONG (repaired 2026-09-07)
------------------------------------
The old check read ONE artifact, `console-vs-mockup-*/divergences.json`, and
asserted `open == 0`. It never looked at a clipped or overrun count anywhere. Two
consequences, and the second is the serious one:

  1. IT MISLABELLED A RED. On 2026-09-07 it reported VIOLATED — "the console does
     not yet match the mockup" — on a directive named `-no-overrun`, so the red
     read as "labels are overrunning the edges". The four open items were:
     field ORDER plus a missing "pin" label; NICKNAME/ENDPOINT stacked instead of
     side by side; the pasted code shown in full instead of truncated; and the
     inbox not capped at 5 cards with a "+N MORE" strip (a tracked P2 backlog
     row). Not one of them is a clipped or overrun text element.

  2. IT COULD NOT FAIL ON ITS OWN PROPERTY. Because it never read an overflow
     count, it would have flipped to MET the moment those four cosmetic items
     closed — while a genuine overrun sat unmeasured at some width × theme. A
     green from it said nothing whatsoever about overrun. That is the same defect
     class as a check that passes because its input dried up, pointed at the one
     directive the operator was angriest about.

WHAT THIS VERSION MEASURES
--------------------------
A. THE OBSERVABLE (the property this directive is NAMED for): 0 clipped and
   0 overrun text elements across 1680/1180/900/625/390 x lcars/crt.
   Source: the flagbridge gate verdict (`schema: flagbridge-gate/N`), which is the
   only artifact in the fleet that measures this. Guarded four ways —
     * FRESHNESS  — a stale overflow measurement is not a live one;
     * NON-VACUITY — every result must have actually scanned elements and passed
       its own selftest probe. A scan that matched nothing must fail loudly, not
       report "0 overrun" by measuring nothing;
     * COVERAGE   — the width x theme matrix must really be present, so the count
       cannot be 0 merely because a width was never rendered;
     * PROVENANCE — `target_provenance.stale` must be false. A verdict taken
       against a served build that differs from the tree describes code nobody is
       shipping. This is not hypothetical: `gate-PROD` (target :8930) recorded
       `stale: true` with 2 asset mismatches while the tree-spawned run was clean.

B. PARITY: open divergences against the mockup, which is the "see how they
   compare" half. Source: the newest `console-vs-mockup-*/divergences.json`.
   Reported SEPARATELY and named as parity, never as overrun.

VERDICT PRECEDENCE
------------------
  * Any DEFINITE failure (overrun > 0, clipped > 0, or open divergences > 0)
    -> VIOLATED, naming WHICH property failed and with what numbers.
    A definite violation outranks an unmeasurable half: downgrading a known-true
    failure to CHECK_BROKEN would discard a fact we actually have.
  * Else if either half is UNMEASURABLE -> CHECK_BROKEN. Never MET on a half that
    could not be read.
  * Else MET.
An unmeasurable half is ALWAYS printed, so "could not measure" can never be read
as "measured clean".

Exit 0 = MET, 1 = VIOLATED, 2 = CHECK_BROKEN.

Env (for testing; all default to the live artifact locations):
  PARITY_ROUNDS_GLOB   parity round dirs
  PARITY_GATE_GLOB     gate verdict.json files
  PARITY_MAX_AGE_MIN   freshness limit, default 90
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import glob
import json
import os
import sys
import time

ROUNDS_GLOB = os.environ.get(
    "PARITY_ROUNDS_GLOB",
    "/home/reviewer/src/cso-w1/reports/orchestrator/console-vs-mockup-*",
)
# Gate verdicts are emitted by whichever pane ran the gate (w1/w3/w4 all do), so
# this deliberately spans the clones rather than pinning one pane's directory.
GATE_GLOB = os.environ.get(
    "PARITY_GATE_GLOB",
    "/home/reviewer/src/cso-w*/reports/orchestrator/**/verdict.json",
)
MAX_AGE_MIN = int(os.environ.get("PARITY_MAX_AGE_MIN", "90"))

WIDTHS = {1680, 1180, 900, 625, 390}
THEMES = {"lcars", "crt"}


def age_min(path):
    return (time.time() - os.path.getmtime(path)) / 60.0


# ---------------------------------------------------------------- A. overflow
def read_overflow():
    """-> (verdict_str, detail). verdict_str in {'clean','failing','unmeasurable'}."""
    cands = [p for p in glob.glob(GATE_GLOB, recursive=True) if os.path.isfile(p)]
    gates = []
    for p in cands:
        try:
            d = json.load(open(p))
        except Exception:
            continue
        if not str(d.get("schema", "")).startswith("flagbridge-gate/"):
            continue
        if "overflow" not in (d.get("summary") or {}):
            continue
        gates.append((os.path.getmtime(p), p, d))
    if not gates:
        return "unmeasurable", (
            "no flagbridge-gate verdict carrying summary.overflow was found under %s "
            "— the clipped/overrun count is UNMEASURED, which is not the same as 0"
            % GATE_GLOB
        )

    gates.sort()
    _, path, d = gates[-1]
    a = age_min(path)
    name = os.path.relpath(path, "/home/reviewer/src")

    if a > MAX_AGE_MIN:
        return "unmeasurable", (
            "newest gate verdict %s is %.0f min old (limit %d) — a stale overflow "
            "measurement is not a live one" % (name, a, MAX_AGE_MIN)
        )

    # PROVENANCE: what build was actually measured?
    tp = d.get("target_provenance") or {}
    if tp.get("stale") is True:
        return "unmeasurable", (
            "gate %s measured %s but its provenance says STALE (%d asset mismatch(es)) "
            "— that verdict describes a build that is not this tree, so it cannot "
            "settle the directive" % (name, d.get("target"), len(tp.get("mismatches") or []))
        )

    results = [r for r in (d.get("results") or []) if isinstance(r, dict) and "overflow" in r]
    if not results:
        return "unmeasurable", (
            "gate %s carries summary.overflow but NO per-result overflow rows — "
            "nothing was actually measured" % name
        )

    # NON-VACUITY: a scan that matched nothing must not read as "0 overrun".
    unscanned = [r for r in results if not (r["overflow"].get("scanned") or 0)]
    if unscanned:
        return "unmeasurable", (
            "gate %s has %d result(s) that scanned ZERO elements — a scan that matched "
            "nothing reports 0 overrun by measuring nothing" % (name, len(unscanned))
        )
    selftest_bad = [r for r in results if r["overflow"].get("selftest") is not True]
    if selftest_bad:
        return "unmeasurable", (
            "gate %s has %d result(s) whose overflow SELFTEST probe did not fire — the "
            "detector is not known to work, so its 0 is not evidence"
            % (name, len(selftest_bad))
        )

    # COVERAGE: the count cannot be 0 because a width was never rendered.
    seen_w = {r.get("width") for r in results}
    seen_t = {r.get("theme") for r in results}
    missing_w, missing_t = WIDTHS - seen_w, THEMES - seen_t
    if missing_w or missing_t:
        return "unmeasurable", (
            "gate %s does not cover the directive's matrix — missing width(s) %s, "
            "theme(s) %s. An unrendered width cannot report 0 overrun."
            % (name, sorted(missing_w) or "none", sorted(missing_t) or "none")
        )

    offenders = []
    for r in results:
        o = r["overflow"]
        if o.get("clipped") or o.get("overrun"):
            offenders.append(
                "%sx%s/%s: clipped=%s overrun=%s %s"
                % (r.get("width"), r.get("theme"), r.get("state"),
                   o.get("clipped"), o.get("overrun"),
                   json.dumps({k: v for k, v in (o.get("offenders") or {}).items() if v})[:200])
            )
    scanned = sum(r["overflow"].get("scanned") or 0 for r in results)
    if offenders:
        return "failing", (
            "gate %s (%.0f min old): %d result(s) with clipped/overrun text:\n    %s"
            % (name, a, len(offenders), "\n    ".join(offenders))
        )
    return "clean", (
        "gate %s (%.0f min old, target %s): 0 clipped + 0 overrun across %d result(s), "
        "%d elements scanned, %d widths x %d themes, selftest fired on all"
        % (name, a, d.get("target"), len(results), scanned, len(seen_w & WIDTHS), len(seen_t & THEMES))
    )


# ------------------------------------------------------------------ B. parity
def read_parity():
    dirs = sorted((p for p in glob.glob(ROUNDS_GLOB) if os.path.isdir(p)),
                  key=os.path.getmtime)
    if not dirs:
        return "unmeasurable", "no console-vs-mockup round dir on disk — nothing has rendered the pair"
    newest = dirs[-1]
    name = os.path.basename(newest)
    a = age_min(newest)
    if a > MAX_AGE_MIN:
        return "unmeasurable", ("newest round %s is %.0f min old (limit %d) — a stale render "
                                "is not a live match" % (name, a, MAX_AGE_MIN))
    div = os.path.join(newest, "divergences.json")
    if not os.path.exists(div):
        return "unmeasurable", ("%s carries no divergences.json — the open-divergence count "
                                "is unmeasurable" % name)
    try:
        r = json.load(open(div))
    except Exception as e:
        return "unmeasurable", "%s/divergences.json is unreadable: %s" % (name, e)
    if "open" not in r:
        return "unmeasurable", "%s/divergences.json has no 'open' key" % name
    if r["open"]:
        items = [i for i in (r.get("items") or []) if i.get("state") == "open"]
        listed = "\n    ".join(
            "%s [%s/%s] %s" % (i.get("id"), i.get("surface"), i.get("kind"), str(i.get("note"))[:130])
            for i in items) or "(items not itemised)"
        return "failing", ("%s reports %d open PARITY divergence(s) — these are mockup "
                           "differences, NOT overrun:\n    %s" % (name, r["open"], listed))
    return "clean", "%s reports 0 open parity divergences (%.0f min old)" % (name, a)


def main():
    ov_state, ov_detail = read_overflow()
    pa_state, pa_detail = read_parity()

    print("OVERRUN/CLIPPED (the directive's observable): %s\n  %s" % (ov_state.upper(), ov_detail))
    print("PARITY vs mockup:                             %s\n  %s" % (pa_state.upper(), pa_detail))

    failing = [n for n, s in (("overrun/clipped", ov_state), ("parity", pa_state)) if s == "failing"]
    unmeasurable = [n for n, s in (("overrun/clipped", ov_state), ("parity", pa_state)) if s == "unmeasurable"]

    if failing:
        sys.stderr.write("VIOLATED: %s failing.%s\n" % (
            " + ".join(failing),
            (" NOTE: %s could not be measured — that is UNKNOWN, not clean."
             % " + ".join(unmeasurable)) if unmeasurable else ""))
        sys.exit(1)
    if unmeasurable:
        sys.stderr.write("CHECK_BROKEN: %s could not be measured — MET cannot be asserted.\n"
                         % " + ".join(unmeasurable))
        sys.exit(2)
    print("MET: 0 clipped + 0 overrun across the matrix, and 0 open parity divergences.")
    sys.exit(0)


if __name__ == "__main__":
    main()
