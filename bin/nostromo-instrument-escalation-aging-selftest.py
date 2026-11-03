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
never form. This is the "close vocabulary the reader does not accept" defect that the verification
skill documents (WritingChecks.md) — a fix recorded in a vocabulary the reader rejects is invisible.

The test drives the REAL instrument as a subprocess against synthetic escalations logs in a
temp NOSTROMO_REPORTS_DIR, and asserts BOTH halves: a genuine disposition CLOSES its target
(so the check does not cry wolf) AND a genuinely-open row STILL ages (so the check has not
gone vacuous). Every NOSTROMO_* knob it (and close-without-fix, which it imports) reads is
scrubbed; the observer repo is a throwaway git repo and PR views come from a fixture file.

Run: python3 bin/nostromo-instrument-escalation-aging-selftest.py [--gate PATH]  (0 = pass).
  --gate PATH  run the arms against another copy of I10 (e.g. origin/main's, saved beside a
               copy of nostromo-instrument-lib.py) for a same-bytes before/after. The C5 arms
               are the ones that must FAIL there.
  --close PATH the same for nostromo-escalation-close.py (the T6-T10 arms).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import atexit, json, os, shutil, subprocess, sys, tempfile, pathlib, re
from datetime import datetime, timezone, timedelta

HERE = pathlib.Path(__file__).resolve().parent
I10 = (pathlib.Path(sys.argv[sys.argv.index("--gate") + 1]).resolve() if "--gate" in sys.argv
       else HERE / "nostromo-instrument-escalation-aging.py")
OLD = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()   # well past the 4h base
SCRUB = ("NOSTROMO_EXECUTION_REPO", "NOSTROMO_I7_BRANCH_INCLUDE", "NOSTROMO_I7_ALSO_AUDIT",
         "NOSTROMO_MASTER_PLAN", "NOSTROMO_REPO_ROOT", "NOSTROMO_I8_PR_JSON", "NOSTROMO_I8_PR_ALLOW",
         "NOSTROMO_REPORTS_DIR", "NOSTROMO_INSTRUMENTS_DIR", "NOSTROMO_CONTROLLER_REPORTS",
         "NOSTROMO_ESCALATION_AGE_H", "NOSTROMO_I10_BACKING_SINCE", "NOSTROMO_I8_LINK_SINCE")
# The arms written before C0/C1 (adversary panel wf_0139ed28-138) pin the rules a close stamped
# BEFORE those cutoffs is judged by. Their closes are stamped "now", so they run with both cutoffs
# moved into the far future (LEGACY). The C0 arms run with NO override: the gate's real defaults.
LEGACY = {"NOSTROMO_I10_BACKING_SINCE": "2999-01-01T00:00:00+00:00",
          "NOSTROMO_I8_LINK_SINCE": "2999-01-01T00:00:00+00:00"}

# A throwaway observer repo: close-without-fix (which I10 asks whether a same-write `resolved`
# close is backed, C5c) reads its origin to tell an observer PR from a peer programme's.
FIXDIR = pathlib.Path(tempfile.mkdtemp(prefix=f"i10-selftest-{os.environ.get('USER', 'u')}-"))
atexit.register(shutil.rmtree, str(FIXDIR), True)
OBS = FIXDIR / "observer"
OBS.mkdir()
for _args in (["init", "-q"], ["remote", "add", "origin", "https://github.com/test/observer.git"]):
    subprocess.run(["git", "-C", str(OBS), *_args], check=True, capture_output=True)
PRS = {}   # PR-view fixture (NOSTROMO_I8_PR_JSON); filled by the C5c arms
PLAN = FIXDIR / "MASTER_PLAN.md"   # the OD-<n> ids an operator_gated close may cite
PLAN.write_text("# MASTER_PLAN (fixture)\n- OD-07: defer the soak to the next plan (escalation c4-named).\n"
                "- **OD-08 — [CLOSED 09-27] nothing for the operator** (escalation c4-closed).\n"
                "Prose that mentions OD-09 without defining it.\n")


def run(rows, verdict=None, legacy=True):
    """Write rows to a temp escalations.jsonl, run I10 against it, return (exit, aged_names).
    aged_names is lowercased: a finding's `--match` keeps the row's own case, and comparing a
    lowercase name against it made arm B pass whether or not its row was closed.
    verdict: if a dict, receives {"stdout": ..., "json": <verdict file>}."""
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "escalations.jsonl"
        p.write_text("".join(json.dumps(r) + "\n" for r in rows))
        prj = pathlib.Path(d) / "prs.json"
        prj.write_text(json.dumps(PRS))
        env = {k: v for k, v in os.environ.items() if k not in SCRUB}
        env.update(NOSTROMO_REPORTS_DIR=d, NOSTROMO_REPO_ROOT=str(OBS), NOSTROMO_I8_PR_JSON=str(prj),
                   NOSTROMO_MASTER_PLAN=str(PLAN))
        if legacy:
            env.update(LEGACY)
        r = subprocess.run([sys.executable, str(I10)], capture_output=True, text=True, env=env)
        LAST.update(rc=r.returncode, out=r.stdout, err=r.stderr)
        aged = {a.lower() for a in re.findall(r"--match '([^']*)' --state", r.stdout)}
        if verdict is not None:
            verdict["stdout"] = r.stdout
            try:
                verdict["json"] = json.loads((pathlib.Path(d) / "instruments" / "escalation-aging.json").read_text())
            except Exception:
                verdict["json"] = {}
        return r.returncode, aged


FAILS = []
LAST: dict = {}   # the most recent gate run, printed with any FAIL so a failure is diagnosable


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)
        print(f"     last gate run: rc={LAST.get('rc')} stdout={str(LAST.get('out', ''))[:300]!r} "
              f"stderr={str(LAST.get('err', ''))[-400:]!r}")


def esc(reason, label="w1"):
    return {"ts": OLD, "pane_id": "p", "label": label, "reason": reason, "screen_excerpt": "x"}


def resolution(ref, disposition="resolved", evidence="fixed by PR #1 (abc123)"):
    return {"kind": "resolution", "ts": datetime.now(timezone.utc).isoformat(),
            "ref": ref, "resolved_by": "orchestrator", "disposition": disposition, "evidence": evidence}


# A — a lowercase-ref disposition CLOSES its target (the base case that broke live).
rc, aged = run([esc("foo"), resolution("foo")])
check("A: kind:resolution/ref/disposition closes a lowercase-ref escalation", "foo" not in aged)

# B — an UPPERCASE ref closes too (the case-mismatch regression: _key lowercases, ref did not).
#     Since C5 a superseded close names the escalation that replaces it, so B's fixture carries one.
rc, aged = run([esc("BAR_UPPER"), esc("bar_other", label="w2"),
                resolution("BAR_UPPER", "superseded",
                           evidence="superseded by bar_other, which carries the same defect with fresher evidence")])
check("B: an uppercase ref is closed (case-insensitive index vs lowercased key)",
      "bar_upper" not in aged and "bar_other" in aged)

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
#     It is a DECISION close, so since C5 its evidence must say why in >= 40 characters, and it
#     must cite the operator decision (an OD-<n> MASTER_PLAN.md carries) it leans on.
rc, aged = run([esc("corge"), resolution("corge", "operator_gated",
                                         evidence="operator deferred this to the next plan (OD-07) in /blockers")])
check("F: operator_gated disposition closes (on-record operator deferral)", "corge" not in aged)
rc, aged = run([esc("corge2"), resolution("corge2", "operator_gated",
                                          evidence="operator deferred this to the next plan in /blockers today")])
check("F2: an operator_gated disposition citing no OD-<n> on record does NOT close", "corge2" in aged and rc == 1)
rc, aged = run([esc("corge3"), resolution("corge3", "operator_gated",
                                          evidence="operator deferred this to the next plan (OD-99) in /blockers")])
check("F3: an operator_gated disposition citing an OD id MASTER_PLAN lacks does NOT close", "corge3" in aged and rc == 1)
def _c4esc(reason, esc_id):
    return {"ts": OLD, "pane_id": "p", "label": "w1", "reason": reason, "id": esc_id, "screen_excerpt": "x"}


