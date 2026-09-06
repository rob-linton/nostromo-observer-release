#!/usr/bin/env python3
"""Itemised, DATED $/mo for what is actually running — measured, not estimated.

Replaces a prose figure. The number it supersedes ("AWS teardown, ~A$845/mo") was an
inherited super-tick estimate about a rig believed retired; this reads two independent
sources and joins them:

  * EC2 describe (via the latest bin/aws-orphan-sweep.py artifact) — WHAT is running,
    account-wide, with instance type, region, launch date and Project tag.
  * Cost Explorer actual UnblendedCost grouped by the Project cost-allocation tag — what
    each of those things is ACTUALLY BILLED, which beats list-price arithmetic because it
    already includes whatever discounts, RIs and Savings Plans the account carries.

THE DISTINCTION THAT MATTERS. This is a shared corporate account (RDS, WAF, Security Hub,
Directory Service, a dozen "PERMANENT"-named app servers). Attributing the whole account to
the fleet would be as wrong as the stale figure it replaces, in the opposite direction. So
spend is split into PLAN-TAGGED (what the fleet's own work is costing) and UNTAGGED
STANDING INFRASTRUCTURE (the business's, and not a teardown candidate).

STRICTLY READ-ONLY: `ce:GetCostAndUsage` plus the already-written sweep artifact. Nothing
here can stop, resize or terminate anything — teardown is the operator's decision.

Usage: python3 bin/aws-cost-report.py [--days 7]
Exit: 0 wrote the report, 2 could not measure (no sweep artifact, or CE unreadable).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import collections
import datetime
import glob
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(os.environ.get("NOSTROMO_CONTROLLER_REPO")
                    or (pathlib.Path.home() / "src" / "nostromo-observer"))
ORCH = ROOT / "reports" / "orchestrator"
DAYS_IN_MONTH = 30.44


def aws_json(args, timeout=200):
    p = subprocess.run(["aws"] + args + ["--output", "json"], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr.strip() or f"exit {p.returncode}")[:300])
    return json.loads(p.stdout or "null")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    args = ap.parse_args()

    sweeps = sorted(glob.glob(str(ORCH / "aws-orphan-sweep-*.json")))
    if not sweeps:
        print(f"CANNOT MEASURE: no sweep artifact in {ORCH}. Run bin/aws-orphan-sweep.py first.",
              file=sys.stderr)
        return 2
    sweep = json.load(open(sweeps[-1]))

    end = datetime.datetime.now(datetime.timezone.utc).date()
    start = end - datetime.timedelta(days=args.days)
    try:
        ce = aws_json([
            "ce", "get-cost-and-usage",
            "--time-period", f"Start={start.isoformat()},End={end.isoformat()}",
            "--granularity", "DAILY", "--metrics", "UnblendedCost",
            "--group-by", "Type=TAG,Key=Project",
        ])
    except Exception as exc:  # noqa: BLE001
        print(f"CANNOT MEASURE: Cost Explorer unreadable: {exc}", file=sys.stderr)
        return 2

    per_tag = collections.defaultdict(float)
    days = set()
    for period in ce.get("ResultsByTime", []):
        days.add(period["TimePeriod"]["Start"])
        for grp in period.get("Groups", []):
            key = grp["Keys"][0].split("$", 1)[1] or "(untagged)"
            per_tag[key] += float(grp["Metrics"]["UnblendedCost"]["Amount"])
    n = len(days) or 1

    # Join: which running instances carry which Project tag.
    by_tag = collections.defaultdict(list)
    for inst in sweep["instances"]:
        by_tag[inst.get("project") or "(untagged)"].append(inst)

    # PER-INSTANCE, when the account has resource-level Cost Explorer enabled. This is the
    # defensible granularity: an actual billed figure per instance id, not instance-type
    # arithmetic. It is NOT always available (resource-level data is an opt-in that costs
    # extra and only covers ~14 days), so the report records WHICH granularity it used
    # rather than quietly degrading to tag-level and presenting it as per-instance.
    per_instance, granularity = {}, "tag-level (resource-level Cost Explorer unavailable)"
    try:
        vols = {}
        for inst in sweep["instances"]:
            if inst.get("project"):
                v = aws_json(["ec2", "describe-volumes", "--region", inst["region"],
                              "--filters", f"Name=attachment.instance-id,Values={inst['instance_id']}",
                              "--query", "Volumes[].VolumeId"], timeout=90)
                vols[inst["instance_id"]] = v or []
        res = collections.defaultdict(dict)
        for svc in ("Amazon Elastic Compute Cloud - Compute", "EC2 - Other"):
            data = aws_json([
                "ce", "get-cost-and-usage-with-resources",
                "--time-period", f"Start={start.isoformat()},End={end.isoformat()}",
                "--granularity", "DAILY", "--metrics", "UnblendedCost",
                "--filter", json.dumps({"Dimensions": {"Key": "SERVICE", "Values": [svc]}}),
                "--group-by", "Type=DIMENSION,Key=RESOURCE_ID",
            ], timeout=300)
            for period in data.get("ResultsByTime", []):
                day = period["TimePeriod"]["Start"][:10]
                for grp in period.get("Groups", []):
                    rid = grp["Keys"][0]
                    res[rid][day] = res[rid].get(day, 0.0) + float(grp["Metrics"]["UnblendedCost"]["Amount"])
        month_start = end.replace(day=1).isoformat()

        def stats(series):
            mtd = sum(v for k, v in series.items() if k >= month_start)
            last = sorted(series.items())[-7:]
            return mtd, (sum(v for _, v in last) / len(last) if last else 0.0)

        for inst in sweep["instances"]:
            if not inst.get("project"):
                continue
            iid = inst["instance_id"]
            cm, cr = stats(res.get(iid, {}))
            om = orr = 0.0
            for vol in vols.get(iid, []):
                a_, b_ = stats(res.get(vol, {}))
                om += a_; orr += b_
            per_instance[iid] = {
                "instance_id": iid, "instance_type": inst["instance_type"],
                "region": inst["region"], "project": inst["project"],
                "name": inst.get("name"), "launch_time": inst.get("launch_time"),
                "mtd_usd": round(cm + om, 2),
                "usd_per_day": round(cr + orr, 4),
                "usd_per_month": round((cr + orr) * DAYS_IN_MONTH, 2),
                "compute_usd_per_day": round(cr, 4), "ebs_usd_per_day": round(orr, 4),
                "volumes": vols.get(iid, []),
            }
        if per_instance:
            granularity = "per-instance (resource-level Cost Explorer), compute + attached EBS"
    except Exception as exc:  # noqa: BLE001 — degrade LOUDLY to tag-level, never silently
        granularity = f"tag-level — per-instance unavailable: {type(exc).__name__}: {str(exc)[:120]}"

    # Does anything DISCOUNT these? Unblended cost is only equal to recoverable spend if no
    # Reserved Instance or Savings Plan is covering the usage — otherwise terminating an
    # instance stops the usage but not the commitment, and the "saving" is imaginary.
    coverage = {"reserved_instances": None, "savings_plans": None, "purchase_types": {}}
    try:
        pt = aws_json([
            "ce", "get-cost-and-usage",
            "--time-period", f"Start={start.isoformat()},End={end.isoformat()}",
            "--granularity", "MONTHLY", "--metrics", "UnblendedCost",
            "--group-by", "Type=DIMENSION,Key=PURCHASE_TYPE",
        ])
        agg = collections.defaultdict(float)
        for period in pt.get("ResultsByTime", []):
            for grp in period.get("Groups", []):
                agg[grp["Keys"][0]] += float(grp["Metrics"]["UnblendedCost"]["Amount"])
        coverage["purchase_types"] = {k: round(v, 2) for k, v in agg.items() if v > 0.01}
    except Exception:  # noqa: BLE001
        pass

    rows = []
    for tag, total in per_tag.items():
        if total < 0.005:
            continue
        rows.append({
            "project": tag,
            "billed_usd": round(total, 2),
            "usd_per_day": round(total / n, 2),
            "usd_per_month": round(total / n * DAYS_IN_MONTH, 2),
            "running_now": [i["instance_id"] for i in by_tag.get(tag, [])],
            "types": sorted({f'{i["instance_type"]}@{i["region"]}' for i in by_tag.get(tag, [])}),
        })
    rows.sort(key=lambda r: -r["usd_per_month"])

    tagged = [r for r in rows if r["project"] != "(untagged)"]
    untagged = [r for r in rows if r["project"] == "(untagged)"]
    fleet_mo = round(sum(r["usd_per_month"] for r in tagged), 2)
    infra_mo = round(sum(r["usd_per_month"] for r in untagged), 2)

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    art = {
        "schema": "aws-cost-report/1",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "window": {"start": start.isoformat(), "end": end.isoformat(), "days": n},
        "sweep_artifact": os.path.basename(sweeps[-1]),
        "account_wide": sweep.get("account_wide"),
        "regions_scanned": sweep.get("regions_scanned"),
        "billable_instances": len(sweep["instances"]),
        "plan_tagged_usd_per_month": fleet_mo,
        "untagged_standing_infra_usd_per_month": infra_mo,
        "account_total_usd_per_month": round(fleet_mo + infra_mo, 2),
        "by_project": rows,
        "cost_granularity": granularity,
        "per_instance": sorted(per_instance.values(), key=lambda r: -r["usd_per_month"]),
        "discount_coverage": coverage,
        "currency": "USD",
        "read_only": True,
        "method": "EC2 describe (what runs) joined to Cost Explorer UnblendedCost by the "
                  "Project cost-allocation tag (what it is actually billed).",
    }
    ORCH.mkdir(parents=True, exist_ok=True)
    out = ORCH / f"aws-cost-report-{stamp}.json"
    out.write_text(json.dumps(art, indent=2))

    w = max((len(r["project"]) for r in rows), default=10)
    print(f"AWS COST — MEASURED {start} .. {end} ({n} days), account {sweep['instances'] and ''}"
          f"{len(sweep['instances'])} billable instances across {sweep.get('regions_scanned')} regions")
    print(f"{'PROJECT':<{w+2}}{'$/day':>9}{'$/mo':>12}  RUNNING NOW")
    for r in rows:
        print(f"{r['project']:<{w+2}}{r['usd_per_day']:>9.2f}{r['usd_per_month']:>12,.2f}  "
              f"{len(r['running_now'])} inst {','.join(r['types'][:2])}")
    print()
    print(f"  PLAN-TAGGED (the fleet's own spend)        ${fleet_mo:>10,.2f}/mo")
    print(f"  UNTAGGED standing infrastructure          ${infra_mo:>10,.2f}/mo")
    print(f"  ACCOUNT TOTAL                             ${fleet_mo + infra_mo:>10,.2f}/mo")
    if per_instance:
        print(f"\nPER-INSTANCE (plan-tagged) — {granularity}")
        print(f"  {'INSTANCE':<21}{'TYPE':<13}{'MTD $':>9}{'$/mo':>10}  NAME")
        for r in sorted(per_instance.values(), key=lambda r: -r["usd_per_month"]):
            print(f"  {r['instance_id']:<21}{r['instance_type']:<13}{r['mtd_usd']:>9.2f}"
                  f"{r['usd_per_month']:>10.2f}  {str(r['name'])[:34]}")
        pt = coverage.get("purchase_types") or {}
        print(f"  purchase types over the window: {pt or 'unknown'}")
        if set(pt) - {"On Demand Instances"}:
            print("  NOTE: a non-on-demand purchase type is present — unblended cost may NOT "
                  "equal recoverable spend.")
    else:
        print(f"\nPER-INSTANCE: NOT AVAILABLE — {granularity}")
    print(f"\nwrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
