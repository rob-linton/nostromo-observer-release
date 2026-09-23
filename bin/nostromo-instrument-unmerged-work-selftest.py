#!/usr/bin/env python3
"""Selftest for I2 unmerged-work's execution-repo dangling-branch check (panel wf_38331e09-051 C3).

Builds throwaway git repos (a bare `origin` with plan and peer branches, a clone as the
execution repo, a controller root holding floor-config.json) and a fake `gh` on PATH, then
runs the REAL gate. Hermetic: no network, no GitHub, no live reports dir is written.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, pathlib, subprocess, sys, tempfile

HERE = pathlib.Path(__file__).resolve().parent
I2 = HERE / "nostromo-instrument-unmerged-work.py"
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def sh(*a, cwd=None):
    subprocess.run(list(a), cwd=cwd, check=True, capture_output=True)


GH = r'''#!/usr/bin/env python3
import sys
a = sys.argv[1:]
if "--state" in a and a[a.index("--state") + 1] == "merged":
    head = a[a.index("--head") + 1] if "--head" in a else ""
    print('[{"number": 1}]' if head == "sampleorg/merged" else "[]")
else:
    print("[]")
'''


def run(tmp, include):
    ctl = tmp / "ctl"
    (ctl / "reports" / "orchestrator").mkdir(parents=True, exist_ok=True)
    cfg = {"execution_repo_dir": str(tmp / "exec")}
    if include is not None:
        cfg["execution_branch_include"] = include
    (ctl / "reports" / "orchestrator" / "floor-config.json").write_text(json.dumps(cfg))
    env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ.get('PATH', '')}",
               NOSTROMO_REPO_ROOT=str(ctl), NOSTROMO_REPORTS_DIR=str(ctl / "reports" / "orchestrator"),
               NOSTROMO_INSTRUMENTS_DIR=str(tmp / "inst"))
    r = subprocess.run([sys.executable, str(I2)], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout


with tempfile.TemporaryDirectory() as d:
    tmp = pathlib.Path(d)
    (tmp / "bin").mkdir()
    (tmp / "bin" / "gh").write_text(GH)
    (tmp / "bin" / "gh").chmod(0o755)
    sh("git", "init", "-q", "--bare", str(tmp / "origin.git"))
    seed = tmp / "seed"
    sh("git", "init", "-q", "-b", "main", str(seed))
    sh("git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base", cwd=seed)
    sh("git", "remote", "add", "origin", str(tmp / "origin.git"), cwd=seed)
    for b in ("main", "sampleorg/dangling", "sampleorg/merged", "dod7-peer-programme"):
        sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{b}", cwd=seed)
    sh("git", "clone", "-q", str(tmp / "origin.git"), str(tmp / "exec"))

    rc, out = run(tmp, "^sampleorg/")
    check("C3: a pushed plan branch with no PR is reported (rc=1)", rc == 1 and "sampleorg/dangling" in out)
    check("C3: a plan branch whose PR merged is NOT reported", "sampleorg/merged" not in out)
    check("C3: a branch outside the plan allowlist is NOT reported", "dod7-peer-programme" not in out)
    rc, out = run(tmp, None)
    check("C3: control - with no allowlist the old (check-off) behaviour stands (rc=0)", rc == 0 and "sampleorg/dangling" not in out)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)}: {FAILS}")
    sys.exit(1)
print("unmerged-work selftest: ALL PASS")
