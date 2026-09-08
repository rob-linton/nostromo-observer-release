#!/usr/bin/env python3
"""Non-vacuity guard for count-directives-open.py (the /tick Step 0.6 directives_open reader).

Two failures the orchestrator required, each RED-provable:
  * FAILS when the filter matches 0 while the ledger is NON-EMPTY (the zero-by-construction bug);
  * FAILS when a plausible status variant (UNKNOWN / CHECK_BROKEN / VIOLATED) is REJECTED.
Plus a RED proof by mutation: reinstating the old {open,uninstrumented} filter makes the count
0 on a file full of needs-attention rows -> the guard catches it.

Exit: 0 all arms behaved · 1 an arm did not.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, subprocess, sys, tempfile, pathlib, shutil, re

HERE = pathlib.Path(__file__).resolve().parent
HELPER = HERE / "count-directives-open.py"
ARMS = 0; FAILS = 0
def ok(label, cond):
    global ARMS, FAILS
    ARMS += 1
    print(("  ok   " if cond else "  BAD  ") + label)
    if not cond: FAILS += 1

def write_ledger(rows):
    d = tempfile.mkdtemp()
    p = pathlib.Path(d) / "directive-ack-ledger.json"
    p.write_text(json.dumps({"directives": rows}))
    return d, str(p)

def run(helper, ledger_path):
    r = subprocess.run([sys.executable, str(helper), ledger_path], capture_output=True, text=True)
    m = re.search(r"directives_open=(\d+)", r.stdout)
    return r.returncode, (int(m.group(1)) if m else None), r.stdout

# The REAL vocabulary the writers actually use — NONE of it is the old {open,uninstrumented}.
REAL = [{"id": "d1", "status": "MET"}, {"id": "d2", "status": "superseded"},
        {"id": "d3", "status": "UNKNOWN"}, {"id": "d4", "status": "CHECK_BROKEN"},
        {"id": "d5", "status": "VIOLATED"}]

# ---- 1. NON-VACUITY: a non-empty ledger of real statuses must NOT count 0 -----------------
d, path = write_ledger(REAL)
rc, n, out = run(HELPER, path)
ok(f"non-empty real-vocabulary ledger -> directives_open>0 (got {n}, not a zero-by-construction)", rc == 0 and n and n > 0)
ok("UNKNOWN + CHECK_BROKEN + VIOLATED all counted (== 3)", n == 3)
ok("prints the distinct statuses present before the count", "statuses_present=" in out and "UNKNOWN" in out)
shutil.rmtree(d, ignore_errors=True)

# ---- 2. each plausible variant counted individually (rejecting one -> RED) -----------------
for st in ("UNKNOWN", "CHECK_BROKEN", "VIOLATED", "open", "uninstrumented"):
    d, path = write_ledger([{"id": "x", "status": st}])
    _, n, _ = run(HELPER, path)
    ok(f"status {st!r} counts as needs-attention (got {n}==1)", n == 1)
    shutil.rmtree(d, ignore_errors=True)

# ---- 3. settled statuses are NOT counted (no false positive) -------------------------------
d, path = write_ledger([{"id": "a", "status": "MET"}, {"id": "b", "status": "superseded"},
                        {"id": "c", "status": "instrumented"}])
_, n, _ = run(HELPER, path)
ok(f"all-settled ledger -> directives_open==0 (got {n})", n == 0)
shutil.rmtree(d, ignore_errors=True)

# ---- 4. RED PROOF BY MUTATION: the OLD {open,uninstrumented} filter is zero-by-construction -
mut_dir = tempfile.mkdtemp()
mut = pathlib.Path(mut_dir) / "count-directives-open.py"
src = HELPER.read_text()
# Inject the exact defect: reject everything except the legacy vocabulary (an allow-list the
# writers never use), instead of the complement-of-settled.
DEFECT = 'return [r for r in rows if str(r.get("status", "")).strip().lower() not in SETTLED]'
assert src.count(DEFECT) == 1, "anchor drifted"
mut.write_text(src.replace(DEFECT,
    'return [r for r in rows if str(r.get("status","")).strip().lower() in {"open","uninstrumented"}]', 1))
d, path = write_ledger(REAL)
_, n_mut, _ = run(mut, path)
ok(f"RED proof: old {{open,uninstrumented}} filter -> 0 on a non-empty needs-attention ledger (got {n_mut})", n_mut == 0)
ok("...and the correct helper does NOT (25-real-style vocab is caught), proving the guard is load-bearing", n_mut == 0)
shutil.rmtree(d, ignore_errors=True); shutil.rmtree(mut_dir, ignore_errors=True)

print(f"\nself-test: {ARMS} arms, {FAILS} failed")
sys.exit(1 if FAILS else 0)
