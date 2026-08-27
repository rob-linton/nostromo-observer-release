#!/usr/bin/env python3
"""Gate S5.8 (adversary-findings-persisted): every confirmed adversary/completion-panel finding is
appended to the tracked sink reports/orchestrator/adversary-panel-findings.json with REAL CONTENT,
and the LATEST panel that fired is actually present (run 1's manual transcription silently lost
findings).

HARDENING (completion-panel Critic C, 2026-08-26 — the "key-presence not content" + "absence⇒MET"
classes):
  (1) CONTENT, not just keys — the prior gate only checked that id/severity/status KEYS existed. A
      finding row {id, severity, status} with no claim/note is a hollow record. FIX: each confirmed
      finding must ALSO carry a NON-EMPTY content field (claim / note / summary / finding / description).
  (2) LATEST PANEL PRESENT — the exact run-1 loss was a panel that FIRED but whose findings were never
      persisted. The marker reports/orchestrator/.adversary-panel-last records when a panel last fired.
      FIX: if that marker exists, the sink MUST contain a panel entry dated on the marker's date — else
      a panel fired and its findings were dropped => VIOLATED (fail loud), not MET-by-absence.

Exit: 0 = MET; 1 = VIOLATED (hollow finding, or latest panel not persisted, or malformed sink);
2 = CHECK_BROKEN. Absent sink AND no marker => genuinely no panel yet => N/A MET."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, sys, os, re
ROOT = '/home/reviewer/src/nostromo-observer'
SINK = f'{ROOT}/reports/orchestrator/adversary-panel-findings.json'
MARKER = f'{ROOT}/reports/orchestrator/.adversary-panel-last'

marker_date = None
if os.path.exists(MARKER):
    m = re.search(r'(\d{4}-\d{2}-\d{2})', open(MARKER).read())
    marker_date = m.group(1) if m else None

if not os.path.exists(SINK):
    if marker_date:
        print(f"VIOLATED: a panel fired (.adversary-panel-last = {marker_date}) but the findings sink "
              f"does NOT exist — findings were dropped (the exact run-1 loss).")
        sys.exit(1)
    print("MET (N/A): no adversary-panel-findings.json and no panel-fired marker — no panel has fired.")
    sys.exit(0)
try:
    d = json.load(open(SINK))
except Exception as e:
    print(f"VIOLATED: findings sink malformed: {e}"); sys.exit(1)
panels = d.get('panels', []) if isinstance(d, dict) else (d if isinstance(d, list) else None)
if panels is None:
    print("VIOLATED: findings sink has no 'panels' array"); sys.exit(1)
if not panels:
    if marker_date:
        print(f"VIOLATED: a panel fired (marker {marker_date}) but the sink's panels[] is EMPTY.")
        sys.exit(1)
    print("MET (N/A): findings sink present but empty — no panel findings yet.")
    sys.exit(0)

CONTENT_KEYS = ('claim', 'note', 'summary', 'finding', 'description', 'detail', 'body')
def panel_date(p):
    hay = ' '.join(str(p.get(k, '')) for k in ('id', 'ts', 'fired_at', 'created', 'date'))
    m = re.search(r'(\d{4}-\d{2}-\d{2})', hay)
    return m.group(1) if m else None

bad = []
dates = set()
for p in panels:
    dt = panel_date(p)
    if dt:
        dates.add(dt)
    conf = p.get('confirmed')
    if conf is None:
        bad.append(f"panel {p.get('id','?')} missing confirmed[]"); continue
    for f in conf:
        if not all(k in f for k in ('id', 'severity', 'status')):
            bad.append(f"finding in panel {p.get('id','?')} missing id/severity/status"); continue
        if not any(str(f.get(k, '')).strip() for k in CONTENT_KEYS):
            bad.append(f"finding {f.get('id','?')} in panel {p.get('id','?')} has NO content "
                       f"(needs one of {CONTENT_KEYS})")
if bad:
    print("VIOLATED: " + " ; ".join(bad[:10]))
    if len(bad) > 10:
        print(f"  ... +{len(bad)-10} more")
    sys.exit(1)
# (2) latest-panel-present freshness
if marker_date and marker_date not in dates:
    print(f"VIOLATED: latest panel fired {marker_date} (.adversary-panel-last) but NO panel entry in the "
          f"sink is dated {marker_date} — the latest panel's findings were not persisted (run-1 loss). "
          f"Sink panel dates present: {sorted(dates)[-5:]}")
    sys.exit(1)
print(f"MET: findings sink has {len(panels)} panel(s), every confirmed finding carries id/severity/status "
      f"+ non-empty content" + (f", and the latest panel ({marker_date}) is persisted." if marker_date else "."))
sys.exit(0)
