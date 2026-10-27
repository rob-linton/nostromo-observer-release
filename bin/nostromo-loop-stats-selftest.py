#!/usr/bin/env python3
"""Self-test for bin/nostromo-loop-stats.py on a fixture reports dir and two throwaway git repos.

Pins each measurement against a known answer: ticks are grouped by gaps (and a 90-minute hole is a
dead window); the no-op share; an identical nudge sent three times is listed and a varied one is not;
an unchanged screen with no action for four ticks is a possible missed hang, while the same streak
categorized busy_stuck is not; escalations split by class with closes counted separately; backlog
opened/closed/open-now; panel fires and tokens; floor median/p90/flagged share; and the effort split
(panel-driven / promotion / other harness commits against execution-repo commits, and the share).
An empty decision log exits 2 (VACUOUS), never a clean report.
Run: python3 bin/nostromo-loop-stats-selftest.py   (exit 0 = all pass)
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

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-loop-stats.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="loopstats-selftest-"))
R = D / "rep"
(R / "instruments").mkdir(parents=True)
NOW = datetime.datetime.now().astimezone().replace(microsecond=0)
ago = lambda m: (NOW - datetime.timedelta(minutes=m)).isoformat()  # noqa: E731


def jl(path, rows):
    pathlib.Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


# Ticks at 300,285,270,255 min ago, then a 90-min hole, then 165,150,135,120,105,90 — ten ticks.
tick_ages = [300, 285, 270, 255, 165, 150, 135, 120, 105, 90]
rows = []
for i, age in enumerate(tick_ages):
    # w1: the same nudge on the first three ticks, then idle rows
    rows.append({"ts": ago(age), "pane_id": "p1", "label": "w1", "category": "idle_prompt",
                 "action": "send_input" if i < 3 else "none",
                 "payload": "[orchestrator] continue with S3.2" if i < 3 else "", "screen_hash": f"h1-{i}"})
    # w2: an identical screen, no action, categorized busy_progressing on every tick -> missed hang
    rows.append({"ts": ago(age), "pane_id": "p2", "label": "w2", "category": "busy_progressing",
                 "action": "none", "screen_hash": "same2"})
    # w3: identical screen but correctly busy_stuck -> NOT a missed hang
    rows.append({"ts": ago(age), "pane_id": "p3", "label": "w3", "category": "busy_stuck",
                 "action": "none", "screen_hash": "same3"})
    # w4: three nudges with different payloads -> not a repeated nudge
    rows.append({"ts": ago(age), "pane_id": "p4", "label": "w4", "category": "idle_prompt",
                 "action": "send_input" if i < 3 else "none", "payload": f"[orchestrator] step {i}" if i < 3 else "",
                 "screen_hash": f"h4-{i}"})
old = [{"ts": ago(60 * 30), "pane_id": "p1", "label": "w1", "category": "error", "action": "none"}]
jl(R / f"orchestrator-{NOW.strftime('%Y-%m-%d')}.jsonl", rows)
jl(R / "orchestrator-2020-01-01.jsonl", old)          # outside the window
jl(R / "escalations.jsonl", [
    {"ts": ago(200), "id": "e1", "class": "delivery", "severity": "high"},
    {"ts": ago(190), "id": "e2", "class": "harness", "severity": "minor"},
    {"ts": ago(180), "id": "e3", "severity": "critical"},
    {"ts": ago(100), "id": "e2", "class": "harness", "state": "stood_down", "resolution": "decision"},
    {"ts": ago(60 * 40), "id": "e0", "class": "delivery", "severity": "high"}])
jl(R / "harness-backlog.jsonl", [   # the real writer's field is row_type (bin/nostromo-harness-backlog.py)
    {"ts": ago(60 * 40), "row_type": "item", "id": "b0"},
    {"ts": ago(200), "row_type": "item", "id": "b1"}, {"ts": ago(150), "row_type": "item", "id": "b2"},
    {"ts": ago(120), "row_type": "close", "id": "b1", "state": "done"}])
jl(R / "adversarial-narrow.jsonl", [
    {"ts": ago(age), "phase": "narrow", "claims_checked": [{"claim": "c", "held": held}]}
    for age, held in ((300, True), (285, False), (270, "unverified"))]
   # an older row shape: claims as plain strings, no verdict (st0231 crashed here)
   + [{"ts": ago(260), "phase": "narrow", "claims_checked": ["w1 merged #9", "w2 idle"]}])
jl(R / "adversarial-cost.jsonl", [{"ts": ago(240), "tokens": 1200000, "phase": "deep"},
                                  {"ts": ago(60 * 40), "tokens": 900000, "phase": "deep"}])
jl(R / "instruments" / "floor-history.jsonl",
   [{"ts": ago(290 - 15 * k), "duration_s": d, "close_or_block": c, "run": "fast"}
    for k, (d, c) in enumerate([(2.0, "CLEAR"), (3.0, "ATTENTION"), (4.0, "CLEAR"), (40.0, "CLEAR")])])


def git(repo, *args, env=None):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env)


def mkrepo(name, commits):
    repo = D / name
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    git(repo, "remote", "add", "origin", f"https://example.invalid/{name}.git")
    for i, (msg, fname) in enumerate(commits):
        (repo / fname).parent.mkdir(parents=True, exist_ok=True)
        (repo / fname).write_text(f"{i}\n")
        git(repo, "add", fname)
        stamp = ago(200 - i)
        env = dict(os.environ, GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
        git(repo, "commit", "-q", "-m", msg, env=env)
    return repo


harness = mkrepo("obs", [("fix(floor): close panel3da2:C0 finding", "bin/a.py"),
                         ("docs: tighten rule", "CLAUDE.md"),
                         ("docs(claude-md): promote the lock lesson", "CLAUDE.md"),
                         ("fix(tick): reap on timeout", "bin/b.py"),
                         ("fix: escalation tick-1215:lane-dead", "bin/c.py")])
# 15 squash merges on the product repo's main: #100-#104 from this plan's PR/acp1- branches, the rest from
# another programme (PR/cbr-), plus one merge commit from an acp1 branch.
product = mkrepo("sd", [(f"feat: S{i} (#{100 + i})", f"src/f{i}.rs") for i in range(15)]
                 + [("Merge pull request #200 from ExampleOrg/PR/acp1-gate-x", "src/m.rs")])
HEADS = D / "heads.json"
HEADS.write_text(json.dumps({str(100 + i): ("PR/acp1-feed-s%d" % i if i < 5 else "PR/cbr-c-%d" % i) for i in range(15)}))
PLAN = D / "plan.md"
PLAN.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\nLanes push PR/acp1- branches; a peer ships PR/cbr- ones; PR/acp1-feed\n")
ENV = dict(os.environ, NOSTROMO_REPORTS_DIR=str(R), NOSTROMO_INSTRUMENTS_DIR=str(R / "instruments"),
           NOSTROMO_OBSERVER_REPO=str(harness), NOSTROMO_MASTER_PLAN=str(PLAN), NOSTROMO_PR_HEADS=str(HEADS))


def stats(*args, env=ENV):
    r = subprocess.run([sys.executable, "-B", str(TOOL), "--json", "--hours", "6", *args],
                       capture_output=True, text=True, env=env)
    return r.returncode, json.loads(r.stdout)


rc, j = stats("--exec-clone", str(product))
c = j["cadence"]
check("exit 0 with rows", rc == 0 and j["vacuous"] is False)
check("ten ticks grouped by gap, 40 rows, 4 per tick", c["ticks"] == 10 and c["rows"] == 40 and c["rows_per_tick"] == 4.0)
check("dead windows: 60 min before the first tick, the 90-min hole, and 90 min since the last tick (loop not ticking now)",
      sorted(d["minutes"] for d in c["dead_windows"]) == [60, 90, 90])
check("rows older than the window are ignored", "error" not in j["categories"]["mix"])
check("no-op share = 34 of 40", j["categories"]["noop_share"] == round(34 / 40, 2))
rn = j["repeated_nudges"]
check("an identical nudge sent 3x to w1 is listed; w4's varied nudges are not",
      len(rn) == 1 and rn[0]["pane"] == "w1" and rn[0]["count"] == 3)
mh = {h["pane"]: h for h in j["missed_hangs"]}
check("w2: identical screen, no action, busy_progressing for 10 ticks -> possible missed hang",
      "w2" in mh and mh["w2"]["ticks"] == 10)
check("w3: the same streak categorized busy_stuck is NOT a missed hang", "w3" not in mh)
check("w1/w4 (changing screens) are not missed hangs", "w1" not in mh and "w4" not in mh)
e = j["escalations"]
check("escalations: filed by class incl. unclassed, a close counted separately, old rows ignored",
      e["filed"] == {"delivery": 1, "harness": 1, "unclassed": 1} and e["closed"] == {"harness": 1}
      and e["filed_by_severity"] == {"high": 1, "minor": 1, "critical": 1})
b = j["backlog"]
check("backlog: 2 opened and 1 closed in the window, 2 open now (b0 from earlier + b2)",
      b["opened"] == 2 and b["closed"] == 1 and b["open_now"] == 2)
check("narrow: 4 rows for 10 ticks (one with plain-string claims), one claim held:false, one unverified",
      j["narrow"] == {"rows": 4, "ticks": 10, "held_false": 1, "unverified": 1})
check("panel: one fire in the window with its tokens", j["panel"]["fires"] == 1 and j["panel"]["tokens"] == 1200000)
f = j["floor"]
check("floor: 4 runs, median 3.5s, p90 40s, flagged 0.25", f["runs"] == 4 and f["median_s"] == 3.5
      and f["p90_s"] == 40.0 and f["flagged_share"] == 0.25)
ef = j["effort"]
check("effort: harness commits split panel-driven 2 / promotion 2 / other 1",
      ef["harness"] == {"commits": 5, "panel_driven": 2, "promotion": 2, "other": 1})
check("effort: only the plan's PR/acp1- merges count as product (6 of 16 on main), harness_share 5/11",
      ef["product"]["commits"] == 6 and ef["product"]["repo_commits"] == 16
      and ef["product"]["branch_prefix"] == "PR/acp1-" and ef["harness_share"] == round(5 / 11, 2))
rc, j5 = stats("--exec-clone", str(product), env=dict(ENV, NOSTROMO_PR_HEADS=str(D / "missing.json")))
check("PRs unreadable: product commits are not attributed (None), never every commit on main",
      j5["effort"]["product"]["commits"] is None and j5["effort"]["harness_share"] is None
      and any("not attributed" in n for n in j5["effort"]["notes"]))
rc, j2 = stats("--exec-clone", str(harness))
check("an execution clone that IS the harness repo is not counted as product",
      j2["effort"]["product"] is None and any("no execution clone" in n for n in j2["effort"]["notes"]))
txt = subprocess.run([sys.executable, "-B", str(TOOL), "--hours", "6", "--exec-clone", str(product)],
                     capture_output=True, text=True, env=ENV).stdout
check("the text view carries the share and the missed hang",
      "harness_share 0.45" in txt and "w2 10 ticks as busy_progressing" in txt)
check("loop-stats.json is written", (R / "loop-stats.json").is_file())
# F2 (panelwf8f17e2:M2): plan PRs on off-prefix branches. The plan cites #105 as `(PR: #105)`, #106/#107 as a
# list anchor, #109 as `PR: <this repo>#109` and #108 only for ANOTHER repo, and merely mentions peer #110 on a
# step line; all six are on PR/cbr- branches.
PLAN2 = D / "plan2.md"
PLAN2.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\nLanes push PR/acp1- branches.\nL6 resumed the old fix (PR: #105).\n"
                 "- [x] [S2.1] ✅ merged (PR: #106, #107)\n- [x] [S2.2] ✅ docs (PR: other/repo#108)\n"
                 "- [x] [S2.3] ✅ (PR: example.invalid/sd#109)\n"
                 "- [x] [S2.4] ✅ alert #12 in tests from peer #110 (artifact: /tmp/x)\n")
rc, j6 = stats("--exec-clone", str(product), env=dict(ENV, NOSTROMO_MASTER_PLAN=str(PLAN2)))
check("F2: a merge whose PR the plan cites counts as product even off the PR/acp1- prefix (6 + #105-#107 + #109; "
      "#108 is cited for another repo only; peer #110 is only mentioned on a step line)",
      j6["effort"]["product"]["commits"] == 10)
# F4 (panelwf4abd4d:M3, panelwfdb891c:M6, panelwf9e4967:M6): an operator stand-down is not an outage. Spans:
# 370..355 min ago (overlaps the leading 60-min edge, leaving 55 min still dead), 250..170 (covers the 90-min hole)
# and 85..now (still stood down: covers the trailing 90 min).
jl(R / "loop-events.jsonl", [{"ts": ago(370), "action": "standdown", "by": "operator"},
                             {"ts": ago(355), "action": "standup", "by": "operator"},
                             {"ts": ago(250), "action": "standdown", "by": "operator"},
                             {"ts": ago(170), "action": "standup", "by": "operator"},
                             {"ts": ago(85), "action": "standdown", "by": "operator"}])
rc, j7 = stats("--no-git")
c7 = j7["cadence"]
check("F4: windows overlapping a stand-down are reported as stood_down, apart from dead windows",
      sorted(d["minutes"] for d in c7.get("stood_down_windows", [])) == [60, 90, 90])
check("F4: only the 55 min of the leading edge outside any stand-down stays dead, and dead_minutes leaves the rest out",
      [d["minutes"] for d in c7["dead_windows"]] == [55] and c7["dead_minutes"] == 55)
E = D / "empty"
E.mkdir()
rc, j3 = stats("--no-git", env=dict(ENV, NOSTROMO_REPORTS_DIR=str(E), NOSTROMO_INSTRUMENTS_DIR=str(E)))
check("an empty decision log with the plan IN_FLIGHT exits 2 (the loop was not running)", rc == 2 and j3["vacuous"] is True)
PLAN.write_text("# P\n`PLAN_STATE: COMPLETE`\n")
rc, j4 = stats("--no-git", env=dict(ENV, NOSTROMO_REPORTS_DIR=str(E), NOSTROMO_INSTRUMENTS_DIR=str(E)))
check("an empty decision log at rest (plan COMPLETE) exits 3, not an outage", rc == 3 and j4["plan_state"] == "COMPLETE")

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: loop cadence, no-ops, repeated nudges, missed hangs, escalations, backlog, panel, floor, effort split")
