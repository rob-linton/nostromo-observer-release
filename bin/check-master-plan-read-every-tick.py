#!/usr/bin/env python3
"""Operator directive 2026-08-02: "make sure the master plan is being referenced every
tick and super-tick".

OBSERVABLE: every /tick decision row carries master_plan_sha — the sha of MASTER_PLAN.md
as actually read that tick. A tick that did not read it cannot produce the field.

COMPLIANT WHEN: every tick in the last 10 recorded ticks carries the field on at least
one row, AND the sha matches the file's current sha for the most recent tick.

Exit 0 MET · 1 VIOLATED · 2 CANNOT-TELL. Non-vacuity: zero rows is CANNOT-TELL, not a pass.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, subprocess, sys, os, glob, collections

repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
mp = os.path.join(repo, "MASTER_PLAN.md")
if not os.path.exists(mp):
    print("CANNOT TELL: MASTER_PLAN.md not found"); sys.exit(2)
# THE HASH IS THE ORACLE, SO A FAILED HASH IS "COULD NOT LOOK", NOT A VERDICT. This line
# used to take .stdout[:12] with no returncode check: if shasum were absent, or the file
# unreadable, `cur` became "" and the comparison below reported VIOLATED "stale read" with
# an empty sha — a could-not-look wearing the clothes of a compliance failure, and one that
# would send the fleet chasing a tick that read the plan perfectly well.
# The try/except is not decoration: subprocess RAISES FileNotFoundError when the binary is
# absent rather than returning non-zero, so a returncode check alone still crashed to exit 1
# — measured, when this fix was falsified by running it with shasum off PATH.
try:
    _sha = subprocess.run(["shasum", "-a", "256", mp], capture_output=True, text=True)
    _rc, _out = _sha.returncode, _sha.stdout
except OSError as e:
    _rc, _out = -1, ""
    print(f"CANNOT TELL: cannot run shasum ({e})")
if _rc != 0 or not _out.strip():
    print(f"CANNOT TELL: could not hash MASTER_PLAN.md (shasum exit {_rc}) — with no "
          f"current sha there is nothing to compare a tick's recorded sha against, and "
          f"an empty sha would read as a 'stale read' VIOLATION that nobody could fix")
    sys.exit(2)
cur = _out[:12]

logs = sorted(glob.glob(os.path.join(repo, "reports/orchestrator/orchestrator-*.jsonl")))
if not logs:
    print("CANNOT TELL: no decision logs"); sys.exit(2)
rows = []
for p in logs[-2:]:
    for l in open(p, errors="ignore"):
        if not l.strip().startswith("{"):
            continue
        try: rows.append(json.loads(l))
        except Exception: pass
if not rows:
    print("CANNOT TELL: decision logs present but empty — a broken reader, not a clean pass")
    sys.exit(2)

byts = collections.OrderedDict()
for r in rows:
    byts.setdefault(r.get("ts", "")[:19], []).append(r)
ticks = list(byts.items())[-10:]
if len(ticks) < 2:
    print(f"CANNOT TELL: only {len(ticks)} tick(s) recorded"); sys.exit(2)

missing = [ts for ts, rs in ticks if not any(r.get("master_plan_sha") for r in rs)]
latest_ts, latest_rows = ticks[-1]
latest_sha = next((r.get("master_plan_sha") for r in latest_rows if r.get("master_plan_sha")), None)

print(f"ticks examined: {len(ticks)} | current MASTER_PLAN sha: {cur}")
if missing:
    print(f"VIOLATED: {len(missing)} of {len(ticks)} ticks carry NO master_plan_sha — "
          f"MASTER_PLAN was not read: {missing[:4]}")
    sys.exit(1)
if latest_sha != cur:
    print(f"VIOLATED: latest tick recorded sha {latest_sha}, file is now {cur} — stale read")
    sys.exit(1)
print("MET: every recorded tick carries a master_plan_sha and the latest matches the file")
sys.exit(0)