# panele159:C4 — the OD must be DEFINED, still OPEN, and (for an id-bearing escalation) its line must
# name that escalation. RED arms first, then the GREEN twin.
rc, aged = run([_c4esc("c4-closed-r", "c4-closed"), resolution("c4-closed", "operator_gated",
                evidence="operator deferred this to the next plan (OD-08) in /blockers today")])
check("F4: an operator_gated close citing a CLOSED OD does NOT close (panele159:C4)", "c4-closed" in " ".join(aged) and rc == 1)
rc, aged = run([_c4esc("c4-other-r", "c4-other"), resolution("c4-other", "operator_gated",
                evidence="operator deferred this to the next plan (OD-07) in /blockers today")])
check("F5: an operator_gated close citing an OD whose line does not name the escalation does NOT close",
      "c4-other" in " ".join(aged) and rc == 1)
rc, aged = run([_c4esc("c4-prose-r", "c4-prose"), resolution("c4-prose", "operator_gated",
                evidence="operator deferred this to the next plan (OD-09) in /blockers today")])
check("F6: an operator_gated close citing an OD the plan only mentions (no definition line) does NOT close",
      "c4-prose" in " ".join(aged) and rc == 1)
rc, aged = run([_c4esc("c4-named-r", "c4-named"), resolution("c4-named", "operator_gated",
                evidence="operator deferred this to the next plan (OD-07) in /blockers today")])
check("F7: GREEN twin: an open OD whose line names the escalation closes it", "c4-named" not in " ".join(aged))

# G — `resolved_by` must NOT be mistaken for the pointer (it starts 'resol'): a disposition
#     whose ref is present must close by REF, never by the author value.
rc, aged = run([esc("grault"), resolution("grault", "resolved")])
check("G: ref wins over the resolved_by authorship field", "grault" not in aged)

# --- Re-file / undateable cases (adversary panel wf_2095d21d-bd5 C3, 2026-09-23) ------------
# Only the NEWEST open row of a (label, reason) kind is aged; before this fix it was aged
# from ITS OWN ts, so re-filing an unresolved condition every tick reset the clock forever.


