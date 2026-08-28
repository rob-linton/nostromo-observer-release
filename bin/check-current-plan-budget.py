#!/usr/bin/env python3
"""Current-plan (ExampleOrg Auto-Classification Engine + native Purview) AWS spend-cap gate.

Host-portable, FAIL-CLOSED. This is the CURRENT-PLAN cost gate the adversary panel (2026-08-28,
wnv7or2wa F2 + w5m6a2vze F1) demanded: `bin/check-rcc-budget.py` meters the RETIRED RCC program's
8 tags and reports a false-clean "$0.1 of $1000" for the plan actually in flight. That gate is
STRUCTURALLY BLIND to the auto-classification plan and MUST NOT be the ceiling that protects the
Stage-8 paid AWS run. This file is that missing ceiling.

Exit 0 = MET      — real (CE MTD) + in-flight projection for the CURRENT-PLAN tags is UNDER the ceiling.
Exit 1 = VIOLATED — real + projected current-plan spend EXCEEDS the ceiling.
Exit 2 = CHECK BROKEN — could NOT verify spend against AWS (CE/EC2 unreachable / no creds / aws CLI
         missing / timeout). A gate that cannot reach AWS is BROKEN, NOT green. NO fallback-to-green.

🚨 SPEND IS QUERIED FROM REAL AWS, never a hand-typed number. Two live sources (identical design to the
RCC gate so the two are auditable side by side):
  (1) AWS Cost Explorer month-to-date UnblendedCost, filtered on the CURRENT-PLAN `Project` tag values
      (GLOBAL — CE aggregates every region's cost by tag, so cross-region spend is caught automatically).
  (2) An IN-FLIGHT PROJECTION: every currently running/pending current-plan-tagged EC2 instance is
      enumerated and charged a conservative near-term cost, ADDED to the CE figure (errs HIGH — safe
      for a ceiling), so a run that JUST launched and has not yet posted to Cost Explorer still counts.

CONFIG (env) — the ONLY lever is the ceiling; lowering it only makes the gate STRICTER. No env can
reduce measured/projected spend:
  CURRENT_PLAN_CAP_CEILING_USD   ceiling in USD (default 1000 — the operator's standing envelope).

🚨 STAGE-8 TAG NOTE. The Stage-8 paid run has NOT yet fired, so its final Project tag is not frozen.
CURRENT_PLAN_PROJECT_TAGS below is a forward-looking SUPERSET: the anticipated Stage-8 tags + the
observed current-fleet spike/build tags. A CE Tags filter with multiple Values is an OR; a value that
does not exist yet costs nothing and only BROADENS what is counted — the safe direction for a ceiling.
When Stage-8's real tag is chosen, ADD it here (the launch script and this list must agree) BEFORE the
paid GO — that is the one manual step this gate depends on, and it is asserted in the run runbook.

This gate deliberately shares NOTHING with the retired RCC/board-demo gates (no RCC tags, no ledger
file). Paths are derived from __file__ so it runs on any host / any login unchanged.
"""
import os
import sys
import json
import subprocess
import datetime

BIN_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BIN_DIR)  # informational only; no file is read from it

try:
    CEILING_USD = float(os.environ.get("CURRENT_PLAN_CAP_CEILING_USD", "1000"))
except ValueError:
    print("CHECK BROKEN: CURRENT_PLAN_CAP_CEILING_USD is not a number — cannot evaluate the cap. "
          "A gate that cannot evaluate its ceiling is broken, not green.")
    sys.exit(2)

# ---- CURRENT-PLAN Project tag values ----
# Anticipated Stage-8 tags (forward-looking; add the real one before the paid GO) + observed
# current-fleet spike/build tags seen live in `aws ce ... group-by TAG:Project` (2026-08-28):
#   sampleproject-warm-build  — this plan's fleet-artifact build box ($12.39 MTD; terminated 2026-08-28)
#   p3-multi-rack-spike / p5-cluster-cert — current-fleet spike tags ($0.22 / $0.56 MTD)
# Extra values that don't exist cost nothing and only BROADEN what is counted (safe for a ceiling).
CURRENT_PLAN_PROJECT_TAGS = [
    # anticipated Stage-8 / auto-classification paid-run tags (add the frozen tag here before GO):
    "autoclass", "auto-classification", "autoclass-stage8", "autoclass-10k",
    "ExampleOrg-autoclass", "ExampleOrg-auto-classification",
    # observed current-fleet tags (real, live):
    "sampleproject-warm-build", "p3-multi-rack-spike", "p5-cluster-cert",
]

CE_ENDPOINT_REGION = "us-east-1"       # CE global endpoint; NOT a cost filter (returns all-region spend)
LAUNCH_REGION = "ap-southeast-2"        # the fleet's proven launch region for the in-flight EC2 scan

PROJ_RATE_USD_PER_HR = 1.00             # ~30x headroom over the small instance types the plan uses
PROJ_MIN_HOURS = 2.0                    # self-destruct backstop; err HIGH


def ce_spend(project_tags):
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
    out = subprocess.run(
        ["aws", "ec2", "describe-instances",
         "--region", LAUNCH_REGION,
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
                hours = max(accrued, PROJ_MIN_HOURS)
            except Exception:
                hours = PROJ_MIN_HOURS
        cost = round(PROJ_RATE_USD_PER_HR * hours, 2)
        total += cost
        descs.append(f"{iid} ({itype}, {state}, ~{hours:.1f}h -> ${cost})")
    return round(total, 2), descs


def main():
    from shutil import which
    if which("aws") is None:
        print("CHECK BROKEN: aws CLI not found on PATH — cannot verify current-plan spend against AWS. "
              "A gate that cannot reach AWS is broken, not green.")
        sys.exit(2)

    try:
        ce_real = ce_spend(CURRENT_PLAN_PROJECT_TAGS)
    except Exception as ex:
        print(f"CHECK BROKEN: could not verify current-plan spend against AWS Cost Explorer — {ex}. "
              f"A gate that cannot reach AWS is broken, not green.")
        sys.exit(2)

    try:
        proj_usd, proj_descs = inflight_projection(CURRENT_PLAN_PROJECT_TAGS)
    except Exception as ex:
        print(f"CHECK BROKEN: could not enumerate in-flight current-plan instances via AWS EC2 — {ex}. "
              f"The in-flight projection is part of verifying live spend; cannot verify -> broken, not green.")
        sys.exit(2)

    total = round(ce_real + proj_usd, 2)
    brk = f"(CE MTD ${ce_real} + in-flight projection ${proj_usd})"
    print(f"spend source: AWS CE (Project in {CURRENT_PLAN_PROJECT_TAGS}, MTD, all regions) "
          f"+ EC2 in-flight projection ({LAUNCH_REGION})")
    if proj_descs:
        print("  in-flight current-plan instances: " + "; ".join(proj_descs))
    else:
        print("  in-flight current-plan instances: none running")

    if total > CEILING_USD:
        print(f"VIOLATED: real+projected ${total} {brk} > ceiling ${CEILING_USD}")
        sys.exit(1)
    print(f"MET: real+projected ${total} of ${CEILING_USD} ceiling {brk}")
    sys.exit(0)


if __name__ == "__main__":
    main()
