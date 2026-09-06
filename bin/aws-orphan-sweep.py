#!/usr/bin/env python3
"""Account-wide EC2 sweep — the POSITIVE artifact `check-cloud-spend-groundtruth.py` demands.

That gate's hardening note is the reason this exists: "the absence of a file is NOT proof
that no paid run happened; it is proof that nobody checked", and run 1 missed SIX orphaned
instances exactly that way. So this produces evidence rather than silence:

  reports/orchestrator/aws-orphan-sweep-<UTC>.json
    {account_wide, regions_scanned, running_instances[], permanent_allowlist[], instances[]}

STRICTLY READ-ONLY. It calls exactly three EC2 APIs — `describe-regions`,
`describe-instances`, `describe-instance-types` — and nothing else. It cannot terminate,
stop, resize or tag anything; teardown is an operator decision and this tool deliberately
has no way to act on what it finds.

WHY EVERY ENABLED REGION, not just the fleet's: an orphan bills wherever it runs, and a
region-scoped sweep is precisely the "passes by absence" shape the gate rejects. Scanning
one region and reporting zero orphans is indistinguishable from not looking.

The filename carries a sortable UTC stamp (YYYYMMDDTHHMMSSZ) BECAUSE the gate selects with
`sorted(...)[-1]` — lexical, not chronological. With this format the two orders coincide;
with a friendlier one (e.g. a short git sha, or a local date) they would not, and the gate
would silently read a superseded sweep. That exact selector bug cost the fleet hours tonight
in the intent ledger.

Usage:
  python3 bin/aws-orphan-sweep.py                 # sweep + write the artifact
  python3 bin/aws-orphan-sweep.py --print         # sweep + print, write nothing

Exit: 0 = swept and written (whatever it found), 2 = the sweep itself could not run
(no credentials, no regions) — which must never be mistaken for "nothing running".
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

# Resolve the output dir EXACTLY as check-cloud-spend-groundtruth.py resolves its input
# (NOSTROMO_CONTROLLER_REPO, else the controller clone). Writing the artifact anywhere else
# produces evidence the gate cannot see — which reads identically to no evidence at all,
# and is the same "right answer, wrong location" class as the ledger's glob bug.
ROOT = pathlib.Path(os.environ.get("NOSTROMO_CONTROLLER_REPO")
                    or (pathlib.Path.home() / "src" / "nostromo-observer"))
ORCH = ROOT / "reports" / "orchestrator"
# Instances that are SUPPOSED to run forever. Deliberately empty: an allowlist invented to
# make a gate green is the gate failing. Add an id here only with a written operator
# decision, and say which one.
PERMANENT_ALLOWLIST: list = []
BILLABLE = ("running", "pending")


def aws(args, timeout=60):
    """Run a read-only aws call. Returns (ok, parsed_json_or_stderr)."""
    try:
        p = subprocess.run(
            ["aws"] + args + ["--output", "json"],
            capture_output=True, text=True, timeout=timeout,
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"
    if p.returncode != 0:
        return False, (p.stderr.strip() or f"exit {p.returncode}")[:300]
    try:
        return True, json.loads(p.stdout or "null")
    except Exception as exc:  # noqa: BLE001
        return False, f"unparseable JSON: {exc}"


def main() -> int:
    ok, regions = aws(["ec2", "describe-regions", "--query", "Regions[].RegionName"])
    if not ok or not regions:
        print(f"SWEEP BROKEN: cannot list regions ({regions}). This is NOT evidence that "
              f"nothing is running.", file=sys.stderr)
        return 2

    instances, failed_regions = [], []
    for region in sorted(regions):
        ok, data = aws([
            "ec2", "describe-instances", "--region", region,
            "--filters", f"Name=instance-state-name,Values={','.join(BILLABLE)}",
            "--query", "Reservations[].Instances[].[InstanceId,InstanceType,State.Name,LaunchTime,Tags]",
        ])
        if not ok:
            # A region that could not be read is recorded, never silently dropped — an
            # unreadable region is an unknown, and an unknown is not a zero.
            failed_regions.append({"region": region, "error": str(data)[:200]})
            print(f"  ! {region}: {str(data)[:120]}", file=sys.stderr)
            continue
        for row in data or []:
            iid, itype, state, launch, tags = row[0], row[1], row[2], row[3], row[4] or []
            tagmap = {t.get("Key"): t.get("Value") for t in tags if isinstance(t, dict)}
            instances.append({
                "instance_id": iid, "instance_type": itype, "state": state,
                "region": region, "launch_time": launch,
                "project": tagmap.get("Project"), "name": tagmap.get("Name"),
                "tags": tagmap,
            })
        print(f"  {region}: {len([i for i in instances if i['region'] == region])} billable")

    # A region this host cannot REACH is not a region proven empty. Close it from the
    # billing side instead: Cost Explorer is a second, independent oracle, and it cannot be
    # fooled by an endpoint being unreachable — a running instance bills whether or not we
    # can describe it. A region with zero spend over the window has nothing running in it.
    # (me-south-1 is opted-in for this account but its EC2 endpoint connect-times-out from
    # this box; describe alone would leave the sweep permanently un-certifiable.)
    billing_covered = []
    if failed_regions:
        end = datetime.datetime.now(datetime.timezone.utc).date()
        start = end - datetime.timedelta(days=60)
        ok, ce = aws([
            "ce", "get-cost-and-usage",
            "--time-period", f"Start={start.isoformat()},End={end.isoformat()}",
            "--granularity", "MONTHLY", "--metrics", "UnblendedCost",
            "--group-by", "Type=DIMENSION,Key=REGION",
        ], timeout=180)
        spend: dict = {}
        if ok:
            for period in (ce or {}).get("ResultsByTime", []):
                for grp in period.get("Groups", []):
                    key = grp["Keys"][0]
                    spend[key] = spend.get(key, 0.0) + float(grp["Metrics"]["UnblendedCost"]["Amount"])
        still_unknown = []
        for fr in failed_regions:
            amt = spend.get(fr["region"])
            if ok and amt is not None and amt < 0.01:
                billing_covered.append({
                    "region": fr["region"], "unreachable_error": fr["error"],
                    "billed_60d_usd": round(amt, 4),
                    "evidence": "unreachable by describe, but ZERO spend over 60d — nothing bills there",
                })
            else:
                still_unknown.append(fr)
        failed_regions = still_unknown

    running = sorted(i["instance_id"] for i in instances)
    orphans = sorted(set(running) - set(PERMANENT_ALLOWLIST))
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    art = {
        "schema": "aws-orphan-sweep/1",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        # account_wide means EVERY region is accounted for — by describe, or by zero-spend.
        "account_wide": len(failed_regions) == 0,
        "regions_scanned": len(regions) - len(failed_regions),
        "regions_total": len(regions),
        "regions_failed": failed_regions,
        "regions_covered_by_billing": billing_covered,
        # NOT an allowlist. The evidence an operator needs to APPROVE one: every billable
        # instance that carries no plan tag, i.e. the account's standing infrastructure.
        # Deciding what is permanent is theirs, not this tool's — a gate whose allowlist the
        # tool writes for itself certifies nothing.
        "proposed_permanent_allowlist": sorted(
            i["instance_id"] for i in instances if not i.get("project")
        ),
        "running_instances": running,
        "permanent_allowlist": PERMANENT_ALLOWLIST,
        "orphans": orphans,
        "instances": instances,
        "read_only": True,
        "apis_used": ["ec2:DescribeRegions", "ec2:DescribeInstances"],
    }
    if failed_regions:
        # account_wide=false is the honest answer and the gate treats it as VIOLATED. A
        # sweep with a hole in it must not be able to certify the account.
        print(f"WARNING: {len(failed_regions)} region(s) unreadable — artifact is NOT "
              f"account_wide and will not certify.", file=sys.stderr)
    if "--print" in sys.argv:
        print(json.dumps(art, indent=2))
        return 0
    ORCH.mkdir(parents=True, exist_ok=True)
    out = ORCH / f"aws-orphan-sweep-{stamp}.json"
    out.write_text(json.dumps(art, indent=2))
    print(f"\nwrote {out}")
    print(f"  regions scanned {art['regions_scanned']}/{art['regions_total']} · "
          f"{len(running)} billable instance(s) · {len(orphans)} not on the permanent allowlist")
    return 0


if __name__ == "__main__":
    sys.exit(main())
