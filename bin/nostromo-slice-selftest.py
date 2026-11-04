#!/usr/bin/env python3
"""Selftest for bin/nostromo-slice: exit codes, slices, re-attach, kill, bash -c, unknown ids. Uses a temp
NOSTROMO_SLICE_DIR; runs in about 10 s."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import pathlib
import subprocess
import sys
import tempfile
import time

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-slice")
D = tempfile.mkdtemp(prefix="slice-selftest-")
ENV = dict(os.environ, NOSTROMO_SLICE_DIR=D)
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def s(*args, timeout=60):
    return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=ENV, timeout=timeout)


def run_id(out):
    for ln in out.splitlines():
        if ln.startswith("SLICE id="):
            return ln.split()[1][3:]
    return None


r = s("run", "--", "bash", "-c", "echo hello; exit 3")
check("a quick command finishes inside the slice with its own exit code (3)", r.returncode == 3)
check("its output tail and an EXIT line are printed", "hello" in r.stdout and "EXIT 3" in r.stdout)

r = s("run", "--", "for i in 1 2 3; do echo line$i; done")
check("one argument runs through bash -c", r.returncode == 0 and "line3" in r.stdout)

t0 = time.monotonic()
r = s("run", "--slice", "1", "--", "bash", "-c", "echo start; sleep 4; echo done-x; exit 0")
rid = run_id(r.stdout)
check(f"a long command returns 75 (RUNNING) after the slice ({time.monotonic() - t0:.1f}s)",
      r.returncode == 75 and "RUNNING id=" in r.stdout and time.monotonic() - t0 < 4)
check("the run id is printed first", rid is not None and r.stdout.startswith("SLICE id="))
r = s("wait", rid, "--slice", "10")
check("wait re-attaches and returns the final exit code with the output", r.returncode == 0 and "done-x" in r.stdout)
r = s("wait", rid, "--slice", "1")
check("waiting on a finished run returns at once with its exit code", r.returncode == 0 and "EXIT 0" in r.stdout)

r = s("run", "--slice", "1", "--tail", "2", "--", "bash", "-c", "seq 1 50; sleep 30")
rid2 = run_id(r.stdout)
r = s("kill", rid2)
check("kill stops the process group", "killed process group" in r.stdout)
r = s("wait", rid2, "--slice", "5")
check("a killed run ends with a non-zero exit", r.returncode != 0 and r.returncode != 75)
r = s("tail", rid2, "-n", "3")
check("tail -n prints the last lines", r.stdout.strip().splitlines()[-1] == "50")

r = s("run", "--tail", "5", "--", "seq 1 211")
check("a cut tail says so first, with the full line count", r.returncode == 0
      and "CUT showing the last 5 of 211 lines" in r.stdout and r.stdout.find("CUT ") < r.stdout.find("\n207\n")
      and "full log 211 lines" in r.stdout)
r = s("run", "--tail", "60", "--", "seq 1 3")
check("a short log prints no CUT line", r.returncode == 0 and "CUT " not in r.stdout and "full log 3 lines" in r.stdout)
r = s("run", "--", "printf 'a\\nb'")
check("a last line without a newline is counted", "full log 2 lines" in r.stdout)

r = s("wait", "nope")
check("an unknown id is a usage error (2)", r.returncode == 2)
r = s("run", "cmd-without-separator")
check("run without -- is a usage error (2)", r.returncode == 2)
r = s("list")
check("list shows the runs", rid in r.stdout and rid2 in r.stdout)

owner = subprocess.Popen(["sleep", "300"])
env_o = dict(ENV, NOSTROMO_SLICE_OWNER_PID=str(owner.pid))
r = subprocess.run([sys.executable, str(TOOL), "run", "--slice", "1", "--", "bash", "-c", "sleep 120; echo never"],
                   capture_output=True, text=True, env=env_o, timeout=30)
rid3 = run_id(r.stdout)
owner.kill()
owner.wait()
r = s("wait", rid3, "--slice", "30")
check("the run is stopped when its owning session exits (no orphan holding a lock)",
      r.returncode != 75 and "owner process" in r.stdout and "never" not in r.stdout)

old = pathlib.Path(D) / "0101-000000-old000"
old.mkdir()
(old / "meta.json").write_text('{"argv": ["true"], "cwd": "/", "started": 0}')
(old / "rc").write_text("0")
os.utime(old / "rc", (time.time() - 5 * 86400,) * 2)
s("run", "--", "true")
check("finished runs older than 3 days are pruned on the next run", not old.exists())

cwd_test = tempfile.mkdtemp(prefix="slice-cwd-")
r = subprocess.run([sys.executable, str(TOOL), "run", "--", "pwd"], capture_output=True, text=True, env=ENV,
                   cwd=cwd_test, timeout=30)
check("the command runs in the caller's cwd", os.path.realpath(cwd_test) in r.stdout)

print(f"\n{len(FAILS)} FAIL(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
