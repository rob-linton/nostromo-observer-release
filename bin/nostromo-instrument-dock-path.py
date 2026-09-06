#!/usr/bin/env python3
"""I18 `dock-path` — is the DOCKING path healthy right now, and can this ship mint?

WHY IT EXISTS. `bin/nostromo-dock-rehearsal.py` proved the whole path 13/13 — once.
A one-off proof decays: the next broker, bridge or viewer change can break the dock
and nobody would know until the operator answers and the GO fails. That is the same
shape as every frozen-artifact check retired today — a measurement that HAPPENED
rather than a property that HOLDS.

WHAT IT RUNS. The rehearsal, which stands up a private console + bridge + broker,
each on its own port with its own `mktemp -d` dir and its own password, and drives
mint -> browser decode -> dock -> ship in fleet -> question -> visible in console ->
answered from the console -> ship sees the answer. It never touches /home/flag,
:8930, the live broker, and restarts nothing.

THE THREE KINDS OF LEG, and the distinction is the whole game:

  setup      the rig booting. A setup failure means the rig did not run, so this
             says NOTHING about the docking path -> VACUOUS (2), never FAIL and
             never pass. A failure is normally trusted, so a red for the wrong
             reason is worse than a false green.
  path       the docking sequence itself. A failure here is a real red and names
             the leg.
  readiness  can THIS SHIP mint a docking code right now. Separate on purpose: red
             here means "the operator has not set a reachable bridge address yet"
             (the DALLAS-q5 signal), not "the path regressed". It flips green the
             moment BRIDGE_BIND is reachable or NOSTROMO_VPN_ADDR is set, with
             nobody re-running anything by hand.

TIER: gated, NOT per-tick. Measured cost is ~2.6 s, which is cheap in wall-clock —
but the tick host (the controller clone) has no flagbridge build, so as a tick
instrument this would report VACUOUS on every tick, and a vacuous instrument is a
FAILURE in this contract. A permanently-red roll-up for a reason unrelated to
docking is worse than not running. It resolves the console binary through a ladder
ending at the deployed /usr/local/bin one, and RECORDS which it used, because a
repo build and the deployed build are different subjects.

    bin/nostromo-instruments.sh --gated        # run the gated tier
    bin/nostromo-instruments.sh --only I18
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import pathlib
import subprocess

_p = pathlib.Path(__file__).with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT, SLUG = "I18", "dock-path"
REHEARSAL = pathlib.Path(__file__).with_name("nostromo-dock-rehearsal.py")
TIMEOUT_S = 180


def main() -> None:
    if not REHEARSAL.exists():
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[str(REHEARSAL)],
                    reason=f"the rehearsal is missing at {REHEARSAL} — cannot exercise the docking path")
        return
    try:
        out = subprocess.run(["python3", str(REHEARSAL), "--json"],
                             capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[str(REHEARSAL)],
                    reason=f"the rig did not finish within {TIMEOUT_S}s — it did not run, so this "
                           "proves nothing about the docking path")
        return
    try:
        res = json.loads((out.stdout or "").strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[str(REHEARSAL)],
                    reason="the rig produced no parseable verdict — unreadable input, "
                           f"not an empty one: {(out.stderr or out.stdout or '')[:160]}")
        return

    steps = res.get("steps") or []
    setup = [s for s in steps if s.get("kind") == "setup"]
    path = [s for s in steps if s.get("kind") == "path"]
    ready = [s for s in steps if s.get("kind") == "readiness"]
    subject = res.get("subject") or {}

    # THE RIG DID NOT BOOT -> VACUOUS. This is the trap the instrument exists to
    # avoid: reporting a red that means "my fixture didn't start".
    broken_setup = [s for s in setup if not s["pass"]]
    if broken_setup or not path:
        why = ", ".join(f"{s['step']}: {json.dumps(s['evidence'])[:90]}" for s in broken_setup) \
            or "the rig produced no path legs at all"
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[str(REHEARSAL)],
                    reason=f"the RIG failed to start ({why}) — this run says nothing about the "
                           "docking path; it is UNKNOWN, not a pass and not a path failure")
        return

    findings = []
    for s in path:
        if not s["pass"]:
            findings.append({
                "kind": "dock_path_broken",
                "leg": s["step"],
                "evidence": s["evidence"],
                "why": "the docking sequence broke at this leg — the operator's GO would fail here",
            })
    for s in ready:
        if not s["pass"]:
            ev = s["evidence"] or {}
            findings.append({
                "kind": "ship_cannot_mint",
                "evidence": ev,
                "why": "this ship cannot mint a docking code yet (the DALLAS-q5 signal). NOT a "
                       "path regression — the path legs above are the health check. Fix: "
                       + str(ev.get("fix") or "set a reachable bridge address"),
            })

    ms = res.get("total_ms") or sum(s.get("ms", 0) for s in steps)
    lead = ("the docking PATH is broken" if any(f["kind"] == "dock_path_broken" for f in findings)
            else "the docking path is healthy" )
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=len(path) + len(ready),
        findings=findings,
        detail=(f"{lead}: {sum(1 for s in path if s['pass'])}/{len(path)} path legs pass"
                f" · {sum(1 for s in ready if s['pass'])}/{len(ready)} readiness"
                f" · {ms} ms · console binary {subject.get('console')}"
                f" (private rig — not the live service)"),
        inputs=[str(REHEARSAL)],
    )


if __name__ == "__main__":
    main()