def esc_at(reason, hours_ago, label="w1", **extra):
    ts = (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    return {"ts": ts, "pane_id": "p", "label": label, "reason": reason, "screen_excerpt": "x", **extra}


# H — re-filing does NOT reset the clock: first filed 48h ago, re-filed 10 min ago → still aged.
rc, aged = run([esc_at("refiled", 48), esc_at("refiled", 0.17)])
check("H: a condition re-filed 10 min ago but first filed 48h ago still ages (streak start)",
      "refiled" in aged and rc == 1)

# I — a re-file AFTER a close reopens the condition (the stand-down pairing ignored ordering,
#     so one old `resolved:<reason>` row silently closed every later re-file of that reason).
# (The close carries a reason so the arm keeps testing ORDERING once its 49h-old ts falls after
#  LEGACY_CLOSE_CUTOFF — a reason-less legacy close stops counting then, which is Q's subject.)
rc, aged = run([esc_at("reopened", 50),
                {"ts": (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat(),
                 "label": "resolution", "reason": "resolved:reopened",
                 "close_reason": "fixed by PR #1 (abc1234), verified"},
                esc_at("reopened", 30)])
check("I: a re-file after its stand-down reopens and ages from the re-file", "reopened" in aged)

# J — an OPEN row with no parseable ts cannot be proven young → it is a finding (fail closed),
#     not silently skipped; a dated row is present so the file is not vacuous.
rc, aged = run([esc_at("dated_young", 0.1),
                {"pane_id": "p", "label": "w1", "reason": "undateable_open", "screen_excerpt": "x"}])
check("J: an open undateable escalation is reported, never silently passed", "undateable_open" in aged)

# K — control (the fix must not over-age): a streak whose FIRST instance is young stays young.
rc, aged = run([esc_at("young_streak", 0.3), esc_at("young_streak", 0.05)])
check("K: a young streak (first filed 18 min ago) is not aged", "young_streak" not in aged)

# L — control: a streak CLOSED in between restarts from the re-file (only the post-close part counts).
rc, aged = run([esc_at("closed_then_young", 50),
                {"ts": (datetime.now(timezone.utc) - timedelta(hours=49)).isoformat(),
                 "label": "resolution", "reason": "resolved:closed_then_young",
                 "close_reason": "fixed by PR #1 (abc1234), verified"},
                esc_at("closed_then_young", 0.2)])
check("L: a re-file 12 min after an old close is young (the closed streak does not count)",
      "closed_then_young" not in aged)

# M — severity 'blocker' is a critical (1h), not the 4h medium fallback (panel wf_38331e09-051 C2/F6):
#     a blocker open 3h must be aged; the control 'med' row open 3h must not be.
rc, aged = run([esc_at("blocker_3h", 3, severity="blocker"), esc_at("med_3h", 3, severity="med", label="w2")])
check("M: a 'blocker' open 3h is aged like a critical", "blocker_3h" in aged)
check("M: control - a 'med' open 3h is not aged", "med_3h" not in aged)

# --- Negated / descriptive marker words in a RE-FILE (adversary panel wf_aba10f2a-2e0 L2F3) -----
# A later same-kind row's free text containing "resolved/cleared/closed" used to CLOSE the older
# rows of its own open streak, so the streak restarted at the re-file. The panel's fixtures: a
# critical first filed 3h ago, re-filed 9 min ago, must FAIL (rc=1) whatever words the re-file
# uses to describe the still-open problem.
for tag, excerpt in (("benign_word", "port 443 still closed"),
                     ("negated", "still NOT resolved; lock not cleared"),
                     # panel wf_c9afd330-240 C3's exact re-file text (the peer path is structured
                     # since #748, so this arm pins it rather than reproducing a live defect)
                     ("c3_panel", "still open, not resolved yet - waiting on E-1's comment PR"),
                     ("plain", "all panes still dead")):
    rc, aged = run([esc_at(f"refile_{tag}", 3, severity="critical", screen_excerpt=excerpt),
                    esc_at(f"refile_{tag}", 0.15, severity="critical", screen_excerpt=excerpt)])
    check(f"N: critical re-filed 9 min ago saying {excerpt!r} still ages from 3h (rc=1)",
          f"refile_{tag}" in aged and rc == 1)

# O — the other half: a later same-kind row that STRUCTURALLY closes (truthy resolution field,
#     or the close CLI's `state`) still closes the kind — the fix must not make closure impossible.
rc, aged = run([esc_at("struct_close_field", 3, severity="critical"),
                esc_at("struct_close_field", 0.15, severity="critical",
                       resolution="fixed by #748 (abc1234)")])
check("O: a same-kind row with a truthy resolution field closes the kind", "struct_close_field" not in aged)
rc, aged = run([esc_at("struct_close_state", 3, severity="critical"),
                esc_at("struct_close_state", 0.15, severity="critical", state="resolved",
                       close_reason="fixed by #748")])
check("O: a same-kind row with state=resolved closes the kind", "struct_close_state" not in aged)
# ...and the closing row does not then age as an open escalation of its own (it was filed 3h
#     after the original, so as an open critical it would be past the 1h threshold).
rc, aged = run([esc_at("struct_self", 6, severity="critical"),
                esc_at("struct_self", 3, severity="critical", resolution="fixed by #748 (abc1234)")])
check("O: the structured close row does not itself age as open", "struct_self" not in aged and rc == 0)
# ...but a FIRST row born already-resolved still ages (panel wyuo24d2m born-resolved guard).
rc, aged = run([esc_at("born_fixed_row", 3, severity="critical", resolution="fixed")])
check("O: a born-resolved first row (no earlier row to close) still ages", "born_fixed_row" in aged)
# ...and a structured field saying it is NOT resolved does not close it.
rc, aged = run([esc_at("struct_open", 3, severity="critical"),
                esc_at("struct_open", 0.15, severity="critical", resolution="unresolved")])
check("O: resolution='unresolved' does not close the kind", "struct_open" in aged and rc == 1)


# --- Malformed rows + reason-less legacy closes (adversary panel wf_38331e09-051 C2 F2/F4) ---
def run_raw(text):
    """Like run(), but writes RAW text so a malformed line can be planted."""
    with tempfile.TemporaryDirectory() as d:
        p = pathlib.Path(d) / "escalations.jsonl"
        p.write_text(text)
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=d, **LEGACY)
        r = subprocess.run([sys.executable, str(I10)], capture_output=True, text=True, env=env)
        return r.returncode, r.stdout


crit3 = json.dumps(esc_at("malformed_neighbour", 3, severity="critical"))
# P1 — the ONLY row is a truncated critical: it used to read VACUOUS (rc=2, never blocks).
rc, out = run_raw(crit3[:-1] + "\n")
check("P: a lone malformed critical row is reported fail-closed (rc=1), not VACUOUS",
      rc == 1 and "malformed line 1" in out)
# P2 — a malformed row among well-formed CLOSED rows used to vanish under a PASS.
ok_open = esc_at("fine_row", 3, severity="critical")
ok_close = {"ts": esc_at("x", 0.1)["ts"], "label": "resolution", "reason": "resolved:fine_row",
            "close_reason": "fixed by PR #1 (abc123)"}
rc, out = run_raw(json.dumps(ok_open) + "\n" + json.dumps(ok_close) + "\n" + crit3[:-1] + "\n")
check("P: a malformed row among closed rows is reported (rc=1), not dropped", rc == 1 and "malformed line 3" in out)
# P3 — a non-object JSON line (an array) is malformed too.
rc, out = run_raw("[1, 2, 3]\n")
check("P: a non-object JSON line is reported as malformed", rc == 1 and "malformed line 1" in out)
# P4 — control: the same file WITHOUT the malformed line passes.
rc, out = run_raw(json.dumps(ok_open) + "\n" + json.dumps(ok_close) + "\n")
check("P: control - the same file without the malformed line passes (rc=0)", rc == 0)

# Q1 — a NEW (post-cutoff) legacy close with no reason closes nothing.
q_open = esc_at("legacy_noreason", 3, severity="critical")
q_close = {"ts": esc_at("x", 0)["ts"], "label": "resolution", "reason": "resolved:legacy_noreason"}  # now: after the cutoff
rc, aged = run([q_open, q_close])
check("Q: a post-cutoff legacy resolved:<x> close with NO reason closes nothing", "legacy_noreason" in aged and rc == 1)
# Q2 — the same legacy close WITH a reason closes it.
rc, aged = run([esc_at("legacy_reasoned", 3, severity="critical"),
                dict(q_close, reason="resolved:legacy_reasoned", close_reason="fixed by PR #1 (abc123)")])
check("Q: a legacy close that says why still closes", "legacy_reasoned" not in aged)
# Q3 — history is kept: a reason-less legacy close written BEFORE the cutoff still closes.
old_open = {"ts": "2026-09-19T01:00:00+00:00", "label": "w1", "reason": "legacy_history", "severity": "critical"}
old_close = {"ts": "2026-09-19T02:00:00+00:00", "label": "resolution", "reason": "resolved:legacy_history"}
rc, aged = run([old_open, old_close])
check("Q: a pre-cutoff reason-less legacy close is still honoured (history kept)", "legacy_history" not in aged)

# --- R: NEGATION in free text (adversary panel wf_c9afd330-240 C3). The one path where free text
#     still decides a verdict is the closure-MARKER test: a row that carries a pointer field and a
#     "resolved/cleared/closed" word is treated as a closure and never aged. `\b` guarded only
#     `unresolved`, so a row saying "not resolved" was a closure marker and vanished.
NOW_TS = datetime.now(timezone.utc).isoformat()
for tag, excerpt in (("not_resolved", "still open, not resolved yet"),
                     ("not_yet_resolved", "not yet resolved"),
                     ("unresolved", "unresolved, waiting on E-1"),
                     ("not_closed", "ticket not closed"),
                     ("not_cleared", "lock not cleared"),
                     ("not_yet_cleared", "not yet cleared"),
                     ("no_longer", "no longer considered closed, it is open again")):
    rc, aged = run([esc_at(f"neg_{tag}", 3, severity="critical", resolves="some-other-kind",
                           screen_excerpt=excerpt)])
    check(f"R: a pointer row saying {excerpt!r} is NOT a closure marker and ages (rc=1)",
          f"neg_{tag}" in aged and rc == 1)
# ...controls: an un-negated marker still makes the row a closure marker (never aged), including
#    one after a negation in an EARLIER sub-clause.
for tag, excerpt in (("plain", "resolved: fix merged in #7921"),
                     ("after_clause", "not a blocker; resolved by #7921")):
    rc, aged = run([esc_at(f"pos_{tag}", 3, severity="critical", resolves="some-other-kind",
                           screen_excerpt=excerpt)])
    check(f"R: control - a pointer row saying {excerpt!r} is still a closure marker", f"pos_{tag}" not in aged)

# --- S: the say-WHY bar, layered on #752 (adversary panel wf_c9afd330-240 C0). After
#     LEGACY_CLOSE_CUTOFF a reason must meet the close CLI's own bar (>= 10 chars), not merely be
#     non-empty, and the peer path must apply the rule too.
rc, aged = run([esc_at("legacy_short", 3, severity="critical"),
                {"ts": NOW_TS, "label": "resolution", "reason": "resolved:legacy_short", "close_reason": "done"}])
check("S: a post-cutoff legacy close with a 4-char reason closes nothing", "legacy_short" in aged and rc == 1)
rc, aged = run([esc_at("explicit_short", 3, severity="critical"),
                {"ts": NOW_TS, "label": "resolution", "reason": "resolved:explicit_short",
                 "closes": "explicit_short", "state": "resolved", "close_reason": "ok"}])
check("S: a post-cutoff explicit close with a 2-char reason closes nothing", "explicit_short" in aged and rc == 1)
rc, aged = run([esc_at("peer_noreason", 3, severity="critical"),
                esc_at("peer_noreason", 0.15, severity="critical", state="resolved")])
check("S: a same-kind re-file with state=resolved and NO reason does not close the kind",
      "peer_noreason" in aged and rc == 1)
rc, aged = run([esc_at("peer_reason", 3, severity="critical"),
                esc_at("peer_reason", 0.15, severity="critical", state="resolved",
                       close_reason="fixed by #748, verified on main")])
check("S: control - the same re-file WITH a reason closes the kind", "peer_reason" not in aged and rc == 0)

# --- T: id-bearing escalations close only by their own id (adversary panel wf_bea2ab96-315 C7).
#     Before the fix a close naming the shared reason "outage" retired every outage row of any
#     label, and a close naming an id matched nothing. PRE is before ID_CLOSE_CUTOFF (history).
PRE_TS = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc).isoformat()
def id_close(target, ts=None, reason_text="fixed by #761, verified on origin/main"):
    return {"ts": ts or NOW_TS, "label": "resolution", "reason": f"resolved:{target}",
            "closes": target, "state": "resolved", "close_reason": reason_text}
a = esc_at("outage", 3, label="fleet", severity="critical", id="out-a")
b = esc_at("outage", 3, label="xo", severity="critical", id="out-b")
rc, aged = run([a, b, id_close("out-a")])
check("T1: closing one outage by its id leaves the other outage open", "out-b" in aged and "out-a" not in aged and rc == 1)
rc, aged = run([a, b, id_close("out-a"), id_close("out-b")])
check("T2: control - closing both by id clears the gate", not aged and rc == 0)
rc, aged = run([a, b, id_close("outage")])
check("T3: a post-cutoff close naming the shared reason closes NEITHER id-bearing row", {"out-a", "out-b"} <= aged and rc == 1)
# Absolute filing time before PRE_TS: a relative "30 h ago" drifted past the fixed close time, so the
# close came to predate its escalation and the case failed on the fixture, not the gate (tick0026).
OLD_A = {**esc_at("outage", 0, label="fleet", severity="critical", id="old-a"),
         "ts": datetime(2026, 9, 22, 12, 0, 0, tzinfo=timezone.utc).isoformat()}
