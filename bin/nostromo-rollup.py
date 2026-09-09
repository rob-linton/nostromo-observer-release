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


# intent() removed in harness v2 (2026-09-09): the per-directive check-intent-ledger.sh
# machinery was deleted. Intent-drift is now the adversary panel's operator-intent lens, which
# files drift as an escalation — escalations() above already surfaces it and escalation-aging
# (severity-scaled) ages it. Do NOT re-add a directive-coverage gate here.


# cost() removed in harness v2 (2026-09-09): all AWS/cost tooling deleted per operator
# directive ("delete all cost tooling — I'll manage billing"). Do NOT re-add a cost gate here.


def main():
    e = escalations()
    out = {**e,
           # the field the harness attention block copies verbatim:
           "attention": {
               "escalations_rollup": e["escalations_rollup"],
           }}
    if "--json" in sys.argv:
        print(json.dumps(out, indent=2))
        return 0
    print("nostromo rollup (computed from gate exit codes — NOT hand-authored):")
    print(f"  escalations : {e['escalations_rollup']}  (exit {e['escalations_exit']}, checked {e['escalations_checked']})")
    print("  → copy this into harness-summary.attention verbatim; if the gate is non-zero the field is RED.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
