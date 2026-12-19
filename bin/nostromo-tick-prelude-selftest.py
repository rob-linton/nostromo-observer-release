#!/usr/bin/env python3
"""Self-test for bin/nostromo-tick-prelude.py against a stub bin dir (no broker, no gh, no disk guard).

Pins what the prelude exists for: every step runs CONCURRENTLY (nine 1-second stubs finish in well
under nine seconds); the lines the operator must hear are surfaced verbatim (a disk RECOVER, a
failover warning, a new critical escalation, a changed production version, an UNFILED red main run);
a hung step is cut off by its timeout and a crashed or silent step is reported, never raised, while the
others still report; --diagnose runs none of the side-effecting steps and reads lane reports without
acking them; every full output is kept on disk; the exit code is always 0.
Run: python3 bin/nostromo-tick-prelude-selftest.py   (exit 0 = all pass)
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
import time

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-tick-prelude.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="prelude-selftest-"))
B, R, P = D / "bin", D / "rep", D / "path"
for d in (B, R, P):
    d.mkdir()
CALLS = D / "calls.log"


def stub(name, body, kind="py"):
    f = B / name
    if kind == "py":
        f.write_text("#!/usr/bin/env python3\nimport json, sys, time\n"
                     f"open({str(CALLS)!r}, 'a').write({name!r} + ' ' + ' '.join(sys.argv[1:]) + '\\n')\n"
                     "time.sleep(1)\n" + body)
    else:
        f.write_text(f"#!/usr/bin/env bash\necho \"{name} $*\" >> {CALLS}\nsleep 1\n" + body)
    f.chmod(0o755)


FLOOR = {"ts": "t", "close_or_block": "ATTENTION", "mode": "advisory", "attention": ["escalation-aging:FAIL"],
         "duration_s": 4.2, "claims_waived": 1, "claims_refuted": 0,
         "gates": {"escalation-aging": {"verdict": "FAIL", "line": "[I9 escalation-aging] 3 overdue"},
                   "claim-vs-rerun": {"verdict": "PASS", "line": "ok", "cached": True, "age_min": 12.5},
                   "deploy-current": {"verdict": "PASS", "line": "ok"}},
         "new_escalations": {"since": "x", "error": "", "rows": [
             {"id": "tick-1200:lane-dead", "severity": "critical", "reason": "w3 turn died"},
             {"id": "tick-1200:nit", "severity": "minor", "reason": "x"}]},
         "served_version": {"served": "2026.09.28.1", "previous": "2026.09.27.9", "changed": True}}
USAGE = {"budget_pressure": True, "reasons": ["active projected 5h cap in 18 min"],
         "weekly_runway": {"runway_h": 30, "hours_to_next_weekly_reset": 50},
         "accounts": [{"email": "a@x", "active": True, "five_hour_pct": 71, "delta_5h_pct": 9, "seven_day_pct": 40,
                       "projected_5h_cap_in_min": 18, "measured_age_min": 2.0},
                      {"email": "b@x", "active": False, "five_hour_pct": 3, "seven_day_pct": 88, "stale": True,
                       "measured_age_min": 41.0}]}
MAINCI = {"ts": "t", "repos": ["ExampleOrg/sampleproject"], "error": None, "gh_budget_line": "GITHUB BUDGET LOW: 512 of 5000 GraphQL points left until 10:30; x", "red": [{"repo": "ExampleOrg/sampleproject", "name": "CI Nightly", "run_id": 123456789,
                              "conclusion": "failure", "filed": False}], "unread": []}
stub("reclaim-disk.sh", 'echo "reclaim-disk: RECOVER 93% used (avail 20G) >= 90%"\n'
                        'echo "reclaim-disk: cleaned: sampleproject3 sampleproject5; now 78% used (avail 90G)"\n'
                        'echo "reclaim-disk:   /var/tmp cargo target /var/tmp/wauth/train-target 30.9G, last write 14h ago"\n', "sh")
stub("reap-rust-analyzer.sh", 'echo "reap: pid=42 mem=7000MB  (rust-analyzer over per-process cap 6000MB)"\n'
                              'echo "reap-rust-analyzer: killed=1 ra_watched=0"\n', "sh")
stub("nostromo-outside-guard.sh", 'echo "installed nostromo-outside-guard.timer"\n', "sh")
stub("sync-claude-accounts.py", 'print("sync: nothing to lend")\nprint("failover: the active account is over 90% and no account can take over")\n')
stub("nostromo-usage.py", f"print(json.dumps({USAGE!r}))\n")
stub("nostromo-floor.py", f"print(json.dumps({FLOOR!r}))\n")
stub("nostromo-lane-reports.py", "ack = '--ack' in sys.argv\n"
     f"print('lane-reports: 2 report(s) across 3 lane(s) written to {R}/lane-reports/lane-reports-20260928-1200.txt' if ack else 'lane-reports: 2 unread report(s) across 3 lane(s) — cursor NOT advanced')\n"
     "print('  w1: 1 report(s), from line 2')\n")
stub("nostromo-main-ci.py", f"print(json.dumps({MAINCI!r}))\n")
stub("nostromo-tick-snapshot.py", "print('SNAPSHOT panes=4 lock: holder w3; waiters w1 12.0m')\nprint('w1 queued_on_lock (high)')\n")
stub("nostromo-plan-state.py", "print(json.dumps({'plan_state': 'IN_FLIGHT', 'frozen': True}))\n")
stub("nostromo-token-kpi.py", "print('cost: 2 session(s) averaged > 250K context in the last hour (w1 600K, w2 400K): x')\n")
stub("nostromo-harness-backlog.py", "print(json.dumps([{'id': 'a'}, {'id': 'b'}]))\n")
stub("nostromo-harness-news.py", "print(json.dumps([]))\n")
(P / "systemctl").write_text("#!/usr/bin/env bash\necho inactive\nexit 3\n")
(P / "systemctl").chmod(0o755)
ENV = dict(os.environ, NOSTROMO_PRELUDE_BIN=str(B), NOSTROMO_REPORTS_DIR=str(R), PATH=f"{P}:{os.environ['PATH']}",
           NOSTROMO_USAGE_POLL_SECS="180",   # the broker's default poll: a reading is STALE past 6 min
           NOSTROMO_REMOTE_HOME=str(D / "no-remote"))   # this box's own remote lanes never reach the test
for _k in ("NOSTROMO_REMOTE_MAP", "NOSTROMO_REMOTE_LOG"):
    ENV.pop(_k, None)


def prelude(*args, env=None):
    CALLS.write_text("")
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env or ENV, timeout=120)
    return r, time.monotonic() - t0, CALLS.read_text()


r, secs, calls = prelude()
out = r.stdout
check("exit 0", r.returncode == 0)
check(f"steps run concurrently: 9 groups of 1-2 one-second stubs finish in {secs:.1f}s (< 6s)", secs < 6)
check("the token tripwire line is printed (advisory)", "cost: 2 session(s) averaged > 250K" in out)
check("disk RECOVER surfaced as ACTION with the cleaned line",
      "disk: ACTION" in out and "RECOVER 93%" in out and "cleaned: sampleproject3" in out)
check("disk: a reported /var/tmp cargo target is surfaced (reclaim-disk-misses-var-tmp-targets)",
      "/var/tmp cargo target /var/tmp/wauth/train-target 30.9G" in out)
check("reap: the kill count is surfaced", "reap: killed=1" in out)
check("guard: an inactive timer is installed", "nostromo-outside-guard.sh --install" in calls and "install rc=0" in out)
check("usage: sync runs BEFORE the measurement",
      calls.index("sync-claude-accounts.py sync") < calls.index("nostromo-usage.py --json"))
check("usage: a failover line from sync is surfaced verbatim", "failover: the active account is over 90%" in out)
check("usage: pressure, the active account's projection and a STALE reserve are shown",
      "pressure=True" in out and "cap in 18m" in out and "b@x" in out and "STALE" in out)
check("usage: each account's measurement age is shown, and a fresh active reading is not FROZEN",
      "measured 2m ago" in out and "measured 41m ago" in out and "usage poller FROZEN" not in out)
check("floor: advisory state, attention list, cached age and waived count",
      "floor (advisory): ATTENTION escalation-aging:FAIL" in out and "claim-vs-rerun 12.5m" in out
      and "1 claim(s) WAIVED" in out)
check("floor: a FAILing gate's line is shown, a passing one is not",
      "escalation-aging: FAIL" in out and "deploy-current: PASS" not in out)
check("floor: a new critical escalation is surfaced for the operator",
      "NEW CRITICAL, tell the operator: tick-1200:lane-dead" in out)
check("floor: a changed served version is surfaced", "SERVED VERSION CHANGED 2026.09.27.9 -> 2026.09.28.1" in out)
check("floor runs with --fast", "nostromo-floor.py --fast --json" in calls)
check("lanes: --ack is passed and the file to Read is named",
      "nostromo-lane-reports.py --ack" in calls and "lane reports: 2 new — Read" in out and "lane-reports-20260928-1200.txt" in out)
check("main CI: an UNFILED red main run carries the escalation id to file",
      "RED ExampleOrg/sampleproject CI Nightly run 123456789" in out and "tick-main-ci-123456789" in out)
check("main CI: the GitHub budget line is printed under it", "\n  GITHUB BUDGET LOW: 512 of 5000 GraphQL points left until 10:30" in out)
check("snapshot text is passed through", "holder w3; waiters w1 12.0m" in out)
check("plan: state, freeze and open backlog count", "plan: IN_FLIGHT · harness freeze ON · harness backlog 2 open" in out)
check("every full output is kept on disk", all((R / "tick-prelude" / f"{n}.out").is_file()
                                              for n in ("disk", "floor", "usage", "snapshot", "mainci")))
j = json.loads((R / "tick-prelude.json").read_text())
check("tick-prelude.json records per-step rc and seconds", j["steps"]["floor"]["rc"] == [0] and "lines" in j)

r, secs, calls = prelude("--diagnose")
check("--diagnose skips disk, reap, guard and account sync",
      not any(x in calls for x in ("reclaim-disk", "reap-rust", "outside-guard", "sync-claude")))
check("--diagnose reads lane reports WITHOUT --ack and says the cursor did not move",
      "nostromo-lane-reports.py \n" in calls and "cursor NOT advanced" in r.stdout)
check("--diagnose never writes the snapshot's sample state", "nostromo-tick-snapshot.py --no-state-write" in calls)

# A hung floor, a crashed usage, a silent main-CI: each is reported and the rest still report.
PIDF = D / "floor-child.pid"
(B / "nostromo-floor.py").write_text("#!/usr/bin/env python3\nimport subprocess, time\n"
                                     f"c = subprocess.Popen(['sleep', '120'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); open({str(PIDF)!r}, 'w').write(str(c.pid))\n"
                                     "time.sleep(30)\n")
(B / "nostromo-usage.py").write_text("#!/usr/bin/env python3\nraise SystemExit('boom')\n")
(B / "nostromo-main-ci.py").write_text("#!/usr/bin/env python3\nprint('not json')\n")
env = dict(ENV, NOSTROMO_PRELUDE_TIMEOUTS=json.dumps({"floor": 3}))
r, secs, calls = prelude(env=env)
check("a hung floor is cut off at its timeout and reported as not reporting",
      secs < 10 and "floor: DID NOT REPORT (rc=timeout)" in r.stdout)
time.sleep(0.3)
try:
    _st = pathlib.Path(f"/proc/{int(PIDF.read_text())}/status").read_text()
    _alive = "\nState:\tZ" not in _st          # a zombie under a non-reaping PID 1 runs nothing
except (OSError, ValueError):
    _alive = False
check("the hung step's child process is killed with its process group (no orphan)", not _alive)
check("a crashed usage step reads UNMEASURED, never a reused value", "usage: UNMEASURED this tick" in r.stdout)
check("a main-CI step with no JSON reads UNREAD", "main CI: UNREAD this tick" in r.stdout)
check("the other steps still report and the exit is 0",
      r.returncode == 0 and "disk: ACTION" in r.stdout and "plan: IN_FLIGHT" in r.stdout)
(B / "nostromo-main-ci.py").write_text("#!/usr/bin/env python3\nimport json\n"
    "print(json.dumps({'repos': [], 'error': 'slot repos unreadable: broker down', 'red': [], 'unread': ['ALL: x'],"
    " 'gh_budget_line': 'GITHUB BUDGET EXHAUSTED until 10:30: x'}))\n")
(B / "nostromo-usage.py").write_text("#!/usr/bin/env python3\nimport json\n"
    "print(json.dumps({'budget_pressure': None, 'reasons': ['could not read broker /usage']}))\n")
r2, _, _ = prelude(env=env)
check("main CI that read no repository still prints the GitHub budget line", "  GITHUB BUDGET EXHAUSTED until 10:30" in r2.stdout)
check("main CI that read no repository is UNREAD, never green",
      "main CI: UNREAD this tick — slot repos unreadable" in r2.stdout and "runs green" not in r2.stdout)
check("usage that measured nothing is UNMEASURED with its reason, not pressure=None",
      "usage: UNMEASURED this tick — could not read broker /usage" in r2.stdout and "pressure=None" not in r2.stdout)
check("--only limits the run", "floor" not in prelude("--only", "plan", env=env)[0].stdout.split("plan:")[0].split("\n", 1)[1])

# The usage poller is FROZEN when the active reading is old (the numbers are history, not a measurement).
_frozen = dict(USAGE, accounts=[dict(USAGE["accounts"][0], measured_age_min=47.0), USAGE["accounts"][1]])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_frozen!r}))\n")
r3 = prelude("--only", "usage", env=env)[0]
check("an active reading 47 min old prints the mechanical 'usage poller FROZEN' line with its age",
      "usage poller FROZEN: active reading 47.0m old" in r3.stdout and "every account older" in r3.stdout)
# ...but an active account in a live 429 back-off is the broker waiting out Retry-After (#982), which a
# restart cannot fix (usage-429-prelude-display): say "unmeasured: 429 back-off until", never PRIORITY ONE.
_bo = dict(USAGE, accounts=[dict(USAGE["accounts"][0], measured_age_min=47.0, stale=True, backoff_429=True,
                                 rate_limited_until_ms=1, rate_limited_until_local="01:29", retry_after_secs=3600),
                            USAGE["accounts"][1]])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_bo!r}))\n")
r5 = prelude("--only", "usage", env=env)[0]
check("an active account in a 429 back-off prints 'unmeasured: 429 back-off until 01:29' and no restart advice",
      "unmeasured: 429 back-off until 01:29" in r5.stdout and "PRIORITY ONE" not in r5.stdout
      and "usage poller FROZEN" not in r5.stdout and "no restart" in r5.stdout)
_bo2 = dict(USAGE, accounts=[dict(USAGE["accounts"][0], measured_age_min=None, stale=True, never_measured=True,
                                  backoff_429=True, rate_limited_until_ms=1, rate_limited_until_local="01:29",
                                  retry_after_secs=600), USAGE["accounts"][1]])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_bo2!r}))\n")
r6 = prelude("--only", "usage", env=env)[0]
check("a never-measured active account in back-off reads '429 back-off', not 'never measured' + PRIORITY ONE",
      "429 back-off until 01:29" in r6.stdout and "never measured" not in r6.stdout.split("reserve")[0]
      and "PRIORITY ONE" not in r6.stdout)
# The operator's no-poll list (operator 10 Dec 2026): an account paused on purpose ages on purpose. A paused ACTIVE
# account 90 min old is "usage PAUSED", never FROZEN or PRIORITY ONE, and a paused reserve is not "STALE".
_np = dict(USAGE, budget_pressure=False, reasons=[],
           accounts=[dict(USAGE["accounts"][0], measured_age_min=90.0, stale=True, state="stale", nopoll=True,
                          nopoll_until="14:05", nopoll_reason="429 storm", projected_5h_cap_in_min=None),
                     dict(USAGE["accounts"][1], measured_age_min=95.0, nopoll=True, nopoll_until="removed")])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_np!r}))\n")
r7 = prelude("--only", "usage", env=env)[0]
check("a paused (no-poll) ACTIVE account prints 'usage PAUSED ... until 14:05, 429 storm', never FROZEN",
      "usage PAUSED: active a@x" in r7.stdout and "until 14:05, 429 storm" in r7.stdout
      and "usage poller FROZEN" not in r7.stdout and "PRIORITY ONE" not in r7.stdout)
check("a paused reserve reads 'paused (no-poll) until removed', not STALE",
      "b@x paused (no-poll) until removed" in r7.stdout and "STALE" not in r7.stdout)
# ...while an UNPAUSED active account 47 min old beside a paused reserve is still FROZEN (RED stays RED).
_np2 = dict(USAGE, accounts=[dict(USAGE["accounts"][0], measured_age_min=47.0),
                             dict(USAGE["accounts"][1], measured_age_min=95.0, nopoll=True, nopoll_until="removed")])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_np2!r}))\n")
r8 = prelude("--only", "usage", env=env)[0]
check("an unpaused active reading 47 min old is still FROZEN beside a paused reserve",
      "usage poller FROZEN: active reading 47.0m old" in r8.stdout)

# tick-prelude-reserve-slice-4 (operator 13 Nov: "There are MANY more accounts than four backup accounts"): the
# reserve list was cut at four with no count, so failover headroom was misreported. Every reserve is printed.
_many = dict(USAGE, accounts=[USAGE["accounts"][0]] + [
    {"email": f"r{i}@x", "active": False, "five_hour_pct": i, "seven_day_pct": 10 + i, "measured_age_min": 2.0,
     **({"unusable": True} if i == 3 else {})} for i in range(1, 8)])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_many!r}))\n")
r7 = prelude("--only", "usage", env=env)[0]
check("usage: all 7 reserves are listed, with a count line that says how many are usable",
      all(f"reserve r{i}@x" in r7.stdout for i in range(1, 8)) and "reserves: 7 (6 usable)" in r7.stdout)

# A descendant that LEFT the process group (setsid) and still holds the pipes must not hang the prelude.
GRAND = D / "grandchild.pid"
(B / "nostromo-floor.py").write_text(
    "#!/usr/bin/env python3\nimport subprocess, sys, time\n"
    "c = subprocess.Popen([sys.executable, '-c', 'import os, time; os.setsid(); time.sleep(90)'])\n"
    f"open({str(GRAND)!r}, 'w').write(str(c.pid))\n"
    "time.sleep(30)\n")
r4, secs4, _ = prelude("--only", "floor", env=env)
try:
    os.kill(int(GRAND.read_text()), 9)
except (OSError, ValueError):
    pass
check(f"a setsid'd grandchild holding the pipes does not hang the prelude ({secs4:.1f}s < 15s) and the lost output is said",
      secs4 < 15 and "floor: DID NOT REPORT (rc=timeout)" in r4.stdout
      and "output lost" in (R / "tick-prelude" / "floor.out").read_text())

# prelude-main-ci-cache-green-over-failed-nightly: "newest main runs green" was printed while CI Nightly 39103141812 was in
# progress with Clippy already failed. A run still in progress is never green; one with a failed job is RED.
_mc = {"ts": "t", "repos": ["ExampleOrg/sampleproject"], "error": None, "unread": [], "red": [],
       "in_progress": [{"repo": "ExampleOrg/sampleproject", "name": "CI", "run_id": 391031430, "status": "in_progress"}]}
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r7 = prelude("--only", "mainci", env=env)[0]
check("main CI with a newest run still in progress (no failed job) says IN PROGRESS, never green",
      "1 in progress (not green yet)" in r7.stdout and "IN PROGRESS ExampleOrg/sampleproject CI run 391031430" in r7.stdout
      and "runs green" not in r7.stdout)
_mc = dict(_mc, in_progress=[], red=[{"repo": "ExampleOrg/sampleproject", "name": "CI Nightly", "run_id": 39103141812,
                                      "conclusion": None, "in_progress": True, "failed_jobs": ["Clippy"], "filed": False}])
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r8 = prelude("--only", "mainci", env=env)[0]
check("an in-progress run with a failed job prints RED 'failing (in progress)' with the job, never 'None'",
      "RED ExampleOrg/sampleproject CI Nightly run 39103141812 failing (in progress; failed: Clippy)" in r8.stdout
      and "tick-main-ci-39103141812" in r8.stdout and "None" not in r8.stdout and "runs green" not in r8.stdout)

# F4 (panelwf8fa802:M9, panelwfa722de:M5): samplecluster's mainci.out had "workflows": [] (ci.yml is workflow_dispatch only)
# and the prelude printed "newest main runs green". No workflow run on main is no CI, never green.
_mc = {"ts": "t", "repos": ["review-maintainer/samplecluster"], "error": None, "cached_age_min": 16.7, "red": [], "unread": [],
       "in_progress": [], "results": [{"repo": "review-maintainer/samplecluster", "workflows": [], "error": None, "stale": False}]}
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r9 = prelude("--only", "mainci", env=env)[0]
check("F4: a repo with no workflow runs on main prints no CI and that the build train is the gate, never green",
      "review-maintainer/samplecluster has no CI workflow runs on main: not green, the build train is the gate" in r9.stdout
      and "green" not in r9.stdout.replace("not green", ""))
_mc["repos"].append("ExampleOrg/sampleproject")
_mc["results"].append({"repo": "ExampleOrg/sampleproject", "workflows": [{"name": "CI", "conclusion": "success"}], "error": None})
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r10 = prelude("--only", "mainci", env=env)[0]
check("F4: with one CI repo and one without, green is claimed only for the repos that have CI",
      "newest main runs green on the repos that have CI" in r10.stdout and "review-maintainer/samplecluster has no CI" in r10.stdout)

# A branch the plan names (CI_BRANCHES) is read like main: its red run prints with its branch and the id to file, and
# a named branch no run was read on is said not to be green.
_mc = {"ts": "t", "repos": ["ExampleOrg/sampleproject"], "branches": ["main", "integration/x", "quiet/z"], "error": None,
       "unread": [], "in_progress": [], "no_runs": ["quiet/z"],
       "red": [{"repo": "ExampleOrg/sampleproject", "name": "CI", "branch": "integration/x", "run_id": 700000002,
                "conclusion": "failure", "filed": False}],
       "results": [{"repo": "ExampleOrg/sampleproject", "error": None,
                    "workflows": [{"name": "CI", "branch": "main", "conclusion": "success"}]}]}
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r11 = prelude("--only", "mainci", env=env)[0]
check("a red run on a plan-named branch prints with its branch and the escalation id to file",
      "RED ExampleOrg/sampleproject CI [integration/x] run 700000002 failure UNFILED -> file tick-main-ci-700000002" in r11.stdout
      and "no run read on quiet/z (not green)" in r11.stdout and "runs green" not in r11.stdout)
_mc = dict(_mc, red=[], no_runs=[], branches=["main", "integration/x"])
(B / "nostromo-main-ci.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_mc!r}))\n")
r12 = prelude("--only", "mainci", env=env)[0]
check("with every named branch read and green, the green line names the branches",
      "newest runs green on main, integration/x" in r12.stdout)

# panelwfc8678e:M4: the status said "Backlog: 1 open" (a --since count) while 89 were open. The prelude's count is the
# open total, and a since-count is labelled as one.
import datetime  # noqa: E402
_now = datetime.datetime.now().astimezone()
_bl = [{"id": "a", "first_ts": (_now - datetime.timedelta(hours=1)).isoformat()},
       {"id": "b", "first_ts": (_now - datetime.timedelta(days=3)).isoformat()}, {"id": "c", "first_ts": "2026-10-01T00:00"}]
(B / "nostromo-harness-backlog.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_bl!r}))\n")
r11 = prelude("--only", "plan", env=env)[0]
check("backlog: the open total, with the 24 h count labelled as a subset",
      "harness backlog 3 open in total (1 of them first filed in the last 24 h)" in r11.stdout)
check("harness news: nothing pending prints no reminder", "HARNESS NEWS" not in r11.stdout)
(B / "nostromo-harness-news.py").write_text("#!/usr/bin/env python3\nimport json\n"
                                            "print(json.dumps([{'id': '2026-11-06-pilot-and-speed', 'title': 't'}]))\n")
r11n = prelude("--only", "plan", env=env)[0]
check("harness news: a pending order prints one reminder naming it and /harness-news",
      "HARNESS NEWS: 1 operator policy order(s) not applied on this instance (2026-11-06-pilot-and-speed)"
      " — run /harness-news" in r11n.stdout)
(B / "nostromo-harness-news.py").write_text("#!/usr/bin/env python3\nprint('garbage')\n")
check("harness news: unreadable output prints nothing (never a crash)",
      "HARNESS NEWS" not in prelude("--only", "plan", env=env)[0].stdout)

# usage-429-prelude-display: the back-off's time remaining is printed, and never a restart.
_bo3 = dict(USAGE, budget_pressure=False, reasons=[],
            accounts=[dict(USAGE["accounts"][0], measured_age_min=47.0, backoff_429=True, rate_limited_until_local="01:29",
                           retry_after_secs=900, rate_limited_remaining_s=754), USAGE["accounts"][1]])
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_bo3!r}))\n")
r12 = prelude("--only", "usage", env=env)[0]
check("429: the back-off prints its time remaining (12m 34s left) and no restart",
      "429 back-off until 01:29 (12m 34s left" in r12.stdout and "PRIORITY ONE" not in r12.stdout)

# panelwf31bd0d:C0: at 07:47 on 5 Nov the line read "operator5 5h 58.0% (+9) ... measured 6.8m ago unmeasured: 429
# back-off until 08:43" with no STALE (nostromo-usage.py flags stale only past 15 min), and the XO reported 58 % as
# current while the account burned on to its cap. The usage-trend.jsonl row, as nostromo-usage.py analyses it:
_c0 = {"budget_pressure": True, "reasons": [], "accounts": [
    {"email": "d5@x", "active": True, "state": "stale", "five_hour_pct": 58.0, "delta_5h_pct": 9.0, "seven_day_pct": 45.0,
     "measured_age_min": 6.8, "stale": False, "backoff_429": True, "rate_limited_until_local": "08:43",
     "retry_after_secs": 3600, "rate_limited_remaining_s": 3372},
    {"email": "d4@x", "active": False, "state": "fresh", "five_hour_pct": 12.0, "delta_5h_pct": 1.0, "seven_day_pct": 30.0,
     "measured_age_min": 7.5},
    {"email": "d3@x", "active": False, "state": "error", "five_hour_pct": 5.0, "seven_day_pct": 20.0,
     "measured_age_min": 1.0},
    {"email": "d2@x", "active": False, "state": "fresh", "five_hour_pct": 20.0, "delta_5h_pct": 2.0,
     "seven_day_pct": 50.0, "measured_age_min": 2.0}]}
(B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_c0!r}))\n")
r13 = prelude("--only", "usage", env=env)[0].stdout
_act = next((ln for ln in r13.splitlines() if ln.startswith("usage:")), "")
check("C0: an active reading in a 429 back-off leads with STALE, real state unknown, and its age, never a current 58%",
      "d5@x 5h STALE, real state unknown (last reading 58.0% measured 6.8m ago; 429 back-off" in _act
      and "d5@x 5h 58" not in _act and "(+9)" not in _act)
check("C0: a fresh-state reading older than two poll intervals (7.5m > 6m) is STALE with its age",
      "d4@x 5h STALE, real state unknown (last reading 12.0% measured 7.5m ago; older than two poll intervals (6m))" in r13)
check("C0: a recent reading whose broker state is not fresh is STALE",
      "d3@x 5h STALE, real state unknown (last reading 5.0% measured 1m ago; broker state error)" in r13)
check("C0: a fresh reading 2 min old is shown as current with its age, not STALE",
      "d2@x 5h 20.0% (+2) measured 2m ago wk" in r13)
r14 = prelude("--only", "usage", env=dict(env, NOSTROMO_USAGE_POLL_SECS="300"))[0].stdout
check("C0: the threshold follows the broker's poll interval (300 s -> 10 min: a 7.5m fresh reading is current)",
      "d4@x 5h 12.0% (+1) measured 7.5m ago" in r14)

# Extra prelude items (tick.md efficiency): the --check-xo lines, the Slack ask/plan fetch since the cursors (the
# operator's messages in full, bots and 🛰️ posts dropped, the ask payload merged into the corpus except on --diagnose),
# a short lane-report file inline, and the QUIET verdict.
Q = D / "quiet"
QB, QR = Q / "bin", Q / "rep"
for d in (QB, QR):
    d.mkdir(parents=True)
for f in B.iterdir():
    (QB / f.name).write_text(f.read_text())
    (QB / f.name).chmod(0o755)
QCALLS = Q / "corpus.log"


def qstub(name, body):
    (QB / name).write_text("#!/usr/bin/env python3\nimport json, sys, time, os, pathlib\n" + body)
    (QB / name).chmod(0o755)


LANES = [{"label": "w1", "suggested": {"category": "busy_progressing", "confidence": "high"}},
         {"label": "w2", "suggested": {"category": "queued_on_lock", "confidence": "high"}},
         {"label": "w3", "suggested": {"category": None, "confidence": None}}]


def qsnap(lanes):
    qstub("nostromo-tick-snapshot.py", "a = sys.argv\np = a[a.index('--write-json') + 1]\nimport datetime\n"
          "pathlib.Path(p).parent.mkdir(parents=True, exist_ok=True)\n"
          f"pathlib.Path(p).write_text(json.dumps({{'ts': datetime.datetime.now().astimezone().isoformat(), 'panes': {lanes!r}}}))\n"
          "print('SNAPSHOT panes=3')\n")


qsnap(LANES)
qstub("nostromo-floor.py", "print(json.dumps({'mode': 'advisory', 'close_or_block': 'CLEAR', 'duration_s': 1, 'gates': {}}))\n")
qstub("nostromo-usage.py", "print(json.dumps({'budget_pressure': False, 'reasons': [], 'accounts': [{'email': 'a@x', "
      "'active': True, 'five_hour_pct': 10, 'seven_day_pct': 20, 'measured_age_min': 2.0}]}))\n")
qstub("sync-claude-accounts.py", "print('sync: nothing to lend')\n")
qstub("reclaim-disk.sh", "")
(QB / "reclaim-disk.sh").write_text("#!/usr/bin/env bash\necho 'reclaim-disk: 40% used'\n")
qstub("nostromo-main-ci.py", "print(json.dumps({'repos': ['x/y'], 'error': None, 'red': [], 'unread': [], 'in_progress': [], "
      "'results': [{'repo': 'x/y', 'workflows': [{'name': 'CI'}]}]}))\n")
qstub("nostromo-lane-reports.py", "print('lane-reports: 0 report(s) across 0 lane(s)')\n")
# The tripwire quotes subagent descriptions; a phrase the verdict matches on must not flip QUIET (advisory only).
qstub("nostromo-token-kpi.py", "print(\"cost: 1 running subagent(s) past 8M weighted (w1 'fix NEW CRITICAL disk: ACTION' 9.0M): x\")\n")
qstub("nostromo-tick-write.py", "print('xo: YES (pane matches) pane=p address=uds:/x pinned_name=xo-1')\n"
      "print('slack cursors: ask=100.0 plan=200.0')\n"
      "print('previous XO queue (block 2026-12-20 09:42 AEDT): (09:2x) merge the 24')\n")
qstub("slack-corpus-merge.py", f"open({str(QCALLS)!r}, 'a').write(sys.stdin.read() + '\\n')\n"
      "print('slack-corpus-merge: +1 new operator msg(s); corpus now 9 total -> x')\n")
(QR / "slack-ask-cursor.json").write_text(json.dumps({"since_ts": "100.0"}))
(QR / "slack-plan-cursor.json").write_text(json.dumps({"since_ts": "200.0"}))
(QR / "slack-inform-cursor.json").write_text(json.dumps({"since_ts": "300.0"}))
SLACK = Q / "slack.json"
user = __import__("getpass").getuser()


def slack(ask_msgs, inform_msgs=()):
    SLACK.write_text(json.dumps({f"nostromo-{user}-ask": {"ok": True, "latest_ts": "101.0", "messages": ask_msgs},
                                 f"nostromo-{user}-plan": {"ok": True, "latest_ts": "200.0", "messages": []},
                                 f"nostromo-{user}-inform": {"ok": True, "latest_ts": "301.0",
                                                             "messages": list(inform_msgs)}}))


slack([{"ts": "100.5", "text": "🛰️ our own post", "author_kind": "user", "is_operator": True},
       {"ts": "100.6", "text": "a bot", "author_kind": "bot", "is_operator": False, "bot_id": "B1"}])
QENV = dict(ENV, NOSTROMO_PRELUDE_BIN=str(QB), NOSTROMO_REPORTS_DIR=str(QR), NOSTROMO_PRELUDE_SLACK_JSON=str(SLACK))
QENV.pop("NOSTROMO_FLEET_CHANNELS", None)
rq = prelude(env=QENV)[0].stdout
check("xo: the --check-xo lines (XO verdict, pinned address, Slack cursors) are printed",
      "xo: YES (pane matches)" in rq and "slack cursors: ask=100.0 plan=200.0" in rq)
check("slack: bots and our own 🛰️ posts are not operator messages; the latest_ts is given for the Step 8 cursors",
      "ask 0 new operator message(s) since 100.0 (latest_ts 101.0)" in rq and "OPERATOR" not in rq)
check("QUIET=yes when every lane is busy/queued at high or skipped and nothing needs the operator",
      "QUIET=yes" in rq and "poll_answers()" in rq)
check("the advisory cost: line is printed but never feeds the QUIET verdict",
      "fix NEW CRITICAL disk: ACTION" in rq and "QUIET=yes" in rq)
qsnap(LANES + [{"label": "w4", "suggested": {"category": "idle_prompt", "confidence": "medium"}}])
slack([{"ts": "100.7", "text": "GO on the merge " + "x" * 30, "author_kind": "user", "is_operator": True}])
QCALLS.write_text("")
rq2 = prelude(env=QENV)[0].stdout
check("slack: a new operator message is printed in full, and the ask payload is merged into the corpus",
      "OPERATOR ask 100.7: GO on the merge" in rq2 and "ask corpus: slack-corpus-merge: +1" in rq2
      and "GO on the merge" in QCALLS.read_text())
check("xo: the previous status block's XO queue line is printed for the tick to carry",
      "previous XO queue (block 2026-12-20 09:42 AEDT): (09:2x) merge the 24" in rq2)
check("QUIET=no names an idle lane and the operator message",
      "QUIET=no" in rq2 and "w4 idle_prompt/medium" in rq2 and "1 operator message(s) in ask" in rq2)
QCALLS.write_text("")
rq3 = prelude("--diagnose", env=QENV)[0].stdout
check("--diagnose still reads Slack but never merges the corpus",
      "OPERATOR ask 100.7" in rq3 and QCALLS.read_text() == "")
# prelude-no-inform-poll: the operator replies to -inform posts (standing order 7 Nov); the prelude reads them,
# skips our own 🛰️ mirror posts, merges only his replies into the operator-words corpus (panel-inform-extractor,
# 20 Dec 2026: the intent check reads that corpus alone), and they flip QUIET.
slack([], [{"ts": "300.5", "text": "🛰️ tick 12:00 mirror", "author_kind": "user", "is_operator": True},
           {"ts": "300.6", "text": "read my reply: rerun the arm leg " + "y" * 20, "author_kind": "user",
            "is_operator": True}])
qsnap(LANES)
QCALLS.write_text("")
rq4 = prelude(env=QENV)[0].stdout
check("slack: an operator reply in -inform is printed, flips QUIET and joins the corpus; the 🛰️ mirror is skipped and never merged",
      "OPERATOR inform 300.6: read my reply" in rq4 and "🛰️ tick 12:00" not in rq4
      and "1 operator message(s) in inform" in rq4 and "QUIET=no" in rq4 and "read my reply" in QCALLS.read_text()
      and "tick 12:00 mirror" not in QCALLS.read_text()
      and "inform 1 new operator message(s) since 300.0 (latest_ts 301.0)" in rq4)
SMALL = QR / "lane-reports" / "lane-reports-small.txt"
SMALL.parent.mkdir()
SMALL.write_text("===== w1 (/src/w1): 1 unread report(s)\n--- 2026-11-03T06:21:56Z\n#527 merged as abc123\n")
BIG = QR / "lane-reports" / "lane-reports-big.txt"
BIG.write_text("x" * 9000 + "\n")
for path, name in ((SMALL, "small"), (BIG, "big")):
    qstub("nostromo-lane-reports.py", f"print('lane-reports: 1 report(s) across 1 lane(s) written to {path}')\n"
          "print('  w1: 1 report(s), from line 2')\n")
    out_l = prelude("--only", "lanes", env=QENV)[0].stdout
    if name == "small":
        check("lanes: a short report file is printed inline, whole, with no Read needed",
              "the whole file" in out_l and "  | #527 merged as abc123" in out_l and "(end of lane reports)" in out_l
              and "Read " not in out_l)
    else:
        check("lanes: a report file over the inline limit is never cut: the XO is told to Read it",
              f"Read {BIG} in full" in out_l and "x" * 100 not in out_l)

# tick-prelude-main-ci-misses-tip-check: the train's tip check is the real branch verdict and GitHub's line cannot see it.
TIP = D / "tip-stale.log"
TIP.write_text("23:20:04Z TC-FRESH main GREEN aaaa1111 / int GREEN bbbb2222\n"
               "23:30:05Z TC-PENDING main 27 (tip d30e8476 unchecked) | main RED 64eeb30f (last green 82b28de3) / int GREEN bbbb2222\n")
(QR / "floor-config.json").write_text(json.dumps({"tip_check_log": str(TIP)}))
out_t = prelude("--only", "lanes", env=QENV)[0].stdout
check("tip check: the log's last line is printed, a RED is named and the tick is not quiet",
      "tip check RED (train, written 0m ago): 23:30:05Z" in out_t and "the train tip check is red" in out_t)
(QR / "floor-config.json").write_text(json.dumps({"tip_check_log": str(D / "absent.log")}))
check("tip check: an unreadable log is UNREAD, never silence", "tip check: UNREAD" in prelude("--only", "lanes", env=QENV)[0].stdout)
(QR / "floor-config.json").unlink()
check("tip check: no config key, no line", "tip check" not in prelude("--only", "lanes", env=QENV)[0].stdout)

# Remote-hands lanes (remote-token-follow-not-in-prelude, remote-lane-dead-ssh-reads-idle): one line per mapped lane,
# from box files only. A lane FOLLOWS only when it started while the box was on the ACTIVE account and the server
# record names that account; a lane whose process is gone is DEAD; either breaks the quiet tick.
RH = D / "remote"
RH.mkdir()
HERE = os.getcwd()
(RH / "remote-map.conf").write_text(f"# map\n{HERE} developer@192.0.2.228\n/nowhere/remote-l99 developer@192.0.2.204\n")
(RH / "wrapper.log").write_text(
    f"2026-12-19T16:27:19+1100 remote+continue host=developer@192.0.2.228 cwd={HERE} pid={os.getpid()} argc=18\n"
    "2026-12-19T16:27:20+1100 remote host=developer@192.0.2.204 cwd=/nowhere/remote-l99 pid=4194999 argc=18\n")
(R / "remote-vm-accounts.json").write_text(json.dumps({"updated": "19 Dec", "box_active": "a@x (wk 42%)"}))
RENV = dict(ENV, NOSTROMO_REMOTE_HOME=str(RH))


def remote_run(active, trend):
    (R / "usage-trend.jsonl").write_text("".join(
        json.dumps({"ts": t, "accounts": [{"email": e, "active": True}]}) + "\n" for t, e in trend))
    _u = {"budget_pressure": False, "reasons": [], "active": active,
          "accounts": [{"email": active, "active": True, "five_hour_pct": 1, "seven_day_pct": 2, "measured_age_min": 1.0}]}
    (B / "nostromo-usage.py").write_text(f"#!/usr/bin/env python3\nimport json\nprint(json.dumps({_u!r}))\n")
    return prelude("--only", "usage", env=RENV)[0].stdout


ro = remote_run("a@x", [("2026-12-19T09:49:00+11:00", "a@x")])
check("remote: a live lane started on the box's active account, with the record agreeing, FOLLOWS",
      ": FOLLOWS a@x" in ro and "2 mapped, 1 need action" in ro)
check("remote: a lane whose process is gone is DEAD, and that is never a quiet tick",
      "remote-l99 (developer@192.0.2.204) started 19 Dec 16:27: DEAD" in ro and "a dead remote lane" in ro)
ro = remote_run("b@x", [("2026-12-19T09:49:00+11:00", "a@x"), ("2026-12-20T04:24:00+11:00", "b@x")])
check("remote: after the box swaps, a lane still running from before the swap DOES NOT FOLLOW, with the steps named",
      ": DOES NOT FOLLOW \u2014 it read its token when the box was on a@x" in ro and "since 20 Dec 04:24" in ro
      and "steps 2-5" in ro and "a remote lane off the box's account" in ro)
(R / "remote-vm-accounts.json").write_text(json.dumps({"updated": "19 Dec", "box_active": "reviewuserb-ExampleCompany"}))
ro = remote_run("a@x", [("2026-12-19T09:49:00+11:00", "a@x")])
check("remote: a record that does not name the active account by email is never FOLLOWS",
      ": FOLLOWS" not in ro and "the record says the server's token file is for an account it does not name" in ro)
ro = prelude("--only", "usage")[0].stdout
check("remote: a ship with no mapped lane prints no remote line", "remote lanes" not in ro)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: tick prelude concurrency, surfacing, timeouts and --diagnose")
