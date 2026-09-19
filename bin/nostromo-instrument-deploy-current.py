#!/usr/bin/env python3
"""Instrument wrapper for bin/check-deploy-current.sh.

The runner resolves ONLY bin/nostromo-instrument-<slug>.py and executes it with $PYTHON
(instrument_path(), nostromo-instruments.sh:148), so a .sh wrapper can never be found — it
reports vac:WIRING "script not found", which is the runner correctly refusing to pass over an
instrument it cannot run. The operator-facing check lives at bin/check-deploy-current.sh and is
referenced by both intent ledgers and by worker dispatches; this wrapper keeps ONE
implementation rather than a renamed copy that could drift from the ledger's check_cmd.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHECK = os.path.join(HERE, "check-deploy-current.sh")
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    ROOT, "reports/orchestrator/instruments", "deploy-current.json")

if not os.path.exists(CHECK):
    json.dump({"status": "vacuous", "checked": 0, "vacuous_kind": "wiring",
               "detail": f"VACUOUS - {CHECK} is missing; the wrapper measures nothing.",
               "inputs": []}, open(OUT, "w"), indent=1)
    sys.exit(2)

p = subprocess.run(["bash", CHECK], capture_output=True, text=True, cwd=ROOT)
out = (p.stdout + p.stderr).strip()
first = out.splitlines()[0] if out else "(no output)"
# checked>0 matters: the runner treats checked==0 as VACUOUS, and a wrapper that always
# reported 0 would make a real pass indistinguishable from an instrument that stopped looking.
# exit 0=current, 1=STALE(fail), 2=CHECK_BROKEN/could-not-look(vacuous — NOT a stale-deploy signal).
# (Fixed 2026-09-20, panel w8wvobuu9 f4: the old `else "fail"` collapsed exit 2 into fail, mislabelling
#  a TLS/curl-unreachable probe as a stale deploy and destroying the shell's vacuity distinction.)
json.dump({"status": "pass" if p.returncode == 0 else ("vacuous" if p.returncode == 2 else "fail"),
           "checked": 1, "detail": first[:400],
           "inputs": [os.path.relpath(CHECK, ROOT)]}, open(OUT, "w"), indent=1)
print(out)
sys.exit(p.returncode)
