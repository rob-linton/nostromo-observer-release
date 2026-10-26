#!/usr/bin/env python3
"""Self-test for bin/check-plan-stage-ledger.py: offline (throwaway git repos, a fake `gh` on PATH, no network).

A plan can ship work in a second repo (stage-ledger-foreign-repo-anchors: the Thales CSP demo's csp-demo-throwaway).
A bare `(PR: #N)` is graded against the execution repo's origin/main as before; `(PR: owner/repo#N)` is graded in
that repo: its local clone's origin/main when NOSTROMO_LEDGER_REPOS maps it, else `gh pr view`. A foreign anchor
must never false-green against an execution-repo commit that happens to carry the same number.
Run: python3 bin/check-plan-stage-ledger-selftest.py   (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import subprocess
import sys
import tempfile

TOOL = pathlib.Path(__file__).resolve().with_name("check-plan-stage-ledger.py")
FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"  [{extra}]" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="ledger-selftest-"))


def repo(name, subjects):
    """A git repo whose origin/main carries one commit per subject."""
    r = D / name
    r.mkdir()
    g = ["git", "-C", str(r), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    for s in subjects:
        subprocess.run(g + ["commit", "-q", "--allow-empty", "-m", s], check=True)
    subprocess.run(["git", "-C", str(r), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True)
    subprocess.run(["git", "-C", str(r), "remote", "add", "origin", f"https://github.com/acme/{name}.git"], check=True)
    return r


EXEC = repo("sampleproject", ["feat: a (#5)", "fix: b (#6)", "chore: c (#7)"])
THROW = repo("throwaway", ["demo: one (#2)"])
BIN = D / "bin"
BIN.mkdir()
(BIN / "gh").write_text(
    "#!/usr/bin/env python3\n"
    "import json, os, sys\n"
    "a = sys.argv[1:]\n"
    "open(os.environ['FAKE_GH_LOG'], 'a').write(' '.join(a) + '\\n')\n"
    "if os.environ.get('FAKE_GH_DOWN'):\n"
    "    sys.stderr.write('error connecting to api.github.com\\n'); sys.exit(1)\n"
    "n, r = a[a.index('view') + 1], a[a.index('--repo') + 1]\n"
    "st = json.load(open(os.environ['FAKE_GH_STATES'])).get(r + '#' + n)\n"
    "if not st:\n"
    "    sys.stderr.write('GraphQL: Could not resolve to a PullRequest\\n'); sys.exit(1)\n"
    "print(st)\n")
(BIN / "gh").chmod(0o755)
STATES = D / "gh-states.json"
STATES.write_text(json.dumps({"acme/other#9": "MERGED", "acme/other#10": "OPEN"}))
GHLOG = D / "gh.log"


def run(steps, extra_env=None):
    plan = D / "MASTER_PLAN.md"
    plan.write_text("# plan\n\n## §5 · STEP LEDGER\n\n" + "".join(s + "\n" for s in steps) + "\n## §6 · next\n")
    env = dict(os.environ, NOSTROMO_MASTER_PLAN=str(plan), NOSTROMO_REPO_ROOT=str(EXEC), NOSTROMO_PLAN_MIN_STEPS="1",
               NOSTROMO_LEDGER_REPOS=f"acme/throwaway={THROW}", PATH=f"{BIN}:{os.environ.get('PATH', '')}",
               FAKE_GH_STATES=str(STATES), FAKE_GH_LOG=str(GHLOG))
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout + r.stderr


GREEN = ["- [x] [S1.1] ✅ exec step (PR: #5)",
         "- [x] [S1.2] ✅ throwaway step, graded in its local clone (PR: acme/throwaway#2)",
         "- [x] [S1.3] ✅ other-repo step, graded with gh (PR: acme/other#9)",
         "- [ ] [S1.4] ⬜ not started (PR: —)"]
rc, out = run(GREEN)
check("bare #N and owner/repo#N anchors that are merged in their own repos -> MET", rc == 0 and "MET" in out, out.strip())
check("an owner/repo#N anchor with a configured clone is graded locally, not with gh",
      "acme/throwaway" not in (GHLOG.read_text() if GHLOG.exists() else ""))

rc, out = run(GREEN[:1] + ["- [x] [S1.2] ✅ throwaway step (PR: acme/throwaway#5)"])
check("a foreign anchor never false-greens against an execution-repo commit with the same number",
      rc == 1 and "claimed_pr_not_merged" in out and "acme/throwaway#5" in out, out.strip())

rc, out = run(GREEN[:1] + ["- [x] [S1.3] ✅ other-repo step (PR: acme/other#10)"])
check("an owner/repo#N that gh reports OPEN -> claimed_pr_not_merged, named with its repo",
      rc == 1 and "claimed_pr_not_merged" in out and "acme/other#10" in out, out.strip())

rc, out = run(GREEN[:1] + ["- [x] [S1.3] ✅ other-repo step (PR: acme/other#9)"], {"FAKE_GH_DOWN": "1"})
check("gh unreachable for a foreign anchor -> CHECK_BROKEN (exit 2), never VIOLATED", rc == 2 and "CHECK_BROKEN" in out,
      out.strip())

rc, out = run(GREEN[:1] + ["- [x] [S1.5] ✅ bare unmerged (PR: #8)"])
check("a bare #N still grades against the execution repo as before", rc == 1 and "#8" in out, out.strip())

GHLOG.write_text("")
rc, out = run(GREEN[:1] + ["- [x] [S1.6] ✅ execution repo named in full (PR: acme/sampleproject#6)"])
check("owner/repo#N naming the execution repo's own origin is graded on its origin/main, without gh",
      rc == 0 and "acme/sampleproject" not in GHLOG.read_text(), out.strip())

rc, out = run(["- [x] [S1.2] ✅ only a foreign anchor (PR: acme/throwaway#2)"])
check("a plan whose ticked steps cite only foreign PRs is not V4-vacuous", rc == 0, out.strip())

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: stage ledger grades bare and owner/repo#N anchors in their own repos, offline")
