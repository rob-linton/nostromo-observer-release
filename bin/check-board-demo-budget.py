#!/usr/bin/env python3
"""Board-demo $1000 ceiling gate (operator ruling 2026-08-09, Slack 1786238066).
Exit 0 = within ceiling. Exit 1 = VIOLATED (spent+committed projection > ceiling, or a
resource row exists with no cost). Exit 2 = check broken (ledger missing/unparseable).
Non-vacuity: once any row exists, spent_to_date must be > 0 or every row must carry est."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json,sys
try:
    L=json.load(open('/Users/reviewer/src/nostromo-observer/reports/orchestrator/aws-spend-ledger.json'))
    e=L['board_demo_envelope']
except Exception as ex:
    print(f'CHECK BROKEN: {ex}'); sys.exit(2)
ceil=e.get('ceiling_usd',1000); spent=e.get('spent_to_date_usd',0); rows=e.get('rows',[])
uncosted=[r for r in rows if not (r.get('actual_usd') or r.get('est_usd'))]
if uncosted:
    print(f'VIOLATED: {len(uncosted)} launched resource row(s) carry no cost figure — meter is going dark again'); sys.exit(1)
committed=sum(r.get('committed_remaining_usd',0) for r in rows)
planned=sum(r.get('planned_usd',0) for r in e.get('planned_rows',[]))
real=spent+committed
proj=max(real, spent+committed+planned) if planned else real
# HARD ceiling on real money (spent + committed): any breach is VIOLATED.
if real>ceil:
    print(f'VIOLATED: spent ${spent} + committed ${committed} = ${real} > ceiling ${ceil}'); sys.exit(1)
# Planned estimates within 5% over ceiling: AT-CEILING warning (operator accepted ~$1.0k ≈ ceiling), still MET.
if proj>ceil*1.05:
    print(f'VIOLATED: projection ${proj} (spent ${spent} + committed ${committed} + planned ${planned}) exceeds ceiling ${ceil} beyond 5% estimate band'); sys.exit(1)
if proj>ceil:
    print(f'MET-AT-CEILING: projection ${proj} vs ceiling ${ceil} — NO SLACK; any overrun breaches. (spent ${spent}, committed ${committed}, planned ${planned})'); sys.exit(0)
print(f'MET: spent ${spent}, committed ${committed}, planned ${planned} → projection ${proj} of ${ceil} ceiling ({len(rows)} rows)'); sys.exit(0)
