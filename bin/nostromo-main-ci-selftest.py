#!/usr/bin/env python3
"""Self-test for bin/nostromo-main-ci.py with a fake `gh` on PATH (no network).

Pins the rules the /tick recipe learned the hard way: only head_branch == main counts (a newer PR run
is ignored), every event is read (a scheduled failure newer than a dispatched success is RED),
disabled workflows are skipped, a red run is UNFILED until an escalation names its run id, a scheduled
workflow whose newest main run is > 48 h old is STALE (never green), an unreadable repo is UNREAD, and
--max-age-min reuses the cache.
Run: python3 bin/nostromo-main-ci-selftest.py   (exit 0 = all pass)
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

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-main-ci.py")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


D = pathlib.Path(tempfile.mkdtemp(prefix="mainci-selftest-"))
(D / "bin").mkdir()
(D / "rep").mkdir()
now = datetime.datetime.now(datetime.timezone.utc)
iso = lambda h: (now - datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
fake = {
    "o/good": {"workflows": [{"id": 1, "name": "CI", "state": "active"}, {"id": 2, "name": "CI Nightly", "state": "active"},
                             {"id": 3, "name": "retired", "state": "disabled_manually"}],
               "runs": {("1", "push"): [{"head_branch": "main", "created_at": iso(3), "event": "push", "status": "completed",
                                         "conclusion": "success", "head_sha": "aaa", "id": 111111111}],
                        ("2", "schedule"): [{"head_branch": "PR/x", "created_at": iso(1), "event": "schedule",
                                             "conclusion": "success", "id": 1},
                                            {"head_branch": "main", "created_at": iso(10), "event": "schedule",
                                             "status": "completed", "conclusion": "failure", "head_sha": "bbb", "id": 222222222}],
                        ("2", "workflow_dispatch"): [{"head_branch": "main", "created_at": iso(30), "event": "workflow_dispatch",
                                                      "status": "completed", "conclusion": "success", "head_sha": "ccc",
                                                      "id": 333333333}],
                        ("3", "push"): [{"head_branch": "main", "created_at": iso(1), "event": "push",
                                         "conclusion": "failure", "id": 444444444}]}},
    "o/stale": {"workflows": [{"id": 9, "name": "CI Nightly", "state": "active"}],
                "runs": {("9", "schedule"): [{"head_branch": "main", "created_at": iso(60), "event": "schedule",
                                              "status": "completed", "conclusion": "success", "id": 555555555}]}},
    # the workflow list reads, but every runs query fails (a 502, a rate limit)
    "o/runsfail": {"workflows": [{"id": 7, "name": "CI", "state": "active"}], "runs": {}, "runs_fail": "all"},
    # one workflow reads green, the other's runs queries fail
    "o/partial": {"workflows": [{"id": 5, "name": "CI", "state": "active"}, {"id": 6, "name": "Nightly", "state": "active"}],
                  "runs": {("5", "push"): [{"head_branch": "main", "created_at": iso(2), "event": "push", "status": "completed",
                                            "conclusion": "success", "head_sha": "ddd", "id": 666666666}]},
                  "runs_fail": ["6"]},
    # prelude-main-ci-cache-green-over-failed-nightly: newest main runs still in progress. The nightly already has a
    # failed job (an older run of it completed green); CI has none yet; Docs is queued and its jobs cannot be read.
    "o/running": {"workflows": [{"id": 11, "name": "CI Nightly", "state": "active"}, {"id": 12, "name": "CI", "state": "active"},
                                {"id": 13, "name": "Lint", "state": "active"}, {"id": 14, "name": "Docs", "state": "active"}],
                  "runs": {("11", "schedule"): [{"head_branch": "main", "created_at": iso(1), "event": "schedule",
                                                 "status": "in_progress", "conclusion": None, "head_sha": "eee", "id": 391031418},
                                                {"head_branch": "main", "created_at": iso(25), "event": "schedule",
                                                 "status": "completed", "conclusion": "success", "head_sha": "fff", "id": 391031400}],
                           ("12", "push"): [{"head_branch": "main", "created_at": iso(0.5), "event": "push", "status": "in_progress",
                                             "conclusion": None, "head_sha": "eee", "id": 391031419}],
                           ("13", "push"): [{"head_branch": "main", "created_at": iso(2), "event": "push", "status": "completed",
                                             "conclusion": "success", "head_sha": "eee", "id": 391031420}],
                           ("14", "workflow_dispatch"): [{"head_branch": "main", "created_at": iso(0.2), "event": "workflow_dispatch",
                                                          "status": "queued", "conclusion": None, "head_sha": "eee", "id": 391031421}]},
                  "jobs": {"391031418": [{"name": "Clippy", "status": "completed", "conclusion": "failure"},
                                         {"name": "Test", "status": "in_progress", "conclusion": None}],
                           "391031419": [{"name": "Build", "status": "in_progress", "conclusion": None},
                                         {"name": "Fmt", "status": "completed", "conclusion": "success"}]}},
    "o/runok": {"workflows": [{"id": 21, "name": "CI", "state": "active"}],
                "runs": {("21", "push"): [{"head_branch": "main", "created_at": iso(0.5), "event": "push", "status": "in_progress",
                                           "conclusion": None, "head_sha": "ggg", "id": 391031430}]},
                "jobs": {"391031430": [{"name": "Build", "status": "in_progress", "conclusion": None}]}},
}
(D / "fake.json").write_text(json.dumps({k: {"workflows": v["workflows"], "runs": {f"{a}|{b}": r for (a, b), r in v["runs"].items()},
                                             "runs_fail": v.get("runs_fail", []), "jobs": v.get("jobs", {})}
                                         for k, v in fake.items()}))
CALLS = D / "gh-calls.log"
(D / "bin" / "gh").write_text(f"""#!/usr/bin/env python3
import json, re, sys
F = json.load(open({str(D / 'fake.json')!r}))
path = sys.argv[2] if len(sys.argv) > 2 else ""
open({str(CALLS)!r}, "a").write(path + "\\n")
j = re.match(r"repos/([^/]+/[^/]+)/actions/runs/(\\d+)/jobs", path)
if j:
    jobs = F.get(j.group(1), {{}}).get("jobs", {{}}).get(j.group(2))
    if jobs is None:
        sys.stderr.write("HTTP 502: Bad Gateway"); sys.exit(1)
    print(json.dumps({{"total_count": len(jobs), "jobs": jobs}})); sys.exit(0)
