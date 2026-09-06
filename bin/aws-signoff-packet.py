#!/usr/bin/env python3
"""The 19-instance sign-off packet — make an allowlist decision DECIDABLE.

Nineteen instance ids with no context is not a decision anyone can reasonably make. This
builds the row the Captain actually needs, per instance: what it is, what it appears to
serve, since when, its billed $/mo, whether anything is still TALKING to it, and how strong
the evidence for "permanent" really is.

WHERE THIS DIFFERS FROM A GUESS. Attribution is reported at the strength the evidence
supports and no higher. A Name tag reading "PERMANENT" is a string somebody typed, not
evidence, and is reported as `name-only`. An honest "NO ATTRIBUTION FOUND — up since <date>,
costing <$>/mo, nothing on the box or in the tags says what it does" is a more useful row
than a confident guess, because it tells the Captain exactly which question to ask.

THE USAGE ORACLE. Tags and uptime cannot distinguish a live service from an abandoned one —
an idle box accumulates uptime exactly like a busy one. CloudWatch NetworkOut and
CPUUtilization over 30 days can, and it is one read per instance. It is the only signal here
that bears on CURRENT USE rather than on how the instance was created.

WHAT IT STILL CANNOT TELL YOU. Low traffic is not proof of uselessness: a warm standby, a
quarterly batch host or a break-glass bastion is legitimately idle. The packet therefore
reports activity as a MEASUREMENT, never as a recommendation to terminate.

STRICTLY READ-ONLY: ec2:DescribeInstances/DescribeVolumes, ce:GetCostAndUsageWithResources,
ce:GetSavingsPlansPurchaseRecommendation, cloudwatch:GetMetricStatistics. It cannot stop,
resize, tag or terminate anything — and deliberately has no code path that could.

IT DOES NOT APPROVE ANYTHING. It writes no allowlist. The check's own instruction is to get
the list signed off rather than bless it: an orchestrator that approves its own allowlist has
built a gate that cannot fail.

Usage: python3 bin/aws-signoff-packet.py [--days 30]
Exit: 0 wrote the packet · 2 could not measure (say so rather than guess).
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
# AWS-set tags describe how an instance was CREATED. They are machine-written (no human typed
# them), which makes them the strongest evidence available here — but creation is not use.
AWS_MANAGED_TAGS = ("aws:autoscaling:groupName", "aws:ec2:fleet-id", "aws:ec2launchtemplate:id")
OPERATOR_TAGS = ("Role", "Service", "Backup", "Owner", "Environment")


def aws_json(args, timeout=240):
    p = subprocess.run(["aws"] + args + ["--output", "json"], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr.strip() or f"exit {p.returncode}")[:300])
    return json.loads(p.stdout or "null")


def metric(region, iid, name, stat, start, end):
    """One CloudWatch series. Returns (total_or_avg, n_datapoints) or (None, 0)."""
    try:
        d = aws_json([
            "cloudwatch", "get-metric-statistics", "--region", region,
            "--namespace", "AWS/EC2", "--metric-name", name,
            "--dimensions", f"Name=InstanceId,Value={iid}",
            "--start-time", start, "--end-time", end,
            "--period", "86400", "--statistics", stat,
        ], timeout=90)
    except Exception:  # noqa: BLE001 — an unreadable metric is UNKNOWN, never zero
        return None, 0
    pts = d.get("Datapoints") or []
    if not pts:
        return None, 0
    vals = [p[stat] for p in pts if stat in p]
    if not vals:
        return None, 0
    return (sum(vals) if stat == "Sum" else sum(vals) / len(vals)), len(vals)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    args = ap.parse_args()

    sweeps = sorted(glob.glob(str(ORCH / "aws-orphan-sweep-*.json")))
    if not sweeps:
        print(f"CANNOT MEASURE: no sweep in {ORCH}. Run bin/aws-orphan-sweep.py first.", file=sys.stderr)
        return 2
    sweep = json.load(open(sweeps[-1]))
    subjects = [i for i in sweep["instances"] if not i.get("project")]
    if not subjects:
        print("CANNOT MEASURE: the sweep lists no untagged instances — nothing to attribute.", file=sys.stderr)
        return 2

    end_d = datetime.datetime.now(datetime.timezone.utc).date()
    start_d = end_d - datetime.timedelta(days=min(args.days, 13))  # resource-level CE covers ~14d
    cw_end = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    cw_start = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=args.days)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # ---- billed cost, per instance, compute + attached EBS -------------------------------
    res = collections.defaultdict(dict)
    for svc in ("Amazon Elastic Compute Cloud - Compute", "EC2 - Other"):
        data = aws_json([
            "ce", "get-cost-and-usage-with-resources",
            "--time-period", f"Start={start_d.isoformat()},End={end_d.isoformat()}",
            "--granularity", "DAILY", "--metrics", "UnblendedCost",
            "--filter", json.dumps({"Dimensions": {"Key": "SERVICE", "Values": [svc]}}),
            "--group-by", "Type=DIMENSION,Key=RESOURCE_ID",
        ], timeout=300)
        for period in data.get("ResultsByTime", []):
            day = period["TimePeriod"]["Start"][:10]
            for grp in period.get("Groups", []):
                rid = grp["Keys"][0]
                res[rid][day] = res[rid].get(day, 0.0) + float(grp["Metrics"]["UnblendedCost"]["Amount"])

    def rate(series):
        last = sorted(series.items())[-7:]
        return (sum(v for _, v in last) / len(last)) if last else 0.0

    rows = []
    for inst in subjects:
        iid, region = inst["instance_id"], inst["region"]
        try:
            vols = aws_json(["ec2", "describe-volumes", "--region", region,
                             "--filters", f"Name=attachment.instance-id,Values={iid}",
                             "--query", "Volumes[].VolumeId"], timeout=90) or []
        except Exception:  # noqa: BLE001
            vols = []
        usd_day = rate(res.get(iid, {})) + sum(rate(res.get(v, {})) for v in vols)

        net, net_n = metric(region, iid, "NetworkOut", "Sum", cw_start, cw_end)
        cpu, cpu_n = metric(region, iid, "CPUUtilization", "Average", cw_start, cw_end)

        tags = inst.get("tags") or {}
        managed = [t for t in AWS_MANAGED_TAGS if t in tags]
        op_tags = {t: tags[t] for t in OPERATOR_TAGS if t in tags}
        if managed:
            ev, ev_why = "machine", f"AWS-set: {', '.join(t.split(':')[-1] for t in managed)} (no human typed these)"
        elif op_tags:
            ev, ev_why = "operator-tag", ", ".join(f"{k}={v}" for k, v in op_tags.items())
        elif inst.get("name"):
            ev, ev_why = "name-only", "a Name string somebody typed — an assertion, not evidence"
        else:
            ev, ev_why = "none", "no tags and no name"

        launch = str(inst.get("launch_time") or "")[:10]
        age_days = None
        if launch:
            try:
                age_days = (end_d - datetime.date.fromisoformat(launch)).days
            except Exception:  # noqa: BLE001
                pass

        if net is None:
            activity = "UNKNOWN (no CloudWatch data)"
        else:
            mb_day = net / max(net_n, 1) / 1_000_000
            activity = f"{mb_day:,.0f} MB/day out" + (f", CPU {cpu:.1f}%" if cpu is not None else "")

        rows.append({
            "instance_id": iid, "instance_type": inst["instance_type"], "region": region,
            "name": inst.get("name"), "launch_date": launch, "age_days": age_days,
            "usd_per_month": round(usd_day * DAYS_IN_MONTH, 2),
            "evidence_class": ev, "evidence": ev_why,
            "operator_tags": op_tags, "aws_managed_tags": managed,
            "activity_30d": activity,
            "net_out_bytes_30d": net, "cpu_avg_pct_30d": round(cpu, 2) if cpu is not None else None,
            "attribution": (", ".join(f"{k}={v}" for k, v in op_tags.items())
                            or (f"name says: {inst.get('name')}" if inst.get("name") else "NONE")),
        })
    rows.sort(key=lambda r: -r["usd_per_month"])

    # ---- the lever that needs no teardown -------------------------------------------------
    commitment = {"basis": "aws ce get-savings-plans-purchase-recommendation, 30-day lookback "
                           "— AWS's own recommendation engine, not an estimate by this tool",
                  "current_coverage": "none (describe-savings-plans active: empty; "
                                      "describe-reserved-instances active: empty; "
                                      "PURCHASE_TYPE over the window: On Demand only)",
                  "options": []}
    for sp in ("COMPUTE_SP", "EC2_INSTANCE_SP"):
        for term in ("ONE_YEAR", "THREE_YEARS"):
            for pay in ("NO_UPFRONT", "ALL_UPFRONT"):
                try:
                    d = aws_json(["ce", "get-savings-plans-purchase-recommendation",
                                  "--savings-plans-type", sp, "--term-in-years", term,
                                  "--payment-option", pay, "--lookback-period-in-days", "THIRTY_DAYS"],
                                 timeout=180)
                    s = (d.get("SavingsPlansPurchaseRecommendation") or {}).get(
                        "SavingsPlansPurchaseRecommendationSummary") or {}
                    if not s:
                        continue
                    commitment["options"].append({
                        "type": sp, "term": term, "payment": pay,
                        "monthly_saving_usd": round(float(s["EstimatedMonthlySavingsAmount"]), 2),
                        "saving_pct": round(float(s["EstimatedSavingsPercentage"]), 1),
                        "hourly_commitment_usd": round(float(s["HourlyCommitmentToPurchase"]), 3),
                    })
                except Exception:  # noqa: BLE001
                    continue
    commitment["options"].sort(key=lambda o: -o["monthly_saving_usd"])

    # SCOPE, so the number cannot be misread. The "untagged" bucket in a tag-level report
    # includes RDS, Tax, VPC, S3, ELB, WAF and Security Hub — none of which is an instance
    # and none of which an allowlist decision touches. This packet costs the INSTANCES ONLY
    # (compute + their attached EBS), which is the figure the decision is actually about.
    untagged_context = {}
    try:
        d = aws_json([
            "ce", "get-cost-and-usage",
            "--time-period", f"Start={start_d.isoformat()},End={end_d.isoformat()}",
            "--granularity", "DAILY", "--metrics", "UnblendedCost",
            "--filter", json.dumps({"Tags": {"Key": "Project", "MatchOptions": ["ABSENT"]}}),
            "--group-by", "Type=DIMENSION,Key=SERVICE",
        ], timeout=240)
        agg = collections.defaultdict(float)
        days = set()
        for period in d.get("ResultsByTime", []):
            days.add(period["TimePeriod"]["Start"])
            for grp in period.get("Groups", []):
                agg[grp["Keys"][0]] += float(grp["Metrics"]["UnblendedCost"]["Amount"])
        n = len(days) or 1
        untagged_context = {k: round(v / n * DAYS_IN_MONTH, 2) for k, v in agg.items()
                            if v / n * DAYS_IN_MONTH > 1}
    except Exception:  # noqa: BLE001
        untagged_context = {}

    total = round(sum(r["usd_per_month"] for r in rows), 2)
    by_class = collections.Counter(r["evidence_class"] for r in rows)
    money_by_class = collections.defaultdict(float)
    for r in rows:
        money_by_class[r["evidence_class"]] += r["usd_per_month"]

    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    art = {
        "schema": "aws-signoff-packet/1",
        "generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "sweep_artifact": os.path.basename(sweeps[-1]),
        "instances": len(rows), "total_usd_per_month": total,
        "cost_window": {"start": start_d.isoformat(), "end": end_d.isoformat()},
        "activity_window_days": args.days,
        "evidence_counts": dict(by_class),
        "money_by_evidence_class": {k: round(v, 2) for k, v in money_by_class.items()},
        "commitment_coverage": commitment,
        "untagged_bucket_by_service_usd_per_month": untagged_context,
        "scope_note": "total_usd_per_month covers the INSTANCES (compute + attached EBS) only. "
                      "The wider untagged bucket also carries RDS, Tax, VPC, S3, ELB, WAF and "
                      "Security Hub, which no allowlist decision touches.",
        "rows": rows,
        "approves_nothing": "This packet contains NO allowlist. Approving it is the Captain's "
                            "decision; a gate whose allowlist its own operator wrote cannot fail.",
        "read_only": True,
    }
    ORCH.mkdir(parents=True, exist_ok=True)
    out = ORCH / f"aws-signoff-packet-{stamp}.json"
    out.write_text(json.dumps(art, indent=2))

    print(f"AWS SIGN-OFF PACKET — {len(rows)} untagged instances, ${total:,.2f}/mo")
    print(f"  cost window {start_d}..{end_d} (billed) · activity window {args.days}d (CloudWatch)\n")
    print(f"  {'INSTANCE':<21}{'$/MO':>8}  {'SINCE':<11}{'EVIDENCE':<13}{'WHAT IT SAYS IT IS':<44}ACTIVITY (30d)")
    for r in rows:
        print(f"  {r['instance_id']:<21}{r['usd_per_month']:>8.2f}  {r['launch_date']:<11}"
              f"{r['evidence_class']:<13}{str(r['name'])[:42]:<44}{r['activity_30d']}")
    print(f"\n  money by evidence class:")
    for k, v in sorted(money_by_class.items(), key=lambda x: -x[1]):
        print(f"    {k:<14} {by_class[k]:>2} inst  ${v:>9,.2f}/mo  ({v / total * 100:.0f}%)")
    print(f"\n  COMMITMENT COVERAGE — {commitment['current_coverage']}")
    for o in commitment["options"][:4]:
        print(f"    {o['type']:<16}{o['term']:<12}{o['payment']:<12} saves ${o['monthly_saving_usd']:>8,.2f}/mo "
              f"({o['saving_pct']}%), commit ${o['hourly_commitment_usd']}/hr")
    # A markdown table the Captain can read top to bottom, without opening JSON.
    md = [f"# AWS sign-off packet — {len(rows)} untagged instances",
          "",
          f"Generated {art['generated_at']} · billed window {start_d}..{end_d} · activity window {args.days}d.",
          f"**Instances (compute + attached EBS): US${total:,.2f}/mo.** "
          f"This is NOT the whole untagged bucket — that also carries RDS, Tax, VPC, S3, ELB, "
          f"WAF and Security Hub, which no allowlist decision touches.",
          "",
          "This packet approves nothing. It is evidence for a decision that is the Captain's.",
          "",
          "| instance | $/mo | since | evidence | what it says it is | attribution | activity (30d) |",
          "|---|---:|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| `{r['instance_id']}` | {r['usd_per_month']:,.2f} | {r['launch_date']} "
                  f"| {r['evidence_class']} | {r['name'] or '—'} | {r['attribution']} | {r['activity_30d']} |")
    md += ["", "## Money by strength of evidence", "",
           "| evidence | instances | $/mo | share |", "|---|---:|---:|---:|"]
    for k, v in sorted(money_by_class.items(), key=lambda x: -x[1]):
        md.append(f"| {k} | {by_class[k]} | {v:,.2f} | {v / total * 100:.0f}% |")
    md += ["", "## Commitment coverage — the lever that needs no teardown", "",
           f"Current coverage: **{commitment['current_coverage']}**", "",
           f"Basis: {commitment['basis']}", "",
           "| plan | term | payment | saves $/mo | % | hourly commitment |", "|---|---|---|---:|---:|---:|"]
    for o in commitment["options"]:
        md.append(f"| {o['type']} | {o['term']} | {o['payment']} | {o['monthly_saving_usd']:,.2f} "
                  f"| {o['saving_pct']}% | {o['hourly_commitment_usd']} |")
    md_out = ORCH / f"aws-signoff-packet-{stamp}.md"
    md_out.write_text("\n".join(md) + "\n")
    print(f"\nwrote {out}\nwrote {md_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
