#!/usr/bin/env python3
"""Selftest for bin/nostromo-token-kpi.py on synthetic transcripts: one count per API call, the weighting, project
by git remote, subagents charged to their parent's project, the tripwire, the KPI line and the advice items."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-token-kpi.py")
T = pathlib.Path(tempfile.mkdtemp(prefix="kpi-selftest-"))
NOW = time.time()
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


repo = T / "lane1"
repo.mkdir()
subprocess.run(["git", "init", "-q", str(repo)], check=True)
subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", "member8dc7eb7@example.invalid:acme/widget.git"], check=True)
proj = T / "projects" / "-x-lane1"
(proj / "S1" / "subagents").mkdir(parents=True)


def call(mid, t, ctx, cw=0, out=100, tool=None, cmd="", ttl="1h"):
    content = [{"type": "tool_use", "id": f"tu-{mid}", "name": tool, "input": {"command": cmd}}] if tool else \
              [{"type": "text", "text": "x"}]
    cc = {"ephemeral_1h_input_tokens": cw} if ttl == "1h" else {"ephemeral_5m_input_tokens": cw}
    u = {"input_tokens": 0, "cache_creation_input_tokens": cw, "cache_read_input_tokens": ctx - cw,
         "output_tokens": out, "cache_creation": cc}
    return {"type": "assistant", "timestamp": iso(t), "cwd": str(repo),
            "message": {"id": mid, "model": "claude-opus-5-5", "content": content, "usage": u}}


def result(mid, t, size):
    return {"type": "user", "timestamp": iso(t), "message": {"content": [
        {"type": "tool_result", "tool_use_id": f"tu-{mid}", "content": "y" * size}]}}


# Main lane session: 40 calls at 600K in the last hour; each call written twice (two content blocks, one usage).
rows = []
for i in range(40):
    t = NOW - 3000 + i * 60
    c = call(f"m{i}", t, 600_000, cw=2_000, tool="Bash", cmd="cargo test --all" if i % 2 else "git status")
    rows += [c, c, result(f"m{i}", t + 1, 40_000 if i % 2 else 100)]
    if i == 1:
        rows.append({"type": "user", "timestamp": iso(t + 2), "message": {"content": [{"type": "text", "text":
                     "Base directory for this skill: /src/lane1/.nostromo-review-agent/skills/big-router\n" + "z" * 70_000}]}})
(proj / "S1.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
# Subagent: a gate, about 9.6M weighted; a 10-minute gap then a full rebuild on a 5-minute cache.
srows = []
for i in range(60):
    srows.append(call(f"s{i}", NOW - 3400 + i * 30, 900_000, cw=1_000, out=10_000, tool="Bash", cmd="until done; do sleep 30; done", ttl="5m"))
srows.append(call("s-rebuild", NOW - 3400 + 59 * 30 + 600, 900_000, cw=890_000, ttl="5m"))
(proj / "S1" / "subagents" / "agent-a1.jsonl").write_text("\n".join(json.dumps(r) for r in srows))
(proj / "S1" / "subagents" / "agent-a1.meta.json").write_text(json.dumps({"description": "Run check-gaps gate"}))
# A chore-shaped subagent on the main model.
(proj / "S1" / "subagents" / "agent-a2.jsonl").write_text(json.dumps(call("c1", NOW - 600, 50_000, cw=50_000, ttl="5m")))
(proj / "S1" / "subagents" / "agent-a2.meta.json").write_text(json.dumps({"description": "Rebase #12 onto main"}))
# An old transcript outside the window is ignored.
old = T / "projects" / "-x-old"
old.mkdir()
(old / "S0.jsonl").write_text(json.dumps(call("o1", NOW - 3 * 86400, 900_000)))
os.utime(old / "S0.jsonl", (NOW - 3 * 86400, NOW - 3 * 86400))

ENV = dict(os.environ, NOSTROMO_TRANSCRIPTS_DIR=str(T / "projects"), NOSTROMO_KPI_NO_GH="1",
           NOSTROMO_KPI_NOW=str(NOW), NOSTROMO_REPORTS_DIR=str(T / "rep"), CLAUDE_CODE_AUTO_COMPACT_WINDOW="300000")


def kpi(*a):
    return subprocess.run([sys.executable, str(TOOL), *a], capture_output=True, text=True, env=ENV, timeout=120)


r = kpi("tripwire")
lines = r.stdout.strip().splitlines()
check("tripwire: exit 0, at most two lines", r.returncode == 0 and 1 <= len(lines) <= 2)
check("tripwire: the lane averaging 600K is named", "lane1 600K" in r.stdout)
check("tripwire: the subagent past 8M weighted is named", "running subagent(s) past 8M" in r.stdout and "check-gaps" in r.stdout)

r = kpi("kpi")
# Expected weighted for the main session: 40 calls x (0.1*598000 + 2*2000 + 5*100) = 40 x 64300 = 2.572M (not doubled).
check("kpi: each API call counted once (2.6M main + subagents, not doubled)", "acme/widget" in r.stdout and "calls" in r.stdout
      and r.stdout.splitlines()[0].split()[-2] == str(40 + 61 + 1))
check("kpi: project from the git remote; the old transcript is outside the window", "-x-old" not in r.stdout
      and "old" not in r.stdout.split("\n", 1)[1])
check("kpi: merged PRs unknown without gh", "merged PRs: unknown" in r.stdout)
check("kpi: gate runs counted from subagent descriptions", "gates 1" in r.stdout)

r = kpi("advise")
check("advise: high lane context", "Lane sessions average 600K context" in r.stdout)
check("advise: rebuild after a wait, with the command before it", "cache rebuilds after 5-60 min waits" in r.stdout
      and "Bash until" in r.stdout)
check("advise: a noisy command with its average size", "`Bash cargo test`" in r.stdout and "11.4K tokens on average" in r.stdout)
check("advise: a large, often-carried skill body, with the split advice", "Skill bodies cost" in r.stdout
      and "big-router 20.0K tokens ×1 loads" in r.stdout and "router" in r.stdout)
check("advise: a chore-shaped subagent on the main model", "chore-shaped subagent(s)" in r.stdout and "Rebase #12" in r.stdout)
r = kpi("advise", "--write")
written = list((T / "rep").glob("token-advice-*.md"))
check("advise --write: writes the dated file and prints one line", r.returncode == 0 and len(written) == 1
      and r.stdout.startswith("token advice:"))

print(f"\n{len(FAILS)} FAIL(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
