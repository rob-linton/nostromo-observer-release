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
MAINCI = {"ts": "t", "repos": ["ExampleOrg/sampleproject"], "error": None, "red": [{"repo": "ExampleOrg/sampleproject", "name": "CI Nightly", "run_id": 123456789,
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
stub("nostromo-harness-backlog.py", "print(json.dumps([{'id': 'a'}, {'id': 'b'}]))\n")
(P / "systemctl").write_text("#!/usr/bin/env bash\necho inactive\nexit 3\n")
(P / "systemctl").chmod(0o755)
ENV = dict(os.environ, NOSTROMO_PRELUDE_BIN=str(B), NOSTROMO_REPORTS_DIR=str(R), PATH=f"{P}:{os.environ['PATH']}")


def prelude(*args, env=None):
    CALLS.write_text("")
    t0 = time.monotonic()
    r = subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True, env=env or ENV, timeout=120)
    return r, time.monotonic() - t0, CALLS.read_text()


r, secs, calls = prelude()
out = r.stdout
check("exit 0", r.returncode == 0)
check(f"steps run concurrently: 9 groups of 1-2 one-second stubs finish in {secs:.1f}s (< 6s)", secs < 6)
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
    "print(json.dumps({'repos': [], 'error': 'slot repos unreadable: broker down', 'red': [], 'unread': ['ALL: x']}))\n")
(B / "nostromo-usage.py").write_text("#!/usr/bin/env python3\nimport json\n"
    "print(json.dumps({'budget_pressure': None, 'reasons': ['could not read broker /usage']}))\n")
r2, _, _ = prelude(env=env)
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

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: tick prelude concurrency, surfacing, timeouts and --diagnose")
