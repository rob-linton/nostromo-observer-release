#!/usr/bin/env python3
"""nostromo-floor-selftest.py — prove nostromo-floor.py computes CLOSE-OR-BLOCK from exit codes.

Builds throwaway gate scripts that exit with chosen codes and asserts BOTH directions: the
floor BLOCKS on a real blocking-gate finding, on a crashed gate and on a missing gate, and it
does NOT block on VACUOUS (exit 2) or on an info gate's failure. A runner that only ever said
CLEAR (or only ever said BLOCKED) fails this test.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
FLOOR = HERE / "nostromo-floor.py"
ALL = ("controller-clone-fresh", "unmerged-work", "claim-vs-rerun", "deploy-current",
       "category-vocabulary", "escalation-aging", "close-without-fix")
FAILS = []


def run(codes: dict, omit=(), lines: dict = None, history: list = None, runs: int = 1, bodies: dict = None):
    """codes: slug -> exit code (default 0). omit: slugs whose script is not created.
    lines: slug -> stdout the stub prints (default a neutral stub line; may be multi-line).
    history: if a list, receives the parsed floor-history.jsonl rows after `runs` floor runs.
    NOSTROMO_INSTRUMENTS_DIR points the floor's history at the temp dir, never a live one."""
    lines = lines or {}
    with tempfile.TemporaryDirectory() as d:
        for slug in ALL:
            if slug in omit:
                continue
            rc = codes.get(slug, 0)
            text = lines.get(slug, f"[stub {slug}] rc={rc}")
            p = pathlib.Path(d) / f"nostromo-instrument-{slug}.py"
            if bodies and slug in bodies:
                p.write_text(bodies[slug])
            else:
                p.write_text(f"import sys\nprint({text!r})\nsys.exit({rc})\n")
        inst = pathlib.Path(d) / "instruments"
        env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(inst))
        for _ in range(runs):
            r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d],
                               capture_output=True, text=True, env=env)
        if history is not None:
            hp = inst / "floor-history.jsonl"
            if hp.is_file():
                history.extend(json.loads(ln) for ln in hp.read_text().splitlines() if ln.strip())
        return r.returncode, json.loads(r.stdout)


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


rc, j = run({})
check("A: all gates 0 -> CLEAR, exit 0", rc == 0 and j["close_or_block"] == "CLEAR")

rc, j = run({"escalation-aging": 1})
check("B: escalation-aging rc1 -> BLOCKED, exit 1", rc == 1 and "escalation-aging:FAIL" in j["blocking"])

rc, j = run({"close-without-fix": 1})
check("C: close-without-fix rc1 -> BLOCKED", rc == 1 and j["close_or_block"] == "BLOCKED")

rc, j = run({"claim-vs-rerun": 1})
check("D: claim-vs-rerun rc1 -> BLOCKED", rc == 1 and j["close_or_block"] == "BLOCKED")

DRY = {s: f"[I0 {s}] VACUOUS(DRIED-UP) checked=0 findings=0"
       for s in ("escalation-aging", "close-without-fix", "claim-vs-rerun")}
rc, j = run({"escalation-aging": 2, "close-without-fix": 2, "claim-vs-rerun": 2}, lines=DRY)
check("E: all blocking gates VACUOUS(DRIED-UP) (rc2) -> CLEAR, but each reported VACUOUS (never PASS)",
      rc == 0 and all(j["gates"][s]["verdict"] == "VACUOUS"
                      for s in ("escalation-aging", "close-without-fix", "claim-vs-rerun")))

# C0 (adversary panel wf_8b4b380d-fc0): each blocking gate's last-resort crash handler prints a BARE
# "VACUOUS checked=0 … instrument failed to report" (no marker) and exits 2. That is a crashed
# forcing function, not a quiet ledger, so it must fail closed.
for s in ("escalation-aging", "close-without-fix", "claim-vs-rerun"):
    rc, j = run({s: 2}, lines={s: f"[I0 {s}] VACUOUS checked=0 findings=0 :: instrument failed "
                                  f"to report: PermissionError"})
    check(f"E2: {s} crash handler (bare VACUOUS, rc2) -> GATE-ERROR -> BLOCKED",
          rc == 1 and f"{s}:GATE-ERROR" in j["blocking"])
