#!/usr/bin/env python3
"""Self-test for bin/nostromo-loop-stats.py on a fixture reports dir and two throwaway git repos.

Pins each measurement against a known answer: ticks are grouped by gaps (and a 90-minute hole is a
dead window); the no-op share; an identical nudge sent three times is listed and a varied one is not;
an unchanged screen with no action for four ticks is a possible missed hang, while the same streak
categorized busy_stuck is not; escalations split by class with closes counted separately; backlog
opened/closed/open-now; panel fires and tokens; floor median/p90/flagged share; and the effort split
(panel-driven / promotion / other harness commits against execution-repo commits, and the share).
F5-F9: time before the plan went IN_FLIGHT is at_rest, not dead; a 30-min gap is a missed tick; each dead window
names its loop-outage row or says it has none (a lane outage or an old close does not count); progress leaves
RETIRED / NOT_SELECTED rows out of the ratio and a recount out of the delta; zero harness commits under the freeze
gives no commit share.
N1-N4: product work is each floor-config product repo's merged PRs on that repo's own branch allowlist (a stub `gh`
answers one `gh pr list -R` per repo, cached); F7b: a fleet-wide cap-kill row filed up to 15 min after a dead
window closes, naming a moment inside it, records that window.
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


def mkrepo(name, commits, base=200):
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
        stamp = ago(base - i)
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
# Product work is read as each product repo's merged PRs, from ONE `gh pr list -R <slug>` per repo: a stub `gh` on
# PATH answers from GH/<owner>__<name>.json, logs every call to GH/calls, and fails when FAKE_GH_FAIL is set.
GH = D / "gh"
(GH / "bin").mkdir(parents=True)
(GH / "bin" / "gh").write_text(f"""#!{sys.executable}
import json, os, sys
a = sys.argv[1:]
open(os.environ["FAKE_GH_DIR"] + "/calls", "a").write(" ".join(a) + "\\n")
if os.environ.get("FAKE_GH_FAIL"):
    sys.stderr.write("HTTP 502 from api.github.com\\n"); sys.exit(1)
if a[:2] != ["pr", "list"] or "-R" not in a:
    sys.exit(2)
