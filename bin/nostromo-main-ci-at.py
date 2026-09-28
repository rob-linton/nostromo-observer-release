#!/usr/bin/env python3
"""nostromo-main-ci-at.py <owner/repo> <iso time>: was `main` CI green at that time, by GitHub's record?

For every active workflow, take its newest main run (schedule or push) created before the time, the
same "newest run of either event" rule /tick Step 3 uses. Exit 0 when each such run completed with
success, 1 otherwise; every workflow's run id is printed, so a receipt's output tail names the runs.

It is the re-run oracle for a "main CI green" claim in a decision row (OD-61): such a claim names no
command, and GitHub's durable run record is the independent observation of it. Run it through
bin/nostromo-rerun-receipt.sh --claim-ts <the claim's ts>, one receipt per claim. The branch filter
is applied client-side because the API's `branch=main` filter is intermittent on this repo."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, subprocess, sys, datetime
repo, at = sys.argv[1], sys.argv[2]
T = datetime.datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
def api(path):
    return json.loads(subprocess.run(["gh", "api", path], capture_output=True, text=True, check=True).stdout)
bad = 0
for wf in api(f"repos/{repo}/actions/workflows?per_page=100")["workflows"]:
    if wf["state"] != "active":
        continue
    best = None
    for ev in ("schedule", "push"):
        runs = api(f"repos/{repo}/actions/workflows/{wf['id']}/runs?event={ev}&per_page=100"
                   f"&created=<{T.strftime('%Y-%m-%dT%H:%M:%SZ')}")["workflow_runs"]
        runs = [r for r in runs if r["head_branch"] == "main"]
        if runs and (best is None or runs[0]["created_at"] > best["created_at"]):
            best = runs[0]
    if best is None:
        print(f"  {wf['name'][:40]:40} no main run before {at}")
        continue
    ok = best["status"] == "completed" and best["conclusion"] == "success"
    bad += not ok
    print(f"  {wf['name'][:40]:40} {best['created_at']} {best['event']:8} {best['conclusion']} {best['id']}"
          f"{'' if ok else '  <- NOT green'}")
print(f"main CI at {at}: {'GREEN' if not bad else f'NOT green ({bad} workflow(s))'}")
sys.exit(1 if bad else 0)
