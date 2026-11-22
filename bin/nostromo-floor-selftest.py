#!/usr/bin/env python3
"""nostromo-floor-selftest.py — prove nostromo-floor.py computes its verdict from exit codes.

Builds throwaway gate scripts that exit with chosen codes and asserts BOTH directions.

Harness v2 semantics (restored with NOSTROMO_FLOOR_BLOCKING=1, the rollback lever — every case
below that asserts BLOCKED runs in that mode): the floor BLOCKS on a real blocking-gate finding,
on a crashed gate and on a missing gate, and it does NOT block on VACUOUS (exit 2) or on an info
gate's failure. A runner that only ever said CLEAR (or only ever said BLOCKED) fails this test.

Harness v3 (the default, operator ruling 2026-09-28 "advisory only"): the same findings are
reported as ATTENTION, `blocking` is always empty and the runner exits 0 (cases V*). The gates run
concurrently (case PAR measures wall time) and `--fast` reuses a fresh cached verdict for the two
slow gates, invalidated by TTL, by a newer input, and by a different gates dir (cases CACHE*).

PILOT (operator ruling 2026-11-06): a plan with `PROCESS: pilot` skips claim-vs-rerun, close-without-fix and
escalation-aging (verdict SKIP, never ATTENTION, the scripts not even started); a standard plan, a plan with no
PROCESS line and a junk value still run them (cases PILOT*). Every other case runs against a throwaway
standard plan (NOSTROMO_MASTER_PLAN), never the live MASTER_PLAN, so a pilot live plan cannot skew them.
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
import time

HERE = pathlib.Path(__file__).resolve().parent
FLOOR = HERE / "nostromo-floor.py"
ALL = ("controller-clone-fresh", "unmerged-work", "claim-vs-rerun", "deploy-current",
       "category-vocabulary", "escalation-aging", "close-without-fix")
FAILS = []
_PLAN_DIR = tempfile.mkdtemp(prefix="floor-selftest-plan-")
STD_PLAN = pathlib.Path(_PLAN_DIR) / "MASTER_PLAN.md"
STD_PLAN.write_text("# Plan\n`PLAN_STATE: IN_FLIGHT`\n")
os.environ["NOSTROMO_MASTER_PLAN"] = str(STD_PLAN)   # every subprocess env below is built from os.environ


def run(codes: dict, omit=(), lines: dict = None, history: list = None, runs: int = 1, bodies: dict = None,
        legacy: bool = True):
    """codes: slug -> exit code (default 0). omit: slugs whose script is not created.
    lines: slug -> stdout the stub prints (default a neutral stub line; may be multi-line).
    history: if a list, receives the parsed floor-history.jsonl rows after `runs` floor runs.
    legacy: True runs with NOSTROMO_FLOOR_BLOCKING=1 (the v2 semantics these cases pin).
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
        env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(inst), NOSTROMO_REPORTS_DIR=str(pathlib.Path(d) / "rep"),
                   BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
        env.pop("NOSTROMO_FLOOR_BLOCKING", None)
        if legacy:
            env["NOSTROMO_FLOOR_BLOCKING"] = "1"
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
check("H2: the verdict names every failing info gate (a CLEAR never hides one)",
      {"deploy-current:FAIL", "unmerged-work:FAIL", "controller-clone-fresh:FAIL",
       "category-vocabulary:FAIL"} <= set(j.get("info_failing") or []))
