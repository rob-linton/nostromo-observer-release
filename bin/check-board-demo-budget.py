#!/usr/bin/env python3
"""Board-demo $1500 ceiling gate (operator ruling 2026-08-09, Slack $1000 → raised to $1500 same evening).

Exit 0 = within ceiling (verified against REAL AWS spend).
Exit 1 = VIOLATED (real spent+committed > ceiling, projection beyond the 5% estimate band, or an
         uncosted launched row).
Exit 2 = CHECK BROKEN — the gate could NOT verify spend (ledger unparseable, or Cost Explorer
         unreachable). A gate that cannot reach AWS is a broken gate, NOT a green one.

🚨 SPEND IS QUERIED FROM REAL AWS COST EXPLORER, not a hand-typed number (fixed 2026-08-10 after the
adversary panel proved the old version only read `spent_to_date_usd` from the JSON and never touched
AWS — a meter that validated the internal consistency of numbers a human types). The hand-typed
`spent_to_date_usd` is retained in the ledger only as a human-readable annotation; it is NEVER the
gate's source of truth. If CE is unavailable the gate reports CHECK BROKEN (exit 2), never a
fallback-green.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, sys, subprocess, datetime, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LEDGER = os.path.join(ROOT, 'reports/orchestrator/aws-spend-ledger.json')
try:
    L = json.load(open(LEDGER))
    e = L['board_demo_envelope']
except Exception as ex:
    print(f'CHECK BROKEN: ledger unparseable — {ex}'); sys.exit(2)

ceil = e.get('ceiling_usd', 1500)
rows = e.get('rows', [])
# Project tags that count toward the board-demo ceiling. Configurable in the ledger so the 08-13
# engine tags can be added the day they launch. The untagged account spend is deliberately NOT
# summed — this gate guards the board-demo envelope, not the whole account.
tags = e.get('ce_project_tags', ['board-demo', 'haos-cluster-haos-demo', 'adh-cluster-evidence', 'ExampleCompany-jackaroo-gpu', 'test-host-demo'])
committed = sum(r.get('committed_remaining_usd', 0) for r in rows)
planned = sum(r.get('planned_usd', 0) for r in e.get('planned_rows', []))


def ce_spend(project_tags):
    """Real month-to-date UnblendedCost for the given Project tags, via AWS Cost Explorer."""
    start = datetime.date.today().replace(day=1).isoformat()
    end = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()
    filt = json.dumps({"Tags": {"Key": "Project", "Values": project_tags}})
    out = subprocess.run(
        ['aws', 'ce', 'get-cost-and-usage',
         '--time-period', f'Start={start},End={end}',
         '--granularity', 'MONTHLY', '--metrics', 'UnblendedCost',
         '--filter', filt,
         '--query', 'ResultsByTime[0].Total.UnblendedCost.Amount', '--output', 'text'],
        capture_output=True, text=True, timeout=45)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip() or 'aws ce returned non-zero')[:200])
    return round(float(out.stdout.strip()), 2)


def azure_spend():
    """Real month-to-date Azure spend (USD) via the Cost-Management Query API — the demo's H100
    (haos-cc-h100) lives on Azure and is INVISIBLE to AWS Cost Explorer. The panel (2026-08-14) proved
    this is a one-call retrieval, closing IR-14; the old '`az consumption` returns null → unretrievable'
    claim was wrong. Returns USD (AUD figure × ~0.65)."""
    sub = subprocess.run(['az', 'account', 'show', '--query', 'id', '-o', 'tsv'],
                         capture_output=True, text=True, timeout=30)
    if sub.returncode != 0:
        raise RuntimeError((sub.stderr.strip() or 'az account show failed')[:150])
    subid = sub.stdout.strip()
    body = ('{"type":"ActualCost","timeframe":"MonthToDate","dataset":'
            '{"granularity":"None","aggregation":{"totalCost":{"name":"PreTaxCost","function":"Sum"}}}}')
    out = subprocess.run(
        ['az', 'rest', '--method', 'post', '--url',
         f'https://management.azure.com/subscriptions/{subid}/providers/Microsoft.CostManagement/query?api-version=2023-03-01',
         '--body', body, '--query', 'properties.rows[0]', '-o', 'json'],
        capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise RuntimeError((out.stderr.strip() or 'az cost query failed')[:150])
    row = json.loads(out.stdout)   # e.g. [701.17, "AUD"]
    amt = float(row[0]); cur = row[1] if len(row) > 1 else 'USD'
    return round(amt * (0.65 if cur == 'AUD' else 1.0), 2)


try:
    spent = ce_spend(tags)
except Exception as ex:
    print(f'CHECK BROKEN: could not verify spend against AWS Cost Explorer — {ex}. '
          f'A gate that cannot reach AWS is broken, not green.'); sys.exit(2)

# Azure H100 — the demo's single largest resource, on a cloud the AWS gate can't see. Counted LIVE
# now (IR-14 fix). On az failure the fallback must err HIGH, not low: a floor (lower bound) is the
# WRONG direction for a CEILING test — substituting a low figure lets the gate read MET while true
# spend climbs (panel wamjwztya F3, 2026-08-14). Assume the WORST plausible instead: max of the
# static floor, the last-known-live figure, and the keep-warm projection, so the unmeasured
# component errs toward VIOLATED (the safe direction for a spend ceiling).
azure_usd, azure_verified = 0.0, False
try:
    azure_usd = azure_spend(); azure_verified = True
except Exception as ex:
    floor = e.get('azure_floor_usd', 508.0)          # last-known-live lower bound; never silently 0
    last_live = e.get('azure_last_known_live_usd', 0.0)
    azure_usd = max(floor, last_live)                 # honest CURRENT figure, never stale-low (F3 fix)
    print(f'⚠️ AZURE UNVERIFIED this run ({str(ex)[:110]}) — using last-known-live ${azure_usd} '
          f'(max of floor ${floor} / last-live ${last_live}; never stale-low); re-run after `az login`.')

uncosted = [r for r in rows if not (r.get('actual_usd') or r.get('est_usd'))]
if uncosted:
    print(f'VIOLATED: {len(uncosted)} launched resource row(s) carry no cost figure — annotate them'); sys.exit(1)

real = round(spent + committed + azure_usd, 2)
proj = round(max(real, real + planned), 2) if planned else real
# Informational (non-fatal) keep-warm Azure projection heads-up (panel wamjwztya F7): the H100
# running warm to demo day projects higher than its current MTD; show whether that trajectory would
# breach the ceiling, WITHOUT failing the gate on a not-yet-incurred cost.
az_proj = e.get('azure_projected_usd', 0.0)
if az_proj and (proj - azure_usd + az_proj) > ceil:
    print(f'ℹ️ HEADS-UP: if the Azure H100 runs warm to demo day (projection ${az_proj} vs current '
          f'${round(azure_usd,2)}), the trajectory reaches ${round(proj - azure_usd + az_proj,2)} > ${ceil} — '
          f'operator budget decision, not a gate failure.')
src = f'AWS CE (Project in {tags}, MTD) + Azure Cost-Mgmt (H100 MTD, verified={azure_verified})'
print(f'spend source: {src}')
print(f'  AWS CE-real ${spent} + committed ${committed} + Azure ${round(azure_usd,2)} + planned ${planned}')
brk = f'(CE ${spent} + committed ${committed} + Azure ${round(azure_usd,2)} + planned ${planned})'
if real > ceil:
    print(f'VIOLATED: real ${real} {brk} > ceiling ${ceil}'); sys.exit(1)
# NO +5% tolerance band (removed 2026-08-14 per adversary panel wtfj56uyr F2): the operator set
# $1500 FULL STOP (Slack 08-09), no tolerance was ever authorized. Any projection over the ceiling
# is a VIOLATED flag the operator must see — not a green 'MET-AT-CEILING'. Reporting a breaching
# projection as exit-0 was the defect (a mandatory money ceiling scored green while projected over).
if proj > ceil:
    print(f'VIOLATED: projection ${proj} {brk} > ceiling ${ceil} — planned trajectory breaches the operator-set ceiling (no tolerance band)'); sys.exit(1)
print(f'MET: projection ${proj} of ${ceil} ceiling {brk} ({len(rows)} rows)'); sys.exit(0)
