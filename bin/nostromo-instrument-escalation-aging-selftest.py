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
        env = dict(os.environ, NOSTROMO_REPORTS_DIR=d)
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
rc, aged = run([esc_at("outage", 30, label="fleet", severity="critical", id="old-a"), id_close("outage", ts=PRE_TS)])
check("T4: history - a pre-cutoff reason close still closes an older id-bearing row", "old-a" not in aged)
rc, aged = run([esc_at("xo_fault", 3, label="xo", severity="high", id="xf-1"),
                esc_at("xo_fault", 0.1, label="xo", severity="high", id="xf-2", state="resolved",
                       close_reason="fixed by #761, verified on origin/main")])
check("T5: a structured re-file with a DIFFERENT id does not close a same-kind escalation", "xf-1" in aged and rc == 1)

# T6 - the close CLI refuses a shared-reason match on id-bearing rows and accepts the id.
CLOSE = HERE / "nostromo-escalation-close.py"
with tempfile.TemporaryDirectory() as d:
    p6 = pathlib.Path(d) / "escalations.jsonl"
    p6.write_text(json.dumps(a) + "\n" + json.dumps(b) + "\n")
    base = [sys.executable, str(CLOSE), "--state", "resolved", "--reason", "fixed by #761, verified", "--file", str(p6)]
    r1 = subprocess.run(base + ["--match", "outage"], capture_output=True, text=True)
    r2 = subprocess.run(base + ["--match", "out-a"], capture_output=True, text=True)
    rows = [json.loads(x) for x in p6.read_text().splitlines() if x.strip()]
    check("T6: close CLI refuses --match on a shared reason of id-bearing rows (exit 2)", r1.returncode == 2)
    check("T6: close CLI closes exactly one row by id", r2.returncode == 0 and rows[-1].get("closes") == "out-a" and rows[-1].get("closes_n") == 1)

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

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: all closure-vocabulary cases hold")
