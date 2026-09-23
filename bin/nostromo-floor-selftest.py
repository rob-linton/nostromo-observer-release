#!/usr/bin/env python3
"""nostromo-floor-selftest.py — prove nostromo-floor.py computes CLOSE-OR-BLOCK from exit codes.

Builds throwaway gate scripts that exit with chosen codes and asserts BOTH directions: the
floor BLOCKS on a real blocking-gate finding, on a crashed gate and on a missing gate, and it
does NOT block on VACUOUS (exit 2) or on an info gate's failure. A runner that only ever said
CLEAR (or only ever said BLOCKED) fails this test.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
FLOOR = HERE / "nostromo-floor.py"
ALL = ("controller-clone-fresh", "unmerged-work", "claim-vs-rerun", "deploy-current",
       "category-vocabulary", "escalation-aging", "close-without-fix")
FAILS = []


def run(codes: dict, omit=(), lines: dict = None):
    """codes: slug -> exit code (default 0). omit: slugs whose script is not created.
    lines: slug -> first stdout line the stub prints (default a neutral stub line)."""
    lines = lines or {}
    with tempfile.TemporaryDirectory() as d:
        for slug in ALL:
            if slug in omit:
                continue
            rc = codes.get(slug, 0)
            text = lines.get(slug, f"[stub {slug}] rc={rc}")
            p = pathlib.Path(d) / f"nostromo-instrument-{slug}.py"
            p.write_text(f"import sys\nprint({text!r})\nsys.exit({rc})\n")
        r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d],
                           capture_output=True, text=True)
        return r.returncode, json.loads(r.stdout)


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


rc, j = run({})
check("A: all gates 0 -> CLEAR, exit 0", rc == 0 and j["close_or_block"] == "CLEAR")

rc, j = run({"escalation-aging": 1})
check("B: escalation-aging rc1 -> BLOCKED, exit 1", rc == 1 and "escalation-aging:FAIL" in j["blocking"])

rc, j = run({"close-without-fix": 1})
check("C: close-without-fix rc1 -> BLOCKED", rc == 1 and j["close_or_block"] == "BLOCKED")

rc, j = run({"claim-vs-rerun": 1})
check("D: claim-vs-rerun rc1 -> BLOCKED", rc == 1 and j["close_or_block"] == "BLOCKED")

rc, j = run({"escalation-aging": 2, "close-without-fix": 2, "claim-vs-rerun": 2})
check("E: all blocking gates VACUOUS (rc2) -> CLEAR, but each reported VACUOUS (never PASS)",
      rc == 0 and all(j["gates"][s]["verdict"] == "VACUOUS"
                      for s in ("escalation-aging", "close-without-fix", "claim-vs-rerun")))

rc, j = run({"close-without-fix": 3})
check("F: a crashed blocking gate (rc3) -> GATE-ERROR -> BLOCKED (fail closed)",
      rc == 1 and "close-without-fix:GATE-ERROR" in j["blocking"])

rc, j = run({}, omit=("escalation-aging",))
check("G: a MISSING blocking gate -> GATE-ERROR -> BLOCKED (fail closed)",
      rc == 1 and "escalation-aging:GATE-ERROR" in j["blocking"])

rc, j = run({"deploy-current": 1, "unmerged-work": 1, "controller-clone-fresh": 1,
             "category-vocabulary": 1})
check("H: info-gate failures are reported but never block", rc == 0 and j["close_or_block"] == "CLEAR"
      and j["gates"]["deploy-current"]["verdict"] == "FAIL")

rc, j = run({"escalation-aging": 2},
             lines={"escalation-aging": "[I10 escalation-aging] VACUOUS(WIRING) checked=0 findings=0"})
check("J: a BLOCKING gate that cannot read its input (VACUOUS(WIRING)) -> GATE-ERROR -> BLOCKED",
      rc == 1 and "escalation-aging:GATE-ERROR" in j["blocking"])

rc, j = run({"escalation-aging": 2},
            lines={"escalation-aging": "[I10 escalation-aging] VACUOUS(DRIED-UP) checked=0 findings=0"})
check("K: a BLOCKING gate whose input is present but empty (DRIED-UP) is VACUOUS, not a block",
      rc == 0 and j["gates"]["escalation-aging"]["verdict"] == "VACUOUS")

rc, j = run({"category-vocabulary": 2},
            lines={"category-vocabulary": "[I14 category-vocabulary] VACUOUS(CANNOT-SEE) checked=0"})
check("L: an INFO gate's CANNOT-SEE stays non-blocking", rc == 0)

rc, j = run({})
check("I: non-vacuity — all 7 gates were actually run", len(j["gates"]) == 7
      and all(j["gates"][s]["rc"] == 0 for s in ALL))

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: CLOSE-OR-BLOCK is computed from exit codes in both directions")
