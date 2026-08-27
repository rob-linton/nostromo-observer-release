#!/usr/bin/env python3
"""Gate S5.6 (no-open-security-bug-dropped, the W-1 concern): every OPEN security-labeled issue
created in the run window MUST appear in the carry-forward manifest surfaced to the operator, so a
security bug the run found can never be silently dropped from the hand-off. Sources searched for
carry-forward tracking: ORCHESTRATOR_STATUS.md ("OPEN for operator" + anywhere), and the
bug-issue-{coverage-audit,followup}-*.json manifests. Exit 0 MET / 1 VIOLATED / 2 CHECK_BROKEN.

If `gh` is unavailable the gate is CHECK_BROKEN (never MET-by-default — a blind gate is the defect)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import subprocess, sys, json, glob, os, re
REPO = 'ExampleOrg/sampleproject'
RUN_START = '2026-08-23'
ROOT = '/home/reviewer/src/nostromo-observer'
SEC_KW = re.compile(r'fail-open|clearance|leak|bypass|AC-3|AC-4|\bACL\b|expires|existence oracle|'
                    r'token enumeration|redaction|zero-leak|passthrough', re.I)

# Completion-panel finding #6 fix (2026-08-26): the old gate hardcoded created:>=RUN_START, so pre-cutoff
# OPEN security issues were STRUCTURALLY invisible and the MET string over-claimed "all ... tracked". Now we
# enumerate ALL currently-open security-labeled issues (no created filter). A RUN-WINDOW issue (the run's own
# found bugs) that is untracked VIOLATES; a PRE-WINDOW issue (pre-existing backlog) is SURFACED as context but
# does not violate (it's not the run's to have tracked) — its visibility is the point (it can never silently
# vanish). The MET string states exactly what was checked.
r = subprocess.run(['gh', '-R', REPO, 'issue', 'list', '--state', 'open',
                    '--label', 'security', '--limit', '300',
                    '--json', 'number,title,labels,createdAt'], capture_output=True, text=True)
if r.returncode != 0:
    print(f"CHECK_BROKEN: gh failed: {r.stderr[:200]}", file=sys.stderr); sys.exit(2)
try:
    issues = json.loads(r.stdout)
except Exception as e:
    print(f"CHECK_BROKEN: gh json parse: {e}", file=sys.stderr); sys.exit(2)

def is_sec(i):
    labs = ' '.join(l.get('name', '') for l in i.get('labels', []))
    return 'security' in labs.lower() or SEC_KW.search(i.get('title', ''))

open_sec = [i for i in issues if is_sec(i)]
in_window = [i for i in open_sec if (i.get('createdAt', '') or '')[:10] >= RUN_START]
pre_window = [i for i in open_sec if (i.get('createdAt', '') or '')[:10] < RUN_START]

# Build the tracked-set from the operator-facing carry-forward surfaces.
tracked = set()
try:
    tracked |= set(re.findall(r'#(\d+)', open(f'{ROOT}/ORCHESTRATOR_STATUS.md').read()))
except Exception:
    pass
for f in glob.glob(f'{ROOT}/reports/orchestrator/bug-issue-*.json'):
    try:
        tracked |= set(re.findall(r'"?#?(\d{3,6})"?', open(f).read()))
    except Exception:
        pass

dropped = [i for i in in_window if str(i['number']) not in tracked]
untracked_pre = [i for i in pre_window if str(i['number']) not in tracked]
if dropped:
    print(f"VIOLATED: {len(dropped)} OPEN run-window security issue(s) NOT in the operator carry-forward surface:")
    for i in dropped[:20]:
        print(f"  #{i['number']} {i['title'][:70]}")
    sys.exit(1)
print(f"MET: all {len(in_window)} run-window open security issues tracked. "
      f"CONTEXT: {len(pre_window)} pre-{RUN_START} open security issues also exist "
      f"({len(untracked_pre)} of them NOT in the carry-forward surface — pre-existing backlog, surfaced not dropped):")
for i in (untracked_pre or pre_window)[:12]:
    print(f"  #{i['number']} {i['title'][:66]}")
sys.exit(0)
