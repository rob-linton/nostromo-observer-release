#!/usr/bin/env python3
"""RED-provable regression test for I6 fleet-inbox-live's INDEPENDENT SECOND ORACLE.

WHY THIS EXISTS. I6 was the unknown-flattened-to-zero defect sitting inside the instrument that
verifies DoD-8 (Fleet Inbox): on 2026-09-06 the ship's broker held DALLAS-q1 open, the console
listed zero, and I6 RETURNED PASS — it flagged a missing question only from the CONSOLE's payload
and never asked the ship. The fix (2026-09-07) added `ship_side_truth()` (a direct read of the
box's own broker `/questions?since=0`) and `cross_check()`, and wired them into main() so an
unreachable ship is VACUOUS, never a green zero. That fix shipped WITHOUT a test — so nothing
stops it silently regressing back to the console-only zero. This is that guard.

It proves the second oracle BOTH ways:
  * the pure `cross_check` catches a console that under-reports (or omits) a ship the ship's own
    /questions says has open questions; and does NOT false-positive when the two AGREE;
  * end-to-end, an UNREACHABLE ship makes the instrument exit 2 (VACUOUS), NOT 0 — and mutating
    out the unreachable->vacuous guard flips it to a green 0, proving the guard is load-bearing.

Exit: 0 all arms behaved · 1 a RED arm did not go red / a GREEN arm did not pass.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util, os, pathlib, subprocess, sys, tempfile, shutil

HERE = pathlib.Path(__file__).resolve().parent
INSTR = HERE / "nostromo-instrument-fleet-inbox-live.py"

def load(path):
    spec = importlib.util.spec_from_file_location("i6_under_test", str(path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

ARMS = 0; FAILS = 0
def ok(label, cond):
    global ARMS, FAILS
    ARMS += 1
    if cond: print(f"  ok   {label}")
    else: print(f"  BAD  {label}"); FAILS += 1

m = load(INSTR)

# ---- 1. pure cross_check: the second oracle catches a lying console zero -------------------
# reachable ship holds 2 open; console lists it with 0 -> a finding (NOT empty).
f = m.cross_check({"reachable": True, "instance_id": "iid-dallas-0", "callsign": "DALLAS",
                   "open": 2, "open_ids": ["DALLAS-q1", "DALLAS-q2"]},
                  [{"ship": "iid-dallas-0", "open_questions": 0, "open_questions_raw": "0"}])
ok("console under-reports a ship the ship says has 2 open -> finding", any(x["kind"] == "console_under_reports_ship" for x in f))

# reachable ship holds 1 open; console's fleet does not contain it at all -> a finding.
f = m.cross_check({"reachable": True, "instance_id": "iid-kane-1", "callsign": "KANE",
                   "open": 1, "open_ids": ["KANE-q1"]},
                  [{"ship": "iid-dallas-0", "open_questions": 0}])
ok("ship absent from console while holding 1 open -> finding", any(x["kind"] == "ship_absent_from_console" for x in f))

# AGREEMENT: ship says 1, console lists 1 -> NO finding (no false positive).
f = m.cross_check({"reachable": True, "instance_id": "iid-dallas-0", "open": 1, "open_ids": ["DALLAS-q1"]},
                  [{"ship": "iid-dallas-0", "open_questions": 1, "open_questions_raw": "1"}])
ok("ship and console AGREE (1==1) -> no false positive", f == [])

# UNREACHABLE ship -> cross_check returns [] (the caller must turn this into VACUOUS, tested below).
ok("unreachable ship -> cross_check defers (empty), never a fabricated pass",
   m.cross_check({"reachable": False, "why": "no broker"}, [{"ship": "x", "open_questions": 0}]) == [])

# ---- 2. end-to-end: an unreachable ship is VACUOUS (exit 2), NEVER a green 0 ---------------
def run_instrument(instr_path, extra_env):
    """Run the instrument with a STUB poller (valid INBOX, one ok ship, exit 0) and an
    unreachable ship (NOSTROMO_REVIEW_OBSERVER_TERM_DIR points at an empty dir -> no broker token). A correct
    instrument must exit 2 (cannot corroborate the console -> UNKNOWN)."""
    d = tempfile.mkdtemp()
    poller = pathlib.Path(d) / "poll.sh"
    poller.write_text('#!/usr/bin/env bash\n'
                      'echo "INBOX: open_badge=0 questions=0"\n'
                      'echo "   ok iid-dallas-0 health=online age=1000ms open_questions=0"\n')
    poller.chmod(0o755)
    empty_term = pathlib.Path(d) / "term-empty"; empty_term.mkdir()
    out = pathlib.Path(d) / "out"; out.mkdir()
    env = dict(os.environ)
    env.update({
        "NOSTROMO_INBOX_POLLER": str(poller),
        "NOSTROMO_REVIEW_OBSERVER_TERM_DIR": str(empty_term),   # no token -> ship_side_truth unreachable
        "NOSTROMO_INSTRUMENTS_DIR": str(out),
    })
    env.update(extra_env)
    r = subprocess.run([sys.executable, str(instr_path)], capture_output=True, text=True, env=env)
    shutil.rmtree(d, ignore_errors=True)
    return r.returncode, (r.stdout + r.stderr)

rc, blob = run_instrument(INSTR, {})
ok("GREEN check: stub poller + unreachable ship -> VACUOUS (exit 2), not 0", rc == 2)
ok("     and the reason names the un-corroborated ship", "corroborate" in blob or "reach this ship" in blob.lower())

# ---- 3. RED proof by mutation: delete the unreachable->VACUOUS guard -> it flips to a 0 ----
# Inject the EXACT defect: treat an unreachable ship as reachable (skip the guard). A regressed
# instrument then exits 0/1 (a green/finding zero) instead of VACUOUS — which THIS test catches.
mut_dir = tempfile.mkdtemp()
mut = pathlib.Path(mut_dir) / "nostromo-instrument-fleet-inbox-live.py"
# copy the lib next to the mutant so its by-name import resolves
shutil.copy(HERE / "nostromo-instrument-lib.py", pathlib.Path(mut_dir) / "nostromo-instrument-lib.py")
src = INSTR.read_text()
DEFECT_ANCHOR = '    ship = ship_side_truth()\n    if not ship.get("reachable"):'
assert src.count(DEFECT_ANCHOR) == 1, "anchor drifted — re-locate the unreachable guard before trusting this RED arm"
mutated = src.replace(DEFECT_ANCHOR,
                      '    ship = ship_side_truth()\n    if False:  # MUTATION: unknown flattened to zero',
                      1)
mut.write_text(mutated)
rc_m, _ = run_instrument(mut, {})
shutil.rmtree(mut_dir, ignore_errors=True)
ok("RED proof: deleting the unreachable->VACUOUS guard makes it exit non-2 (the defect)", rc_m != 2)

print(f"\nself-test: {ARMS} arms, {FAILS} failed")
sys.exit(1 if FAILS else 0)