rc, j = run({})
check("H3: no failing info gate -> info_failing is empty", j.get("info_failing") == [])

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
            {"ts": "2026-09-28T11:07:00+10:00", "id": "backstop:red", "severity": "critical", "state": "open",
             "reason": "main red"},  # machine-filed rows carry state=open (panelwf2decf8:K0)
            {"ts": "2026-09-28T11:08:00+10:00", "id": "other:x", "severity": "high", "state": "stood_down"},
            {"ts": "2026-09-28T11:10:00+10:00", "closes": "new:high", "state": "stood_down", "reason": "r" * 45}]
    (rep / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(inst), NOSTROMO_REPORTS_DIR=str(rep))
    r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d], capture_output=True, text=True, env=env)
    j = json.loads(r.stdout); ne = j.get("new_escalations") or {}
    ids = [x["id"] for x in ne.get("rows", [])]
    check("P: new escalations since the previous run listed (state=open rows too), older and close rows excluded",
          ids == ["new:crit", "new:high", "backstop:red"] and ne.get("since", "").startswith("2026-09-28T10:00"))
    check("P: the listing does not change the verdict", r.returncode == 0 and j["close_or_block"] == "CLEAR")
    (inst / "floor-history.jsonl").write_text(json.dumps({"ts": "2026-09-28T10:00:00+10:00"}) + "\n")  # rewind the mark
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("P: text mode names the new critical for the operator, and nothing on the next run",
          "NEW CRITICAL, raise with the operator: new:crit" in t
          and "NEW ESCALATIONS since 2026-09-28T10:00:00+10:00: 3 (critical 2)" in t and "backstop:red" in t)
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

# ---------------------------------------------------------------- v3 ADVISORY (the default)
rc, j = run({}, legacy=False)
check("V1: advisory, all gates 0 -> CLEAR, exit 0, mode advisory",
      rc == 0 and j["close_or_block"] == "CLEAR" and j["mode"] == "advisory" and j["attention"] == [])
rc, j = run({"escalation-aging": 1, "claim-vs-rerun": 1}, legacy=False)
check("V2: advisory, blocking-class findings -> ATTENTION, blocking [], exit 0 (nothing blocks)",
      rc == 0 and j["close_or_block"] == "ATTENTION" and j["blocking"] == []
      and "escalation-aging:FAIL" in j["attention"] and "claim-vs-rerun:FAIL" in j["attention"])
rc, j = run({}, omit=("close-without-fix",), legacy=False)
check("V3: advisory, a MISSING gate is still reported (GATE-ERROR in attention), exit 0",
      rc == 0 and "close-without-fix:GATE-ERROR" in j["attention"])
rc, j = run({"deploy-current": 1}, legacy=False)
check("V4: advisory, an info gate's failure is reported but never raises ATTENTION",
      rc == 0 and j["close_or_block"] == "CLEAR" and j["gates"]["deploy-current"]["verdict"] == "FAIL")
hist = []
rc, j = run({"escalation-aging": 1}, history=hist, legacy=False)
check("V5: an advisory history row records mode, attention, run and duration",
      bool(hist) and hist[-1]["mode"] == "advisory" and hist[-1]["attention"] == ["escalation-aging:FAIL"]
      and hist[-1]["run"] == "full" and isinstance(hist[-1].get("duration_s"), (int, float)))


def _gates_dir(d, codes=None, sleep=0.0):
    """Stub gates whose exit code comes from codes.json beside them: changing `codes` models the WORLD
    changing (the gate would now fail) without touching the gate's code. A gate script is rewritten only
    when its text changes, because the floor treats a changed gate script as an input change."""
    codes = codes or {}
    (pathlib.Path(d) / "codes.json").write_text(json.dumps({s: codes.get(s, 0) for s in ALL}))
    for slug in ALL:
        gp = pathlib.Path(d) / f"nostromo-instrument-{slug}.py"
        text = (f"import json, pathlib, sys, time\ntime.sleep({sleep})\n"
                f"rc = json.loads(pathlib.Path(__file__).with_name('codes.json').read_text())[{slug!r}]\n"
                f"print(f'[I0 {slug}] rc={{rc}}')\nsys.exit(rc)\n")
        if not gp.is_file() or gp.read_text() != text:
            gp.write_text(text)


