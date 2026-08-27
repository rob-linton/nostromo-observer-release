#!/usr/bin/env python3
"""Gate S5.4+S5.3 (full-app coverage with accepted-instrumented terminal status): a row is
compliant when status=='verified' OR it is one of the 2 PINNED architecturally-blocked rows
carrying status=='accepted-instrumented'. Any OTHER status — including an accepted-instrumented
on a row NOT on the allowlist (a false-green) — VIOLATES. Fetch-first; non-vacuity floor.

The 2 accepted rows are terminal, real-3-node-AWS-HW-confirmed (do NOT re-attempt):
  cluster-nodes-racks / ActivateDaemonsDialog  (IN_PROCESS_ACTIVATION_UNSUPPORTED)
  cluster-nodes-racks / RestartClusterRollingDialog  (#2149 pre-flight 409)

Exit: 0 = MET (coverage complete at the honest ceiling); 1 = VIOLATED; 2 = CHECK_BROKEN."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, subprocess, sys
SD = '/home/reviewer/src/sampleproject'
LEDGER = 'Documentation/verification/mcp/coverage-ledger.jsonl'
# pinned allowlist — (cluster, screen-substring) of the ONLY rows allowed to be accepted-instrumented
ACCEPTED = [('cluster-nodes-racks', 'ActivateDaemonsDialog'),
            ('cluster-nodes-racks', 'RestartClusterRollingDialog')]

def is_pinned(r):
    c = r.get('cluster', ''); s = r.get('screen', '') or ''
    return any(c == ac and sub in s for ac, sub in ACCEPTED)

subprocess.run(['git', '-C', SD, 'fetch', 'origin', 'main', '--quiet'], capture_output=True)
data = subprocess.run(['git', '-C', SD, 'show', f'origin/main:{LEDGER}'], capture_output=True, text=True).stdout
rows = [json.loads(l) for l in data.splitlines() if l.strip()]
if len(rows) < 500:
    print(f"CHECK_BROKEN: ledger read only {len(rows)} rows", file=sys.stderr); sys.exit(2)
bad = []
accepted_seen = 0
for r in rows:
    st = r.get('status')
    if st == 'verified':
        continue
    if st == 'accepted-instrumented' and is_pinned(r):
        accepted_seen += 1
        continue
    bad.append(f"{r.get('cluster')}/{r.get('screen')} status={st!r}"
               + (" (accepted-instrumented but NOT on the pinned allowlist — false-green)"
                  if st == 'accepted-instrumented' else ""))
if bad:
    print(f"VIOLATED: {len(bad)} rows neither verified nor a pinned accepted-instrumented")
    for b in bad[:20]:
        print(f"  {b}")
    sys.exit(1)
print(f"MET: {sum(1 for r in rows if r.get('status')=='verified')} verified + {accepted_seen} accepted-instrumented == {len(rows)} (honest ceiling)")
sys.exit(0)
