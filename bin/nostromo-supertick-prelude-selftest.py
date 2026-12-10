#!/usr/bin/env python3
"""Self-test for bin/nostromo-supertick-prelude.py against a stub bin dir (no broker, no gh, no floor).

Pins what the prelude exists for: the digest lines come from the tools (an operator message typed since
the last pass is listed, panelwf850c81:M5/M6; a dead window in loop-stats is listed with its filing state,
panelwfc6a618:M2); the cap gates read the weekly figures (the 3 Oct case: active 5 h 0 %, weekly 90 %, every
reserve at weekly >= 90 %, no swap projection, must SKIP the panel and defer Step 5; a 0.5 h runway with no
failover defers Step 5); an unchanged hour is QUIET and --write-quiet writes the minimal record (digest,
one JSONL row per lane, live hints, the status section), at most MAX_QUIET times in a row; a lane change, a
merge or a failed step is never QUIET; --write-quiet refuses a non-QUIET verdict.
Run: python3 bin/nostromo-supertick-prelude-selftest.py   (exit 0 = all pass)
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

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-supertick-prelude.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="st-prelude-selftest-"))
B, R, P, MEM = D / "bin", D / "rep", D / "path", D / "projects"
for d in (B, R, P, MEM):
    d.mkdir()
FIX = D / "fix"
FIX.mkdir()
NOW = datetime.datetime.now().astimezone().replace(microsecond=0)
iso = lambda **kw: (NOW - datetime.timedelta(**kw)).isoformat()  # noqa: E731


def stub(name, body):
    f = B / name
    f.write_text("#!/usr/bin/env python3\nimport json, os, sys, pathlib\nFIX = pathlib.Path(%r)\n" % str(FIX) + body)
    f.chmod(0o755)


def fix(name, obj):
    (FIX / name).write_text(json.dumps(obj) if not isinstance(obj, str) else obj)


# Each stub prints its fixture; a fixture named <tool>.rc sets the exit code.
for tool, fx in (("nostromo-floor.py", "floor"), ("nostromo-tick-snapshot.py", "snapshot"),
                 ("nostromo-usage.py", "usage"), ("nostromo-plan-state.py", "plan"),
                 ("nostromo-operator-prompts.py", "operator")):
    stub(tool, f"rcf = FIX / '{fx}.rc'\nprint((FIX / '{fx}.json').read_text())\n"
               "sys.exit(int(rcf.read_text()) if rcf.exists() else 0)\n")
stub("nostromo-loop-stats.py", "d = json.loads((FIX / 'loop.json').read_text())\n"
     "pathlib.Path(os.environ['NOSTROMO_REPORTS_DIR'], 'loop-stats.json').write_text(json.dumps(d))\n"
     "print('LOOP STATS last 24h\\ncadence: %d ticks' % d['cadence']['ticks'])\n")
stub("nostromo-harness-backlog.py", "print(json.dumps([{'id': 'd1', 'severity': 'major'}] if '--delivery' in sys.argv "
     "and (FIX / 'delivery.flag').exists() else [] if '--delivery' in sys.argv else [{'id': 'b1'}, {'id': 'b2'}]))\n")
stub("nostromo-lane-reports.py", "n = int((FIX / 'lanes.n').read_text()) if (FIX / 'lanes.n').exists() else 0\n"
     "f = FIX / 'lane-reports-x.txt'\nf.write_text('===== w1\\nI need a GO on #7\\n')\n"
     "print(f'lane-reports: {n} report(s) across 1 lane(s) written to {f}' if n else 'lane-reports: 0 unread report(s)')\n")
stub("nostromo-token-kpi.py", "print('COST 24h: 1458M weighted, 9.42B context tokens, 32179 calls')\nprint('  acme/widget: 1371M (94%) · 61 merged → 22M/PR')\n")
stub("nostromo-adversarial-cost.py", "print('adversarial-cost: 3 samples · mean duration 21 min over 3 measured row(s)')\n")
(B / "check-coordination-hints.sh").write_text(
    "#!/usr/bin/env bash\npython3 - \"$NOSTROMO_REPORTS_DIR/coordination-hints.json\" <<'PY'\nimport json,sys,datetime\n"
    "d=json.load(open(sys.argv[1]))\nassert d\n[datetime.datetime.fromisoformat(v['valid_until']) for v in d.values()]\nPY\n")
(B / "check-coordination-hints.sh").chmod(0o755)
(P / "gh").write_text("#!/usr/bin/env bash\nif [[ \"$*\" == *merged* ]]; then cat %s/merged.json; else echo '[{\"number\": 9}]'; fi\n"
                      % FIX)
(P / "gh").chmod(0o755)

PANES = [{"pane_id": "p1", "label": "w1", "cwd": "/src/w1", "connected": True,
          "suggested": {"category": "busy_progressing"}, "git": {"branch": "PR/a", "head": "aaa"}},
         {"pane_id": "p2", "label": "w2", "cwd": "/src/w2", "connected": True,
          "suggested": {"category": "idle_prompt"}, "git": {"branch": "PR/b", "head": "bbb"}}]
ACCT = lambda email, act, h5, d7, **kw: dict({"email": email, "active": act, "five_hour_pct": h5, "seven_day_pct": d7,  # noqa: E731
                                              "unusable": d7 >= 100 or h5 >= 100, "measured_age_min": 1.0}, **kw)
USAGE_OK = {"budget_pressure": False, "reasons": [],
            "weekly_runway": {"runway_h": 40, "hours_to_next_weekly_reset": 20},
            "accounts": [ACCT("a@x", True, 20, 30, projected_5h_cap_in_min=300, projected_swap_in_min=240),
                         ACCT("b@x", False, 0, 10)]}


def base():
    for f in FIX.glob("*"):
        f.unlink()
    fix("floor.json", {"close_or_block": "CLOSE", "mode": "advisory", "attention": [], "duration_s": 1.0,
                       "gates": {"g1": {"verdict": "PASS", "line": "[I1 g1] PASS"}}, "new_escalations": {"rows": []}})
    fix("snapshot.json", {"broker": {"ok": True}, "panes": PANES, "slots": []})
    fix("usage.json", USAGE_OK)
    fix("plan.json", {"plan_state": "IN_FLIGHT", "frozen": True})
    fix("operator.json", {"count": 1, "shapes": {"user": 1}, "messages": [{"ts": iso(hours=30), "text": "old order"}]})
    fix("loop.json", {"cadence": {"ticks": 90, "rows_per_tick": 8.0, "dead_windows": [], "stood_down_windows": []}})
    fix("merged.json", [])


ENV = dict(os.environ, NOSTROMO_PRELUDE_BIN=str(B), NOSTROMO_REPORTS_DIR=str(R), PATH=f"{P}:{os.environ['PATH']}",
           NOSTROMO_MASTER_PLAN=str(D / "MASTER_PLAN.md"), NOSTROMO_STATUS_FILE=str(D / "STATUS.md"),
           NOSTROMO_CLAUDE_PROJECTS=str(MEM))
(D / "MASTER_PLAN.md").write_text("# Plan\n## §1 Program\nbuild it\n## §2 · LIVE STATUS\nlive 1\n## §3 Rules\nr\n")
(D / "STATUS.md").write_text("# Status\n## Super-tick (last: old)\nold body\n## Tick 1\nlanes\n")
(R / "floor-config.json").write_text(json.dumps({"execution_repo": "o/r"}))
(R / "super-tick-2026-01-01-0000.md").write_text("# d\nPLAN PROGRESS: 40 % (2 of 5)\n")
(R / "super-tick-2026-01-01.jsonl").write_text(json.dumps({"pane_id": "p1", "super_category": "on_plan",
                                                            "recommended_tick_bias": "hands-off"}) + "\n")
(R / ".adversary-panel-last").write_text((NOW - datetime.timedelta(hours=5)).astimezone(datetime.timezone.utc)
                                         .strftime("%Y-%m-%dT%H:%M:%SZ"))


def run(*args):
    p = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=ENV, timeout=120)
    return p.returncode, p.stdout + p.stderr


def state():
    return json.loads((R / "super-tick-prelude.json").read_text())


base()
rc, out = run()
check("first run exits 0 and is ACTIVE (no previous state)", rc == 0 and "VERDICT: ACTIVE" in out and "first pass" in out)
check("the digest lines come from the tools: OPERATOR_MSGS, LOOP, BACKLOG, FLOOR",
      all(k in out for k in ("OPERATOR_MSGS=1", "LOOP: 90 ticks", "BACKLOG: 2 harness items", "g1")))
check("the token KPI is printed per project", "TOKENS per project" in out and "acme/widget: 1371M" in out)
check("the gates print the weekly figures", "weekly: active 30" in out and "failover target b@x" in out)
rc, out = run()
check("an unchanged hour is QUIET", "VERDICT: QUIET" in out and state()["verdict"] == "QUIET")
check("an unchanged hour defers Step 5 at rest and skips the panel",
      "step5-deferred: at rest" in out and "panel: SKIP" in out and "no external change" in out)

rc, out = run("--write-quiet")
st = state()
dig = sorted(R.glob("super-tick-2*.md"))[-1].read_text()
rows = [json.loads(l) for l in sorted(R.glob("super-tick-2*.jsonl"))[-1].read_text().splitlines() if "quiet" in l]
hints = json.loads((R / "coordination-hints.json").read_text())
status = (D / "STATUS.md").read_text()
check("--write-quiet writes the digest with Mode, INTENT, PLAN PROGRESS carried, LOOP and Floor",
      rc == 0 and "Mode: quiet" in dig and "INTENT_VERDICT" in dig and "40 %" in dig and "LOOP: 90 ticks" in dig and "g1" in dig)
check("--write-quiet writes one JSONL row per lane, carrying the category and bias",
      len(rows) == 2 and rows[0]["recommended_tick_bias"] == "hands-off" and rows[0]["mode"] == "quiet")
check("--write-quiet refreshes live hints (valid_until ~65 min ahead) and they pass the hints check",
      set(hints) == {"p1", "p2"} and datetime.datetime.fromisoformat(hints["p1"]["valid_until"]) > NOW
      + datetime.timedelta(minutes=60) and "check-coordination-hints rc=0" in out)
check("--write-quiet replaces the status file's Super-tick section, keeping the rest",
      status.count("## Super-tick (last:") == 1 and "old body" not in status and "## Tick 1\nlanes" in status)
check("--write-quiet prints the -inform line", "-inform line: 🛰️ super-tick" in out)
rc, out = run("--write-quiet")
check("--write-quiet refuses a verdict that is not a fresh QUIET", rc == 2 and "REFUSED" in out)

run()
run("--write-quiet")
rc, out = run()
check(f"after {2} quiet passes in a row a full pass is forced", "VERDICT: ACTIVE" in out and "quiet passes in a row" in out)

# M5/M6: an operator message since the last pass makes it ACTIVE and is listed verbatim.
run()
# Stamp the message 1 s after the pass just recorded (the next pass's `since`), never at a wall-clock offset from
# selftest start: NOW + 5 s fell before that pass whenever the passes above took longer than 5 s
# (supertick-selftest-intent-timing-flaky; measured 2026-11-05: the pass was at NOW + 4 s).
PREV_PASS = datetime.datetime.fromisoformat(state()["ts"])
fix("operator.json", {"count": 2, "shapes": {"user": 2}, "messages": [
    {"ts": iso(hours=30), "text": "old order"},
    {"ts": (PREV_PASS + datetime.timedelta(seconds=1)).isoformat(), "text": "any performance comparisons to minio yet?"}]})
rc, out = run()
check("an operator message since the last pass is ACTIVE and listed under INTENT (panelwf850c81:M5/M6)",
      "VERDICT: ACTIVE" in out and "any performance comparisons to minio yet?" in out and "1 since" in out)
base()
fix("operator.json", {"count": 0, "shapes": {"user": 0}, "messages": []})
fix("operator.rc", "2")
rc, out = run()
check("zero operator messages in 72 h is VACUOUS, never 'no drift'", "VACUOUS (UNKNOWN)" in out)

# M2: a dead window in loop-stats appears in the LOOP line, with its filing state.
base()
fix("loop.json", {"cadence": {"ticks": 70, "rows_per_tick": 8.0, "stood_down_windows": [],
                              "dead_windows": [{"from": iso(hours=10), "to": iso(hours=6, minutes=25), "minutes": 215}]}})
rc, out = run()
check("a loop-stats dead window is in the LOOP line, never 'No dead windows' (panelwfc6a618:M2)",
      "1 dead window(s) > 45 min" in out and "(215m)" in out and "NONE FILED" in out
      and not any(l.startswith("  LOOP:") and "no dead window" in l for l in out.splitlines()))

# panel-gate-swap-starvation (operator, harness-review 2026-11-22): an account swap due soon is not a cap. With
# hourly swaps "projected_swap_in_min < 90" was true most of the time and kept Step 5 and the panel off (4 of 8
# passes on 22 Nov). A swap 14 min away with the 5-hour cap far off no longer defers either.
base()
fix("usage.json", dict(USAGE_OK, accounts=[ACCT("a@x", True, 20, 30, projected_5h_cap_in_min=300, projected_swap_in_min=14),
                                            ACCT("b@x", False, 0, 10)]))
fix("merged.json", [{"number": 7, "title": "lane PR"}])
rc, out = run()
check("a swap due in 14 min, with the 5-hour cap 300 min away, defers neither Step 5 nor the panel",
      "projected_swap_in_min" not in out and "panel: OPEN" in out and "\n  Mode: full" in out)
base()
fix("usage.json", dict(USAGE_OK, accounts=[ACCT("a@x", True, 20, 30, projected_5h_cap_in_min=40, projected_swap_in_min=14),
                                            ACCT("b@x", False, 0, 10)]))
fix("merged.json", [{"number": 8, "title": "lane PR"}])
rc, out = run()
check("the 5-hour cap clause still defers Step 5 (cap projected in 40 min)",
      "Mode: step5-deferred: projected_5h_cap_in_min 40 < 90" in out)

# L2: the 3 Oct case and the 0.5 h runway case.
base()
fix("usage.json", {"budget_pressure": True, "reasons": ["every account with 5h headroom has weekly >= 85%"],
                   "weekly_runway": {"runway_h": 30, "hours_to_next_weekly_reset": 20},
                   "accounts": [ACCT("a@x", True, 0, 90), ACCT("b@x", False, 0, 95), ACCT("c@x", False, 0, 100)]})
fix("merged.json", [{"number": 5, "title": "lane PR"}])
rc, out = run()
check("panel SKIPs at the weekly swap threshold with no failover target (3 Oct case)",
      "panel: SKIP" in out and "swap threshold, no failover target" in out)
check("Step 5 defers at the weekly swap threshold with no failover target", "Mode: step5-deferred: active weekly 90%" in out)
base()
fix("usage.json", {"budget_pressure": True, "reasons": ["runway"],
                   "weekly_runway": {"runway_h": 0.5, "hours_to_next_weekly_reset": 20},
                   "accounts": [ACCT("a@x", True, 10, 80, projected_5h_cap_in_min=400), ACCT("b@x", False, 0, 100)]})
fix("merged.json", [{"number": 6, "title": "lane PR"}])
rc, out = run()
check("Step 5 defers when the weekly runway is under 1 h with no failover (super-tick-step5-no-weekly-deferral)",
      "step5-deferred: weekly runway 0.5 h < 1 h, no failover target" in out)
base()
fix("usage.json", dict(USAGE_OK, weekly_runway={"runway_h": 0.5, "hours_to_next_weekly_reset": 20}))
fix("merged.json", [{"number": 7, "title": "lane PR"}])
rc, out = run()
check("a failover target lifts the weekly deferral (lean, not deferred)", "Mode: lean" in out and "panel: OPEN" in out)
check("an open panel gate prints the fire values", "PANEL FIRE" in out and "lensOffset=0" in out)

# Never QUIET on a lane change, a merge, or a failed step.
base()
run()
run()
check("baseline QUIET before the negative cases", state()["verdict"] == "QUIET")
fix("snapshot.json", {"broker": {"ok": True}, "panes": [dict(PANES[0], git={"branch": "PR/a", "head": "ccc"}), PANES[1]]})
rc, out = run()
check("a lane head change is ACTIVE", "VERDICT: ACTIVE" in out and "lane w1" in out)
run()
fix("merged.json", [{"number": 8, "title": "merged"}])
rc, out = run()
check("a merge since the last pass is ACTIVE", "VERDICT: ACTIVE" in out and "merged #8" in out)
fix("merged.json", [])
run()
fix("floor.rc", "1")
fix("floor.json", "Traceback: boom")
rc, out = run()
check("a failed step is ACTIVE, never QUIET, and the run still exits 0", rc == 0 and "step floor failed" in out)
base()
run()
(FIX / "lanes.n").write_text("1")
rc, out = run()
check("a new lane report is ACTIVE and printed inline", "VERDICT: ACTIVE" in out and "I need a GO on #7" in out)

base()
run()
(FIX / "lanes.n").write_text("1")
stub("nostromo-lane-reports.py", "f = FIX / 'lane-reports-big.txt'\nf.write_text('===== w1\\n' + 'x' * 400000 + '\\nTAIL-ASK\\n')\n"
     "print(f'lane-reports: 1 report(s) across 1 lane(s) written to {f}')\n")
rc, out = run()
check("a lane-report file too big to inline is never cut: the XO is told to Read it", "TAIL-ASK" not in out
      and "x" * 1000 not in out and "Read " in out and "lane-reports-big.txt" in out)

# The operator's no-poll list (10 Dec 2026): a paused reserve is not a failover target (the broker's failover never
# picks its kept, Stale row), and a paused ACTIVE account's numbers are unmeasured for the cap gates.
import importlib.util  # noqa: E402
_spec = importlib.util.spec_from_file_location("st_prelude_sut", TOOL)
_m = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_m)
_res = {"email": "r@x", "active": False, "five_hour_pct": 5.0, "seven_day_pct": 10.0}
check("no-poll: an unpaused reserve with headroom is a failover target",
      _m.failover_target({"accounts": [_res]}) == "r@x")
check("no-poll: the same reserve paused (no-poll) is not",
      _m.failover_target({"accounts": [dict(_res, nopoll=True)]}) is None)
_act = {"email": "a@x", "active": True, "five_hour_pct": 10.0, "seven_day_pct": 10.0, "nopoll": True,
        "nopoll_until": "14:05"}
_five, _measured = _m.cap_numbers({"budget_pressure": False, "accounts": [_act]})
check("no-poll: a paused ACTIVE account defers the cap gates as unmeasured",
      any("paused (no-poll) until 14:05: unmeasured" in x for x in _five))

print(f"\n{'SELFTEST PASSED' if not FAILS else 'SELFTEST FAILED: ' + ', '.join(FAILS)}")
sys.exit(1 if FAILS else 0)