rc, aged = run([OLD_A, id_close("outage", ts=PRE_TS)])
check("T4: history - a pre-cutoff reason close still closes an older id-bearing row", "old-a" not in aged)
rc, aged = run([esc_at("xo_fault", 3, label="xo", severity="high", id="xf-1"),
                esc_at("xo_fault", 0.1, label="xo", severity="high", id="xf-2", state="resolved",
                       close_reason="fixed by #761, verified on origin/main")])
check("T5: a structured re-file with a DIFFERENT id does not close a same-kind escalation", "xf-1" in aged and rc == 1)

# T7 - a row whose id IS its reason: a close naming that string names the id, so it closes the row.
#      Before, ID_CLOSE_CUTOFF filed that close as a shared-reason close, and nothing (not even the
#      finding's own `--match <id>` remedy) could ever close such a row.
rc, aged = run([esc_at("same-id", 3, severity="critical", id="same-id"), id_close("same-id")])
check("T7: a close naming the id of a row whose id equals its reason closes it", "same-id" not in aged and rc == 0)

# T6 - the close CLI refuses a shared-reason match on id-bearing rows and accepts the id.
CLOSE = (pathlib.Path(sys.argv[sys.argv.index("--close") + 1]).resolve() if "--close" in sys.argv
         else HERE / "nostromo-escalation-close.py")   # --close PATH: another copy of the CLI
with tempfile.TemporaryDirectory() as d:
    p6 = pathlib.Path(d) / "escalations.jsonl"
    p6.write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n")
    base = [sys.executable, str(CLOSE), "--state", "resolved", "--reason", "fixed by #761, verified", "--file", str(p6)]
    r1 = subprocess.run(base + ["--match", "outage"], capture_output=True, text=True)
    r2 = subprocess.run(base + ["--match", "out-a"], capture_output=True, text=True)
    rows = [json.loads(x) for x in p6.read_text().splitlines() if x.strip()]
    check("T6: close CLI refuses --match on a shared reason of id-bearing rows (exit 2)", r1.returncode == 2)
    check("T6: close CLI closes exactly one row by id", r2.returncode == 0 and rows[-1].get("closes") == "out-a" and rows[-1].get("closes_n") == 1)

# T8-T10 - the close CLI refuses a decision close escalation-aging would not honour (C5), so the
#          writer learns it at write time; and it still writes the ones the gate honours.
with tempfile.TemporaryDirectory() as d:
    p8 = pathlib.Path(d) / "escalations.jsonl"
    fresh = esc_at("outage", 1 / 60, label="xo", severity="critical", id="out-fresh")   # filed 1 min ago
    p8.write_text("".join(json.dumps(r) + "\n" for r in (a, b, fresh)))

    def cli(match, state, why):
        before = p8.read_text()
        r = subprocess.run([sys.executable, str(CLOSE), "--file", str(p8), "--match", match,
                            "--state", state, "--reason", why], capture_output=True, text=True)
        return r.returncode, p8.read_text() != before, r.stdout

    rc8, wrote, _ = cli("out-a", "stood_down", "stood down, not ours")
    check("T8: close CLI refuses a stood_down reason under 40 chars (exit 2, nothing written)", rc8 == 2 and not wrote)
    rc8, wrote, _ = cli("out-a", "superseded", "superseded: a newer finding covers all of this one")
    check("T9: close CLI refuses a superseded close that names no other escalation", rc8 == 2 and not wrote)
    rc8, wrote, _ = cli("out-a", "superseded", "superseded by out-b, which carries the same outage with fresher evidence")
    check("T9: close CLI writes a superseded close that names another existing escalation", rc8 == 0 and wrote)
    rc8, wrote, _ = cli("out-fresh", "stood_down", "the lane owner confirmed it duplicated the cap stall on record")
    check("T10: close CLI refuses a stood_down close 1 min after filing (a same-write)", rc8 == 2 and not wrote)
    rc8, wrote, out8 = cli("out-fresh", "resolved", "fixed in #7001, merged before this was filed")
    check("T10: a resolved close that soon is written, with a NOTE that it must be backed",
          rc8 == 0 and wrote and "NOTE:" in out8)

# C6 (adversary panel wf_8b4b380d-fc0): severity is normalised and never defaults to the 4 h tier.
def aged_at(hours, **extra):
    row = {"ts": (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(), "pane_id": "p",
           "label": "w1", "id": f"sev-{hours}-{len(extra)}-{sorted(extra.items())}", "screen_excerpt": "x"}
    row.update(extra)
    return run([row])[0]
check("C6: 'P0' is critical — open 1.5 h -> aged (FAIL)", aged_at(1.5, severity="P0", reason="r1") == 1)
check("C6: 'CRITICAL!' is critical — open 1.5 h -> aged", aged_at(1.5, severity="CRITICAL!", reason="r2") == 1)
check("C6: no field, prose 'severity=critical' -> critical — open 1.5 h -> aged",
      aged_at(1.5, reason="panel says severity=critical here") == 1)
check("C6: no severity at all -> HIGH (2 h), not med — open 3 h -> aged",
      aged_at(3, reason="no severity stated") == 1)
check("C6: no severity at all — open 1 h -> not yet aged", aged_at(1, reason="no severity stated") == 0)
check("C6: explicit 'minor' keeps its 8 h grace — open 3 h -> not aged", aged_at(3, severity="minor", reason="r3") == 0)

# ============================================================================================
# C5 (adversary panel wf_8b4b380d-fc0): the escalation path could be satisfied by one sentence.
# Every RED arm is a close origin/main HONOURED — so each FAILS against origin/main's I10.
# ============================================================================================
def c5_close(target, why, state, hours_ago=None):
    """The close CLI's own shape, stamped `hours_ago` (default: now)."""
    ts = NOW_TS if hours_ago is None else (datetime.now(timezone.utc) - timedelta(hours=hours_ago)).isoformat()
    return {"ts": ts, "label": "resolution", "reason": f"resolved:{target}", "closes": target,
            "state": state, "close_reason": why}


WHY40 = "the lane owner confirmed it duplicated the cap stall already on record"   # >= 40 chars
MIN1 = 3 - 1 / 60      # one minute after a row filed 3 h ago
MIN10 = 3 - 10 / 60    # ten minutes after it

# C5a — a decision close says why in >= 40 characters (>= 10 is enough only for `resolved`).
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-short"),
                c5_close("c5-short", "stood down, not ours", "stood_down")])
check("C5a-RED-1: a stood_down close whose reason is 20 chars (>= 10, < 40) is NOT honoured",
      "c5-short" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c5-long"),
                c5_close("c5-long", WHY40, "stood_down")])
check("C5a-GREEN-1: the same stood_down close with a 40+ char reason closes it", "c5-long" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-res10"),
                c5_close("c5-res10", "fixed in #1 on main", "resolved")])
check("C5a-GREEN-2: control - a RESOLVED close still needs only 10 chars", "c5-res10" not in aged and rc == 0)

# C5a — a superseded close names ANOTHER escalation that exists in this log.
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-sup-none"),
                c5_close("c5-sup-none", "superseded: the newer finding covers this, see the panel thread", "superseded")])
check("C5a-RED-2: a superseded close that names no escalation is NOT honoured", "c5-sup-none" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-sup-ghost"),
                c5_close("c5-sup-ghost", "superseded by c5-no-such-escalation, which covers the same defect", "superseded")])
check("C5a-RED-3: a superseded close naming an id that is NOT in the log is NOT honoured",
      "c5-sup-ghost" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-sup-self"),
                c5_close("c5-sup-self", "superseded by c5-sup-self; this reason is long enough for forty", "superseded")])
check("C5a-RED-4: a superseded close naming only ITSELF is NOT honoured", "c5-sup-self" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-sup-old"),
                esc_at("over_claim", 0.2, severity="critical", id="c5-sup-new"),
                c5_close("c5-sup-old", "superseded by c5-sup-new, which re-files the defect with current evidence",
                         "superseded")])
check("C5a-GREEN-3: a superseded close naming another existing escalation id closes it",
      "c5-sup-old" not in aged and rc == 0)

