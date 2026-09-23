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

import json, os, subprocess, sys, tempfile, pathlib, time
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
GATE = HERE / "nostromo-instrument-close-without-fix.py"
NOW = datetime.now(timezone.utc).isoformat()

# A file that certainly exists in this repo (the shared lib), for the BACKED control.
PRESENT_FILE = "bin/nostromo-instrument-lib.py"
# A file that certainly does NOT exist anywhere, for the RED case.
ABSENT_FILE = "bin/this-file-does-not-exist-xyz.py"
# Arms that test PATH RESOLUTION (exact path, dot-prefix, supersession) name long-standing tracked
# files; since C6 an exact path also has to be RECENT evidence, so those arms widen the evidence
# window to isolate resolution from recency. Recency itself is tested by the C6-* arms.
WIDE = {"NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D": "3650"}


def run(rows, extra_env=None, drop_files=None, aged=None):
    """Write rows to a temp escalations.jsonl, run the gate, return (exit, verdict_dict, stdout).

    extra_env: extra env vars for the gate (e.g. a wider window).
    drop_files: {relpath: contents} of extra files to create UNDER the temp reports dir before the
    run — used to construct a file that EXISTS (basename indexed) but lives OUTSIDE any git tree, so
    it is present-but-not-git-backed (the #3 name-not-git-backed case)."""
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d)
        (rep / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        for rel, contents in (drop_files or {}).items():
            fp = rep / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(contents)
        for rel, days in (aged or {}).items():  # back-date a dropped file's mtime (C6 arms)
            t = time.time() - days * 86400
            os.utime(rep / rel, (t, t))
        inst = rep / "instruments"
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=str(rep), NOSTROMO_INSTRUMENTS_DIR=str(inst))
        if extra_env:
            env.update(extra_env)
        r = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, env=env)
        verdict = {}
        vf = inst / "close-without-fix.json"
        if vf.exists():
            try:
                verdict = json.loads(vf.read_text())
            except Exception:
                verdict = {}
        return r.returncode, verdict, r.stdout.strip()


def finding_kinds(v):
    return {(f.get("closes", ""), f.get("kind", "")) for f in v.get("findings", [])}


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
# C6 (panel wf_38331e09-051): an exact path backs only RECENT evidence, so GREEN-1 names a freshly
# produced runtime evidence file (untracked, mtime now) rather than a long-standing tracked file.
rc, v, _ = run([esc("grn-a"), close("grn-a", "REAL FIX LANDED: proof in evidence/fix-proof.txt")],
               drop_files={"evidence/fix-proof.txt": "proof"})
check("GREEN-1: fix-claim naming an existing file is NOT flagged (backed)",
      "grn-a" not in finding_names(v) and rc == 0,
      f"rc={rc} status={v.get('status')} findings={finding_names(v)}")

# --- GREEN: a fix-claiming close referencing a RESOLVABLE PR# is BACKED -> NOT flagged ----------
# F1 fix (panel whrm62j6s): a PR# now backs ONLY if it gh-resolves in a fleet repo. The test hook
# NOSTROMO_I8_PR_ALLOW injects the resolvable set so the selftest stays hermetic (no live gh).
rc, v, _ = run([esc("grn-b"), close("grn-b", "root cause fixed and merged in PR #1234, verified green")],
               extra_env={"NOSTROMO_I8_PR_ALLOW": "1234"})
