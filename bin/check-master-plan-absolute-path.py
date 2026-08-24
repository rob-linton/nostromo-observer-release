#!/usr/bin/env python3
"""Did every MASTER_PLAN reference that reached a WORKER carry the absolute path?

Operator directive 2026-08-01 12:18: "ALWAYS give the full path to the MASTER PLAN
when telling a term to read it."

ORACLE CHOICE MATTERS HERE. The previous version of this check read the `payload`
field of the controller's OWN decision log — which holds an abbreviated summary I
write, not the injection text. It therefore reported VACUOUS forever: the subject
it needed was never in the file it read. A check whose subject cannot appear in
its input is not a lenient check, it is an inert one.

This version reads the WORKER's Claude Code session transcript instead. Those files
are written by Claude Code when an injection lands as a user turn — they are not
authored by the controller, so the controller cannot satisfy this check by
changing how it logs. That is the whole point.

exit 0  every reference absolute
exit 1  at least one bare/relative reference reached a worker
exit 2  cannot measure (no transcripts, or zero references in the window)
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import datetime
import glob
import json
import os
import re
import sys

WINDOW_HOURS = 24

# A directive cannot be violated before it exists. The operator stated this one
# at 2026-08-01T12:18:57Z; the three references this check first reported were
# authored at 12:12, 12:17 and 12:17 -- all BEFORE it. Counting pre-directive
# history as a violation makes a gate that is red on facts nobody can change,
# and a check that cries wolf gets ignored, which is worse than no check.
DIRECTIVE_STATED = "2026-08-01T12:18:57"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ABS = os.path.join(ROOT, "MASTER_PLAN.md")
# A reference is any mention of the plan filename. It is COMPLIANT only when the
# absolute path is present in the same message.
REF = re.compile(r"MASTER[_ ]?PLAN(\.md)?", re.I)
# PRECISION MATTERS. The directive is about "telling a term to READ it". A bare
# prose mention ("MASTER_PLAN has you on the release-key path") is not an
# instruction to open a file, and failing on it makes the rule easy to disprove
# and therefore easy to ignore wholesale — including for the cases that do harm.
# So: an IMPERATIVE reference (read / open / see / consult / check / refer to /
# per, within ~40 chars before the mention) without the absolute path is the
# violation. A prose mention is reported separately and does not fail.
IMPERATIVE = re.compile(
    r"(read|re-read|open|see|consult|check|refer to|look at|per)\b[^.]{0,40}$", re.I
)

worker_dirs = sorted(
    glob.glob(os.path.expanduser("~/.nostromo-review-agent/projects/-Users-rob-src-sampleproject*"))
)
if not worker_dirs:
    print("VACUOUS: no worker project dirs found — cannot measure")
    sys.exit(2)

cut = (
    datetime.datetime.now(datetime.timezone.utc)
    - datetime.timedelta(hours=WINDOW_HOURS)
).isoformat()

refs = 0
offenders = []
prose = []
for d in worker_dirs:
    label = os.path.basename(d).replace("-Users-rob-src-", "")
    for f in glob.glob(d + "/*.jsonl"):
        try:
            fh = open(f, errors="ignore")
        except OSError:
            continue
        with fh:
            for line in fh:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("timestamp", "") < max(cut, DIRECTIVE_STATED):
                    continue
                if r.get("type") != "user":
                    continue
                m = r.get("message") or {}
                if m.get("role") != "user":
                    continue
                c = m.get("content")
                t = (
                    " ".join(
                        b.get("text", "")
                        for b in c
                        if isinstance(b, dict) and b.get("type") == "text"
                    )
                    if isinstance(c, list)
                    else str(c or "")
                )
                if not t or not REF.search(t):
                    continue
                # Only injections we authored are in scope; the worker quoting the
                # plan back to itself is not a controller defect.
                if "[orchestrator]" not in t and "[super-tick]" not in t:
                    continue
                for hit in REF.finditer(t):
                    refs += 1
                    if ABS in t:
                        continue
                    before = t[max(0, hit.start() - 60) : hit.start()]
                    around = t[max(0, hit.start() - 60) : hit.end() + 60]
                    row = (label, r.get("timestamp", "")[:19], " ".join(around.split()))
                    if IMPERATIVE.search(before):
                        offenders.append(row)
                    else:
                        prose.append(row)

if refs == 0:
    print(
        "VACUOUS: no controller-authored MASTER_PLAN reference reached any worker "
        f"in the last {WINDOW_HOURS}h — nothing to measure"
    )
    sys.exit(2)

if prose:
    print(
        f"NOTE (not a failure): {len(prose)} bare PROSE mention(s) of the plan — no "
        "read instruction attached, so out of scope for this directive:"
    )
    for label, ts, around in prose[:5]:
        print(f"  {label} {ts}: ...{around}...")
    print()

if offenders:
    print(
        f"VIOLATED: {len(offenders)} of {refs} controller-authored MASTER_PLAN "
        "reference(s) told a worker to READ the plan WITHOUT the absolute path."
    )
    for label, ts, around in offenders[:10]:
        print(f"  {label} {ts}: ...{around}...")
    print(f"\nAlways write {ABS}. A worker's cwd is its own clone, so a bare")
    print("MASTER_PLAN.md resolves to a file that exists in NO worker tree — the")
    print("read fails silently and the worker proceeds on the prose alone.")
    sys.exit(1)

print(
    f"OK: {refs} controller-authored MASTER_PLAN reference(s) reached workers in the "
    f"last {WINDOW_HOURS}h; every READ instruction among them carried the absolute path."
)
print("ORACLE: worker session transcripts (written by Claude Code, not by the")
print("controller) — the controller cannot satisfy this check by changing its log.")
sys.exit(0)