rc, j = run({"escalation-aging": 2}, lines={"escalation-aging": "[I10 escalation-aging] rc=2"})
check("E3: a blocking gate's rc2 with NO vacuity marker at all -> GATE-ERROR -> BLOCKED",
      rc == 1 and "escalation-aging:GATE-ERROR" in j["blocking"])

rc, j = run({"close-without-fix": 3})
check("F: a crashed blocking gate (rc3) -> GATE-ERROR -> BLOCKED (fail closed)",
      rc == 1 and "close-without-fix:GATE-ERROR" in j["blocking"])

rc, j = run({}, omit=("escalation-aging",))
check("G: a MISSING blocking gate -> GATE-ERROR -> BLOCKED (fail closed)",
      rc == 1 and "escalation-aging:GATE-ERROR" in j["blocking"])

rc, j = run({"deploy-current": 1, "unmerged-work": 1, "controller-clone-fresh": 1,
             "category-vocabulary": 1})
check("H: info-gate failures are reported but never block", rc == 0 and j["close_or_block"] == "CLEAR"
      and j["gates"]["deploy-current"]["verdict"] == "FAIL")

rc, j = run({"escalation-aging": 2},
             lines={"escalation-aging": "[I10 escalation-aging] VACUOUS(WIRING) checked=0 findings=0"})
check("J: a BLOCKING gate that cannot read its input (VACUOUS(WIRING)) -> GATE-ERROR -> BLOCKED",
      rc == 1 and "escalation-aging:GATE-ERROR" in j["blocking"])

rc, j = run({"escalation-aging": 2},
            lines={"escalation-aging": "[I10 escalation-aging] VACUOUS(DRIED-UP) checked=0 findings=0"})
check("K: a BLOCKING gate whose input is present but empty (DRIED-UP) is VACUOUS, not a block",
      rc == 0 and j["gates"]["escalation-aging"]["verdict"] == "VACUOUS")

rc, j = run({"category-vocabulary": 2},
            lines={"category-vocabulary": "[I14 category-vocabulary] VACUOUS(CANNOT-SEE) checked=0"})
check("L: an INFO gate's CANNOT-SEE stays non-blocking", rc == 0)

rc, j = run({})
check("I: non-vacuity — all 7 gates were actually run", len(j["gates"]) == 7
      and all(j["gates"][s]["rc"] == 0 for s in ALL))

# C2 (adversary panel wf_c9afd330-240): claim-vs-rerun prints `suppressed […]` diagnostics BEFORE
# lib.emit's verdict, and the floor published the FIRST line — so the operator saw a diagnostic
# where "13 green claims … 13 lack an independent re-run" belonged.
VERDICT = "[I7 claim-vs-rerun] FAIL checked=13 findings=13 :: 13 lack an independent re-run"
rc, j = run({"claim-vs-rerun": 1},
            lines={"claim-vs-rerun": "    suppressed [clippy-clean (quoted)] w5 :: x\n" + VERDICT})
check("M: the published line is the gate's VERDICT line, not a diagnostic printed before it",
      j["gates"]["claim-vs-rerun"]["line"] == VERDICT)
# ...and the verdict line is what decides a blind gate: a diagnostic first must not hide CANNOT-SEE.
rc, j = run({"claim-vs-rerun": 2},
            lines={"claim-vs-rerun": "    PR claim source UNAVAILABLE: gh exited 1\n"
                                     "[I7 claim-vs-rerun] VACUOUS(CANNOT-SEE) checked=0 findings=0"})
check("M: a CANNOT-SEE verdict line after a diagnostic still -> GATE-ERROR -> BLOCKED",
      rc == 1 and "claim-vs-rerun:GATE-ERROR" in j["blocking"])
rc, j = run({"deploy-current": 0}, lines={"deploy-current": "deploy current: abc123 served\nmore"})
check("M: a gate with no [I<n> …] verdict line falls back to its first line",
      j["gates"]["deploy-current"]["line"] == "deploy current: abc123 served")