check("GREEN-2: fix-claim citing a RESOLVABLE PR# is NOT flagged (backed)",
      "grn-b" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- F1 RED: a fix-claim citing an UNRESOLVABLE (fabricated) PR# is NOT backed -> flagged --------
# The laundering hole this fix closes: the old code counted ANY `#<n>` as backing. With an empty
# allow-set (nothing resolves) a #99999-only fix-claim must now FLAG as no-artifact.
rc, v, _ = run([esc("f1-red"), close("f1-red", "REAL FIX LANDED, merged in PR #99999")],
               extra_env={"NOSTROMO_I8_PR_ALLOW": ""})
check("F1-RED: fix-claim citing an UNRESOLVABLE PR# is flagged (no-artifact)",
      "f1-red" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

# --- C6 (panel wf_38331e09-051): backing must be RECENT evidence of THIS fix --------------------
# A long-unchanged tracked file named by exact path no longer backs a fix-claim.
rc, v, _ = run([esc("c6-stale-tracked"), close("c6-stale-tracked", "REAL FIX LANDED in backend/Cargo.toml")])
check("C6-1: fix-claim naming a tracked file untouched for months is flagged",
      "c6-stale-tracked" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")
# An untracked runtime evidence file backs only if it was produced within the window.
rc, v, _ = run([esc("c6-stale-runtime"), close("c6-stale-runtime", "REAL FIX LANDED: proof in evidence/old-proof.txt")],
               drop_files={"evidence/old-proof.txt": "old"}, aged={"evidence/old-proof.txt": 30})
check("C6-2: fix-claim naming a 30-day-old runtime evidence file is flagged",
      "c6-stale-runtime" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")
# A PR backs only if it MERGED within the window: open or long-ago PRs no longer launder a close.
_now = datetime.now(timezone.utc)
with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as _fx:
    json.dump({"5555": {"state": "OPEN", "mergedAt": None},
               "5556": {"state": "MERGED", "mergedAt": (_now - timedelta(days=30)).isoformat()},
               "5557": {"state": "MERGED", "mergedAt": (_now - timedelta(hours=1)).isoformat()}}, _fx)
_prj = {"NOSTROMO_I8_PR_JSON": _fx.name}
rc, v, _ = run([esc("c6-pr-open"), close("c6-pr-open", "REAL FIX LANDED in PR #5555")], extra_env=_prj)
check("C6-3: fix-claim citing an OPEN (unmerged) PR is flagged", "c6-pr-open" in finding_names(v) and rc == 1)
rc, v, _ = run([esc("c6-pr-old"), close("c6-pr-old", "REAL FIX LANDED in PR #5556")], extra_env=_prj)
check("C6-4: fix-claim citing a PR merged 30 days ago is flagged", "c6-pr-old" in finding_names(v) and rc == 1)
rc, v, _ = run([esc("c6-pr-new"), close("c6-pr-new", "REAL FIX LANDED in PR #5557")], extra_env=_prj)
check("C6-5: fix-claim citing a PR merged an hour ago is backed", "c6-pr-new" not in finding_names(v) and rc == 0)
os.unlink(_fx.name)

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
], extra_env=WIDE)
check("MIXED-1: only the unbacked close is flagged",
      finding_names(v) == {"mix-bad"} and rc == 1, f"findings={finding_names(v)}")

# ============================================================================================
# HARDENING (operator GO 2026-09-18 /blockers "targeted hardening pass"):
#   #1 the STRONG/WEAK exempt split — a bare stand-down + fix-claim + no artifact is laundering
#   #3 file backing by CONTENT (exact path or git-corroborated basename), not basename-anywhere
# ============================================================================================

# --- #1 RED: a WEAK stand-down marker + a fix-claim + NO artifact is LAUNDERING -> flagged ------
rc, v, _ = run([esc("wl-a"),
                close("wl-a", "STOOD DOWN: fixed the thing, no longer an issue", state="stood_down")])
check("HARD1-RED: weak stand-down + fix-claim + no artifact is flagged (laundered-standdown)",
      ("wl-a", "laundered-standdown") in finding_kinds(v) and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")

# --- #1 GREEN: a WEAK marker + fix-claim but BACKED by a PR# stays exempt (no over-flagging) ----
rc, v, _ = run([esc("wl-b"), close("wl-b", "advisory: fixed and merged in PR #4321", state="resolved")],
               extra_env={"NOSTROMO_I8_PR_ALLOW": "4321"})
check("HARD1-GREEN-a: weak marker + fix-claim + a RESOLVABLE PR# is NOT flagged (backed)",
      "wl-b" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- #1 GREEN (corpus pattern): a STRONG marker + fix-word + no artifact stays exempt -----------
# This is the shape of EVERY real exempt fix-claiming close on the live log (operator gate/ruled,
# superseded + "corrected"): a genuine decision/supersession close must NOT flip to a finding.
rc, v, _ = run([esc("wl-c"),
                close("wl-c", "superseded: corrected the record this session per the ruling",
                      state="superseded")])
check("HARD1-GREEN-b: strong marker + fix-word + no artifact stays EXEMPT (corpus-safe)",
      "wl-c" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- #3 RED: a fix-claim naming a PRESENT file that is NOT git-backed (coincidental name) --------
# The dropped file exists (basename indexed) but lives OUTSIDE any git tree, so it cannot be
# git-corroborated — the old basename-anywhere test would have called it BACKED; it must not.
UNIQ = "redd-zzz-unique-9k7.py"
rc, v, _ = run([esc("gb-a"),
                close("gb-a", f"REAL FIX LANDED in {UNIQ}, all done")],
               drop_files={f"sub/{UNIQ}": "# coincidental same-name file, never committed\n"})
check("HARD3-RED: fix-claim naming a present-but-not-git-backed file is flagged (name-not-git-backed)",
      ("gb-a", "name-not-git-backed") in finding_kinds(v) and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")

# --- #3 GREEN: a fix-claim naming a repo file by BASENAME that IS in git history stays BACKED ----
# (the real super-tick.md case: named by basename, actually modified in git). A wide window makes
# this robust to time — any file with ANY commit history backs, exactly the legitimate case.
BN = os.path.basename(PRESENT_FILE)  # a real repo file, referenced by basename only
rc, v, _ = run([esc("gb-b"), close("gb-b", f"REAL FIX LANDED in {BN} this session")],
               extra_env={"NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D": "99999"})
check("HARD3-GREEN-a: fix-claim naming a git-tracked file by basename is NOT flagged (git-backed)",
      "gb-b" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- #3 GREEN: an EXACT relative-path match still backs (unchanged, belt-and-braces) ------------
rc, v, _ = run([esc("gb-c"), close("gb-c", f"REAL FIX LANDED: edited {PRESENT_FILE}")], extra_env=WIDE)
check("HARD3-GREEN-b: fix-claim naming the EXACT repo path is NOT flagged (backed)",
      "gb-c" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- SUPERSESSION: an append-only ledger must have a DISCHARGE path -----------------------------
# The ledger cannot be edited, so a citation corrected after the fact arrives only as a LATER row.
# A fix-claiming close is discharged ONLY by a LATER close on the SAME finding that is ITSELF
# backed. The three negative controls below are the load-bearing half: prose does not discharge,
# and an EARLIER backed close does not discharge a later bad one (ordering is not decoration).
EARLIER = (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat()
LATER = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

rc, v, _ = run([esc("sup-a"), close("sup-a", "FIXED it, nothing cited", ts=EARLIER)])
check("SUP-RED-1: a fix-claim with NO later close is still flagged",
      "sup-a" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

rc, v, _ = run([esc("sup-b"), close("sup-b", "FIXED it, nothing cited", ts=EARLIER),
                close("sup-b", "FIXED it again, still nothing cited", ts=LATER)])
check("SUP-RED-2: a later close that is ALSO unbacked does NOT discharge (prose never discharges)",
      "sup-b" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

rc, v, _ = run([esc("sup-c"), close("sup-c", f"REAL FIX LANDED: edited {PRESENT_FILE}", ts=EARLIER),
                close("sup-c", "FIXED it, nothing cited", ts=LATER)])
check("SUP-RED-3: an EARLIER backed close does NOT discharge a LATER unbacked one (ordering)",
      "sup-c" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

rc, v, _ = run([esc("sup-d"), close("sup-d", "FIXED it, nothing cited", ts=EARLIER),
                close("sup-d", f"REAL FIX LANDED: edited {PRESENT_FILE}", ts=LATER)], extra_env=WIDE)
check("SUP-GREEN: a LATER BACKED close on the same finding discharges the earlier unbacked one",
      "sup-d" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- DOT-PATH GREEN (panel wf_81328085-274, 1450-panel-findings-dropped): a close naming a
# dot-prefixed repo file must resolve that EXACT file. The old `.lstrip("./")` stripped every
# leading '.' and '/' character, so `.mcp.json` became `mcp.json` (absent everywhere) and a
# genuinely backed close read as names-absent-file; `.nostromo-review-agent/...` became `claude/...`.
DOT_FILE = ".mcp.json"
assert (HERE.parent / DOT_FILE).is_file(), f"dot-path fixture {DOT_FILE} missing from the repo root"
rc, v, _ = run([esc("dot-a"), close("dot-a", f"REAL FIX LANDED: edited {DOT_FILE} to close it")], extra_env=WIDE)
check("DOT-GREEN-1: fix-claim naming a dot-prefixed existing file is NOT flagged (backed)",
      "dot-a" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_kinds(v)}")
rc, v, _ = run([esc("dot-b"), close("dot-b", f"REAL FIX LANDED: edited ./{DOT_FILE} to close it")], extra_env=WIDE)
check("DOT-GREEN-2: a leading './' is still stripped (./.mcp.json resolves to .mcp.json)",
      "dot-b" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_kinds(v)}")

# --- C0b (adversary panel wf_c9afd330-240, reproduced live): "Fixed: … corrected, see
# MASTER_PLAN.md". The ledger files always exist, are untracked and are rewritten every tick, so
# they pass the exact-path arm AND the mtime-recency rule (C6). Planted fresh in the temp reports
# root, where the exact-path arm finds them — the live shape.
LEDGER = {"MASTER_PLAN.md": "# plan\n", "ORCHESTRATOR_STATUS.md": "# status\n"}
rc, v, _ = run([esc("c0-mp"), close("c0-mp", "Fixed: the claim was corrected, see MASTER_PLAN.md")],
               drop_files=LEDGER)
check("C0b-RED-1: fix-claim naming only MASTER_PLAN.md is flagged (names-only-ledger-file)",
      ("c0-mp", "names-only-ledger-file") in finding_kinds(v) and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, _ = run([esc("c0-os"), close("c0-os", "REAL FIX LANDED: corrected in ORCHESTRATOR_STATUS.md")],
               drop_files=LEDGER)
check("C0b-RED-2: fix-claim naming only ORCHESTRATOR_STATUS.md is flagged",
      "c0-os" in finding_names(v) and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
# GREEN control: a real, recent file cited beside the ledger file still backs (other files keep
# their rules).
rc, v, _ = run([esc("c0-real"), close("c0-real", "REAL FIX LANDED in fresh-evidence-c0.txt; see MASTER_PLAN.md")],
               drop_files=dict(LEDGER, **{"fresh-evidence-c0.txt": "evidence\n"}))
check("C0b-GREEN: a real recent file beside MASTER_PLAN.md still backs the close",
      "c0-real" not in finding_names(v) and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")


# --- C4: a malformed line is a close this gate cannot see -> VACUOUS(CANNOT-SEE), which the floor
# BLOCKS on. It used to be skipped silently, so the gate PASSed over whatever happened to parse.
def run_raw(text):
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d)
        (rep / "escalations.jsonl").write_text(text)
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=str(rep),
                   NOSTROMO_INSTRUMENTS_DIR=str(rep / "instruments"), **WIDE)
        r = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout


good = (json.dumps(esc("c4-ok")) + "\n"
        + json.dumps(close("c4-ok", f"REAL FIX LANDED: edited {PRESENT_FILE}")) + "\n")
bad_close = json.dumps(close("c4-bad", "FIXED it, trust me"))[:-1]   # missing its closing brace
rc, out = run_raw(good + bad_close + "\n")
check("C4-RED-1: a truncated close row makes the gate CANNOT-SEE (rc=2), naming the line",
      rc == 2 and "VACUOUS(CANNOT-SEE)" in out and "line 3" in out, f"rc={rc} out={out[:160]}")
rc, out = run_raw(good + "[1, 2, 3]\n")
check("C4-RED-2: a non-object JSON line is CANNOT-SEE too", rc == 2 and "VACUOUS(CANNOT-SEE)" in out,
      f"rc={rc} out={out[:160]}")
rc, out = run_raw(good)
check("C4-GREEN: the same log without the malformed line passes (rc=0)", rc == 0, f"rc={rc}")

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: RED + GREEN + exempt + supersession + non-vacuity + window "
      "+ strong/weak-laundering (#1) + content-not-basename backing (#3) "
      "+ no ledger-file backing (C0b) + malformed-line CANNOT-SEE (C4) all hold")