def _floor(d, *extra, env_extra=None):
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"),
               NOSTROMO_REPORTS_DIR=str(pathlib.Path(d) / "rep"), BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
    env.pop("NOSTROMO_FLOOR_BLOCKING", None)
    env.update(env_extra or {})
    r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d, *extra],
                       capture_output=True, text=True, env=env)
    return r.returncode, json.loads(r.stdout)


# PAR: seven gates that each sleep 1.5 s. Run in sequence they need >= 10.5 s; concurrently ~1.5 s.
with tempfile.TemporaryDirectory() as d:
    _gates_dir(d, sleep=1.5)
    t0 = time.monotonic()
    rc, j = _floor(d)
    wall = time.monotonic() - t0
    check(f"PAR: the gates run concurrently (7 x 1.5 s gates finished in {wall:.1f}s, < 6 s)",
          wall < 6.0 and len(j["gates"]) == 7)

# CACHE: the slow gates' verdict is reused only by --fast, only while fresh, only for the same gates
# dir, and only when no input changed after it was recorded.
with tempfile.TemporaryDirectory() as d:
    rep = pathlib.Path(d) / "rep"; (rep / "instruments").mkdir(parents=True)
    _gates_dir(d)                                   # claim-vs-rerun passes on the full run
    rc, j = _floor(d)
    check("CACHE0: a full run records both slow gates in the cache, uncached",
          (pathlib.Path(d) / "instruments" / "floor-gate-cache.json").is_file()
          and not j["gates"]["claim-vs-rerun"]["cached"])
    _gates_dir(d, codes={"claim-vs-rerun": 1, "close-without-fix": 1})   # the gates would now FAIL
    rc, j = _floor(d, "--fast")
    check("CACHE1: --fast reuses the fresh cached PASS (cached true, age_min present)",
          j["gates"]["claim-vs-rerun"]["rc"] == 0 and j["gates"]["claim-vs-rerun"]["cached"]
          and "age_min" in j["gates"]["claim-vs-rerun"] and j["gates"]["close-without-fix"]["cached"])
    rc, j = _floor(d, "--fast")
    check("CACHE1b: a cache hit does not refresh the cache (the next --fast still reuses the original)",
          j["gates"]["claim-vs-rerun"]["cached"])
    rc, j = _floor(d)
    check("CACHE2: without --fast the gate re-runs (rc 1, uncached) and refreshes the cache",
          j["gates"]["claim-vs-rerun"]["rc"] == 1 and not j["gates"]["claim-vs-rerun"]["cached"])
    _gates_dir(d)                                   # gates pass again; cache holds rc 1
    rc, j = _floor(d, "--fast", env_extra={"NOSTROMO_FLOOR_CACHE_TTL_MIN": "0"})
    check("CACHE3: TTL 0 disables reuse (the gate re-runs and passes)",
          j["gates"]["claim-vs-rerun"]["rc"] == 0 and not j["gates"]["claim-vs-rerun"]["cached"])
    _gates_dir(d, codes={"claim-vs-rerun": 1})
    time.sleep(1.1)
    (pathlib.Path(d) / "instruments" / "reruns.jsonl").write_text('{"x":1}\n')   # a new receipt
    rc, j = _floor(d, "--fast")
    check("CACHE4: a re-run receipt newer than the cache invalidates it (re-run -> rc 1)",
          j["gates"]["claim-vs-rerun"]["rc"] == 1 and not j["gates"]["claim-vs-rerun"]["cached"])
    check("CACHE4b: close-without-fix, whose inputs did not change, is still reused",
          j["gates"]["close-without-fix"]["cached"])
    time.sleep(1.1)
    (rep / "escalations.jsonl").write_text('{"id":"e1","severity":"high"}\n')
    rc, j = _floor(d, "--fast")
    check("CACHE5: a newer escalations.jsonl invalidates close-without-fix only",
          not j["gates"]["close-without-fix"]["cached"] and j["gates"]["claim-vs-rerun"]["cached"])
    time.sleep(1.1)
    _cg = pathlib.Path(d) / "nostromo-instrument-close-without-fix.py"
    _cg.write_text(_cg.read_text() + "# edited\n")      # the gate's own code changes
    rc, j = _floor(d, "--fast")
    check("CACHE5b: a changed gate script invalidates that gate only",
          not j["gates"]["close-without-fix"]["cached"] and j["gates"]["claim-vs-rerun"]["cached"])
    with tempfile.TemporaryDirectory() as d2:
        _gates_dir(d2, codes={"claim-vs-rerun": 1})
        env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"),
                   NOSTROMO_REPORTS_DIR=str(rep), BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
        env.pop("NOSTROMO_FLOOR_BLOCKING", None)
        r = subprocess.run([sys.executable, str(FLOOR), "--json", "--fast", "--gates-dir", d2],
                           capture_output=True, text=True, env=env)
        j = json.loads(r.stdout)
        check("CACHE6: a cache recorded for another gates dir is never reused",
              not j["gates"]["claim-vs-rerun"]["cached"] and j["gates"]["claim-vs-rerun"]["rc"] == 1)

