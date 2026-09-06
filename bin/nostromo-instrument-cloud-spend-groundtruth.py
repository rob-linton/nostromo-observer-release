#!/usr/bin/env python3
"""I11 `cloud-spend-groundtruth` — is there a POSITIVE, account-wide artifact proving what
is running in AWS?

WHY THIS IS AN INSTRUMENT AT ALL. `bin/check-cloud-spend-groundtruth.py` has existed and
read a real billing system for some time, and was wired to nothing: not in the instrument
set, not in either ledger, not in ORCHESTRATOR_STATUS.md. The fleet built ten instruments
over artifacts it authors itself while the only checks that read AWS ran nowhere. A gate
nobody runs is indistinguishable from a gate that passes.

WHAT IT MEASURES. The gate refuses to read "no artifact" as "no spend" — run 1 missed six
orphaned instances exactly that way. So `checked` here is the number of positive artifacts
available to it (0 or 1), and CHECK_BROKEN is deliberately mapped to VACUOUS, which this
runner already counts as a FAILURE, never as quiet:

    gate exit 0  MET           -> checked=1, no findings   -> pass
    gate exit 1  VIOLATED      -> checked=1, findings      -> fail
    gate exit 2  CHECK_BROKEN  -> checked=0                -> VACUOUS (loud)

Produce the artifact it wants with `python3 bin/aws-orphan-sweep.py` (read-only).

ENV KNOBS
    NOSTROMO_CONTROLLER_REPO   repo whose reports/orchestrator holds the artifacts
    NOSTROMO_INSTRUMENTS_DIR   where the verdict JSON is written

EXIT: 0 pass, 1 fail (the artifact shows orphans / is malformed), 2 VACUOUS (no artifact —
nobody attested, which is not the same as nothing running).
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

IDENT, SLUG = "I11", "cloud-spend-groundtruth"

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

GATE = pathlib.Path(__file__).resolve().with_name("check-cloud-spend-groundtruth.py")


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
    inputs = [os.environ.get("NOSTROMO_CONTROLLER_REPO") or str(GATE.parents[1] / "reports" / "orchestrator")]
    if rc == 0:
        lib.emit(ident=IDENT, slug=SLUG, checked=1, findings=[], detail=msg[:140], inputs=inputs)
    elif rc == 1:
        lib.emit(ident=IDENT, slug=SLUG, checked=1, findings=[msg], detail=msg[:140], inputs=inputs)
    else:
        # CHECK_BROKEN. The absence of an attestation is the finding; treating it as a pass
        # is the exact defect the gate was hardened against.
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail=msg[:140], inputs=inputs,
                 vacuous_reason="no positive account-wide artifact — run bin/aws-orphan-sweep.py")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit exits through here — swallowing it reports a false "crashed"
    except BaseException as exc:  # noqa: BLE001 — an instrument must never raise
        lib.emit(ident=IDENT, slug=SLUG, checked=0, findings=[],
                 detail="instrument crashed: %s: %s" % (type(exc).__name__, str(exc)[:120]),
                 inputs=[], vacuous_reason="instrument crashed")
