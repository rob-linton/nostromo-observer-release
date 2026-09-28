#!/usr/bin/env python3
"""Self-test for bin/nostromo-freeze-guard.py and bin/nostromo-plan-state.py.

Drives the hook exactly as Claude Code does (PreToolUse JSON on stdin; exit 2 = refused) against a
throwaway MASTER_PLAN and runtime dir, never the live ones. Every refusal arm has a matching allow
arm, and a BASELINE arm proves the same tool calls pass when no plan is in flight, so a guard that
refused everything (or nothing) fails here.
Run: python3 bin/nostromo-freeze-guard-selftest.py   (exit 0 = all pass)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent
GUARD = HERE / "nostromo-freeze-guard.py"
STATE = HERE / "nostromo-plan-state.py"
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


TMP = pathlib.Path(tempfile.mkdtemp(prefix="freeze-guard-selftest-"))
PLAN = TMP / "MASTER_PLAN.md"
REP = TMP / "reports"
REP.mkdir()
OTHER = TMP / "other-repo"
subprocess.run(["git", "init", "-q", str(OTHER)], check=True)


def env(**extra):
    e = dict(os.environ, NOSTROMO_MASTER_PLAN=str(PLAN), NOSTROMO_REPORTS_DIR=str(REP), HOME=str(TMP))
    e.pop("NOSTROMO_FREEZE_GUARD", None)
    e.update(extra)
    return e


def set_plan(state):
    PLAN.write_text("# Plan\n\n## §2 · LIVE STATUS\n" + (f"`PLAN_STATE: {state}`\n" if state else "no state line\n"))


def guard(tool, tool_input, cwd=REPO, **extra):
    r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(
        {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd)}), capture_output=True, text=True, env=env(**extra))
    return r.returncode


def bash(cmd, cwd=REPO, **extra):
    return guard("Bash", {"command": cmd}, cwd=cwd, **extra)


R = str(REPO)
BLOCK = [
    ("Edit of bin/", lambda: guard("Edit", {"file_path": f"{R}/bin/nostromo-floor.py"})),
    ("Write of a loop file", lambda: guard("Write", {"file_path": f"{R}/.nostromo-review-agent/commands/tick.md"})),
    ("MultiEdit of CLAUDE.md (relative path)", lambda: guard("MultiEdit", {"file_path": "CLAUDE.md"})),
    ("git commit in the repo", lambda: bash("git commit -m 'fix(floor): x'")),
    ("git -C <repo> push from elsewhere", lambda: bash(f"git -C {R} push origin HEAD", cwd=TMP)),
    ("cd <repo> && git push", lambda: bash(f"cd {R} && git push -u origin HEAD", cwd=TMP)),
    ("git merge of a branch (not ff-only)", lambda: bash("git merge feature-x")),
    ("git reset --hard", lambda: bash("git reset --hard origin/main")),
    ("git show of an OLD revision onto a harness file", lambda: bash("git show HEAD~1:bin/x.py > bin/x.py")),
    ("gh pr create -R this repo", lambda: bash("gh pr create -R review-maintainer/nostromo-observer --fill", cwd=TMP)),
    ("gh pr merge from the repo", lambda: bash("gh pr merge 970 --squash")),
    ("shell redirect onto bin/", lambda: bash("echo x > bin/new-gate.sh")),
    ("sed -i on a loop file", lambda: bash("sed -i 's/a/b/' .nostromo-review-agent/commands/tick.md")),
    ("cp onto CLAUDE.md", lambda: bash("cp /tmp/x CLAUDE.md")),
    ("rm of a harness file", lambda: bash("rm bin/old-gate.py")),
    ("tee onto a workflow", lambda: bash("echo y | tee .nostromo-review-agent/workflows/adversary-panel.mjs")),
    ("a commit on the second line of a multi-line command", lambda: bash("git status\ngit commit -am x")),
    ("redirect onto \"$REPO/bin/…\" with REPO from git rev-parse",
     lambda: bash('REPO="$(git rev-parse --show-toplevel)"; echo x > "$REPO/bin/new.sh"')),
    ("redirect onto \"$UNKNOWN/CLAUDE.md\" (judged by what follows the variable)",
     lambda: bash('echo x > "$SOME_UNSET_DIR/CLAUDE.md"')),
    ("git -C \"$WT\" commit where WT cannot be resolved", lambda: bash('git -C "$WT" commit -m x', cwd=TMP)),
    ("cp onto \"$FAKEROOT/.nostromo-review-agent/…\" where FAKEROOT (environment) is the repo",
     lambda: bash('cp /tmp/x "$FAKEROOT/.nostromo-review-agent/commands/tick.md"', FAKEROOT=R)),
]
ALLOW = [
    ("Edit of reports/orchestrator/", lambda: guard("Edit", {"file_path": f"{R}/reports/orchestrator/pane-state.json"})),
    ("Write of ORCHESTRATOR_STATUS.md", lambda: guard("Write", {"file_path": f"{R}/ORCHESTRATOR_STATUS.md"})),
    ("Edit of MASTER_PLAN.md", lambda: guard("Edit", {"file_path": f"{R}/MASTER_PLAN.md"})),
    ("Write outside the repo", lambda: guard("Write", {"file_path": str(TMP / "scratch.md")})),
    ("git commit in ANOTHER repo", lambda: bash(f"git -C {OTHER} commit -m x")),
    ("git pull --ff-only", lambda: bash("git pull --ff-only origin main")),
    ("git merge --ff-only", lambda: bash("git merge --ff-only origin/main")),
    ("git fetch", lambda: bash("git fetch origin main")),
    ("git stash (fast-forwarding a dirty clone)", lambda: bash("git stash push -- CLAUDE.md")),
    ("git show origin/main:<f> > <f> resync", lambda: bash("git show origin/main:bin/x.py > bin/x.py")),
    ("gh pr create on the product repo", lambda: bash("gh pr create -R ExampleOrg/sampleproject --fill", cwd=TMP)),
    ("redirect into reports/", lambda: bash("echo '{}' > reports/orchestrator/a.json")),
    ("heredoc status write whose body has a '> quote' line",
     lambda: bash("cat > ORCHESTRATOR_STATUS.md <<'EOF'\n# status\n> bin/x.py quoted\nEOF")),
    ("running a gate script", lambda: bash("python3 bin/nostromo-floor.py --fast 2>/dev/null >&2")),
    ("a read-only git log redirected to /tmp", lambda: bash(f"git log -5 > {TMP}/log.txt")),
    ("redirect into \"$SCRATCH/…\" (an unset scratch variable)", lambda: bash('echo x > "$SCRATCH/out.txt"')),
    ("redirect into \"$TMPDIR/…\" from the environment", lambda: bash('python3 bin/nostromo-floor.py > "$TMPDIR/f.txt"',
                                                                     TMPDIR=str(TMP))),
    ("redirect into \"$REPO/reports/…\" with REPO from git rev-parse",
     lambda: bash('REPO="$(git rev-parse --show-toplevel)"; echo x > "$REPO/reports/orchestrator/a.json"')),
    ("assignment then write into a scratch dir", lambda: bash(f'S={TMP}/sp; mkdir -p "$S"; echo x > "$S/a.txt"')),
    ("git -C \"$OTHER\" commit with OTHER set in the command", lambda: bash(f'OTHER={OTHER}; git -C "$OTHER" commit -m x')),
]

# ---- frozen: plan IN_FLIGHT, no grant
set_plan("IN_FLIGHT")
for name, fn in BLOCK:
    check(f"FROZEN refuses: {name}", fn() == 2)
for name, fn in ALLOW:
    check(f"FROZEN allows: {name}", fn() == 0)

# ---- baseline: the same calls with no plan in flight are all allowed
for st in ("COMPLETE", None):
    set_plan(st)
    check(f"BASELINE ({st or 'no PLAN_STATE line'}): every refused call is allowed",
          all(fn() == 0 for _, fn in BLOCK))
PLAN.unlink()
check("BASELINE (no MASTER_PLAN at all): commit allowed", bash("git commit -m x") == 0)

# ---- the kill switch and fail-open
set_plan("IN_FLIGHT")
check("NOSTROMO_FREEZE_GUARD=off disables the guard", bash("git commit -m x", NOSTROMO_FREEZE_GUARD="off") == 0)
r = subprocess.run([sys.executable, str(GUARD)], input="{not json", capture_output=True, text=True, env=env())
check("malformed hook input is allowed (fail open)", r.returncode == 0)
r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps({"tool_name": "Edit", "tool_input": "oops"}),
                   capture_output=True, text=True, env=env())
check("a guard crash is allowed (fail open) and logged",
      r.returncode == 0 and (TMP / ".observer-term-review" / "freeze-guard.log").exists())
r = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(
    {"tool_name": "Bash", "tool_input": {"command": "git commit -m x"}, "cwd": R}), capture_output=True, text=True, env=env())
check("a refusal tells the model to use the backlog and the operator",
      r.returncode == 2 and "nostromo-harness-backlog.py add" in r.stderr and "/harness-review" in r.stderr)

# ---- plan-state CLI: --check, grants, audit
p = subprocess.run([sys.executable, str(STATE), "--check"], capture_output=True, text=True, env=env())
check("plan-state --check exits 3 when frozen", p.returncode == 3 and "freeze=ON" in p.stdout)
p = subprocess.run([sys.executable, str(STATE), "--grant", "--minutes", "30", "--by", "xo", "--reason", "x" * 30],
                   capture_output=True, text=True, env=env())
check("a grant --by anyone but the operator is refused", p.returncode == 2 and not (REP / ".harness-unfreeze").exists())
p = subprocess.run([sys.executable, str(STATE), "--grant", "--minutes", "30", "--by", "operator", "--reason", "short"],
                   capture_output=True, text=True, env=env())
check("a grant with a reason under 20 chars is refused", p.returncode == 2)
p = subprocess.run([sys.executable, str(STATE), "--grant", "--minutes", "999", "--by", "operator", "--reason", "x" * 30],
                   capture_output=True, text=True, env=env())
check("a grant longer than 8 h is refused", p.returncode == 2)
p = subprocess.run([sys.executable, str(STATE), "--grant", "--minutes", "30", "--by", "operator",
                    "--reason", "harness-review batch: fix the lane-reports cursor"], capture_output=True, text=True, env=env())
check("an operator grant succeeds and is audited", p.returncode == 0 and "harness-freeze.jsonl" in os.listdir(REP))
check("GRANTED: a commit is allowed during the window", bash("git commit -m x") == 0)
g = json.loads((REP / ".harness-unfreeze").read_text())
g["until"] = (datetime.datetime.now().astimezone() - datetime.timedelta(minutes=1)).isoformat()
(REP / ".harness-unfreeze").write_text(json.dumps(g))
check("EXPIRED grant: the freeze is back", bash("git commit -m x") == 2)
p = subprocess.run([sys.executable, str(STATE), "--revoke", "--by", "operator", "--reason", "batch landed, closing window"],
                   capture_output=True, text=True, env=env())
audit = [json.loads(line) for line in (REP / "harness-freeze.jsonl").read_text().splitlines()]
check("revoke removes the grant and is audited",
      p.returncode == 0 and not (REP / ".harness-unfreeze").exists() and [a["action"] for a in audit] == ["grant", "revoke"])

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print(f"SELFTEST PASSED: {len(BLOCK)} refusals, {len(ALLOW)} allows, baseline, fail-open and grant arms")
