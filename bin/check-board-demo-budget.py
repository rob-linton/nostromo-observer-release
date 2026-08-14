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

import json, sys, subprocess, datetime

LEDGER = '/Users/reviewer/src/nostromo-observer/reports/orchestrator/aws-spend-ledger.json'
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
tags = e.get('ce_project_tags', ['board-demo', 'haos-cluster-haos-demo'])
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


try:
    spent = ce_spend(tags)
except Exception as ex:
    print(f'CHECK BROKEN: could not verify spend against AWS Cost Explorer — {ex}. '
          f'A gate that cannot reach AWS is broken, not green.'); sys.exit(2)

uncosted = [r for r in rows if not (r.get('actual_usd') or r.get('est_usd'))]
if uncosted:
    print(f'VIOLATED: {len(uncosted)} launched resource row(s) carry no cost figure — annotate them'); sys.exit(1)

real = round(spent + committed, 2)
proj = round(max(real, real + planned), 2) if planned else real
src = f'AWS Cost Explorer (Project in {tags}, MTD)'
print(f'spend source: {src}')
if real > ceil:
    print(f'VIOLATED: real ${real} (CE ${spent} + committed ${committed}) > ceiling ${ceil}'); sys.exit(1)
if proj > ceil * 1.05:
    print(f'VIOLATED: projection ${proj} (CE ${spent} + committed ${committed} + planned ${planned}) '
          f'exceeds ceiling ${ceil} beyond the 5% estimate band'); sys.exit(1)
if proj > ceil:
    print(f'MET-AT-CEILING: projection ${proj} vs ceiling ${ceil} — NO SLACK; any overrun breaches. '
          f'(CE ${spent}, committed ${committed}, planned ${planned})'); sys.exit(0)
print(f'MET: CE-real ${spent}, committed ${committed}, planned ${planned} → projection ${proj} '
      f'of ${ceil} ceiling ({len(rows)} rows)'); sys.exit(0)