f = os.path.join(os.environ["FAKE_GH_DIR"], a[a.index("-R") + 1].replace("/", "__") + ".json")
print(open(f).read() if os.path.exists(f) else "[]")
""")
(GH / "bin" / "gh").chmod(0o755)


def merged(slug, prs):
    """prs: [(number, head, minutes ago merged[, base])]."""
    (GH / (slug.replace("/", "__") + ".json")).write_text(json.dumps(
        [{"number": n, "headRefName": h, "mergedAt": ago(m), "baseRefName": (rest[0] if rest else "main")}
         for n, h, m, *rest in prs]))


def gh_calls():
    try:
        return [ln for ln in (GH / "calls").read_text().splitlines() if ln.strip()]
    except OSError:
        return []


# The 15 squash merges + 1 merge commit on the product repo's main, as merged PRs.
merged("example.invalid/sd", [(100 + i, "PR/acp1-feed-s%d" % i if i < 5 else "PR/cbr-c-%d" % i, 200 - i) for i in range(15)]
       + [(200, "PR/acp1-gate-x", 185)])
PLAN = D / "plan.md"
PLAN.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\nLanes push PR/acp1- branches; a peer ships PR/cbr- ones; PR/acp1-feed\n")
ENV = dict(os.environ, NOSTROMO_REPORTS_DIR=str(R), NOSTROMO_INSTRUMENTS_DIR=str(R / "instruments"),
           NOSTROMO_OBSERVER_REPO=str(harness), NOSTROMO_MASTER_PLAN=str(PLAN), FAKE_GH_DIR=str(GH),
           PATH=str(GH / "bin") + os.pathsep + os.environ.get("PATH", ""), NOSTROMO_LOOPSTATS_PR_CACHE_S="0")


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
      {k: ef["harness"].get(k) for k in ("commits", "panel_driven", "promotion", "other")}
      == {"commits": 5, "panel_driven": 2, "promotion": 2, "other": 1})
check("F9: the harness side carries the audit spend (panel tokens in the window), not only commits",
      ef["harness"].get("audit_tokens") == 1200000 and ef["harness"].get("audit_fires") == 1)
check("effort: with no floor-config allowlist, the plan's PR/acp1- prefix scopes the shared repo (6 of 16 merged PRs), "
      "harness_share 5/11",
      ef["product"]["prs"] == 6 and ef["product"]["merged_prs"] == 16
      and ef["product"]["by_repo"]["example.invalid/sd"]["branch_include"] == "^PR/acp1\\-"
      and ef["harness_share"] == round(5 / 11, 2))
check("effort: one gh pr list per product repo per run, by -R slug", [c.split()[:4] for c in gh_calls()]
      == [["pr", "list", "-R", "example.invalid/sd"]])
rc, j5 = stats("--exec-clone", str(product), env=dict(ENV, FAKE_GH_FAIL="1"))
check("PRs unreadable: product PRs are not attributed (None), never every commit on main",
      j5["effort"]["product"]["prs"] is None and j5["effort"]["harness_share"] is None
      and any("not attributed" in n for n in j5["effort"]["notes"]))
rc, j2 = stats("--exec-clone", str(harness))
check("an execution clone that IS the harness repo is not counted as product",
      j2["effort"]["product"] is None and any("no product repo" in n for n in j2["effort"]["notes"]))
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
      j6["effort"]["product"]["prs"] == 10)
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
# F5-F7 (panelwfc02e74:M1, panelwf8fa802:M7, tick-missed-0512, loop-dead-window-no-outage-row-1013), on their own
# reports dir. PLAN_STATE went NONE -> IN_FLIGHT 300 min ago; ticks at 240..180, a 30-min gap (180 -> 150), ticks to
# 105, a 90-min hole (105 -> 15), then 15 and 5. The guard filed an xo-silent row inside the hole; a lane's red-train
# `outage` and a close of an older outage sit inside the 300 -> 240 window and must not count for it.
R2 = D / "rep2"
(R2 / "instruments").mkdir(parents=True)
jl(R2 / f"orchestrator-{NOW.strftime('%Y-%m-%d')}.jsonl",
   [{"ts": ago(a), "pane_id": "p1", "label": "w1", "category": "busy_progressing", "action": "none", "screen_hash": f"x{a}"}
    for a in (240, 225, 210, 195, 180, 150, 135, 120, 105, 15, 5)])
jl(R2 / "harness-freeze.jsonl", [{"ts": ago(300), "action": "plan_state_change", "from": "NONE", "to": "IN_FLIGHT"}])
jl(R2 / "escalations.jsonl", [
    {"ts": ago(45), "label": "ctrl", "id": "outside-guard:xo-silent-hole", "reason": "outage: no controller decision row"},
    {"ts": ago(250), "label": "samplecluster4", "id": "tick-train-red", "reason": "outage"},
    {"ts": ago(260), "label": "resolution", "closes": "outside-guard:xo-silent-old", "state": "stood_down",
     "gap_from": ago(60 * 30)}])
ENV2 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R2), NOSTROMO_INSTRUMENTS_DIR=str(R2 / "instruments"))
rc, j8 = stats("--no-git", env=ENV2)
c8 = j8["cadence"]
check("F5: the 60 min before the plan went IN_FLIGHT is at_rest, not dead",
      [(d["minutes"], d.get("at_rest_minutes")) for d in c8.get("at_rest_windows", [])] == [(120, 60)])
check("F5: only the in-flight parts stay dead: 300 -> 240 (60 min) and the 90-min hole",
      sorted(d["minutes"] for d in c8["dead_windows"]) == [60, 90] and c8["dead_minutes"] == 150)
check("F6: a 30-min gap on the 15-min cadence is one missed tick",
      c8.get("missed_ticks") == 1 and [d["minutes"] for d in c8.get("missed_tick_gaps", [])] == [30])
out8 = {d["minutes"]: d.get("outage") for d in c8["dead_windows"]}
check("F7: the hole names the guard's xo-silent row; the pre-hole window has none (a lane outage and an old close "
      "do not count)", out8 == {90: "outside-guard:xo-silent-hole", 60: None} and c8.get("dead_without_outage_row") == 1)
txt8 = subprocess.run([sys.executable, "-B", str(TOOL), "--hours", "6", "--no-git"], capture_output=True, text=True,
                      env=ENV2).stdout
check("F7: the text view says NO outage escalation row, and shows the missed tick and the at_rest window",
      "NO outage escalation row" in txt8 and "missed ticks" in txt8 and "at_rest " in txt8)
# F7b (loopstats-outage-row-class-field; blockers-stall-1230 of 17 Nov read "NO outage escalation row"): the XO also
# files a loop outage as `class: outage` with `owner: xo` and no label or `outage` reason. That row counts; a lane's
# `class: outage` still does not. F8b (panelwfc90e1d:M1): a step the operator dropped or parked ("✂ DROPPED FROM THIS
# PLAN", "PARKED") is out of the ratio, like RETIRED.
R2b = D / "rep2b"
(R2b / "instruments").mkdir(parents=True)
for _n in (f"orchestrator-{NOW.strftime('%Y-%m-%d')}.jsonl", "harness-freeze.jsonl"):
    (R2b / _n).write_text((R2 / _n).read_text())
jl(R2b / "escalations.jsonl", [
    {"ts": ago(45), "id": "blockers-stall-hole", "class": "outage", "severity": "high", "owner": "xo", "kind": "blockers_modal_stall"},
    {"ts": ago(250), "label": "samplecluster4", "id": "kit-main-red", "class": "outage"}])
PLAN3b = D / "plan3b.md"
PLAN3b.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\n- [x] [S7.7] **A** done\n- [ ] [S7.8] PARKED by the operator: later\n"
                  "- [ ] [S7.9] ✂ DROPPED FROM THIS PLAN (operator /blockers 04:29Z 15 Nov) DoD-9 key rotation\n"
                  "- [ ] [S7.10] **B** open, mentions a DROPPED packet later in its text\n")
ENV2b = dict(ENV, NOSTROMO_REPORTS_DIR=str(R2b), NOSTROMO_INSTRUMENTS_DIR=str(R2b / "instruments"), NOSTROMO_MASTER_PLAN=str(PLAN3b))
rc, j8b = stats("--no-git", env=ENV2b)
check("F7b: a `class: outage` row owned by the XO records the hole; a lane's `class: outage` row does not count",
      {d["minutes"]: d.get("outage") for d in j8b["cadence"]["dead_windows"]} == {90: "blockers-stall-hole", 60: None})
pgb = j8b.get("progress") or {}
check("F8b: a DROPPED and a PARKED step are out of scope (1 of 2 ticked); DROPPED later in a row's text is not",
      (pgb.get("ticked"), pgb.get("scope"), pgb.get("out_of_scope")) == (1, 2, {"DROPPED": 1, "PARKED": 1}))
# F8 (panelwfdc88d0:M1): progress. A RETIRED row ticked [x] and a NOT_SELECTED row are out of the ratio.
PLAN3 = D / "plan3.md"
PLAN3.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\n- [x] [S0.1] **WP-1** done (PR: #1)\n"
                 "- [ ] [S0.2] **WP-2** NOT_SELECTED (D18): optional\n- [x] [S0.3] **WP-3** RETIRED: moved to WP-9\n"
                 "- [ ] [S0.4] **WP-4** open\n- [ ] **DoD-1** not a step row\n"
                 "- [x] [S1.L2-MFA-MSG-FILENAME] named step, ticked\n- [ ] [S6-ICE-DS] dashed step, open\n")
ENV3 = dict(ENV2, NOSTROMO_MASTER_PLAN=str(PLAN3))
(R2 / "loop-stats.json").unlink()
rc, j9 = stats("--no-git", env=ENV3)
pg = j9.get("progress") or {}
check("F8: 2 of 4 in-scope steps ticked (50%), named and dashed step ids included; the ticked RETIRED row and the NOT_SELECTED row are out of scope",
      (pg.get("ticked"), pg.get("scope"), pg.get("pct"), pg.get("out_of_scope")) == (2, 4, 50.0, {"NOT_SELECTED": 1, "RETIRED": 1}))
# The baseline (10 h ago, before the window) had S0.3 in scope and unticked. Now S0.3 is retired (still [x]), S0.4 is
# ticked, and a new S0.5 arrives already ticked: one step delivered (S0.4); S0.3 leaving and S0.5 entering are a recount.
(R2 / "loop-stats.json").write_text(json.dumps({"progress": {"history": [
    {"ts": ago(600), "ticked": ["S0.1"], "scope": ["S0.1", "S0.3", "S0.4"]}]}}))
PLAN3.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\n- [x] [S0.1] **WP-1** done (PR: #1)\n"
                 "- [ ] [S0.2] **WP-2** NOT_SELECTED (D18): optional\n- [x] [S0.3] **WP-3** RETIRED: moved to WP-9\n"
                 "- [x] [S0.4] **WP-4** done (PR: #4)\n- [x] [S0.5] **WP-5** re-planned in, ticked\n")
rc, j10 = stats("--no-git", env=ENV3)
pg = j10.get("progress") or {}
check("F8: delivered since the baseline = 1 (S0.4); the retired S0.3 and the new pre-ticked S0.5 are a recount, not delivery",
      (pg.get("delta_ticked"), pg.get("newly_ticked"), pg.get("recount")) ==
      (1, ["S0.4"], {"entered_scope": ["S0.5"], "left_scope": ["S0.3"]}))
rc, j11 = stats("--no-git", env=ENV3)
check("F8: a re-run with no plan change keeps the old baseline (history is change-only)",
      (j11.get("progress") or {}).get("delta_ticked") == 1 and len((j11.get("progress") or {}).get("history", [])) == 2)
# F10 (panelwf2e4e1cda-K1, q109): a PROGRESS_GROUPS plan line gives one figure per group and no blended %.
PLAN3.write_text("# P\n`PROCESS: pilot`\n`PROGRESS_GROUPS: S0-S5, S6`\n`PLAN_STATE: IN_FLIGHT`\n"
                 "- [x] [S0.1] **WP-1** done\n- [ ] [S5.2] **WP-2** open\n- [x] [S6.1] **WP-3** done\n"
                 "- [x] [S6-ICE-DS] dashed, done\n- [ ] [S6.4] **WP-4** open\n- [x] [S7.1] **WP-5** done\n")
(R2 / "loop-stats.json").unlink()
rc, j13 = stats("--no-git", env=ENV3)
pg = j13.get("progress") or {}
check("F10: PROGRESS_GROUPS S0-S5, S6 -> S0-S5 1/2 and S6 2/3 (a stage outside every group is not counted in one)",
      [(g["name"], g["ticked"], g["scope"]) for g in pg.get("groups") or []] == [("S0-S5", 1, 2), ("S6", 2, 3)]
      and pg.get("by_stage", {}).get("S6") == {"ticked": 2, "scope": 3})
txt13 = subprocess.run([sys.executable, "-B", str(TOOL), "--hours", "6", "--no-git"], capture_output=True, text=True, env=ENV3).stdout
check("F10: the text line gives the group figures and no blended in-scope %",
      "S0-S5 1/2 (50.0%) · S6 2/3 (66.7%)" in txt13 and "in-scope steps ticked" not in txt13)
# F9 (panelwf78c547:C0): under the freeze no harness commit lands, so 0 harness commits must not read as share 0.0.
harness0 = mkrepo("obs0", [("fix: an old harness change", "bin/z.py")], base=60 * 30)
rc, j12 = stats("--exec-clone", str(product), env=dict(ENV, NOSTROMO_OBSERVER_REPO=str(harness0)))
ef12 = j12["effort"]
check("F9: 0 harness commits with the plan IN_FLIGHT gives no commit share (the freeze), and says so with the audit spend",
      ef12["harness"]["commits"] == 0 and ef12["product"]["prs"] == 6 and ef12["harness_share"] is None
      and any("harness frozen" in n and "1,200,000 tokens" in n for n in ef12["notes"]))
# N1-N4 (loopstats-product-share-undercounts-merges, loopstats-harness-share-branch-prefix, 5 Nov 2026: 5 of 71
# samplecluster main commits counted, harness_share 0.44 while 69 samplecluster PRs merged). The product repos come from
# floor-config, as the floor's gates read them: execution_repo with execution_branch_include ^PR/, and an
# also_audit_repos clone with its own branch_include. MASTER_PLAN's commonest prefix is PR/wp-, which matches only 5.
R4 = D / "rep4"
(R4 / "instruments").mkdir(parents=True)
jl(R4 / f"orchestrator-{NOW.strftime('%Y-%m-%d')}.jsonl",
   [{"ts": ago(a), "pane_id": "p1", "label": "w1", "category": "busy_progressing", "action": "none"} for a in range(0, 360, 15)])
(R4 / "floor-config.json").write_text(json.dumps({
    "execution_repo": "reviewer/NVX", "execution_branch_include": "^PR/",
    # `path`, as this ship's floor-config writes it: reading only `dir` dropped the repo (loop-stats-product-effort-one-repo)
    "also_audit_repos": [{"path": str(product), "branch_include": "^PR/acp1-"}]}))
PLAN4 = D / "plan4.md"
PLAN4.write_text("# P\n`PLAN_STATE: IN_FLIGHT`\nCrew branches: PR/wp-<stage>-<nn>-<slug>, e.g. PR/wp-m0-02, PR/wp-d4-22.\n")
merged("reviewer/nvx", [(600 + i, "PR/wp-m0-%02d-x" % i, 300 - i) for i in range(5)]               # 5 match PR/wp-
       + [(700 + i, "PR/%s-%d" % (("d36", "seam", "kms", "ops")[i % 4], i), 280 - 4 * i) for i in range(64)]
       + [(800, "codex/try-a", 100), (801, "codex/try-b", 90)]                                 # merged, not ^PR/
       + [(500 + i, "PR/wp-old-%d" % i, 60 * 30) for i in range(3)]                            # before the window
       + [(900, "PR/wp-stacked", 50, "PR/wp-base")])                                           # not into main
ENV4 = dict(ENV, NOSTROMO_REPORTS_DIR=str(R4), NOSTROMO_INSTRUMENTS_DIR=str(R4 / "instruments"),
            NOSTROMO_MASTER_PLAN=str(PLAN4))
(GH / "calls").unlink()
rc, j13 = stats(env=ENV4)
p13 = j13["effort"]["product"]
check("N1: product = merged PRs on each floor-config repo's own allowlist: reviewer/nvx 69 of 71 on ^PR/ (not 5 on PR/wp-), "
      "the also-audit clone 6 of 16 on ^PR/acp1-; outside the window and off-main merges left out",
      p13["prs"] == 75 and p13["merged_prs"] == 87
      and p13["by_repo"]["reviewer/nvx"] == {"plan_prs": 69, "merged_prs": 71, "branch_include": "^PR/"}
      and p13["by_repo"]["example.invalid/sd"]["plan_prs"] == 6)
check("N2: harness_share = 5 harness commits / (5 + 75 product PRs) = 0.06, one gh pr list per product repo",
      j13["effort"]["harness_share"] == round(5 / 80, 2)
      and sorted(c.split()[3] for c in gh_calls()) == ["example.invalid/sd", "reviewer/nvx"])
CACHE = D / "rest-cache.json"
ENV4c = dict(ENV4, NOSTROMO_LOOPSTATS_PR_CACHE_S="600", NOSTROMO_FLOOR_REST_CACHE=str(CACHE))
(GH / "calls").unlink()
stats(env=ENV4c)
first = len(gh_calls())
rc, j14 = stats(env=ENV4c)
check("N3: the merged-PR answer is cached: 2 calls on the first run, none on the second, the same count",
      first == 2 and len(gh_calls()) == 2 and j14["effort"]["product"]["prs"] == 75 and CACHE.is_file())
(GH / "calls").unlink()
rc, j15 = stats("--no-git", env=ENV4)
check("N4: --no-git skips the effort step and makes no gh call", j15["effort"] is None and gh_calls() == [])
# F7b (panelwf31bd0d:M7): a fleet-wide cap-kill row (label fleet, pane all) names a moment inside the dead window and
# is filed after it closes, as tick-cap-kill-20261105-0446 was (05:32:27 for 04:38-05:28). Hole A (240 -> 180 min
# ago) has such a row filed 10 min after it closed, behind a decoy cap-kill row that names a moment long before.
# Hole B (150 -> 90) has one filed 20 min after it closed: past the 15-min allowance, so it stays without a row.
R5 = D / "rep5"
(R5 / "instruments").mkdir(parents=True)
jl(R5 / f"orchestrator-{NOW.strftime('%Y-%m-%d')}.jsonl",
   [{"ts": ago(a), "pane_id": "p1", "label": "w1", "category": "busy_progressing", "action": "none"}
    for a in list(range(345, 239, -15)) + [180, 165, 150] + list(range(90, -1, -15))])
idm = lambda m: (NOW - datetime.timedelta(minutes=m)).strftime("%Y%m%d-%H%M")  # noqa: E731
jl(R5 / "escalations.jsonl", [
    {"ts": ago(175), "pane_id": "all", "label": "fleet", "id": f"tick-cap-kill-{idm(400)}", "reason": "outage"},
    {"ts": ago(170), "pane_id": "all", "label": "fleet", "id": f"tick-cap-kill-{idm(230)}", "reason": "outage"},
    {"ts": ago(70), "pane_id": "all", "label": "fleet", "id": f"tick-cap-kill-{idm(140)}", "reason": "outage"}])
rc, j16 = stats("--no-git", env=dict(ENV, NOSTROMO_REPORTS_DIR=str(R5), NOSTROMO_INSTRUMENTS_DIR=str(R5 / "instruments")))
c16 = {d["from"][11:16]: d.get("outage") for d in j16["cadence"]["dead_windows"]}
hole_a, hole_b = ago(240)[11:16], ago(150)[11:16]
check("F7b: a fleet cap-kill row filed 10 min after the window closed, naming a moment inside it, records it; a decoy "
      "naming another moment does not; one filed 20 min after the close does not",
      c16 == {hole_a: f"tick-cap-kill-{idm(230)}", hole_b: None} and j16["cadence"]["dead_without_outage_row"] == 1)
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