# K4 (adversary panel wf_c9afd330-240): every run APPENDS one history row, so a floor verdict has
# a record beyond the XO's prose.
hist = []
rc, j = run({"escalation-aging": 1}, history=hist, runs=2)
check("N: two runs append two floor-history rows (append-only)", len(hist) == 2)
check("N: a history row carries ts, close_or_block, blocking, per-gate rc and the observer HEAD",
      bool(hist) and hist[-1]["close_or_block"] == "BLOCKED"
      and hist[-1]["blocking"] == ["escalation-aging:FAIL"]
      and set(hist[-1]["gates"]) == set(ALL)
      and hist[-1]["gates"]["escalation-aging"]["rc"] == 1
      and bool(hist[-1].get("observer_head")) and hist[-1]["observer_head"] != "unknown"
      and bool(hist[-1].get("ts")))

# O (adversary panel wf_da50f2fe-92b C0): a blocking gate that CRASHES goes through the REAL shared
# library's vacuous() with its real crash reason and an input file that exists. The stubs above print
# hand-written verdict lines, so they could never catch the library stamping a crash DRIED-UP.
_lib = str(HERE / "nostromo-instrument-lib.py")
_existing = str(FLOOR)
for s in ("escalation-aging", "close-without-fix", "claim-vs-rerun"):
    for reason in ("instrument raised KeyError: 'finding'", "instrument error: TypeError: bad row",
                   "cannot resolve reports dir: OSError: gone"):
        body = ("import importlib.util, sys\n"
                f"spec = importlib.util.spec_from_file_location('lib', {_lib!r})\n"
                "lib = importlib.util.module_from_spec(spec); spec.loader.exec_module(lib)\n"
                f"lib.vacuous(ident='I0', slug={s!r}, reason={reason!r}, inputs=[{_existing!r}])\n")
        rc, j = run({}, bodies={s: body})
        check(f"O: {s} crash via the real lib ({reason.split(':')[0]}) -> GATE-ERROR -> BLOCKED",
              rc == 1 and j["close_or_block"] == "BLOCKED" and f"{s}:GATE-ERROR" in j["blocking"])

# OD-35 (operator ruling 2026-09-28): the floor lists escalations filed since the PREVIOUS run and names
# each new CRITICAL. A listing only: it never changes the verdict. Isolated reports + instruments dirs.
with tempfile.TemporaryDirectory() as d:
    for slug in ALL:
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text("import sys\nprint('[stub]')\nsys.exit(0)\n")
    rep = pathlib.Path(d) / "reports"; inst = rep / "instruments"; inst.mkdir(parents=True)
    (inst / "floor-history.jsonl").write_text(json.dumps({"ts": "2026-09-28T10:00:00+10:00"}) + "\n")
    rows = [{"ts": "2026-09-28T09:00:00+10:00", "id": "old:crit", "severity": "critical", "reason": "x"},
            {"ts": "2026-09-28T11:00:00+10:00", "id": "new:crit", "severity": "critical", "reason": "outage",
             "screen_excerpt": "the fleet stopped"},
            {"ts": "2026-09-28T11:05:00+10:00", "id": "new:high", "severity": "high", "reason": "xo_fault"},
            {"ts": "2026-09-28T11:10:00+10:00", "closes": "new:high", "state": "stood_down", "reason": "r" * 45}]
    (rep / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(inst), NOSTROMO_REPORTS_DIR=str(rep))
    r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d], capture_output=True, text=True, env=env)
    j = json.loads(r.stdout); ne = j.get("new_escalations") or {}
    ids = [x["id"] for x in ne.get("rows", [])]
    check("P: new escalations since the previous run listed, older and close rows excluded",
          ids == ["new:crit", "new:high"] and ne.get("since", "").startswith("2026-09-28T10:00"))
    check("P: the listing does not change the verdict", r.returncode == 0 and j["close_or_block"] == "CLEAR")
    (inst / "floor-history.jsonl").write_text(json.dumps({"ts": "2026-09-28T10:00:00+10:00"}) + "\n")  # rewind the mark
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("P: text mode names the new critical for the operator, and nothing on the next run",
          "NEW CRITICAL, raise with the operator: new:crit" in t
          and "NEW ESCALATIONS since 2026-09-28T10:00:00+10:00: 2 (critical 1)" in t)
    t2 = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("P: a second run sees nothing new", ": 0 (critical 0)" in t2 and "NEW CRITICAL" not in t2)