# panel5b3c:C0 / panelfad1:C8 — a superseded close must name an escalation that is still OPEN.
# Before the fix, superseding into an umbrella that was itself already closed was honoured, so the
# condition stopped blocking with nothing left carrying it.
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0s-old"),
                esc_at("over_claim", 3, severity="high", id="c0s-umb"),
                c5_close("c0s-umb", WHY40, "stood_down", hours_ago=MIN10),
                c5_close("c0s-old", "superseded by c0s-umb, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=MIN10)])
check("C0S-RED-1: a superseded close naming an escalation that is already CLOSED is NOT honoured",
      "c0s-old" in aged and "c0s-umb" not in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0s-old2"),
                esc_at("over_claim", 0.2, severity="critical", id="c0s-umb2"),
                c5_close("c0s-old2", "superseded by c0s-umb2, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=MIN10)])
check("C0S-GREEN-1: the same close naming an escalation that is still OPEN closes it",
      "c0s-old2" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0s-a"),
                esc_at("over_claim", 3, severity="critical", id="c0s-b"),
                c5_close("c0s-a", "superseded by c0s-b, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=MIN10),
                c5_close("c0s-b", "superseded by c0s-a, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=MIN10)])
check("C0S-RED-2: two escalations superseding each other do not both close", rc == 1 and ("c0s-a" in aged or "c0s-b" in aged))

# The umbrella's openness is judged at the time of the superseded close, not now. Before this, the
# correct sequence (supersede a child into an open umbrella, then fix the umbrella) reopened the
# child the moment the umbrella was resolved.
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c0t-child"),
                esc_at("over_claim", 3, severity="high", id="c0t-umb"),
                c5_close("c0t-child", "superseded by c0t-umb, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=2),
                c5_close("c0t-umb", WHY40, "stood_down", hours_ago=1)])
check("C0S-GREEN-2: a supersede into an umbrella that was open then and closed LATER stays honoured",
      "c0t-child" not in aged and "c0t-umb" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c0t-child2"),
                esc_at("over_claim", 3, severity="high", id="c0t-umb2"),
                c5_close("c0t-umb2", WHY40, "stood_down", hours_ago=2),
                c5_close("c0t-child2", "superseded by c0t-umb2, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=1)])
check("C0S-RED-3: a supersede written after its umbrella was already closed is NOT honoured",
      "c0t-child2" in aged and rc == 1)

# panel8547:C1 — a superseded close is honoured only into an open escalation of the SAME OR HIGHER
# severity. Before the fix a critical left the gate in two legal writes: supersede it into an open
# minor, then stand the minor down (legal for a non-critical). Closes here are stamped now, after
# SUPERSEDE_SEVERITY_RULES_SINCE.
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c1s-crit"),
                esc_at("over_claim", 3, severity="minor", id="c1s-minor"),
                c5_close("c1s-crit", "superseded by c1s-minor, which carries the same defect with fresher evidence",
                         "superseded", hours_ago=0.02),
                c5_close("c1s-minor", WHY40, "stood_down", hours_ago=0.01)])
check("C1S-RED-1: critical superseded into an open minor, minor stood down -> the critical still ages",
      "c1s-crit" in aged and "c1s-minor" not in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c1s-crit2"),
                esc_at("over_claim", 0.2, severity="minor", id="c1s-minor2"),
                c5_close("c1s-crit2", "superseded by c1s-minor2, which carries the same defect with fresher evidence",
                         "superseded")])
check("C1S-RED-2: critical superseded into a still-open minor is NOT honoured",
      "c1s-crit2" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c1s-high"),
                esc_at("over_claim", 0.2, severity="med", id="c1s-med"),
                c5_close("c1s-high", "superseded by c1s-med, which carries the same defect with fresher evidence",
                         "superseded")])
check("C1S-RED-3: high superseded into an open med is NOT honoured (any lower tier, not only minor)",
      "c1s-high" in aged and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c1s-crit3"),
                esc_at("over_claim", 0.2, severity="critical", id="c1s-crit3u"),
                c5_close("c1s-crit3", "superseded by c1s-crit3u, which carries the same defect with fresher evidence",
                         "superseded")])
check("C1S-GREEN-1: critical superseded into an open critical is honoured",
      "c1s-crit3" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="med", id="c1s-med2"),
                esc_at("over_claim", 0.2, severity="high", id="c1s-high2"),
                c5_close("c1s-med2", "superseded by c1s-high2, which carries the same defect with fresher evidence",
                         "superseded")])
check("C1S-GREEN-2: med superseded into an open HIGHER tier (high) is honoured",
      "c1s-med2" not in aged and rc == 0)
# Absolute filing times before the 19:0x closes below (a relative "30 h ago" drifted past them; tick0026).
_C1S_TS = datetime(2026, 9, 23, 12, 0, 0, tzinfo=timezone.utc).isoformat()
rc, aged = run([{**esc_at("over_claim", 0, severity="critical", id="c1s-hist"), "ts": _C1S_TS},
                {**esc_at("over_claim", 0, severity="minor", id="c1s-histu"), "ts": _C1S_TS},
                {**c5_close("c1s-hist", "superseded by c1s-histu, which carries the same defect with fresher evidence",
                            "superseded"), "ts": "2026-09-24T19:00:00+00:00"},
                {**c5_close("c1s-histu", WHY40, "stood_down"), "ts": "2026-09-24T19:05:00+00:00"}])
check("C1S-HISTORY: a critical-into-minor supersede written before the rule instant is kept",
      "c1s-hist" not in aged and rc == 0)

# C5c — filing and closing in one write: the gate never saw the escalation open.
v = {}
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c5-sw"),
                c5_close("c5-sw", WHY40, "stood_down", hours_ago=MIN1)], verdict=v)
check("C5c-RED-1: a stood_down close stamped 1 min after filing is NOT honoured", "c5-sw" in aged and rc == 1)
fnd = [f for f in v.get("json", {}).get("findings", []) if "'c5-sw'" in f.get("close_with", "")]
check("C5c-REPORT-1: the finding names the un-honoured close and the rule it failed",
      bool(fnd) and any(u.get("rule") == "same-write-decision-close" for u in fnd[0].get("unhonoured_closes", [])))
check("C5c-REPORT-2: stdout prints NOT HONOURED and the verdict line counts it",
      "NOT HONOURED [same-write-decision-close]" in v.get("stdout", "")
      and "close(s) NOT honoured" in v.get("stdout", ""))
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c5-sw10"),
                c5_close("c5-sw10", WHY40, "stood_down", hours_ago=MIN10)])
check("C5c-GREEN-1: the same stood_down close stamped 10 min after filing closes it",
      "c5-sw10" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-swr"),
                c5_close("c5-swr", "fixed it by hand on the box, verified live", "resolved", hours_ago=MIN1)])
check("C5c-RED-2: a RESOLVED close 1 min after filing with nothing backing it is NOT honoured",
      "c5-swr" in aged and rc == 1)
PRS["7001"] = {"state": "MERGED", "headRefName": "prd-fix",
               "mergedAt": (datetime.now(timezone.utc) - timedelta(hours=3, minutes=2)).isoformat()}
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-swb"),
                c5_close("c5-swb", "fixed in #7001, merged just before this was filed", "resolved", hours_ago=MIN1)])
check("C5c-GREEN-2: a RESOLVED close 1 min after filing that close-without-fix finds BACKED closes it",
      "c5-swb" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c5-peer"),
                esc_at("over_claim", MIN1, severity="critical", id="c5-peer", state="stood_down", close_reason=WHY40)])
check("C5c-RED-3: a same-kind re-file carrying state=stood_down 1 min after filing is NOT honoured",
      "c5-peer" in aged and rc == 1)

# panelabae:C8 - an escalation's open streak holds only rows of the SAME escalation. A new id of a
# shared (label, reason) kind must not inherit an older, different escalation's age.
rc, aged = run([esc_at("xo_fault", 5, severity="minor", id="c8-old-minor"),
                esc_at("xo_fault", 0.1, severity="high", id="c8-new-high")])
check("C8-abae-GREEN: a new high id 6 min old is not aged by an older minor of another id",
      "c8-new-high" not in aged and "c8-old-minor" not in aged and rc == 0)
