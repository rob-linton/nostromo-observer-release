#!/usr/bin/env python3
"""RCC (Governed SSH/SCP Gateway) $1000 AWS spend-cap gate — host-portable, FAIL-CLOSED.

Exit 0 = MET      — real (CE MTD) + in-flight projection is UNDER the ceiling, verified against REAL AWS.
Exit 1 = VIOLATED — real + projected RCC spend EXCEEDS the ceiling.
Exit 2 = CHECK BROKEN — could NOT verify spend against AWS (Cost Explorer or EC2 unreachable / no creds /
         aws CLI missing / timeout). A gate that cannot reach AWS is BROKEN, NOT green. There is NO
         fallback-to-green path anywhere in this file.

🚨 SPEND IS QUERIED FROM REAL AWS, never a hand-typed number. Two sources, both live:
  (1) AWS Cost Explorer month-to-date UnblendedCost, filtered on the RCC `Project` tag (GLOBAL — CE
      aggregates every region's cost by tag, so cross-region RCC spend is caught automatically).
  (2) An IN-FLIGHT PROJECTION: every currently running/pending RCC-tagged EC2 instance is enumerated
      and charged a conservative near-term cost, so a run that has JUST launched and has not yet posted
      to Cost Explorer STILL counts toward the cap. The projection is ADDED to the CE figure (not maxed):
      double-counting an instance that has begun to post errs HIGH — the SAFE direction for a ceiling.

CONFIG (env) — lowering your own cap is legitimate; faking a lower SPEND is not, so the ONLY env lever is
the ceiling, and lowering it only makes the gate STRICTER:
  RCC_CAP_CEILING_USD   ceiling in USD (default 1000). Config only. No env can reduce measured/projected spend.

This is a CLEAN check for the RCC program. It deliberately shares NOTHING with the retired board-demo gate
(no ledger file, no $1500 ceiling, no Azure H100 logic, no board-demo/haos/adh/jackaroo tags, no macOS path).
Paths are derived from __file__ so it runs on any host / any login (Linux dev box, CI, macOS) unchanged.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import sys
import json
import subprocess
import datetime

# ---- portable paths: repo root is the parent of this script's bin/ dir; NO hardcoded user path ----
BIN_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BIN_DIR)  # .../nostromo-observer  (informational; no file is read from it)

# ---- ceiling (config only; lowering it only tightens the gate) ----
try:
    CEILING_USD = float(os.environ.get("RCC_CAP_CEILING_USD", "1000"))
except ValueError:
    print("CHECK BROKEN: RCC_CAP_CEILING_USD is not a number — cannot evaluate the cap. "
          "A gate that cannot evaluate its ceiling is broken, not green.")
    sys.exit(2)

# ---- RCC Project tag values (ground-truthed from the Stage-4 launch scripts, 2026-08-24) ----
# rcc-rung2        : sampleproject6 Documentation/PLANS/rcc-ssh-gateway/harness/bin/rung2-aws.sh (t3.small amd64)
# rcc-stage4-rung2 : sampleproject6 scripts/spike-rcc-stage4-rung2.sh                            (t4g.medium arm64)
# The remaining values are the belt-and-braces fallback set proven live to scope RCC resources. A CE Tags
# filter with multiple Values is an OR; extra values that don't exist cost nothing and only BROADEN what is
# counted — the safe direction for a spend ceiling.
RCC_PROJECT_TAGS = [
    "rcc-rung2", "rcc-stage4-rung2",       # confirmed from source
    "rcc-rung3", "rcc-stage6",             # anticipated Stage-6 3-box run tags (IR-17: so the cap gate METERS
                                           # the paid rung-3 spend; a value that doesn't exist yet costs nothing
                                           # and only BROADENS what is counted — the safe direction for a ceiling)
    "rcc", "RCC", "rcc-gateway", "rcc-ssh-gateway",  # fallback superset
]

# CE is a GLOBAL service whose endpoint lives in us-east-1; pin it so the cost query works regardless of the
# host's configured default region. (This is the endpoint region, NOT a cost filter — CE returns all-region spend.)
CE_ENDPOINT_REGION = "us-east-1"

# RCC instances launch in ap-southeast-2 (both launch scripts). describe-instances IS region-scoped, so the
# in-flight projection targets the proven launch region. Held as a constant (NOT env-overridable) so no env can
# hide an in-flight instance by pointing the scan at an empty region. CE (global) remains the authoritative meter.
RCC_LAUNCH_REGION = "ap-southeast-2"

# ---- conservative in-flight projection parameters (constants; NOT env-overridable → no hide-spend lever) ----
# Real RCC instance types are tiny: t3.small ≈ $0.026/hr, t4g.medium ≈ $0.034/hr in ap-southeast-2. A flat
# $1.00/hr per running instance is ~30x headroom (also absorbs incidental EBS/data-transfer). Each running
# instance is projected for at least its self-destruct box (7200s = 2h), or its accrued wall-clock life if longer.
PROJ_RATE_USD_PER_HR = 1.00
PROJ_MIN_HOURS = 2.0  # the launch scripts' --self-destruct-secs 7200 backstop


def ce_spend(project_tags):
    """Real month-to-date UnblendedCost (USD) for the given Project tag values, via AWS Cost Explorer.
    Raises on ANY failure — the caller turns a raise into exit 2 (CHECK BROKEN), never a green."""
    start = datetime.date.today().replace(day=1).isoformat()
    end = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    filt = json.dumps({"Tags": {"Key": "Project", "Values": project_tags}})
    out = subprocess.run(
        ["aws", "ce", "get-cost-and-usage",
         "--region", CE_ENDPOINT_REGION,
         "--time-period", f"Start={start},End={end}",
         "--granularity", "MONTHLY", "--metrics", "UnblendedCost",
         "--filter", filt,
         "--query", "ResultsByTime[0].Total.UnblendedCost.Amount", "--output", "text"],
        capture_output=True, text=True, timeout=45)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip() or "aws ce returned non-zero")[:200])
    return round(float(out.stdout.strip()), 2)


def inflight_projection(project_tags):
    """Conservative near-term cost of currently running/pending RCC-tagged EC2 instances, so an in-flight run
    not yet posted to Cost Explorer still counts. Returns (usd, [descriptions]). Raises on ANY failure — the
    projection is part of verifying live spend, so an unreachable EC2 API is CHECK BROKEN, not a silent 0."""
    out = subprocess.run(
        ["aws", "ec2", "describe-instances",
         "--region", RCC_LAUNCH_REGION,
         "--filters",
         f"Name=tag:Project,Values={','.join(project_tags)}",
         "Name=instance-state-name,Values=running,pending",
         "--query", "Reservations[].Instances[].[InstanceId,InstanceType,LaunchTime,State.Name]",
         "--output", "json"],
        capture_output=True, text=True, timeout=45)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip() or "aws ec2 describe-instances returned non-zero")[:200])
    rows = json.loads(out.stdout or "[]")
    now = datetime.datetime.now(datetime.timezone.utc)
    total = 0.0
    descs = []
    for iid, itype, launch, state in rows:
        hours = PROJ_MIN_HOURS
        if launch:
            try:
                lt = datetime.datetime.fromisoformat(str(launch).replace("Z", "+00:00"))
                accrued = (now - lt).total_seconds() / 3600.0
                hours = max(accrued, PROJ_MIN_HOURS)  # err HIGH: at least the self-destruct box, more if longer
            except Exception:
                hours = PROJ_MIN_HOURS  # unparseable launch time → assume the full box, never skip
        cost = round(PROJ_RATE_USD_PER_HR * hours, 2)
        total += cost
        descs.append(f"{iid} ({itype}, {state}, ~{hours:.1f}h → ${cost})")
    return round(total, 2), descs


def main():
    # aws CLI must exist — its absence means we cannot verify spend → CHECK BROKEN, not green.
    from shutil import which
    if which("aws") is None:
        print("CHECK BROKEN: aws CLI not found on PATH — cannot verify RCC spend against AWS. "
              "A gate that cannot reach AWS is broken, not green.")
        sys.exit(2)

    # (1) real month-to-date spend from Cost Explorer
    try:
        ce_real = ce_spend(RCC_PROJECT_TAGS)
    except Exception as ex:
        print(f"CHECK BROKEN: could not verify RCC spend against AWS Cost Explorer — {ex}. "
              f"A gate that cannot reach AWS is broken, not green.")
        sys.exit(2)

    # (2) in-flight projection from currently running RCC instances
    try:
        proj_usd, proj_descs = inflight_projection(RCC_PROJECT_TAGS)
    except Exception as ex:
        print(f"CHECK BROKEN: could not enumerate in-flight RCC instances via AWS EC2 — {ex}. "
              f"The in-flight projection is part of verifying live spend; cannot verify → broken, not green.")
        sys.exit(2)

    total = round(ce_real + proj_usd, 2)
    brk = f"(CE MTD ${ce_real} + in-flight projection ${proj_usd})"
    print(f"spend source: AWS CE (Project in {RCC_PROJECT_TAGS}, MTD, all regions) "
          f"+ EC2 in-flight projection ({RCC_LAUNCH_REGION})")
    if proj_descs:
        print("  in-flight RCC instances: " + "; ".join(proj_descs))
    else:
        print("  in-flight RCC instances: none running")

    if total > CEILING_USD:
        print(f"VIOLATED: real+projected ${total} {brk} > ceiling ${CEILING_USD}")
        sys.exit(1)
    print(f"MET: real+projected ${total} of ${CEILING_USD} ceiling {brk}")
    sys.exit(0)


if __name__ == "__main__":
    main()
