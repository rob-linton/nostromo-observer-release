#!/usr/bin/env python3
"""Selftest for bin/nostromo-lane-state.py: empty file prompt, re-injection, per-cwd keys, the size cap, bad input."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, pathlib, subprocess, sys, tempfile
TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-lane-state.py")
D = tempfile.mkdtemp(prefix="lane-state-selftest-")
ENV = dict(os.environ, NOSTROMO_LANE_STATE_DIR=D)
FAILS = []
def check(n, c):
    print(("PASS " if c else "FAIL ") + n)
    if not c: FAILS.append(n)
def hook(stdin):
    return subprocess.run([sys.executable, str(TOOL)], input=stdin, capture_output=True, text=True, env=ENV, timeout=30)
r = hook('{"cwd": "/src/lane-a", "source": "startup"}')
path = r.stdout.splitlines()[0].split(": ", 1)[1]
check("first start: names the file and says it is empty", r.returncode == 0 and "Empty." in r.stdout and path.endswith(".md"))
pathlib.Path(path).write_text("PR #12, plan PLANS/x.md, next: fix finding 3\n")
r = hook('{"cwd": "/src/lane-a", "source": "compact"}')
check("after a compaction: the notes come back with the source", "fix finding 3" in r.stdout and "after compact" in r.stdout)
r2 = hook('{"cwd": "/src/lane-b", "source": "clear"}')
check("another cwd gets its own file", r2.stdout.splitlines()[0] != r.stdout.splitlines()[0] and "Empty." in r2.stdout)
pathlib.Path(path).write_text("x" * 9000)
r = hook('{"cwd": "/src/lane-a", "source": "resume"}')
check("an oversized file is cut at 6 KB", "[cut at 6 KB" in r.stdout and r.stdout.count("x") <= 6100)
r = hook("not json")
check("bad stdin never fails the session", r.returncode == 0 and "LANE STATE FILE:" in r.stdout)
lane = tempfile.mkdtemp(prefix="lane-clone-")
r = hook(json.dumps({"cwd": lane, "source": "startup"}))
f = pathlib.Path(r.stdout.splitlines()[0].split(": ", 1)[1])
f.write_text("old plan: PR #9\n")
a = subprocess.run([sys.executable, str(TOOL), "--archive", lane], capture_output=True, text=True, env=ENV, timeout=30)
arch = list((pathlib.Path(D) / "archive").glob(f.stem + "-*.md"))
check("--archive moves a clone's notes aside, never deletes them", a.returncode == 0 and not f.exists()
      and len(arch) == 1 and "old plan" in arch[0].read_text())
r = hook(json.dumps({"cwd": lane, "source": "clear"}))
check("after --archive the next /clear starts empty", "Empty." in r.stdout and "old plan" not in r.stdout)
a = subprocess.run([sys.executable, str(TOOL), "--archive", lane], capture_output=True, text=True, env=ENV, timeout=30)
check("--archive with nothing to move exits 0", a.returncode == 0 and "none for" in a.stdout)
a = subprocess.run([sys.executable, str(TOOL), "--archive"], capture_output=True, text=True, env=ENV, timeout=30)
check("--archive without a dir is a usage error (2)", a.returncode == 2)
print(f"\n{len(FAILS)} FAIL(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
