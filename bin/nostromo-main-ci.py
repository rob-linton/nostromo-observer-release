#!/usr/bin/env python3
"""nostromo-main-ci.py — the newest `main` run of every active workflow in every repo the lanes work in,
and the newest run on each other long-lived branch the plan names.

Harness v3: the /tick Step 3 recipe (a shell loop of `gh api` calls every 15 minutes) as a cached
script. The rules it encodes, each from a real miss:
  * repos come from the SLOT clones' own remotes, never floor-config's execution_repo label
    (panelabae:C0: that label once named a 404 repo, and a keyed-on-one-repo read never saw the
    other repo's red nightly);
  * each workflow is queried per EVENT (schedule, push, workflow_dispatch) and filtered to
    head_branch == main client-side — the API's branch filter is intermittent on ExampleOrg/sampleproject,
    and a hand-dispatched main run is a main run (panel0df6:C1);
  * a workflow is judged by its NEWEST main run; an older red run a later green one replaced is history;
  * the plan's `CI_BRANCHES:` line names the other branches a program lands on (an integration branch). Each
    is judged like main, by its own newest run per workflow: a scheduler on main dispatches their full test
    runs, GitHub notifies nobody when one fails, and a main-only read never saw them. A named branch no run
    was read on is listed as such, never green;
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

Usage: nostromo-main-ci.py [--json] [--max-age-min N] [--repos owner/a,owner/b] [--branches a,b]
Env: NOSTROMO_MASTER_PLAN (plan path), NOSTROMO_REPORTS_DIR (runtime dir).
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
GH_LOW = 800   # GraphQL points; the build train watchdog alerts at the same figure
GH_READS = 6   # reads of the budget per run: enough to meet both counters when an account has two
# `CI_BRANCHES: a b`, optionally in backticks, at the start of a line (the dialect of PLAN_STATE and PROCESS).
BRANCHES_RX = re.compile(r"^[ \t]*`?CI_BRANCHES:[ \t]*`?[ \t]*([^`\n]*?)[ \t]*`?[ \t]*$", re.M)
BRANCH_OK = re.compile(r"[A-Za-z0-9._/-]+")


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def branches_of(names):
    """`main` first, then each other well-formed branch name once, in the order given."""
    return ["main"] + [b for b in dict.fromkeys(names) if b != "main" and BRANCH_OK.fullmatch(b)]


def plan_branches():
    """main, plus the branches the plan's first `CI_BRANCHES:` line names (spaces or commas). No plan, or no
    such line: main only, as before."""
    try:
        text = pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md")).read_text(errors="replace")
    except OSError:
        return ["main"]
    m = BRANCHES_RX.search(text)
    return branches_of(re.split(r"[,\s]+", m.group(1)) if m else [])


def branch_tag(w):
    b = w.get("branch") or "main"
    return "" if b == "main" else f" [{b}]"


def now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def gh_json(path):
    p = subprocess.run(["gh", "api", path], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout).strip()[:200])
    return json.loads(p.stdout)


def gh_budget_once():
    try:
        p = subprocess.run(["gh", "api", "graphql", "-f", "query=query{rateLimit{limit remaining used resetAt}}"],
                           capture_output=True, text=True, timeout=15)
        rl = ((json.loads(p.stdout).get("data") or {}).get("rateLimit")) if p.stdout.strip().startswith("{") else None
        if isinstance(rl, dict) and isinstance(rl.get("remaining"), int):
            return {"remaining": rl["remaining"], "limit": rl.get("limit"), "used": rl.get("used"),
                    "reset_at": rl.get("resetAt")}
        return {"error": " ".join((p.stderr or p.stdout).split())[:200] or f"gh rc={p.returncode}, no answer"}
    except Exception as exc:  # noqa: BLE001  an unread budget is reported as unread, never fatal
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}


def gh_budget():
    """GitHub's GraphQL budget, read from the GraphQL endpoint itself and never cached. -> the LOWEST reading,
    {remaining, limit, used, reset_at, counters: [...]}, or {error}.
    Two traps, both measured on 20 Dec 2026. (1) `gh api rate_limit` is not this figure: it read 3,868 of 5,000
    left while the endpoint read 0 (used 5,004), and every `gh pr list` on the box failed, the build train's
    signer and merge loop included. (2) One account can be served by two counters at once with different reset
    times (the same query read 3,670 left resetting 23:02Z, then 4,570 resetting 23:30:56Z, seconds apart), and
    a call fails when it lands on the empty one. So the endpoint is read up to GH_READS times, until two
    counters have been seen, and the lowest is the budget. A rate-limit refusal counts as an empty counter."""
    seen, err, fails = {}, None, 0
    for _ in range(GH_READS):
        r = gh_budget_once()
        if r.get("error"):
            if "rate limit" in r["error"].lower():
                return {**r, "counters": list(seen.values())}
            err, fails = r, fails + 1
            if fails >= 2:      # GitHub is not answering: two tries, not six, so the tick is never held on it
                break
            continue
        k = str(r.get("reset_at"))
        if k not in seen or r["remaining"] < seen[k]["remaining"]:
            seen[k] = r
        if len(seen) >= 2:
            break
    if not seen:
        return err or {"error": "no answer"}
    low = min(seen.values(), key=lambda x: x["remaining"])
    return {**low, "counters": sorted(seen.values(), key=lambda x: x["remaining"])}


def budget_line(b):
    """One line for a budget reading (the prelude prints the same words from the JSON)."""
    if not isinstance(b, dict):
        return None
    if b.get("error"):
        hit = "rate limit" in str(b["error"]).lower()
        return ("GITHUB BUDGET EXHAUSTED (gh says so): every gh pr and graphql call on this box fails until the reset"
                if hit else "GitHub GraphQL budget: UNREAD") + f" ({str(b['error'])[:120]})"
    try:
        at = datetime.datetime.fromisoformat(str(b.get("reset_at")).replace("Z", "+00:00")).astimezone().strftime("%H:%M")
    except ValueError:
        at = "an unknown time"
    rem, lim = b.get("remaining"), b.get("limit") or 5000
    if rem <= 0:
        return (f"GITHUB BUDGET EXHAUSTED until {at}: 0 of {lim} GraphQL points left; every gh pr and graphql call on "
                "this box fails until then, the build train's signer and merge loop included")
    if rem < GH_LOW:
        return (f"GITHUB BUDGET LOW: {rem} of {lim} GraphQL points left until {at}; at zero every gh pr and graphql "
                "call on this box fails, the build train's signer and merge loop included")
    others = [c for c in (b.get("counters") or []) if c.get("reset_at") != b.get("reset_at")]
    return (f"GitHub GraphQL budget: {rem} of {lim} left (resets {at})"
            + (f"; lowest of {len(others) + 1} counters, the other has {others[0].get('remaining')}" if others else ""))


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


def read_repo(repo, branches=("main",)):
    out = {"repo": repo, "workflows": [], "error": None, "stale": False}
    try:
        wfs = [w for w in gh_json(f"repos/{repo}/actions/workflows?per_page=100")["workflows"] if w.get("state") == "active"]
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"UNREAD: {exc}"
        return out
    newest_sched, unread_wf = None, []
    for wf in wfs:
        best, had_sched, errs = {}, False, []
        for ev in ("schedule", "push", "workflow_dispatch"):
            try:
                runs = gh_json(f"repos/{repo}/actions/workflows/{wf['id']}/runs?event={ev}&per_page=20")["workflow_runs"]
            except Exception as exc:  # noqa: BLE001
                # A runs query that failed is a hole in the reading, never "no runs": the newest run may be
                # exactly the one this event would have returned (review round 2).
                errs.append(f"{ev}: {exc}"[:160])
                continue
            for b in branches:
                on_b = [r for r in runs if r.get("head_branch") == b]
                # GitHub fires a schedule on the default branch only, so staleness is main's to show.
                if b == "main" and ev == "schedule" and on_b:
                    had_sched = True
                    t = on_b[0]["created_at"]
                    newest_sched = t if newest_sched is None or t > newest_sched else newest_sched
                if on_b and (b not in best or on_b[0]["created_at"] > best[b]["created_at"]):
                    best[b] = on_b[0]
        if errs:
            unread_wf.append({"name": wf.get("name"), "errors": errs})
        for b in branches:
            if b not in best:
                continue
            top = best[b]
            w = {"name": wf.get("name"), "branch": b, "event": top.get("event"), "created_at": top.get("created_at"),
                 "status": top.get("status"), "conclusion": top.get("conclusion"),
                 "head_sha": (top.get("head_sha") or "")[:9], "run_id": top.get("id"),
                 "scheduled": had_sched and b == "main", "partial": bool(errs)}
            if running(w):
                w["failed_jobs"], w["jobs_error"] = failed_jobs(repo, top.get("id"))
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
    ap.add_argument("--branches", default=None, help="other branches to read (default: the plan's CI_BRANCHES line)")
    a = ap.parse_args()
    branches = plan_branches() if a.branches is None else branches_of(re.split(r"[,\s]+", a.branches))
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
                    and (not a.repos or sorted(a.repos.split(",")) == c.get("repos")) \
                    and (c.get("branches") or ["main"]) == branches:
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
        doc = {"ts": now().isoformat(), "repos": repos, "branches": branches,
               "results": [read_repo(r, branches) for r in repos], "error": err}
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
    # A branch the plan names that no run was read on, in any repo, has nothing to be green.
    seen = {w.get("branch") or "main" for res in doc["results"] for w in res.get("workflows") or []}
    no_runs = [b for b in (doc.get("branches") or ["main"])[1:] if b not in seen]
    doc["red"], doc["unread"], doc["in_progress"], doc["no_runs"] = red, unread, in_progress, no_runs
    doc["gh_budget"] = gh_budget()   # read every time, after the cache was written: a cached budget is no reading
    doc["gh_budget_line"] = budget_line(doc["gh_budget"])
    if a.json:
        print(json.dumps(doc))
        return 0
    hdr = f"main CI ({'cached ' + str(doc.get('cached_age_min')) + 'm' if 'cached_age_min' in doc else 'fresh'}): "
    if doc.get("error"):
        print(hdr + f"UNREAD — {doc['error']}")
        print(f"  {doc['gh_budget_line']}")
        return 0
    print(hdr + (f"{len(red)} red" if red else "no red among the runs read" if unread or in_progress
                 else "all newest main runs green" if len(doc.get("branches") or ["main"]) == 1
                 else "all newest runs green on " + ", ".join(b for b in doc["branches"] if b not in no_runs))
          + (f", {len(in_progress)} in progress (not green yet)" if in_progress else "")
          + (f", {len(unread)} UNREAD/stale (not green)" if unread else "")
          + (f"; no run read on {', '.join(no_runs)} (not green)" if no_runs else ""))
    for r in red:
        verdict = (f"failing (in progress; failed: {', '.join(map(str, r['failed_jobs'][:4]))})" if r.get("in_progress")
                   else r["conclusion"])
        print(f"  RED {r['repo']} {r['name']}{branch_tag(r)} {r['event']} {r['created_at'][:16]} {verdict} run {r['run_id']}"
              + ("" if r["filed"] else "  <- UNFILED: file it this tick as tick-main-ci-" + str(r["run_id"])))
    for r in in_progress:
        print(f"  IN PROGRESS {r['repo']} {r['name']}{branch_tag(r)} {r['event']} {r['created_at'][:16]} {r['status']} run {r['run_id']}"
              + (f" ({r['jobs_error']})" if r.get("jobs_error") else ", no failed job yet"))
    for u in unread:
        print(f"  UNREAD {u}")
    print(f"  {doc['gh_budget_line']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
