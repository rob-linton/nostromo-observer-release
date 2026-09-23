#!/usr/bin/env python3
"""nostromo-floor.py — run the /tick deterministic FLOOR and compute CLOSE-OR-BLOCK from EXIT CODES.

Why this exists (adversary panel wf_2095d21d-bd5, finding C2, 2026-09-23 — operator chose
"fix the critical one now" in /blockers): CLOSE-OR-BLOCK — the forcing function harness v2 is
built around — was enforced only by PROSE. Nothing read the gates' exit codes; the tick model
ran each gate, read its text, and narrated a verdict. On the tick that prompted the finding,
escalation-aging and close-without-fix both exited 2 with "treat as a FAILURE" in their own
verdicts, and the operator surface said "CLOSE-OR-BLOCK: not blocked" / "everything passes".
A forcing function whose verdict is typed by the party it constrains is not a forcing function.

This is NOT a per-directive instrument and NOT the retired nostromo-instruments.sh ledger run:
it runs the SAME seven floor gates tick.md Step 0 already lists, and turns their exit codes into
the ONE verdict tick.md defines — mechanically, so the model reports it instead of composing it.

Rule (tick.md Step 0, CLOSE-OR-BLOCK):
  * escalation-aging, close-without-fix, claim-vs-rerun  — BLOCKING gates:
      rc 1            -> BLOCKED (a real finding)
      rc 2 DRIED-UP   -> VACUOUS (input present but empty) — NOT a block, but reported as VACUOUS,
                         never as "clean" (the panel's C2 was exactly that conflation)
      rc 2 WIRING / CANNOT-SEE -> GATE-ERROR -> BLOCKED (the gate could not read its input: blind)
      any other rc, a timeout, or a missing gate script -> GATE-ERROR -> BLOCKED (fail closed:
                         a crashed forcing function must never read as a quiet pass)
  * controller-clone-fresh, unmerged-work, deploy-current, category-vocabulary — INFO gates:
      reported with their code; never block (they are acted on by the tick, not forced).

Exit: 1 when BLOCKED, else 0. `--json` prints one JSON object (for harness-summary attention.floor).
`--gates-dir` points at a directory of gate scripts (tests); default: this script's directory.
Read-only: runs gates, mutates nothing.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import datetime
import json
import pathlib
import subprocess
import sys

BLOCKING = ("escalation-aging", "close-without-fix", "claim-vs-rerun")
INFO = ("controller-clone-fresh", "unmerged-work", "deploy-current", "category-vocabulary")
ORDER = ("controller-clone-fresh", "unmerged-work", "claim-vs-rerun", "deploy-current",
         "category-vocabulary", "escalation-aging", "close-without-fix")
TIMEOUT_S = 120


def run_gate(gates_dir: pathlib.Path, slug: str) -> dict:
    script = gates_dir / f"nostromo-instrument-{slug}.py"
    if not script.is_file():
        return {"rc": None, "line": f"gate script missing: {script}"}
    try:
        p = subprocess.run([sys.executable, str(script)], capture_output=True, text=True,
                           timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"rc": None, "line": f"gate timed out after {TIMEOUT_S}s"}
    except Exception as exc:  # noqa: BLE001 — any launch failure is a gate error, never a pass
        return {"rc": None, "line": f"gate failed to launch: {type(exc).__name__}: {exc}"}
    out = (p.stdout or "").strip() or (p.stderr or "").strip()
    first = out.splitlines()[0] if out else "(no output)"
    return {"rc": p.returncode, "line": first[:300]}


def verdict_for(slug: str, rc, line: str = "") -> str:
    if rc == 0:
        return "PASS"
    if rc == 1:
        return "FAIL"
    if rc == 2:
        # The shared instrument lib splits vacuity in two (nostromo-instrument-lib.py):
        # DRIED-UP = the input is present and simply empty (a quiet ledger — legitimately not a
        # block); WIRING / CANNOT-SEE = the gate could not READ its input at all. A BLOCKING gate
        # that cannot see its subject is a blind forcing function, so that half fails closed.
        if slug in BLOCKING and ("VACUOUS(WIRING)" in line or "VACUOUS(CANNOT-SEE)" in line):
            return "GATE-ERROR"
        return "VACUOUS"
    return "GATE-ERROR"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="print one JSON object")
    ap.add_argument("--gates-dir", default=str(pathlib.Path(__file__).resolve().parent))
    args = ap.parse_args()
    gates_dir = pathlib.Path(args.gates_dir)

    gates, blocking = {}, []
    for slug in ORDER:
        r = run_gate(gates_dir, slug)
        v = verdict_for(slug, r["rc"], r["line"])
        gates[slug] = {"rc": r["rc"], "verdict": v, "blocking_gate": slug in BLOCKING,
                       "line": r["line"]}
        if slug in BLOCKING and v in ("FAIL", "GATE-ERROR"):
            blocking.append(f"{slug}:{v}")

    state = "BLOCKED" if blocking else "CLEAR"
    now = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
    if args.json:
        print(json.dumps({"ts": now, "close_or_block": state, "blocking": blocking,
                          "gates": gates}, separators=(",", ":")))
    else:
        for slug in ORDER:
            g = gates[slug]
            tag = "BLOCKING" if g["blocking_gate"] else "info"
            print(f"{slug:24s} rc={g['rc']!s:4s} {g['verdict']:10s} [{tag}] {g['line'][:150]}")
        print(f"CLOSE-OR-BLOCK: {state}" + (f" ({', '.join(blocking)})" if blocking else ""))
    return 1 if blocking else 0


if __name__ == "__main__":
    sys.exit(main())