rc, aged = run([esc_at("xo_fault", 5, severity="high", id="c8-same"),
                esc_at("xo_fault", 0.1, severity="high", id="c8-same")])
check("C8-abae-RED: the same id re-filed 6 min ago still ages from its first filing 5 h ago",
      "c8-same" in aged and rc == 1)

# panel266a:C0/C8 — stood_down cannot retire a critical, nor an open operator question (opq:).
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0-crit"),
                c5_close("c0-crit", WHY40, "stood_down")])
check("C0-266a-RED-1: a stood_down close of a CRITICAL (40+ chars, 3 h after filing) is NOT honoured",
      "c0-crit" in aged and rc == 1)
rc, aged = run([esc_at("xo_fault", 3, severity="high", id="opq:Q9-test"),
                c5_close("opq:Q9-test", WHY40, "stood_down")])
check("C0-266a-RED-2: a stood_down close of an operator question (opq:) is NOT honoured",
      "opq:q9-test" in {a.lower() for a in aged} and rc == 1)
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c0-high"),
                c5_close("c0-high", WHY40, "stood_down")])
check("C0-266a-GREEN-1: control - a stood_down close of a HIGH non-question still closes it",
      "c0-high" not in aged and rc == 0)
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0-sup-old"),
                # Critical, not minor: since SUPERSEDE_SEVERITY_RULES_SINCE a critical may only be superseded
                # into the same or a higher tier, which this case must respect to test what it names (tick0026).
                esc_at("over_claim", 0.2, severity="critical", id="c0-sup-new"),
                c5_close("c0-sup-old", "superseded by c0-sup-new, which re-files the defect with current evidence",
                         "superseded", hours_ago=MIN10)])
check("C0-266a-GREEN-2: a critical can still be SUPERSEDED by a named escalation", "c0-sup-old" not in aged and rc == 0)
rc, aged = run([{"ts": "2026-09-24T06:00:00+00:00", "label": "w1", "id": "c0-hist", "reason": "r", "severity": "critical"},
                {"ts": "2026-09-24T06:30:00+00:00", "label": "resolution", "reason": "resolved:c0-hist", "closes": "c0-hist",
                 "state": "stood_down", "close_reason": WHY40}])
check("C0-266a-HIST: a critical stood down BEFORE the rule's instant is still honoured", "c0-hist" not in aged and rc == 0)

# operator_gated is a decision close too: 40 chars, like stood_down / superseded.
rc, aged = run([esc("c5-opg"), resolution("c5-opg", "operator_gated")])   # evidence is 23 chars
check("C5-OPG-RED: an operator_gated disposition with a 23-char reason is NOT honoured", "c5-opg" in aged and rc == 1)

# History is kept: a close written before LEGACY_CLOSE_CUTOFF is judged by the rules of its day.
rc, aged = run([{"ts": "2026-09-19T01:00:00+00:00", "label": "w1", "reason": "c5-hist", "severity": "critical"},
                {"ts": "2026-09-19T01:01:00+00:00", "label": "resolution", "reason": "resolved:c5-hist",
                 "closes": "c5-hist", "state": "stood_down", "close_reason": "dup"}])
check("C5-HIST: a pre-cutoff stood_down same-write close with a short reason is still honoured",
      "c5-hist" not in aged and rc == 0)

# ============================================================================================
# C0 (adversary panel wf_0139ed28-138, critical): a `resolved` close 5+ minutes after filing
# needed only a 10-character reason, so any aged block cleared by waiting 5 minutes and writing
# one sentence. These arms run with the gate's REAL cutoffs (legacy=False). Every RED arm is a
# close origin/main HONOURED, so each FAILS against origin/main's I10.
# ============================================================================================
def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()


# The panel's own reproduction: a prose close that cites nothing, written 3 h after filing.
v = {}
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0-prose"),
                c5_close("c0-prose", "Re-homed to a lane and tracked in the plan; restarted.", "resolved")],
               verdict=v, legacy=False)
check("C0-RED-1: a resolved close citing nothing, 3 h after filing, is NOT honoured",
      "c0-prose" in aged and rc == 1)
check("C0-RED-1b: it is reported as resolved-unbacked",
      "NOT HONOURED [resolved-unbacked]" in v.get("stdout", ""))
# A real PR merged inside the window that does NOT name the escalation (the "FIXED by #804" shape).
PRS["7101"] = {"state": "MERGED", "headRefName": "docs-promote", "mergedAt": _ago(1),
               "title": "docs(claude): promote two memory learnings", "body": "doc-only"}
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0-unlinked"),
                c5_close("c0-unlinked", "FIXED by #7101, merged on main", "resolved")], legacy=False)
check("C0-RED-2: a resolved close citing an in-window PR that does not name the escalation is NOT honoured",
      "c0-unlinked" in aged and rc == 1)
# GREEN: the same shape, but the PR names the escalation id in its title.
PRS["7102"] = {"state": "MERGED", "headRefName": "fix-gate", "mergedAt": _ago(1),
               "title": "fix(harness): refuse the prose close (c0-linked)", "body": "adds the rule"}
rc, aged = run([esc_at("over_claim", 3, severity="critical", id="c0-linked"),
                c5_close("c0-linked", "fixed by #7102, merged on main", "resolved")], legacy=False)
check("C0-GREEN-1: a resolved close citing an in-window PR that names the escalation id closes it",
      "c0-linked" not in aged and rc == 0)
# Decision closes keep their own rules: a 40+ char stand-down 10 min after filing still closes.
rc, aged = run([esc_at("over_claim", 3, severity="high", id="c0-stood"),
                c5_close("c0-stood", WHY40, "stood_down", hours_ago=MIN10)], legacy=False)
check("C0-GREEN-2: a stood_down decision close (40+ chars, 10 min after filing) still closes",
      "c0-stood" not in aged and rc == 0)
# History: a resolved close stamped BEFORE BACKING_REQUIRED_SINCE is judged by the old rule.
rc, aged = run([{"ts": "2026-09-23T20:00:00+00:00", "label": "xo", "id": "c0-hist",
                 "reason": "over_claim", "severity": "critical"},
                {"ts": "2026-09-23T21:00:00+00:00", "label": "resolution", "reason": "resolved:c0-hist",
                 "closes": "c0-hist", "state": "resolved", "close_reason": "handled in the lane, restarted"}],
               legacy=False)
check("C0-HIST: a resolved close stamped before the C0 cutoff (10+ chars, 1 h after filing) still closes",
      "c0-hist" not in aged and rc == 0)

# U1 (adversary panel wf_fbc01bf3-767, escalation panelfbc0:U1): a FINDING filed with `state: "open"`
# is an escalation, not a close. A resolution-ish field on it must not self-close it, and a
# superseded close must be able to name it as the escalation that replaces another.
rc, aged = run([esc_at("u1_open_state", 3, label="xo", severity="critical", id="u1-open",
                       state="open", resolution="operator to decide")], legacy=False)
check("U1: a critical filed {state: open, resolution: ...} 3 h ago still ages (no born-resolved bypass)",
      "u1-open" in aged and rc == 1)
rc, aged = run([esc_at("u1_open_plain", 3, label="xo", severity="critical", id="u1-plain", state="open")],
               legacy=False)
check("U1: a critical filed {state: open} 3 h ago ages", "u1-plain" in aged and rc == 1)
with tempfile.TemporaryDirectory() as d:
    pu = pathlib.Path(d) / "escalations.jsonl"
    pu.write_text("".join(json.dumps(r) + "\n" for r in (
        esc_at("u1_target", 3, label="xo", severity="critical", id="u1-target", state="open"),
        esc_at("u1_dup", 1, label="xo", severity="critical", id="u1-dup", state="open"))))
    r = subprocess.run([sys.executable, str(CLOSE), "--file", str(pu), "--match", "u1-dup", "--state",
                        "superseded", "--reason", "same condition as u1-target, which stays open and tracks it"],
                       capture_output=True, text=True)
    check("U1: close CLI lets a superseded close name an escalation filed with state: open",
          r.returncode == 0 and '"closes"' in pu.read_text())

