#!/usr/bin/env python3
"""nostromo-rollup — compute the operator-facing rollup from the wired gates'
ACTUAL exit codes, so the harness-summary `attention` block can never again be
hand-authored green while the checks underneath return red.

Root cause the adversary panel (ww4xp8exg, 2026-09-08) named: the rollup was free
JSON the controller typed each tick; it drifted green while `check-intent-ledger.sh`
returned exit 3 and the escalations instrument (26h-windowed) hid 36 open items.
This script RUNS each gate and derives the fields from its exit code + output.

Usage:
  nostromo-rollup.py            # human summary
  nostromo-rollup.py --json     # the attention-block fields, for the tick to copy in verbatim

/tick Step 8b and /super-tick MUST populate the harness `attention` fields
(escalations_rollup, directives_open, intent_violated) from THIS output — never
by hand. If a gate exits non-zero the field is RED and cannot be typed green.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, sys, subprocess, os, re

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def _run(cmd):
    try:
        p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return 127, f"RUN_ERROR: {e}"


def escalations():
    rc, out = _run([sys.executable, "bin/nostromo-instrument-escalation-aging.py"])
    m = re.search(r"\[I10 escalation-aging\]\s*(.*)", out)
    verdict = m.group(1).strip() if m else out.strip().splitlines()[-1] if out.strip() else "no output"
    checked = 0
    mc = re.search(r"checked=(\d+)", out)
    if mc:
        checked = int(mc.group(1))
    # green ONLY on exit 0 AND a non-vacuous corpus
    if rc == 0 and checked > 0 and ("PASS" in verdict.upper() or "OK" in verdict):
        rollup = "GREEN: 0 unhandled (whole corpus)"
    elif checked == 0:
        rollup = "UNKNOWN (VACUOUS: instrument examined 0 escalations)"
    else:
        rollup = f"RED: {verdict}"
    return {"escalations_rollup": rollup, "escalations_exit": rc, "escalations_checked": checked}


def intent():
    rc, out = _run(["bash", "bin/check-intent-ledger.sh"])
    cov = None
    mcov = re.search(r"coverage\s+(\d+)\s*/\s*(\d+)", out)
    if mcov:
        cov = f"{mcov.group(1)}/{mcov.group(2)}"
    grounded = int(mcov.group(1)) if mcov else None
    total = int(mcov.group(2)) if mcov else None
    uninstrumented = (total - grounded) if (total is not None and grounded is not None) else None
    # exit 0 = compliant; exit 1 = a VIOLATED directive; exit 3 = vacuous/not-compliant
    if rc == 0:
        intent_line = f"OK ({cov} grounded)"
    elif rc == 1:
        intent_line = f"VIOLATED (a directive is violated; {cov} grounded)"
    else:
        intent_line = f"UNKNOWN/VACUOUS ({cov} grounded, {uninstrumented} uninstrumented, exit {rc})"
    return {"intent_line": intent_line, "intent_exit": rc, "intent_coverage": cov,
            "directives_open": uninstrumented, "intent_grounded": grounded, "intent_total": total}


def cost():
    rc, out = _run([sys.executable, "bin/nostromo-instrument-cost-spend.py"])
    m = re.search(r"cost-spend:\s*(.*)", out)
    verdict = m.group(1).strip() if m else (out.strip().splitlines()[-1] if out.strip() else "no output")
    checked = 0
    mc = re.search(r"checked=(\d+)", out)
    if mc:
        checked = int(mc.group(1))
    # green ONLY on exit 0 AND a non-vacuous CE read (>=1 day)
    if rc == 0 and checked > 0:
        rollup = f"GREEN: {verdict}"
    elif rc == 2 or checked == 0:
        rollup = f"CHECK_BROKEN: {verdict}"
    else:
        rollup = f"RED: {verdict}"
    return {"cost_rollup": rollup, "cost_exit": rc, "cost_checked": checked}


def main():
    e = escalations()
    i = intent()
    c = cost()
    out = {**e, **i, **c,
           # the fields the harness attention block copies verbatim:
           "attention": {
               "escalations_rollup": e["escalations_rollup"],
               "intent": i["intent_line"],
               "directives_open": i["directives_open"],
               "cost_rollup": c["cost_rollup"],
           }}
    if "--json" in sys.argv:
        print(json.dumps(out, indent=2))
        return 0
    print("nostromo rollup (computed from gate exit codes — NOT hand-authored):")
    print(f"  escalations : {e['escalations_rollup']}  (exit {e['escalations_exit']}, checked {e['escalations_checked']})")
    print(f"  intent      : {i['intent_line']}  (exit {i['intent_exit']})")
    print(f"  cost-spend  : {c['cost_rollup']}  (exit {c['cost_exit']}, checked {c['cost_checked']})")
    print("  → copy these into harness-summary.attention verbatim; if a gate is non-zero the field is RED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