# CACHE7 (panelwf8cf64f:M5): with no BUILD_TRAIN_DIR the train dir comes from floor-config
# `build_train_dir`, as the gate reads it, so a new result there invalidates the cached verdict.
with tempfile.TemporaryDirectory() as d:
    rep = pathlib.Path(d) / "rep"; (rep / "instruments").mkdir(parents=True)
    ctrain = pathlib.Path(d) / "cfgtrain"; (ctrain / "results").mkdir(parents=True)
    (rep / "floor-config.json").write_text(json.dumps({"build_train_dir": str(ctrain)}))
    _gates_dir(d)

    def _floor_cfg_train(*extra):
        env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"),
                   NOSTROMO_REPORTS_DIR=str(rep))
        env.pop("NOSTROMO_FLOOR_BLOCKING", None)
        env.pop("BUILD_TRAIN_DIR", None)
        r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d, *extra],
                           capture_output=True, text=True, env=env)
        return json.loads(r.stdout)
    _floor_cfg_train()
    _gates_dir(d, codes={"claim-vs-rerun": 1})
    j = _floor_cfg_train("--fast")
    check("CACHE7a: unchanged config train dir: the cached claim-vs-rerun verdict is reused",
          j["gates"]["claim-vs-rerun"]["cached"])
    time.sleep(1.1)
    (ctrain / "results" / "train-x.json").write_text("{}\n")
    (ctrain / "results").touch()
    j = _floor_cfg_train("--fast")
    check("CACHE7b: a new result in floor-config's build_train_dir invalidates it (re-run -> rc 1)",
          not j["gates"]["claim-vs-rerun"]["cached"] and j["gates"]["claim-vs-rerun"]["rc"] == 1)

# HUNG: a gate that hangs AND started a child is cut off at its timeout, reads GATE-ERROR (never a
# pass), and the whole process group dies with it (a subprocess.run timeout orphans the child).
with tempfile.TemporaryDirectory() as d:
    _gates_dir(d)
    pidf = pathlib.Path(d) / "child.pid"
    (pathlib.Path(d) / "nostromo-instrument-deploy-current.py").write_text(
        "import subprocess, time\n"
        f"c = subprocess.Popen(['sleep', '120'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); open({str(pidf)!r}, 'w').write(str(c.pid))\n"
        "time.sleep(60)\n")
    t0 = time.monotonic()
    rc, j = _floor(d, env_extra={"NOSTROMO_FLOOR_GATE_TIMEOUT_S": "2"})
    wall = time.monotonic() - t0
    time.sleep(0.3)
    # Dead = no /proc entry or a zombie (a killed orphan is reparented to PID 1, which may not
    # reap it in a container; a zombie runs nothing).
    try:
        st = pathlib.Path(f"/proc/{int(pidf.read_text())}/status").read_text()
        child_alive = "\nState:\tZ" not in st
    except (OSError, ValueError):
        child_alive = False
    check(f"HUNG: a hung gate is cut off at its timeout ({wall:.1f}s) and reads GATE-ERROR",
          wall < 10 and j["gates"]["deploy-current"]["verdict"] == "GATE-ERROR" and rc == 0)
    check("HUNG: the hung gate's child process was killed with it (no orphan)", not child_alive)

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
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"),
               NOSTROMO_REPORTS_DIR=str(pathlib.Path(d) / "rep"), BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
    env.pop("NOSTROMO_FLOOR_BLOCKING", None)
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("R: the operator line names the rulings beside the waivers",
          "claim-vs-rerun: 2 claim(s) cleared by an operator RULING, not re-run "
          "(1 over a claim a measured re-run REFUTED)" in t)
    for slug in ALL:
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text("import sys\nprint('[stub]')\nsys.exit(0)\n")
    t = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d], capture_output=True, text=True, env=env).stdout
    check("R-BASELINE with no ruling the operator line says nothing about rulings",
          "FLOOR (advisory, nothing blocks): CLEAR" in t and "RULING" not in t)