# panele51c:K0/C0: a change of the served version since the previous floor run is printed on its own line.
with tempfile.TemporaryDirectory() as d:
    for slug in ALL:
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text("import sys\nprint('[stub]')\nsys.exit(0)\n")
    rep = pathlib.Path(d) / "reports"; inst = rep / "instruments"; inst.mkdir(parents=True)
    (inst / "floor-history.jsonl").write_text(json.dumps({"ts": "2026-09-28T10:00:00+10:00", "served_version": "2026.09.22.144625"}) + "\n")
    (inst / "deploy-current.json").write_text(json.dumps({"served": "2026.09.28.020333"}))
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(inst), NOSTROMO_REPORTS_DIR=str(rep))
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env)
    check("Q: a served-version change is named, verdict unchanged",
          "SERVED VERSION: 2026.09.28.020333 (CHANGED from 2026.09.22.144625" in t.stdout and t.returncode == 0)
    t2 = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env)
    check("Q: the next run records the new version and does not repeat the change",
          "SERVED VERSION: 2026.09.28.020333" in t2.stdout and "CHANGED" not in t2.stdout)

# OD-70/OD-71 (review of observer PR #969, required change 1): claims an operator RULING cleared are shown on the
# operator line, as waivers are, counted from claim-vs-rerun's own RULED / RULED-REFUTED stdout lines (never from its
# verdict detail, which the gate clips at 200 characters). A RULING-REJECTED line is not a ruling and is not counted.
_RULED_OUT = ("    RULED PR #7806 by OD-71 \"reconstructed\" (claimed t) at t by=xo on 1 measured evidence receipt(s) :: r\n"
              "    RULED-REFUTED sampleproject4 by OD-70 \"refuted, then repaired\" (claimed t) at t by=xo :: r\n"
              "    RULING-REJECTED PR #7901 OD-66: OD-66's line does not name 7901 — the claim stays open\n"
              "[I7 claim-vs-rerun] PASS checked=3 findings=0 :: 3 green claims")
_hist = []
rc, j = run({}, lines={"claim-vs-rerun": _RULED_OUT}, history=_hist)
check("R: ruled claims counted from I7's RULED lines (2, 1 over a refuted claim); RULING-REJECTED not counted",
      (j.get("claims_ruled"), j.get("claims_ruled_refuted")) == (2, 1))
check("R: a ruling never changes the verdict (still CLEAR, exit 0)", rc == 0 and j["close_or_block"] == "CLEAR")
check("R: floor-history records claims_ruled / claims_ruled_refuted",
      bool(_hist) and (_hist[-1].get("claims_ruled"), _hist[-1].get("claims_ruled_refuted")) == (2, 1))
rc, j = run({})
check("R-BASELINE no RULED lines -> claims_ruled 0", (j.get("claims_ruled"), j.get("claims_ruled_refuted")) == (0, 0))
with tempfile.TemporaryDirectory() as d:
    for slug in ALL:
        text = _RULED_OUT if slug == "claim-vs-rerun" else "[stub]"
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text(f"import sys\nprint({text!r})\nsys.exit(0)\n")
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"))
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("R: the operator line names the rulings beside the waivers",
          "claim-vs-rerun: 2 claim(s) cleared by an operator RULING, not re-run "
          "(1 over a claim a measured re-run REFUTED)" in t)
    for slug in ALL:
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text("import sys\nprint('[stub]')\nsys.exit(0)\n")
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("R-BASELINE with no ruling the operator line says nothing about rulings",
          "CLOSE-OR-BLOCK: CLEAR" in t and "RULING" not in t)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: CLOSE-OR-BLOCK is computed from exit codes in both directions")