# panel3a3d:C0 - a critical must not leave the gate through a lower-severity re-file.
rc, aged = run([esc_at("outage", 3, severity="critical", id="lh-crit"),
                esc_at("outage", 0.5, severity="minor", id="lh-crit"),
                c5_close("lh-crit", WHY40, "stood_down", hours_ago=0.2)], legacy=False)
check("C3A-RED: a critical re-filed as minor and then stood down still ages (rc=1)",
      "lh-crit" in aged and rc == 1)
rc, aged = run([esc_at("outage", 3, severity="critical", id="lh-thr"),
                esc_at("outage", 0.3, severity="minor", id="lh-thr")], legacy=False)
check("C3A-RED-2: a critical streak re-filed as minor ages at the critical threshold (rc=1)",
      "lh-thr" in aged and rc == 1)
rc, aged = run([esc_at("outage", 3, severity="minor", id="lh-minor"),
                esc_at("outage", 0.3, severity="minor", id="lh-minor")], legacy=False)
check("C3A-CONTROL: a minor streak 3 h old is still young at the minor threshold (rc=0)",
      "lh-minor" not in aged and rc == 0)

# OD-25 (operator, 2026-09-28): a critical may close operator_gated on an OD the operator has RULED on,
# recorded in the plan's decision TABLE; an OD that is still open never gates a critical closed.
PLAN.write_text(PLAN.read_text()
                + "| OD-40 | an open question for od25-open | (operator) | S1 | \u23f3 OPEN |\n"
                + "| OD-41 | a ruled question for od25-ruled | (operator) | S1 | \u2705 RULED 2026-09-28 15:13: dev only · (was) \u23f3 OPEN |\n"
                + "| OD-42 | a ruled question naming someone else (od25-other) | (operator) | S1 | \u2705 RULED 2026-09-28 15:13 |\n")
WHY_OD = "the operator decided this at the 15:13 /blockers; OD-{n} records the ruling in the plan table"
rc, aged = run([esc_at("outage", 3, severity="critical", id="od25-open"),
                c5_close("od25-open", WHY_OD.format(n=40) + " (OD-40)", "operator_gated")], legacy=False)
check("OD25-RED-1: a critical gated on an OD whose table row is still OPEN keeps blocking (rc=1)",
      "od25-open" in aged and rc == 1)
rc, aged = run([esc_at("outage", 3, severity="critical", id="od25-ruled"),
                c5_close("od25-ruled", WHY_OD.format(n=41) + " (OD-41)", "operator_gated")], legacy=False)
check("OD25-GREEN: a critical gated on an OD whose table row records the operator's RULING closes (rc=0)",
      "od25-ruled" not in aged and rc == 0)
rc, aged = run([esc_at("outage", 3, severity="critical", id="od25-wrong"),
                c5_close("od25-wrong", WHY_OD.format(n=42) + " (OD-42)", "operator_gated")], legacy=False)
check("OD25-RED-2: a ruled OD row that does not name THIS escalation does not close it (rc=1)",
      "od25-wrong" in aged and rc == 1)
with tempfile.TemporaryDirectory() as d:
    pe = pathlib.Path(d) / "escalations.jsonl"
    pe.write_text("".join(json.dumps(r) + "\n" for r in (
        esc_at("outage", 3, severity="critical", id="od25-open"),
        esc_at("outage", 3, severity="critical", id="od25-ruled"))))
    envp = dict(os.environ, NOSTROMO_MASTER_PLAN=str(PLAN))
    r1 = subprocess.run([sys.executable, str(CLOSE), "--file", str(pe), "--match", "od25-open", "--state",
                         "operator_gated", "--reason", WHY_OD.format(n=40) + " (OD-40)"],
                        capture_output=True, text=True, env=envp)
    r2 = subprocess.run([sys.executable, str(CLOSE), "--file", str(pe), "--match", "od25-ruled", "--state",
                         "operator_gated", "--reason", WHY_OD.format(n=41) + " (OD-41)"],
                        capture_output=True, text=True, env=envp)
    check("OD25-CLI: the close CLI refuses a critical gated on an OPEN OD and writes one gated on a RULED OD",
          r1.returncode != 0 and r2.returncode == 0 and '"od25-ruled"' in pe.read_text()
          and '"closes": "od25-open"' not in pe.read_text())

# paneld5c2:C3: a line that records the operator did NOT downgrade a critical must not stand it down.
PLAN.write_text(PLAN.read_text()
                + "- **OD-43 — [ANSWERED] keep the rules. The operator did not say to downgrade critical dg-neg**\n"
                + "- **OD-44 — [ANSWERED] the operator downgrades critical dg-pos to high**\n")
WHY_DG = "the operator's answer on OD-{n} is recorded in the plan; standing this one down on that record"
rc, aged = run([esc_at("outage", 3, severity="critical", id="dg-neg"),
                c5_close("dg-neg", WHY_DG.format(n=43) + " (OD-43)", "stood_down")], legacy=False)
check("C3-RED: a NEGATED downgrade line ('did not say to downgrade') does not stand a critical down (rc=1)",
      "dg-neg" in aged and rc == 1)
rc, aged = run([esc_at("outage", 3, severity="critical", id="dg-pos"),
                c5_close("dg-pos", WHY_DG.format(n=44) + " (OD-44)", "stood_down")], legacy=False)
check("C3-GREEN: a line where the operator downgrades the critical stands it down (rc=0)",
      "dg-pos" not in aged and rc == 0)

# ============================================================================================
# RESOLVED BY MERGE (harness-review 2026-10-27; ~7 panel findings 2026-10-09..13): an escalation
# whose own text cites a PR that MERGED after its newest filing stayed open and aged, so the gate
# FAILed on every tick and the overdue list was mostly stale. Such a row is now reported in
# `resolved_by_merge` (id, PR, merged_at), not aged; nothing is closed for it. Fail closed: a PR
# merged before the filing, an open PR, an absent PR or an unanswerable lookup leaves it aged.
# Merge state comes from the NOSTROMO_I8_PR_JSON fixture here (never the real gh).
# ============================================================================================
PRS["7201"] = {"state": "MERGED", "headRefName": "fix-a", "mergedAt": _ago(1)}
PRS["7202"] = {"state": "MERGED", "headRefName": "fix-b", "mergedAt": _ago(5)}
PRS["7203"] = {"state": "OPEN", "headRefName": "fix-c", "mergedAt": None}
PRS["7204"] = {"lookup_failed": True}
PRS["7205"] = {"state": "MERGED", "headRefName": "fix-e", "mergedAt": _ago(3)}
PRS["7206"] = {"state": "MERGED", "headRefName": "fix-f", "mergedAt": _ago(1)}
PRS["7207"] = {"state": "MERGED", "headRefName": "fix-g", "mergedAt": _ago(1)}
v = {}
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-after",
                       screen_excerpt="SX.4b (PR #7201) is the fix and is still unmerged")], verdict=v, legacy=False)
rbm = (v.get("json") or {}).get("resolved_by_merge") or []
check("RBM-1: an escalation citing a PR merged AFTER its filing is not aged (rc=0)",
      "rbm-after" not in aged and rc == 0)
check("RBM-1b: it is listed in resolved_by_merge with id, PR and merged_at",
      any(r.get("id") == "rbm-after" and "7201" in str(r.get("pr")) and r.get("merged_at") for r in rbm))
check("RBM-1c: stdout says bin/nostromo-escalation-close.py closes it (the gate writes no close)",
      "RESOLVED-BY-MERGE" in v.get("stdout", "") and re.search(r"RESOLVED-BY-MERGE rbm-after .*nostromo-escalation-close\.py --state resolved --match 'rbm-after'",
                v.get("stdout", "")) is not None)
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-before",
                       screen_excerpt="#7202 merged without gate lines")], legacy=False)
check("RBM-2: a PR merged BEFORE the filing does not resolve it (still aged, rc=1)", "rbm-before" in aged and rc == 1)
rc, aged = run([esc_at("see PR #7203", 3, label="panel", severity="high", id="rbm-open")], legacy=False)
check("RBM-3: a cited PR that is still OPEN does not resolve it (still aged)", "rbm-open" in aged and rc == 1)
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-unknown",
                       screen_excerpt="fixed by #7204")], legacy=False)