m = re.match(r"repos/([^/]+/[^/]+)/actions/workflows(?:/(\\d+)/runs\\?event=(\\w+))?", path)
repo = m.group(1) if m else ""
if repo not in F:
    sys.stderr.write("HTTP 404"); sys.exit(1)
if m.group(2) is None:
    print(json.dumps({{"workflows": F[repo]["workflows"]}}))
elif F[repo]["runs_fail"] == "all" or m.group(2) in F[repo]["runs_fail"]:
    sys.stderr.write("HTTP 502: Bad Gateway"); sys.exit(1)
else:
    print(json.dumps({{"workflow_runs": F[repo]["runs"].get(m.group(2) + "|" + m.group(3), [])}}))
""")
(D / "bin" / "gh").chmod(0o755)
ENV = dict(os.environ, PATH=f"{D / 'bin'}:{os.environ['PATH']}", NOSTROMO_REPORTS_DIR=str(D / "rep"))


def run(*args):
    r = subprocess.run([sys.executable, str(TOOL), "--json", *args], capture_output=True, text=True, env=ENV)
    return json.loads(r.stdout)


j = run("--repos", "o/good,o/stale,o/missing")
red = {(r["repo"], r["name"]): r for r in j["red"]}
check("a scheduled main FAILURE newer than a dispatched success is RED",
      ("o/good", "CI Nightly") in red and red[("o/good", "CI Nightly")]["run_id"] == 222222222)
check("a newer non-main (PR) run is ignored", red[("o/good", "CI Nightly")]["event"] == "schedule")
check("a disabled workflow is skipped", ("o/good", "retired") not in red)
check("a green newest run is not red", ("o/good", "CI") not in red)
check("the red run is UNFILED until an escalation names it", red[("o/good", "CI Nightly")]["filed"] is False)
check("a scheduled workflow whose newest main run is 60 h old reads STALE", any(u.startswith("o/stale") for u in j["unread"]))
check("an unreadable repo is UNREAD, never green", any(u.startswith("o/missing") and "UNREAD" in u for u in j["unread"]))
check("a result with an unread repo is NOT cached", not (D / "rep" / "main-ci.json").exists())
run("--repos", "o/good,o/stale")          # a complete reading (stale is a reading, not a hole): cached
(D / "rep" / "escalations.jsonl").write_text(json.dumps({"id": "tick-main-ci-222222222", "severity": "high"}) + "\n")
j2 = run("--repos", "o/good,o/stale", "--max-age-min", "30")
check("--max-age-min reuses the cache and re-reads the filed state",
      "cached_age_min" in j2 and all(r["filed"] for r in j2["red"]))

# A failed runs query is a hole, never "no runs" (review round 2).
cached = (D / "rep" / "main-ci.json").read_text()
jr = run("--repos", "o/runsfail")
check("every runs query failing makes the repo UNREAD, not green",
      jr["results"][0].get("error") and not jr["red"] and any(u.startswith("o/runsfail") and "UNREAD" in u for u in jr["unread"]))
jp = run("--repos", "o/partial")
check("one workflow's failed runs query is listed UNREAD beside the readable workflow",
      any(u.startswith("o/partial") and "UNREAD runs for 1 workflow(s) (Nightly)" in u for u in jp["unread"])
      and [w["name"] for w in jp["results"][0]["workflows"]] == ["CI"])
txt = subprocess.run([sys.executable, str(TOOL), "--repos", "o/partial"], capture_output=True, text=True, env=ENV).stdout
check("the text view of a partly-read repo never says green", "no red among the runs read" in txt and "all newest" not in txt)
check("a result with an unread workflow is NOT written over the cache", (D / "rep" / "main-ci.json").read_text() == cached)

# The broker is down (no --repos): the read is UNREAD, never "green", and it is not cached.
(D / "tok").mkdir()
(D / "tok" / "token").write_text("x")
before = (D / "rep" / "main-ci.json").read_text()
env_down = dict(ENV, OBSERVER_TERM_BROKER_URL="http://127.0.0.1:9", NOSTROMO_REVIEW_OBSERVER_TERM_DIR=str(D / "tok"))
r = subprocess.run([sys.executable, str(TOOL), "--json"], capture_output=True, text=True, env=env_down)
jd = json.loads(r.stdout)
check("broker down: the result carries the error and an ALL unread line, no repos, no red",
      jd.get("error") and jd["repos"] == [] and jd["unread"] and jd["unread"][0].startswith("ALL:"))
check("broker down: the unread result is NOT written over the cache", (D / "rep" / "main-ci.json").read_text() == before)
txt = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True, env=env_down).stdout
check("broker down: the text view says UNREAD, never green", "UNREAD" in txt and "green" not in txt)
(D / "rep" / "main-ci.json").write_text(json.dumps({"ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
                                                    "repos": [], "results": [], "error": "old failure"}))
r = subprocess.run([sys.executable, str(TOOL), "--json", "--max-age-min", "30"], capture_output=True, text=True, env=env_down)
check("a cached UNREAD result is never reused as the answer", "cached_age_min" not in json.loads(r.stdout))

# prelude-main-ci-cache-green-over-failed-nightly (2026-10-18): the prelude printed "newest main runs green" (cached)
# while CI Nightly 39103141812 was in progress with Clippy already failed; it then completed red.
# The incident's cache: a fresh main-ci.json whose newest nightly run is in_progress with no conclusion.
(D / "rep" / "main-ci.json").write_text(json.dumps({
    "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(), "repos": ["o/running"], "error": None,
    "results": [{"repo": "o/running", "error": None, "stale": False,
                 "workflows": [{"name": "CI Nightly", "event": "schedule", "created_at": iso(1), "status": "in_progress",
                                "conclusion": None, "head_sha": "eee", "run_id": 391031418, "scheduled": True,
                                "partial": False}]}]}))
CALLS.write_text("")
ji = run("--repos", "o/running", "--max-age-min", "30")
check("a cached result holding an in-progress run is not reused (re-read instead)", "cached_age_min" not in ji)
ired = {r["run_id"]: r for r in ji.get("red", [])}
check("an in-progress newest run with a failed job is RED (failing, in progress), naming the job",
      391031418 in ired and ired[391031418].get("in_progress") is True and ired[391031418].get("failed_jobs") == ["Clippy"])
check("... and an older completed green run of the same workflow does not stand in for it",
      [w["run_id"] for w in ji["results"][0]["workflows"] if w["name"] == "CI Nightly"] == [391031418])
running = {r["run_id"]: r for r in ji.get("in_progress", [])}
check("an in-progress run with no failed job yet (and a queued run) is listed IN PROGRESS, not red",
      set(running) == {391031419, 391031421} and 391031419 not in ired and 391031421 not in ired)
check("a queued run whose jobs cannot be read says so, still in progress",
      running.get(391031421, {}).get("jobs_error") and not running.get(391031419, {}).get("jobs_error"))
jobcalls = sorted(ln.split("/runs/")[1].split("/")[0] for ln in CALLS.read_text().splitlines() if "/jobs" in ln)
check("the jobs API is called only for runs not completed, once each",
      jobcalls == ["391031418", "391031419", "391031421"])
j2r = run("--repos", "o/running", "--max-age-min", "30")
check("the fresh in-progress result is not reused from cache on the next tick either", "cached_age_min" not in j2r)
txt = subprocess.run([sys.executable, str(TOOL), "--repos", "o/running"], capture_output=True, text=True, env=ENV).stdout
check("text view: the failing in-progress run is RED with its failed job, and nothing says all green",
      "1 red" in txt and "in progress" in txt and "Clippy" in txt and "391031418" in txt and "all newest" not in txt)
txt = subprocess.run([sys.executable, str(TOOL), "--repos", "o/runok"], capture_output=True, text=True, env=ENV).stdout
check("text view: an in-progress run with no failed job reads IN PROGRESS, never green",
      "1 in progress" in txt and "IN PROGRESS o/runok CI" in txt and "all newest" not in txt)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s)")
    sys.exit(1)
print("SELFTEST PASSED: main-CI newest-run rules, staleness, UNREAD and cache")
