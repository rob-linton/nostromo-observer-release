#!/usr/bin/env python3
"""Selftest for I8 close-without-fix — proves the gate RED and GREEN on throwaway fixtures.

A check must be shown to FIRE (RED) and to STAY QUIET on a genuinely-backed close (GREEN);
an always-red check wastes the implementer's time exactly as an always-green one wastes the
reviewer's. It also pins the EXEMPT vocabulary (an operator-accepted/advisory/superseded close
is a legitimate close, not a finding) and the NON-VACUITY guard (0 close rows is VACUOUS, never
a confident PASS).

Drives the REAL instrument as a subprocess against synthetic escalations logs in a temp
NOSTROMO_REPORTS_DIR (verdicts to a temp NOSTROMO_INSTRUMENTS_DIR), NEVER the live log.
Run: python3 bin/nostromo-instrument-close-without-fix-selftest.py   (0 = pass).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, subprocess, sys, tempfile, pathlib
from datetime import datetime, timezone

HERE = pathlib.Path(__file__).resolve().parent
GATE = HERE / "nostromo-instrument-close-without-fix.py"
NOW = datetime.now(timezone.utc).isoformat()

# A file that certainly exists in this repo (the shared lib), for the BACKED control.
PRESENT_FILE = "bin/nostromo-instrument-lib.py"
# A file that certainly does NOT exist anywhere, for the RED case.
ABSENT_FILE = "bin/this-file-does-not-exist-xyz.py"


def run(rows):
    """Write rows to a temp escalations.jsonl, run the gate, return (exit, verdict_dict)."""
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d)
        (rep / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        inst = rep / "instruments"
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=str(rep), NOSTROMO_INSTRUMENTS_DIR=str(inst))
        r = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, env=env)
        verdict = {}
        vf = inst / "close-without-fix.json"
        if vf.exists():
            try:
                verdict = json.loads(vf.read_text())
            except Exception:
                verdict = {}
        return r.returncode, verdict, r.stdout.strip()


FAILS = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"   [{extra}]" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)


def finding_names(v):
    return {f.get("closes", "") for f in v.get("findings", [])}


def esc(reason, label="w1", ts=None):
    return {"ts": ts or NOW, "pane_id": "p", "label": label, "reason": reason, "screen_excerpt": "x"}


def close(closes, close_reason, state="resolved", ts=None):
    return {"ts": ts or NOW, "label": "resolution", "closes": closes, "state": state,
            "reason": f"resolved:{closes}", "close_reason": close_reason, "closed_at": ts or NOW}


# --- RED: a fix-claiming close naming a file that does not exist MUST be flagged ----------------
rc, v, _ = run([esc("red-a"), close("red-a", f"REAL FIX LANDED: {ABSENT_FILE} now holds the fix")])
check("RED-1: fix-claim naming an absent file is flagged", "red-a" in finding_names(v) and rc == 1,
      f"rc={rc} status={v.get('status')} findings={finding_names(v)}")
check("RED-1b: it is classified names-absent-file",
      any(f["closes"] == "red-a" and f["kind"] == "names-absent-file" for f in v.get("findings", [])))

# --- RED: a fix-claiming close referencing NOTHING checkable MUST be flagged (no-artifact) ------
rc, v, _ = run([esc("red-b"), close("red-b", "FIXED this tick: corrected the thing, all good now")])
check("RED-2: fix-claim with no artifact is flagged", "red-b" in finding_names(v) and rc == 1)
check("RED-2b: it is classified no-artifact",
      any(f["closes"] == "red-b" and f["kind"] == "no-artifact" for f in v.get("findings", [])))

# --- GREEN: a fix-claiming close naming an EXISTING file is BACKED -> NOT flagged ---------------
rc, v, _ = run([esc("grn-a"), close("grn-a", f"REAL FIX LANDED: edited {PRESENT_FILE} to close it")])
check("GREEN-1: fix-claim naming an existing file is NOT flagged (backed)",
      "grn-a" not in finding_names(v) and rc == 0,
      f"rc={rc} status={v.get('status')} findings={finding_names(v)}")

# --- GREEN: a fix-claiming close referencing a PR# is BACKED -> NOT flagged ---------------------
rc, v, _ = run([esc("grn-b"), close("grn-b", "root cause fixed and merged in PR #1234, verified green")])
check("GREEN-2: fix-claim citing a PR# is NOT flagged (backed)",
      "grn-b" not in finding_names(v) and rc == 0)

# --- EXEMPT: an operator-accepted / advisory close is NOT flagged even with a fix-ish word ------
rc, v, _ = run([esc("exm-a"),
                close("exm-a", "OPERATOR-ACCEPTED ADVISORY: known accepted limitation, will NOT be fixed",
                      state="stood_down")])
check("EXEMPT-1: operator-accepted advisory close is NOT flagged",
      "exm-a" not in finding_names(v) and rc == 0,
      f"rc={rc} findings={finding_names(v)}")

# --- EXEMPT: a superseded close is NOT flagged -------------------------------------------------
rc, v, _ = run([esc("exm-b"),
                close("exm-b", "superseded by harness v2; the machinery this flagged was retired",
                      state="superseded")])
check("EXEMPT-2: superseded close is NOT flagged", "exm-b" not in finding_names(v) and rc == 0)

# --- NOT-A-FIX-CLAIM: a close that does not claim a fix is NOT this gate's concern --------------
rc, v, _ = run([esc("nfc-a"),
                close("nfc-a", "transient rate-limit event, long expired; fleet is live and past it",
                      state="resolved")])
check("NOFIX-1: a non-fix-claiming close is NOT flagged", "nfc-a" not in finding_names(v))

# --- NON-VACUITY: escalations but ZERO close rows -> VACUOUS (exit 2), never a confident PASS ---
rc, v, _ = run([esc("open-only-1"), esc("open-only-2")])
check("VACUOUS-1: a log with 0 close rows is VACUOUS, not PASS",
      rc == 2 and v.get("status") == "vacuous", f"rc={rc} status={v.get('status')}")

# --- NON-VACUITY: empty file -> VACUOUS --------------------------------------------------------
rc, v, _ = run([])
check("VACUOUS-2: an empty log is VACUOUS", rc == 2 and v.get("status") == "vacuous", f"rc={rc}")

# --- WINDOW: a fix-claiming absent-file close OUTSIDE the window is not examined (not flagged) --
OLD = "2020-01-01T00:00:00+00:00"
rc, v, _ = run([esc("win-old"), close("win-old", f"REAL FIX LANDED: {ABSENT_FILE}", ts=OLD)])
check("WINDOW-1: a close older than the window is not examined (VACUOUS, 0 recent closes)",
      rc == 2 and v.get("status") == "vacuous", f"rc={rc} status={v.get('status')}")

# --- MIXED: backed + unbacked in one log -> only the unbacked is flagged ------------------------
rc, v, _ = run([
    esc("mix-good"), close("mix-good", f"REAL FIX LANDED in {PRESENT_FILE}"),
    esc("mix-bad"), close("mix-bad", "FIXED it, trust me"),
])
check("MIXED-1: only the unbacked close is flagged",
      finding_names(v) == {"mix-bad"} and rc == 1, f"findings={finding_names(v)}")

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: RED + GREEN + exempt + non-vacuity + window all hold")
