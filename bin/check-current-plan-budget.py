#!/usr/bin/env python3
"""Current-plan (NOSTROMO Flag Bridge) AWS ground-truth gate.

Host-portable, FAIL-CLOSED. The current plan — NOSTROMO Flag Bridge — is **ZERO-AWS by
design** (no cloud spend; §205 "no paid resources in this plan"). So the cost gate is not a
$-ceiling against a paid run (that was the RETIRED ExampleOrg/RCC plan's gate, whose tags this
file used to carry — autoclass / ExampleOrg-autoclass / sampleproject-warm-build / p3-multi-rack-spike
— and nothing invoked it, so it protected nothing). Rescoped to the current plan:

  (a) ASSERT no running/pending EC2 instance is tagged to the CURRENT plan — any is a
      violation, because Flag Bridge provisions zero AWS.
  (b) FLAG any running/pending instance tagged to a COMPLETED/RETIRED plan as an ORPHAN
      (still billing after its program ended — the exact miss the sweep gate exists for).

NON-VACUOUS: the check enumerates the running fleet from REAL AWS and only interprets a
zero result as clean AFTER a SUCCESSFUL, parseable query. A query that errors / times out /
returns non-JSON / the aws CLI missing => CHECK_BROKEN (exit 2), NEVER a silent clean. A gate
that cannot reach AWS is broken, not green.

Exit 0 = MET      — AWS reached; ZERO current-plan instances AND ZERO retired-plan orphans.
Exit 1 = VIOLATED — a current-plan-tagged instance exists (zero-AWS plan) OR a retired-plan orphan.
Exit 2 = CHECK BROKEN — could not verify against AWS (no aws CLI / query error / unparseable).

CONFIG (env, all optional):
  CURRENT_PLAN_REGION   EC2 region to scan (default ap-southeast-2, the fleet's proven region).
  CURRENT_PLAN_TAGS     comma-separated override of the current-plan Project tag values.
  RETIRED_PLAN_TAGS     comma-separated override of the retired-plan Project tag values.
Paths are derived from __file__; runs on any host / any login unchanged.
"""
import os
import sys
import json
import subprocess
from shutil import which

BIN_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(BIN_DIR)  # informational only; no file is read from it

REGION = os.environ.get("CURRENT_PLAN_REGION", "ap-southeast-2")

# The CURRENT plan (NOSTROMO Flag Bridge) — ZERO AWS by design. Any running instance
# tagged to these is a violation.
CURRENT_PLAN_TAGS = [t for t in (
    os.environ.get("CURRENT_PLAN_TAGS")
    or "nostromo-flag-bridge,flag-bridge,nostromo-flag,nostromo,nostromo-fleet"
).split(",") if t.strip()]

# COMPLETED / RETIRED plans — a running instance still tagged to one of these is an ORPHAN
# (billing after the program ended). Includes the tags this gate used to (wrongly) meter as
# "current".
RETIRED_PLAN_TAGS = [t for t in (
    os.environ.get("RETIRED_PLAN_TAGS")
    or "autoclass,auto-classification,autoclass-stage8,autoclass-10k,"
       "ExampleOrg-autoclass,ExampleOrg-auto-classification,sampleproject-warm-build,"
       "p3-multi-rack-spike,p5-cluster-cert,rcc,board-demo,adh"
).split(",") if t.strip()]


def running_fleet(region):
    """Enumerate running/pending instances with their Project tag. Raises on ANY failure
    (returncode / timeout / unparseable) so the caller fails CHECK_BROKEN, never clean."""
    out = subprocess.run(
        ["aws", "ec2", "describe-instances",
         "--region", region,
         "--filters", "Name=instance-state-name,Values=running,pending",
         "--query",
         "Reservations[].Instances[].[InstanceId,InstanceType,State.Name,"
         "Tags[?Key=='Project']|[0].Value]",
         "--output", "json"],
        capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip() or "aws ec2 describe-instances returned non-zero")[:300])
    try:
        rows = json.loads(out.stdout or "[]")
    except Exception as ex:
        raise RuntimeError(f"aws ec2 output was not parseable JSON ({ex}) — cannot verify")
    if not isinstance(rows, list):
        raise RuntimeError("aws ec2 output was not a JSON array — cannot verify")
    return rows


def main():
    if which("aws") is None:
        print("CHECK BROKEN: aws CLI not found on PATH — cannot verify current-plan AWS state. "
              "A gate that cannot reach AWS is broken, not green.")
        sys.exit(2)
    try:
        rows = running_fleet(REGION)
    except Exception as ex:
        print(f"CHECK BROKEN: could not enumerate the running fleet via AWS EC2 ({REGION}) — {ex}. "
              f"Non-vacuous by design: an errored/empty query is BROKEN, not a silent clean.")
        sys.exit(2)

    current_hits, orphan_hits = [], []
    for iid, itype, state, proj in rows:
        proj = (proj or "").strip()
        if proj in CURRENT_PLAN_TAGS:
            current_hits.append(f"{iid} ({itype}, {state}, Project={proj})")
        elif proj in RETIRED_PLAN_TAGS:
            orphan_hits.append(f"{iid} ({itype}, {state}, Project={proj})")

    # Evidence — proves the query actually ran against AWS (non-vacuity).
    print(f"scanned {len(rows)} running/pending instance(s) in {REGION} via AWS EC2 "
          f"(current-plan tags={CURRENT_PLAN_TAGS}; retired-plan tags={len(RETIRED_PLAN_TAGS)} values)")

    problems = []
    if current_hits:
        problems.append(f"{len(current_hits)} instance(s) tagged to the CURRENT plan, which is "
                        f"ZERO-AWS by design: {current_hits}")
    if orphan_hits:
        problems.append(f"{len(orphan_hits)} ORPHAN instance(s) tagged to a COMPLETED/RETIRED plan "
                        f"(still billing): {orphan_hits}")
    if problems:
        print("VIOLATED: " + " ; ".join(problems))
        sys.exit(1)

    print(f"MET: 0 current-plan instances (Flag Bridge is zero-AWS by design) and 0 retired-plan "
          f"orphans among {len(rows)} running instance(s) in {REGION} — verified live against AWS.")
    sys.exit(0)


if __name__ == "__main__":
    main()