# Merge of #969 into v3: claim-vs-rerun is a CACHED slow gate, so a --fast run must report the RULED counts the
# cached run measured, and a change to the committed rulings file (or the gate's own code) must never be answered
# from the cache.
with tempfile.TemporaryDirectory() as d:
    for slug in ALL:
        text = _RULED_OUT if slug == "claim-vs-rerun" else "[stub]"
        (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text(f"import sys\nprint({text!r})\nsys.exit(0)\n")
    env = dict(os.environ, NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "instruments"),
               NOSTROMO_REPORTS_DIR=str(pathlib.Path(d) / "rep"), BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
    env.pop("NOSTROMO_FLOOR_BLOCKING", None)
    env.pop("NOSTROMO_FLOOR_CACHE_TTL_MIN", None)
    def _floor(*extra):
        r = subprocess.run([sys.executable, str(FLOOR), "--json", "--gates-dir", d, *extra],
                           capture_output=True, text=True, env=env)
        return json.loads(r.stdout)
    _floor()                                              # a full run fills the cache
    j = _floor("--fast")
    check("R-CACHE a --fast run reuses claim-vs-rerun and keeps its RULED counts (2, 1)",
          j["gates"]["claim-vs-rerun"].get("cached") is True
          and (j.get("claims_ruled"), j.get("claims_ruled_refuted")) == (2, 1))
    time.sleep(0.05)
    (pathlib.Path(d) / "nostromo-operator-rulings.json").write_text('{"rulings": []}')
    j = _floor("--fast")
    check("R-CACHE a changed rulings file is never answered from the cache", not j["gates"]["claim-vs-rerun"].get("cached"))
    j = _floor("--fast")
    check("R-CACHE-CONTROL with nothing changed since, the next --fast run reuses it again",
          j["gates"]["claim-vs-rerun"].get("cached") is True)
    time.sleep(0.05)
    _g = pathlib.Path(d) / "nostromo-instrument-claim-vs-rerun.py"
    _g.write_text(_g.read_text())
    j = _floor("--fast")
    check("R-CACHE a changed gate script is never answered from the cache", not j["gates"]["claim-vs-rerun"].get("cached"))

# PILOT: the three review-chasing gates are skipped only when the plan says `PROCESS: pilot`. Each stub gate
# FAILS (rc 1) and leaves a marker when it runs, so a skip that still ran the gate, or a standard plan that
# skipped one, both fail here.
PILOT_SKIP = ("claim-vs-rerun", "close-without-fix", "escalation-aging")


def _pilot_run(process_line, legacy=False, text=False):
    with tempfile.TemporaryDirectory() as d:
        for slug in ALL:
            rc = 1 if slug in PILOT_SKIP else 0
            mark = pathlib.Path(d) / f"ran-{slug}"
            (pathlib.Path(d) / f"nostromo-instrument-{slug}.py").write_text(
                f"import pathlib, sys\npathlib.Path({str(mark)!r}).write_text('x')\n"
                f"print('[I0 {slug}] rc={rc}')\nsys.exit({rc})\n")
        plan = pathlib.Path(d) / "MASTER_PLAN.md"
        plan.write_text("# Plan\n`PLAN_STATE: IN_FLIGHT`\n" + (process_line + "\n" if process_line is not None else ""))
        env = dict(os.environ, NOSTROMO_MASTER_PLAN=str(plan), NOSTROMO_INSTRUMENTS_DIR=str(pathlib.Path(d) / "inst"),
                   NOSTROMO_REPORTS_DIR=str(pathlib.Path(d) / "rep"), BUILD_TRAIN_DIR=str(pathlib.Path(d) / "train"))
        env.pop("NOSTROMO_FLOOR_BLOCKING", None)
        if legacy:
            env["NOSTROMO_FLOOR_BLOCKING"] = "1"
        r = subprocess.run([sys.executable, str(FLOOR), "--gates-dir", d] + ([] if text else ["--json"]),
                           capture_output=True, text=True, env=env)
        ran = {s for s in ALL if (pathlib.Path(d) / f"ran-{s}").exists()}
        hist = [json.loads(x) for x in (pathlib.Path(d) / "inst" / "floor-history.jsonl").read_text().splitlines()]
        return r.returncode, (r.stdout if text else json.loads(r.stdout)), ran, hist


rc, j, ran, hist = _pilot_run("PROCESS: pilot")
check("PILOT1: a pilot plan reports SKIP (reason PROCESS: pilot) for the three gates and never runs them",
      all(j["gates"][s]["verdict"] == "SKIP" and j["gates"][s]["line"].startswith("PROCESS: pilot")
          for s in PILOT_SKIP) and not (ran & set(PILOT_SKIP)) and j["process"] == "pilot")
check("PILOT2: a pilot plan still runs the four info gates, and the skips raise no ATTENTION",
      ran == set(ALL) - set(PILOT_SKIP) and rc == 0 and j["close_or_block"] == "CLEAR" and j["attention"] == []
      and len(j["gates"]) == 7)
check("PILOT3: the history row records the process and the skipped gates",
      hist[-1]["process"] == "pilot" and sorted(hist[-1]["skipped"]) == sorted(PILOT_SKIP)
      and hist[-1]["gates"]["claim-vs-rerun"]["verdict"] == "SKIP")
rc, j, ran, _ = _pilot_run("PROCESS: pilot", legacy=True)
check("PILOT4: under the v2 blocking lever a pilot plan's skips do not block", rc == 0 and j["close_or_block"] == "CLEAR")
rc, t, ran, _ = _pilot_run("`PROCESS: Pilot`", text=True)
check("PILOT5: text mode names the skips (gate rows and head line)",
      "SKIP" in t and "PROCESS: pilot, skipped claim-vs-rerun, close-without-fix, escalation-aging" in t
      and "FLOOR (advisory, nothing blocks): CLEAR" in t)
for label, line in (("no PROCESS line", None), ("PROCESS: standard", "PROCESS: standard"),
                    ("a junk value", "PROCESS: pilot-ish")):
    rc, j, ran, _ = _pilot_run(line)
    check(f"PILOT-STD: {label} still runs all seven gates and the three FAIL into ATTENTION",
          ran == set(ALL) and j["process"] == "standard" and j["close_or_block"] == "ATTENTION"
          and all(f"{s}:FAIL" in j["attention"] for s in PILOT_SKIP)
          and not any(g["verdict"] == "SKIP" for g in j["gates"].values()))

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: the floor verdict is computed from exit codes in both directions, in both "
      "modes (v3 advisory default, v2 blocking via NOSTROMO_FLOOR_BLOCKING=1); gates run concurrently; "
      "the slow-gate cache reuses only fresh, same-dir, input-unchanged verdicts")
