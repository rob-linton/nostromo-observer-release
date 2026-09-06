#!/usr/bin/env python3
"""I12 `current-plan-budget` — is anything still BILLING against a completed/retired plan?

WHY THIS IS AN INSTRUMENT AT ALL. `bin/check-current-plan-budget.py` reads a real billing
system — EC2 `describe-instances` — and was wired to nothing: absent from the instrument
set, from both ledgers, and from ORCHESTRATOR_STATUS.md. It was already finding a real
orphan (a t4g.small tagged to a retired plan, still running) that nothing surfaced.

WHAT IT MEASURES. Running/pending instances tagged to a COMPLETED/RETIRED plan — an ORPHAN
still costing money after its plan ended. CHECK_BROKEN maps to VACUOUS, which this runner
counts as a FAILURE: a gate that cannot reach AWS has not established that nothing is
running, and must never read as quiet.

    gate exit 0  MET           -> checked=1, no findings   -> pass
    gate exit 1  VIOLATED      -> checked=1, findings      -> fail
    gate exit 2  CHECK_BROKEN  -> checked=0                -> VACUOUS (loud)

SCOPE LIMIT, worth knowing: this gate scans ONE region (CURRENT_PLAN_REGION, default
ap-southeast-2). A measured sweep on 2026-09-07 found 24 billable instances account-wide
against 17 in that region — 7 outside it. I11 is the account-wide half; this one is the
plan-tag half. Neither subsumes the other.

ENV KNOBS
    CURRENT_PLAN_REGION        EC2 region to scan (default ap-southeast-2)
    CURRENT_PLAN_TAGS / RETIRED_PLAN_TAGS   plan-tag overrides
    NOSTROMO_INSTRUMENTS_DIR   where the verdict JSON is written

EXIT: 0 pass, 1 fail (an orphan is still billing), 2 VACUOUS (AWS unreachable — which is
not the same as nothing running).
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib
import subprocess
import sys

IDENT, SLUG = "I12", "current-plan-budget"

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

GATE = pathlib.Path(__file__).resolve().with_name("check-current-plan-budget.py")


def main() -> None:
    if not GATE.exists():
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail="VACUOUS — the gate script is missing; nothing was measured.",
                 inputs=[str(GATE)], vacuous_reason="gate script missing")
        return
    try:
        p = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, timeout=120)
        rc, out, err = p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except Exception as exc:  # noqa: BLE001
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail=f"VACUOUS — gate could not run: {type(exc).__name__}",
                 inputs=[str(GATE)], vacuous_reason=f"gate crashed: {exc}"[:160])
        return
    msg = (out or err or f"gate exit {rc}").splitlines()[0][:300]
    inputs = ["ec2:DescribeInstances@" + os.environ.get("CURRENT_PLAN_REGION", "ap-southeast-2")]
    if rc == 0:
        lib.emit(ident=IDENT, slug=SLUG, checked=1, findings=[], detail=msg[:140], inputs=inputs)
    elif rc == 1:
        lib.emit(ident=IDENT, slug=SLUG, checked=1, findings=[msg], detail=msg[:140], inputs=inputs)
    else:
        # CHECK_BROKEN — AWS unreadable. Not knowing is not the same as nothing running.
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail=msg[:140], inputs=inputs,
                 vacuous_reason="gate could not read AWS (credentials/region/network)")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit exits through here — swallowing it reports a false "crashed"
    except BaseException as exc:  # noqa: BLE001 — an instrument must never raise
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail="instrument crashed: %s: %s" % (type(exc).__name__, str(exc)[:120]),
                 inputs=[], vacuous_reason="instrument crashed")
