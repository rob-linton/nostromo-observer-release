#!/usr/bin/env python3
"""Canonical reader for the directive-ack ledger's NEEDS-ATTENTION count (the /tick Step 0.6
tripwire's `directives_open`). ONE helper so no reader hand-rolls a status filter.

THE DEFECT THIS EXISTS FOR (I19, confirmed 2026-09-09). The tripwire filtered
`status in {open, uninstrumented}` — but reports/orchestrator/directive-ack-ledger.json only ever
holds {MET, UNKNOWN, VIOLATED, superseded, CHECK_BROKEN}. So the filter matched 0 BY CONSTRUCTION
and reported directives_open:0 every tick while 25 rows (17 UNKNOWN + 3 CHECK_BROKEN + 5 VIOLATED)
needed attention. CLAUDE.md: "a count that filters on a status vocabulary the writers never use is
zero by construction."

THE FIX, per doctrine: count the COMPLEMENT of SETTLED, not an explicit needs-attention allow-list.
A row is SETTLED iff its status is MET / superseded / instrumented (case-insensitive) — honored or
retired. EVERYTHING ELSE needs attention: UNKNOWN (captured, not proven honored), CHECK_BROKEN (the
check cannot tell), VIOLATED (captured and dishonored), and the legacy open/uninstrumented. A new
status a writer invents tomorrow counts as needs-attention until explicitly settled — it can never
silently become a zero-by-construction miss again.

Prints the distinct statuses ACTUALLY present before the count, so a reader never trusts a bare 0.
Machine line: `directives_open=<n>`. Exit 0 (a reporter, not a gate; the tripwire is advisory)
unless the ledger cannot be read (exit 2 — UNKNOWN, never a silent 0).
"""
import json, os, sys
from collections import Counter

SETTLED = {"met", "superseded", "instrumented"}

def default_ledger():
    root = os.environ.get("NOSTROMO_REPORTS_DIR") or \
        os.path.join(os.path.expanduser("~"), "src", "nostromo-observer",
                     "reports", "orchestrator")
    return os.path.join(root, "directive-ack-ledger.json")

def load_rows(path):
    d = json.load(open(path))
    return d if isinstance(d, list) else d.get("directives", d.get("entries", []))

def needs_attention(rows):
    """Complement of SETTLED. A missing/blank status is NOT settled -> counted (an
    unclassified row is exactly the 'not yet proven honored' state we must surface)."""
    return [r for r in rows if str(r.get("status", "")).strip().lower() not in SETTLED]

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else default_ledger()
    try:
        rows = load_rows(path)
    except Exception as e:
        print(f"directive-ack ledger UNREADABLE ({e}) — UNKNOWN, not zero: {path}")
        sys.exit(2)
    present = Counter(str(r.get("status", "<none>")) for r in rows)
    na = needs_attention(rows)
    na_by = Counter(str(r.get("status", "<none>")) for r in na)
    # print the distinct statuses present BEFORE the count — never trust a bare 0
    print(f"rows={len(rows)} statuses_present={dict(present)}")
    print(f"settled={{met,superseded,instrumented}} needs_attention_by={dict(na_by)}")
    print(f"directives_open={len(na)}")
    sys.exit(0)

if __name__ == "__main__":
    main()
