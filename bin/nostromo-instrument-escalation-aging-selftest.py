#!/usr/bin/env python3
"""Selftest for I10 escalation-aging's closure detection — pins the accepted close
vocabulary so a plausible variant can never again go silently unread.

WHY THIS EXISTS. On 2026-09-09 I10 reported 47 escalations aged past threshold; 50 of
the 52 open idents already carried a `kind:"resolution"` disposition row I10 could not
see, because that shape names its target in `ref` and its verdict in `disposition` and
I10 read neither. Two bugs compounded it: `_pointer_target` matched the AUTHORSHIP field
`resolved_by` (it starts "resol") and returned the author as the target, shadowing `ref`;
and the indexed target kept the ref's original case while the lookup key is lowercased, so
every upper-cased ref (`..._RETRACTED`, `..._FINAL`) indexed under a key the lookup could
never form. This is the "close vocabulary the reader does not accept" defect that CLAUDE.md
documents at length — a fix recorded in a vocabulary the reader rejects is invisible.

The test drives the REAL instrument as a subprocess against synthetic escalations logs in a
temp NOSTROMO_REPORTS_DIR, and asserts BOTH halves: a genuine disposition CLOSES its target
(so the check does not cry wolf) AND a genuinely-open row STILL ages (so the check has not
gone vacuous). Run: python3 bin/nostromo-instrument-escalation-aging-selftest.py  (0 = pass).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, subprocess, sys, tempfile, pathlib, re
from datetime import datetime, timezone, timedelta

HERE = pathlib.Path(__file__).resolve().parent
I10 = HERE / "nostromo-instrument-escalation-aging.py"
OLD = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()   # well past the 4h base


def run(rows):
    """Write rows to a temp escalations.jsonl, run I10 against it, return (exit, aged_reasons)."""
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "escalations.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=d)
        r = subprocess.run([sys.executable, str(I10)], capture_output=True, text=True, env=env)
        aged = set(re.findall(r"--match '([^']*)' --state", r.stdout))
        return r.returncode, aged


FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def esc(reason, label="w1"):
    return {"ts": OLD, "pane_id": "p", "label": label, "reason": reason, "screen_excerpt": "x"}


def resolution(ref, disposition="resolved", evidence="fixed by PR #1 (abc123)"):
    return {"kind": "resolution", "ts": datetime.now(timezone.utc).isoformat(),
            "ref": ref, "resolved_by": "orchestrator", "disposition": disposition, "evidence": evidence}


# A — a lowercase-ref disposition CLOSES its target (the base case that broke live).
rc, aged = run([esc("foo"), resolution("foo")])
check("A: kind:resolution/ref/disposition closes a lowercase-ref escalation", "foo" not in aged)

# B — an UPPERCASE ref closes too (the case-mismatch regression: _key lowercases, ref did not).
rc, aged = run([esc("BAR_UPPER"), resolution("BAR_UPPER", "superseded")])
check("B: an uppercase ref is closed (case-insensitive index vs lowercased key)", "bar_upper" not in aged)

# C — non-vacuity: a genuinely-open row with NO disposition STILL ages (the check can still fail).
rc, aged = run([esc("baz")])
check("C: an undisposed escalation still ages (check is not vacuous)", "baz" in aged and rc == 1)

# D — "say WHY": a disposition with EMPTY evidence closes NOTHING.
rc, aged = run([esc("qux"), resolution("qux", "resolved", evidence="")])
check("D: a disposition with no evidence closes nothing", "qux" in aged)

# E — only CLOSE-CLASS dispositions count; an arbitrary verdict does not close.
rc, aged = run([esc("quux"), resolution("quux", "noted")])
check("E: a non-close disposition ('noted') does not close its ref", "quux" in aged)

# F — operator_gated IS honoured (an on-record operator deferral = close-or-block's deferral branch).
rc, aged = run([esc("corge"), resolution("corge", "operator_gated")])
check("F: operator_gated disposition closes (on-record operator deferral)", "corge" not in aged)

# G — `resolved_by` must NOT be mistaken for the pointer (it starts 'resol'): a disposition
#     whose ref is present must close by REF, never by the author value.
rc, aged = run([esc("grault"), resolution("grault", "resolved")])
check("G: ref wins over the resolved_by authorship field", "grault" not in aged)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: all closure-vocabulary cases hold")
