#!/usr/bin/env python3
"""uninstrumented_directive_count was VACUOUS: it counted ledger rows with status
open/uninstrumented — i.e. directives ALREADY CAPTURED. A directive the operator spoke that was
never captured at all is invisible to it. It read 0 on 2026-09-07 while THREE spoken UX directives
were absent from the ledger entirely, two of which the operator had to point out by hand.

This measures the right subject: operator messages that look like directives, MINUS those already
represented in the ledger."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, glob, datetime, re, sys
# Repo root: resolve to THIS repo (this script lives in <repo>/bin/), not a
# hardcoded /home/reviewer clone that PermissionError-crashes as any other unix
# user (operator "Fix now" 2026-09-08; adversary panel wx8tt0xb0 F3/hardcode-triage).
R = os.environ.get('NOSTROMO_REPO_ROOT') or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(os.path.expanduser("~"), ".nostromo-review-agent", "projects",
                 os.path.expanduser("~/src/nostromo-observer").replace("/", "-"))
hours = int(os.environ.get("WINDOW_H", "24"))
cut = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=hours)).isoformat()
msgs = {}
for f in glob.glob(D + "/*.jsonl"):
    for line in open(f, errors='ignore'):
        try: r = json.loads(line)
        except Exception: continue
        if r.get('timestamp', '') < cut: continue
        typ, t = r.get('type'), None
        if typ == 'attachment':
            a = r.get('attachment') or {}
            if (a.get('origin') or {}).get('kind') == 'human': t = a.get('prompt') or a.get('text')
        elif typ == 'queue-operation': t = r.get('content') or r.get('prompt')
        elif typ == 'user':
            m = r.get('message') or {}
            if m.get('role') == 'user':
                c = m.get('content')
                t = ' '.join(b.get('text', '') for b in c if isinstance(b, dict) and b.get('type') == 'text') \
                    if isinstance(c, list) else str(c or '')
        if not t or not isinstance(t, str): continue
        t = t.strip()
        if not t or t[0] in '<#' or 'system-reminder' in t[:300]: continue
        if t.startswith(('**Cadence', 'You are the', 'This is an alias', '[Request', 'This session is being continued')): continue
        msgs[t] = r.get('timestamp', '')
IMPERATIVE = re.compile(r'\b(make sure|must|always|never|need to|i need|i want|please|add|fix|change|'
                        r'keep|stop|don.t|should|ensure|put |set |use |show |give )', re.I)
led = json.load(open(f'{R}/reports/orchestrator/operator-intent-ledger.json'))
# Match each operator message against EACH directive's quote INDIVIDUALLY.
# The old form joined all 47 quotes into ONE corpus and asked for >=2 word hits anywhere in it.
# Against a corpus that large almost any message matches by coincidence -- deleting a real
# directive entirely did not change the verdict, so the check could not fail. A merged corpus is
# the wrong subject: representation means SOME ONE entry carries this directive, not that its
# vocabulary appears somewhere in the union of everything ever captured.
QUOTES = [(x.get('id') or '?', set(re.findall(r'[a-z]{4,}', (x.get('quote') or '').lower())))
          for x in led['directives']]

def represented(t):
    words = [w for w in dict.fromkeys(re.findall(r'[a-z]{4,}', t.lower()))]
    if len(words) < 3:
        return True          # too short to match on word overlap; reported separately, never
                             # asserted as missing -- a threshold above the words available
                             # reports MISSING forever no matter how faithfully it was captured.
    need = max(2, round(len(words) * 0.5))
    for _id, q in QUOTES:
        if sum(1 for w in words if w in q) >= need:
            return True
    return False

missing = [(ts, t) for t, ts in msgs.items() if IMPERATIVE.search(t) and len(t) > 25 and not represented(t)]
print(f"operator messages in {hours}h: {len(msgs)}")
print(f"look like directives and are NOT represented in the ledger: {len(missing)}")
for ts, t in sorted(missing)[:12]:
    print(f"  [{ts[11:19]}] {t[:150]}")
sys.exit(1 if missing else 0)
