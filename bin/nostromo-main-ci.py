#!/usr/bin/env python3
"""nostromo-main-ci.py — the newest `main` run of every active workflow in every repo the lanes work in.

Harness v3: the /tick Step 3 recipe (a shell loop of `gh api` calls every 15 minutes) as a cached
script. The rules it encodes, each from a real miss:
  * repos come from the SLOT clones' own remotes, never floor-config's execution_repo label
    (panelabae:C0: that label once named a 404 repo, and a keyed-on-one-repo read never saw the
    other repo's red nightly);
  * each workflow is queried per EVENT (schedule, push, workflow_dispatch) and filtered to
    head_branch == main client-side — the API's branch filter is intermittent on ExampleOrg/sampleproject,
    and a hand-dispatched main run is a main run (panel0df6:C1);
  * a workflow is judged by its NEWEST main run; an older red run a later green one replaced is history;
  * a repo whose newest scheduled run is more than 48 h old reads STALE, never green;
  * a red newest run (failure / timed_out / startup_failure) that no escalation names by run id is
    listed as UNFILED so the tick files it (id `tick-main-ci-<runid>`);
  * a newest run still in progress is never green: its jobs are read (runs/{id}/jobs, only for such runs), one
    with a job already failed is RED "failing (in progress)", one without is IN PROGRESS, and a cached result
    holding one is never reused (prelude-main-ci-cache-green-over-failed-nightly);
  * a runs query that FAILS is a hole, never "no runs": the workflow is listed UNREAD, a repo none of
    whose runs could be read is UNREAD, and a result with any hole is never cached.
Results are cached in reports/orchestrator/main-ci.json; --max-age-min reuses a fresh cache (the
tick passes 30), so the GitHub REST budget the lanes share is not spent every 15 minutes.

Usage: nostromo-main-ci.py [--json] [--max-age-min N] [--repos owner/a,owner/b]
Exit 0 always; an unreadable repo is reported UNREAD, never green.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import datetime
import json
import os
import pathlib
import re
import subprocess
import sys
import urllib.request

REPO = pathlib.Path(__file__).resolve().parent.parent
RED = {"failure", "timed_out", "startup_failure"}


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def gh_json(path):
    p = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:200])
    return json.loads(p.stdout)


def slot_repos():
    url = os.environ.get("OBSERVER_TERM_BROKER_URL", "http://127.0.0.1:8910").rstrip("/")
    tok = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR", os.path.expanduser("~/.observer-term-review"))) / "token"
    req = urllib.request.Request(url + "/slots", headers={"Authorization": f"Bearer {tok.read_text().strip()}"})
    with urllib.request.urlopen(req, timeout=10) as r:
        d = json.load(r)
    slots = d.get("slots", d) if isinstance(d, dict) else d
    urls = set()
    for s in slots or []:
        cwd = s.get("cwd") if isinstance(s, dict) else None
        if not cwd:
            continue
        p = subprocess.run(["git", "-C", cwd, "remote", "get-url", "origin"], capture_output=True, text=True, timeout=10)
        if p.returncode == 0 and p.stdout.strip():
            urls.add(p.stdout.strip())
    repos = set()
    for u in urls:
        p = subprocess.run(["gh", "repo", "view", u, "--json", "nameWithOwner", "--jq", ".nameWithOwner"],
                           capture_output=True, text=True, timeout=30)
        if p.returncode == 0 and p.stdout.strip():
            repos.add(p.stdout.strip())
    return sorted(repos)


def running(w):
    """The run has not completed (queued, in_progress, waiting...): it has no conclusion yet, so it is never green."""
    return (w.get("status") or "completed") != "completed"


def failed_jobs(repo, run_id):
    """(names of the jobs already failed, error) for a run still in progress. Only such runs are asked, so a tick
    spends one jobs call per running workflow (prelude-main-ci-cache-green-over-failed-nightly: CI Nightly
    39103141812 read green while Clippy had already failed)."""
    try:
        jobs = gh_json(f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100").get("jobs") or []
    except Exception as exc:  # noqa: BLE001
        return [], f"jobs UNREAD: {exc}"[:160]
    return [j.get("name") for j in jobs if (j.get("conclusion") or "") in RED], None


def read_repo(repo):
    out = {"repo": repo, "workflows": [], "error": None, "stale": False}
    try:
        wfs = [w for w in gh_json(f"repos/{repo}/actions/workflows?per_page=100")["workflows"] if w.get("state") == "active"]
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"UNREAD: {exc}"
        return out
    newest_sched, unread_wf = None, []
    for wf in wfs:
        best, had_sched, errs = None, False, []
        for ev in ("schedule", "push", "workflow_dispatch"):
            try:
                runs = gh_json(f"repos/{repo}/actions/workflows/{wf['id']}/runs?event={ev}&per_page=20")["workflow_runs"]
            except Exception as exc:  # noqa: BLE001
                # A runs query that failed is a hole in the reading, never "no runs": the newest run may be
                # exactly the one this event would have returned (review round 2).
                errs.append(f"{ev}: {exc}"[:160])
                continue
            runs = [r for r in runs if r.get("head_branch") == "main"]
            if ev == "schedule" and runs:
                had_sched = True
                t = runs[0]["created_at"]
                newest_sched = t if newest_sched is None or t > newest_sched else newest_sched
            if runs and (best is None or runs[0]["created_at"] > best["created_at"]):
                best = runs[0]
        if errs:
            unread_wf.append({"name": wf.get("name"), "errors": errs})
        if best is None:
            continue
        w = {"name": wf.get("name"), "event": best.get("event"), "created_at": best.get("created_at"),
             "status": best.get("status"), "conclusion": best.get("conclusion"),
             "head_sha": (best.get("head_sha") or "")[:9], "run_id": best.get("id"),
             "scheduled": had_sched, "partial": bool(errs)}
        if running(w):
            w["failed_jobs"], w["jobs_error"] = failed_jobs(repo, best.get("id"))
        out["workflows"].append(w)
    if unread_wf:
        out["unread_workflows"] = unread_wf
        if wfs and not out["workflows"] and len(unread_wf) == len(wfs):
            out["error"] = f"UNREAD: no workflow's runs could be read ({unread_wf[0]['errors'][0]})"
    if newest_sched:
        age_h = (now() - datetime.datetime.fromisoformat(newest_sched.replace("Z", "+00:00"))).total_seconds() / 3600
        out["stale"] = age_h > 48
        out["newest_scheduled_age_h"] = round(age_h, 1)
    return out


def filed_run_ids():
    ids = set()
    try:
        for line in (reports_dir() / "escalations.jsonl").read_text(errors="replace").splitlines():
            ids.update(re.findall(r"\b\d{8,}\b", line))
    except OSError:
        pass
    return ids


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--max-age-min", type=float, default=0)
    ap.add_argument("--repos", default="")
    a = ap.parse_args()
    cache = reports_dir() / "main-ci.json"
    doc = None
    if a.max_age_min > 0:
        try:
            c = json.loads(cache.read_text())
            age = (now() - datetime.datetime.fromisoformat(c["ts"])).total_seconds() / 60
            # A cached read that saw no repo (broker down, gh failing) is never reused as an answer, and nor is one
            # holding a run still in progress: its verdict was unknown when read (an in-progress nightly was reused
            # as green for 30 min, prelude-main-ci-cache-green-over-failed-nightly).
            if age <= a.max_age_min and c.get("repos") and not c.get("error") \
                    and not any(running(w) for res in c.get("results") or [] for w in res.get("workflows") or []) \
                    and (not a.repos or sorted(a.repos.split(",")) == c.get("repos")):
                doc = c
                doc["cached_age_min"] = round(age, 1)
        except Exception:  # noqa: BLE001
            doc = None
    if doc is None:
        try:
            repos = sorted(r for r in a.repos.split(",") if r) if a.repos else slot_repos()
            err = None
        except Exception as exc:  # noqa: BLE001
            repos, err = [], f"slot repos unreadable: {type(exc).__name__}: {exc}"[:200]
        if not repos and not err:
            err = "no repository found behind the slots (no slot clones, or none has a GitHub remote)"
        doc = {"ts": now().isoformat(), "repos": repos, "results": [read_repo(r) for r in repos], "error": err}
        try:
            # Nothing with a hole in it is cached: an unread repo or workflow is re-read next time, not
            # reused for 30 minutes as if it were an answer.
            if err or any(res.get("error") or res.get("unread_workflows") for res in doc["results"]):
                raise OSError("not caching an unread result")
            cache.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(doc))
            tmp.replace(cache)
        except OSError:
            pass
    filed = filed_run_ids()
    red, unread, in_progress = [], [], []
    for res in doc["results"]:
        if res.get("error") or res.get("stale"):
            unread.append(f"{res['repo']}: {res.get('error') or 'STALE (newest scheduled main run ' + str(res.get('newest_scheduled_age_h')) + ' h old)'}")
        if res.get("unread_workflows") and not res.get("error"):
            names = ", ".join(str(w.get("name")) for w in res["unread_workflows"][:4])
            unread.append(f"{res['repo']}: UNREAD runs for {len(res['unread_workflows'])} workflow(s) ({names}): "
                          f"{res['unread_workflows'][0]['errors'][0]}")
        for w in res["workflows"]:
            # A run still in progress with a job already failed is red now (it will not complete green); one with no
            # failed job yet is IN PROGRESS, never green.
            if (w.get("conclusion") or "") in RED or (running(w) and w.get("failed_jobs")):
                red.append({**w, "repo": res["repo"], "filed": str(w.get("run_id")) in filed, "in_progress": running(w)})
            elif running(w):
                in_progress.append({**w, "repo": res["repo"]})
    if doc.get("error"):
        unread.insert(0, f"ALL: {doc['error']}")
    doc["red"], doc["unread"], doc["in_progress"] = red, unread, in_progress
    if a.json:
        print(json.dumps(doc))
        return 0
    hdr = f"main CI ({'cached ' + str(doc.get('cached_age_min')) + 'm' if 'cached_age_min' in doc else 'fresh'}): "
    if doc.get("error"):
        print(hdr + f"UNREAD — {doc['error']}")
        return 0
    print(hdr + (f"{len(red)} red" if red else "no red among the runs read" if unread or in_progress
                 else "all newest main runs green")
          + (f", {len(in_progress)} in progress (not green yet)" if in_progress else "")
          + (f", {len(unread)} UNREAD/stale (not green)" if unread else ""))
    for r in red:
        verdict = (f"failing (in progress; failed: {', '.join(map(str, r['failed_jobs'][:4]))})" if r.get("in_progress")
                   else r["conclusion"])
        print(f"  RED {r['repo']} {r['name']} {r['event']} {r['created_at'][:16]} {verdict} run {r['run_id']}"
              + ("" if r["filed"] else "  <- UNFILED: file it this tick as tick-main-ci-" + str(r["run_id"])))
    for r in in_progress:
        print(f"  IN PROGRESS {r['repo']} {r['name']} {r['event']} {r['created_at'][:16]} {r['status']} run {r['run_id']}"
              + (f" ({r['jobs_error']})" if r.get("jobs_error") else ", no failed job yet"))
    for u in unread:
        print(f"  UNREAD {u}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