check("RBM-4: a PR whose state cannot be looked up leaves it aged (fail closed)", "rbm-unknown" in aged and rc == 1)
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-absent",
                       screen_excerpt="fixed by #7299")], legacy=False)
check("RBM-5: a cited number that is no PR leaves it aged", "rbm-absent" in aged and rc == 1)
rc, aged = run([esc_at("panel_finding", 5, label="panel", severity="high", id="rbm-refiled",
                       screen_excerpt="fix is #7205"),
                esc_at("panel_finding", 1, label="panel", severity="high", id="rbm-refiled",
                       screen_excerpt="re-filed: still broken on main")], legacy=False)
check("RBM-6: a re-file AFTER the cited merge keeps it aged (the merge did not fix it)",
      "rbm-refiled" in aged and rc == 1)
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-url",
                       screen_excerpt="fix: https://github.com/test/observer/pull/7206")], legacy=False)
check("RBM-7: a github pull URL cite in the right repo resolves it", "rbm-url" not in aged and rc == 0)
rc, aged = run([esc_at("panel_finding", 3, label="panel", severity="high", id="rbm-repo",
                       screen_excerpt="fix: other/elsewhere#7207")], legacy=False)
check("RBM-8: an owner/repo#N cite is looked up in THAT repo only (7207 merged elsewhere: still aged)",
      "rbm-repo" in aged and rc == 1)

# Every aged item carries what tick.md's overdue line prints: id, severity, age (hours), owner.
v = {}
rc, aged = run([esc_at("drift", 3, label="w-train", severity="high", id="own-label"),
                {"ts": _ago(3), "id": "own-field", "owner": "w-gate", "severity": "critical", "finding": "f"},
                {"ts": _ago(3), "id": "own-none", "severity": "critical", "finding": "g"}], verdict=v, legacy=False)
fnd = {f.get("id"): f for f in (v.get("json") or {}).get("findings", [])}
check("OWN-1: each aged item carries id, severity, age_h and owner",
      all(k in fnd.get(i, {}) for i in ("own-label", "own-field", "own-none")
          for k in ("id", "severity", "age_h", "owner"))
      and isinstance(fnd.get("own-label", {}).get("age_h"), (int, float)))
check("OWN-2: owner is the row's owner field, else its label/lane, else 'unowned'",
      fnd.get("own-field", {}).get("owner") == "w-gate" and fnd.get("own-label", {}).get("owner") == "w-train"
      and fnd.get("own-none", {}).get("owner") == "unowned")
check("OWN-3: stdout prints one AGED line per item with id, severity, age and owner",
      re.search(r"AGED own-label severity=high age=3\.\d+h owner=w-train", v.get("stdout", "")) is not None)

# The live path (no fixture): ONE batched `gh api graphql` call for every cited PR, its answers
# cached under the instrument's output dir, and a gh failure fails closed. gh here is a fake.
FAKE_BIN = FIXDIR / "fakebin"
FAKE_BIN.mkdir()
(FAKE_BIN / "gh").write_text(r'''#!/usr/bin/env python3
import json, os, re, sys
a = sys.argv[1:]
log = os.environ.get("FAKE_GH_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(" ".join(a[:2]) + "\n")
if a[:2] == ["auth", "token"]:
    print("fake"); sys.exit(0)
if a[:2] != ["api", "graphql"]:
    sys.exit(1)
if os.environ.get("FAKE_GH_MODE") == "fail":
    sys.stderr.write("gh: API rate limit exceeded\n"); sys.exit(1)
q = next(x[6:] for x in a if x.startswith("query="))
answers = json.load(open(os.environ["FAKE_GH_ANSWERS"]))
data, errors = {}, []
for blk in re.finditer(r'(r\d+): repository\(owner: "([^"]+)", name: "([^"]+)"\) \{(.*?)\}\s*\}', q, re.S):
    ra, slug = blk.group(1), blk.group(2) + "/" + blk.group(3)
    data[ra] = {}
    for pm in re.finditer(r"(p\d+): pullRequest\(number: (\d+)\)", blk.group(4)):
        got = answers.get(f"{slug}#{pm.group(2)}")
        data[ra][pm.group(1)] = got
        if got is None:
            errors.append({"type": "NOT_FOUND", "path": [ra, pm.group(1)], "message": "Could not resolve"})
print(json.dumps({"data": data, "errors": errors} if errors else {"data": data}))
sys.exit(1 if errors else 0)
''')
(FAKE_BIN / "gh").chmod(0o755)


def run_live(d, rows, mode=""):
    """Run I10 in the persistent dir `d` with the fake gh and no PR fixture -> (rc, aged, gh calls, json)."""
    d = pathlib.Path(d)
    (d / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (d / "answers.json").write_text(json.dumps({
        "test/observer#7301": {"number": 7301, "state": "MERGED", "mergedAt": _ago(1)}}))
    log = d / "gh.log"
    log.write_text("")
    env = {k: v for k, v in os.environ.items() if k not in SCRUB}
    env.update(NOSTROMO_REPORTS_DIR=str(d), NOSTROMO_REPO_ROOT=str(OBS), NOSTROMO_MASTER_PLAN=str(PLAN),
               PATH=f"{FAKE_BIN}:{os.environ.get('PATH', '')}", FAKE_GH_LOG=str(log),
               FAKE_GH_ANSWERS=str(d / "answers.json"), FAKE_GH_MODE=mode)
    r = subprocess.run([sys.executable, str(I10)], capture_output=True, text=True, env=env)
    LAST.update(rc=r.returncode, out=r.stdout, err=r.stderr)
    aged = {x.lower() for x in re.findall(r"--match '([^']*)' --state", r.stdout)}
    calls = [ln for ln in log.read_text().splitlines() if ln.startswith("api graphql")]
    try:
        js = json.loads((d / "instruments" / "escalation-aging.json").read_text())
    except Exception:
        js = {}
    return r.returncode, aged, len(calls), js


LIVE_ROWS = [esc_at("panel_finding", 3, label="panel", severity="high", id="gql-merged", screen_excerpt="fix #7301"),
             esc_at("panel_finding", 3, label="panel", severity="high", id="gql-absent", screen_excerpt="fix #7302")]
with tempfile.TemporaryDirectory() as d:
    rc, aged, calls, js = run_live(d, LIVE_ROWS)
    check("GQL-1: the live path resolves a merged cite and ages an absent one, in ONE graphql call",
          "gql-merged" not in aged and "gql-absent" in aged and rc == 1 and calls == 1
          and any(r.get("id") == "gql-merged" for r in js.get("resolved_by_merge") or []))
    rc, aged, calls, js = run_live(d, LIVE_ROWS)
    check("GQL-2: a second run answers from the cache (0 graphql calls), same verdict",
          "gql-merged" not in aged and "gql-absent" in aged and calls == 0)
with tempfile.TemporaryDirectory() as d:
    rc, aged, calls, js = run_live(d, LIVE_ROWS, mode="fail")
    check("GQL-3: a failed gh lookup fails closed: both stay aged",
          "gql-merged" in aged and "gql-absent" in aged and rc == 1)

# CORR — a `row_type: correction` row amends an earlier row's text; it is not an escalation and
# never ages (escalation-aging-reads-correction-rows: the 31 Oct 22:40 correction rows were AGED).
# Shapes copied from escalations.jsonl rows 3-4 of 2026-10-31.
_corr = {"row_type": "correction", "ts": _ago(40), "corrects": {"closes": "x", "closed_at": _ago(41)},
         "reason": "Time stamp in the close reason is wrong: it says 22:5x; the close was at 22:4x."}
_corr2 = {"row_type": "correction", "ts": _ago(40), "corrects": {"row_type": "correction", "ts": _ago(40)},
          "reason": "Exact times: the stood_down close row closed_at 22:40:11."}
rc, aged = run([_corr, _corr2, esc_at("still_open", 40, label="panel", severity="high", id="corr-real")])
check("CORR: correction rows never age, and a real old escalation beside them still does",
      aged == {"corr-real"} and rc == 1)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: all closure-vocabulary cases hold")
