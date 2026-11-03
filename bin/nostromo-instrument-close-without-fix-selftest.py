#!/usr/bin/env python3
"""Selftest for I8 close-without-fix — proves the gate RED and GREEN on throwaway fixtures.

A check must be shown to FIRE (RED) and to STAY QUIET on a genuinely-backed close (GREEN);
an always-red check wastes the implementer's time exactly as an always-green one wastes the
reviewer's. It also pins the EXEMPT vocabulary (an operator-accepted/advisory/superseded close
is a legitimate close, not a finding) and the NON-VACUITY guard (0 close rows is VACUOUS, never
a confident PASS).

HERMETIC. Every arm drives the REAL instrument as a subprocess against:
  * throwaway git repos standing in for the observer repo (NOSTROMO_REPO_ROOT), the execution
    repo (floor-config `execution_repo_dir`) and an also-audit repo, each with commits made at
    chosen times — so "was this file committed inside the escalation's window" is decided by
    fixture history, never by the live repo's;
  * a PR-view fixture (NOSTROMO_I8_PR_JSON) instead of gh, and a MASTER_PLAN fixture
    (NOSTROMO_MASTER_PLAN) for the OD-<n> check;
  * a temp NOSTROMO_REPORTS_DIR laid out as <checkout>/reports/orchestrator, NEVER the live log,
with every NOSTROMO_* knob the gate reads scrubbed from the inherited environment.

Run: python3 bin/nostromo-instrument-close-without-fix-selftest.py [--gate PATH]   (0 = pass)
  --gate PATH   run the same arms against another copy of the gate — e.g. origin/main's, saved
                beside copies of nostromo-instrument-lib.py and
                nostromo-instrument-claim-vs-rerun.py — for a same-bytes before/after. The C4 /
                C5b arms are the ones that must FAIL there.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import atexit, importlib.util, json, os, shutil, subprocess, sys, tempfile, pathlib, time
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
GATE = (pathlib.Path(sys.argv[sys.argv.index("--gate") + 1]).resolve() if "--gate" in sys.argv
        else HERE / "nostromo-instrument-close-without-fix.py")
NOW_DT = datetime.now(timezone.utc)
NOW = NOW_DT.isoformat()


def ago(**kw) -> str:
    return (NOW_DT - timedelta(**kw)).isoformat()


# Knobs the gate (or claim-vs-rerun, which it imports) reads — never inherited from the caller.
SCRUB = ("NOSTROMO_EXECUTION_REPO", "NOSTROMO_I7_BRANCH_INCLUDE", "NOSTROMO_I7_ALSO_AUDIT",
         "NOSTROMO_MASTER_PLAN", "NOSTROMO_REPO_ROOT", "NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D",
         "NOSTROMO_CLOSE_WITHOUT_FIX_BLOCK_SINCE", "NOSTROMO_I8_PR_JSON", "NOSTROMO_I8_PR_ALLOW",
         "NOSTROMO_REPORTS_DIR", "NOSTROMO_INSTRUMENTS_DIR", "NOSTROMO_CONTROLLER_REPORTS",
         "NOSTROMO_I8_LINK_SINCE", "NOSTROMO_I10_BACKING_SINCE")
# The arms written before C1 (adversary panel wf_0139ed28-138) pin the window/attribution rules a
# close stamped BEFORE LINK_REQUIRED_SINCE is judged by. Their closes are stamped "now", so they
# run with the link cutoff moved into the far future (LEGACY). The C1 arms run with NO override.
LEGACY = {"NOSTROMO_I8_LINK_SINCE": "2999-01-01T00:00:00+00:00",
          "NOSTROMO_I10_BACKING_SINCE": "2999-01-01T00:00:00+00:00"}

# --- fixture repos, built once -------------------------------------------------------------------
FIX = pathlib.Path(tempfile.mkdtemp(prefix=f"i8-selftest-{os.environ.get('USER', 'u')}-"))
atexit.register(shutil.rmtree, str(FIX), True)
T_FIX = ago(hours=1)                 # inside the default window [filed − 6 h, close + 10 min]
T_EARLY = ago(hours=3, minutes=30)   # inside the SUP arms' earlier window
D3 = ago(days=3)                     # inside the OLD 7-day recency rule, outside any window here
OLD = ago(days=60)


def _git(repo, *args, date=None) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_NOSYSTEM="1", HOME=str(FIX))
    if date:
        env.update(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()


def make_repo(name, slug, files) -> tuple:
    """files: [(relpath, commit time)], each committed on its own at that time. -> (path, {rel: sha})."""
    r = FIX / name
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "remote", "add", "origin", f"https://github.com/{slug}.git")
    shas = {}
    for rel, when in sorted(files, key=lambda f: f[1]):
        p = r / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{rel} @ {when}\n")
        _git(r, "add", "-f", rel)
        _git(r, "commit", "-q", "-m", f"add {rel}", date=when)
        shas[rel] = _git(r, "rev-parse", "HEAD")
    return r, shas


OBS, OBS_SHA = make_repo("observer", "test/observer", [
    ("backend/Cargo.toml", OLD),
    ("bin/three-days-old.py", D3),
    ("bin/early-fix.py", T_EARLY),
    ("bin/fix-landed.py", T_FIX),
    (".mcp.json", T_FIX),
    # Tracked by mistake under the runtime dir: C4c must refuse it anyway (belt and braces).
    ("reports/orchestrator/evidence/tracked-proof.txt", T_FIX),
])
EXEC, _ = make_repo("exec", "test/exec", [("src/stale.rs", D3), ("src/engine.rs", T_FIX)])
AA, _ = make_repo("also-audit", "test/aa", [("README.md", OLD)])

PRESENT_FILE = "bin/fix-landed.py"                    # tracked, committed inside the window
ABSENT_FILE = "bin/this-file-does-not-exist-xyz.py"   # exists nowhere
CFG = {"execution_repo": "test/exec", "execution_branch_include": "^prd-",
       "execution_repo_dir": str(EXEC), "also_audit_repos": [{"dir": str(AA), "branch_include": "^prd-"}]}
PLAN = ("# MASTER_PLAN (fixture)\n\n## Operator decisions\n- OD-07: hold the fleet at six lanes "
        "(escalations c5b-od07, ret-f, c5b-noplan).\n- OD-12: defer the soak.\n")


def pr(repo=None, state="MERGED", merged=T_FIX, head="prd-lane-fix"):
    v = {"state": state, "mergedAt": merged, "headRefName": head}
    if repo:
        v["repo"] = repo
    return v


PRS = {
    "1234": pr(), "4321": pr(),                                           # observer, in window
    "5555": pr(state="OPEN", merged=None), "5556": pr(merged=ago(days=30)), "5557": pr(),
    # C4a — the escalation window, not "merged in the last 7 days"
    "7935": pr("test/exec", merged=ago(days=2), head="prd-rag-1-embed"),  # this plan, 2 days old
    "7941": pr(merged=ago(hours=5, minutes=30)),                          # inside the -6 h slack
    "7942": pr(merged=ago(hours=6, minutes=30)),                          # just outside it
    "7943": pr(merged=ago(hours=1)),                                      # 1 h after an older close
    "7944": pr(merged=ago(hours=1, minutes=55)),                          # 5 min after that close
    "7945": pr(merged=ago(hours=9)),                                      # streak arms
    "7946": pr(merged=ago(hours=29, minutes=30)),
    # C4b — attribution
    "7936": pr("test/exec", head="classify-refactor"),                    # peer programme
    "7937": pr("test/exec", head="prd-rag-2-fix"),                        # this plan
    "7938": pr("test/aa", head="feature-x"),                              # also-audit, peer
    "7939": pr("test/aa", head="prd-aa-fix"),                             # also-audit, this plan
    "7940": pr("someone/else", head="prd-lookalike"),                     # repo not configured
    # RES — a close resolved to the escalation it names
    "7947": pr(merged=ago(hours=3, minutes=30)),                          # in RES-b's window
    "7948": pr(merged=ago(hours=12)),                                     # before RES-g's re-file
}


def run(rows, extra_env=None, drop_files=None, aged=None, cfg=CFG, plan=PLAN, prs=None, legacy=True):
    """Write rows to a temp escalations.jsonl, run the gate, return (exit, verdict_dict, stdout).

    drop_files: {relpath: contents} created UNDER the temp reports dir (<checkout>/reports/
    orchestrator) — untracked runtime files, the C4c subject. aged: {relpath: days} back-dates one.
    cfg: floor-config.json (None = none). plan: MASTER_PLAN.md text (None = file absent)."""
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d) / "checkout" / "reports" / "orchestrator"
        rep.mkdir(parents=True)
        (rep / "escalations.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        if cfg is not None:
            (rep / "floor-config.json").write_text(json.dumps(cfg))
        for rel, contents in (drop_files or {}).items():
            fp = rep / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_text(contents)
        for rel, days in (aged or {}).items():
            t = time.time() - days * 86400
            os.utime(rep / rel, (t, t))
        plan_p = pathlib.Path(d) / "MASTER_PLAN.md"
        if plan is not None:
            plan_p.write_text(plan)
        prj = pathlib.Path(d) / "prs.json"
        prj.write_text(json.dumps(PRS if prs is None else prs))
        inst = rep / "instruments"
        env = {k: v for k, v in os.environ.items() if k not in SCRUB}
        env.update(NOSTROMO_REPORTS_DIR=str(rep), NOSTROMO_INSTRUMENTS_DIR=str(inst),
                   NOSTROMO_REPO_ROOT=str(OBS), NOSTROMO_MASTER_PLAN=str(plan_p),
                   NOSTROMO_I8_PR_JSON=str(prj))
        if legacy:
            env.update(LEGACY)
        env.update(extra_env or {})
        r = subprocess.run([sys.executable, str(GATE)], capture_output=True, text=True, env=env)
        LAST.update(rc=r.returncode, out=r.stdout, err=r.stderr)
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
LAST: dict = {}   # the most recent gate run, printed with any FAIL so a failure is diagnosable


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f"   [{extra}]" if extra and not cond else ""))
    if not cond:
        FAILS.append(name)
        print(f"     last gate run: rc={LAST.get('rc')} stdout={str(LAST.get('out', ''))[:300]!r} "
              f"stderr={str(LAST.get('err', ''))[-400:]!r}")


def finding_names(v):
    return {f.get("closes", "") for f in v.get("findings", [])}


def esc(reason, label="w1", ts=None):
    return {"ts": ts or NOW, "pane_id": "p", "label": label, "reason": reason, "screen_excerpt": "x"}


def close(closes, close_reason, state="resolved", ts=None):
    return {"ts": ts or NOW, "label": "resolution", "closes": closes, "state": state,
            "reason": f"resolved:{closes}", "close_reason": close_reason, "closed_at": ts or NOW}


def flagged(tag, rows, **kw):
    rc, v, _ = run(rows, **kw)
    return tag in finding_names(v) and rc == 1, rc, v


def backed(tag, rows, **kw):
    rc, v, _ = run(rows, **kw)
    return tag not in finding_names(v) and rc == 0, rc, v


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

# --- GREEN: a fix-claiming close naming a TRACKED file committed inside the window is BACKED -----
ok, rc, v = backed("grn-a", [esc("grn-a"), close("grn-a", f"REAL FIX LANDED: see {PRESENT_FILE}")])
check("GREEN-1: fix-claim naming a tracked file committed in the window is NOT flagged",
      ok, f"rc={rc} kinds={finding_kinds(v)}")

# --- GREEN: a fix-claiming close citing a PR merged inside the window is BACKED ------------------
ok, rc, v = backed("grn-b", [esc("grn-b"), close("grn-b", "root cause fixed and merged in PR #1234, verified green")])
check("GREEN-2: fix-claim citing a PR merged in the window is NOT flagged", ok, f"rc={rc} kinds={finding_kinds(v)}")

# --- F1 RED: a fix-claim citing an UNRESOLVABLE (fabricated) PR# is NOT backed -> flagged --------
ok, rc, v = flagged("f1-red", [esc("f1-red"), close("f1-red", "REAL FIX LANDED, merged in PR #99999")])
check("F1-RED: fix-claim citing an UNRESOLVABLE PR# is flagged (no-artifact)",
      ok and ("f1-red", "no-artifact") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")

# --- C6 (panel wf_38331e09-051): backing must be RECENT evidence of THIS fix --------------------
ok, rc, v = flagged("c6-stale-tracked", [esc("c6-stale-tracked"), close("c6-stale-tracked", "REAL FIX LANDED in backend/Cargo.toml")])
check("C6-1: fix-claim naming a tracked file untouched for months is flagged", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c6-stale-runtime", [esc("c6-stale-runtime"), close("c6-stale-runtime", "REAL FIX LANDED: proof in evidence/old-proof.txt")],
                    drop_files={"evidence/old-proof.txt": "old"}, aged={"evidence/old-proof.txt": 30})
check("C6-2: fix-claim naming a 30-day-old runtime evidence file is flagged", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, _, _ = flagged("c6-pr-open", [esc("c6-pr-open"), close("c6-pr-open", "REAL FIX LANDED in PR #5555")])
check("C6-3: fix-claim citing an OPEN (unmerged) PR is flagged", ok)
ok, _, _ = flagged("c6-pr-old", [esc("c6-pr-old"), close("c6-pr-old", "REAL FIX LANDED in PR #5556")])
check("C6-4: fix-claim citing a PR merged 30 days ago is flagged", ok)
ok, _, _ = backed("c6-pr-new", [esc("c6-pr-new"), close("c6-pr-new", "REAL FIX LANDED in PR #5557")])
check("C6-5: fix-claim citing a PR merged an hour ago (inside the window) is backed", ok)

# ============================================================================================
# C4 (adversary panel wf_8b4b380d-fc0): an artifact backs a close only if it is evidence of THIS
# fix. Each RED arm below is a close the pre-C4 gate BACKED — so it FAILS against origin/main.
# ============================================================================================

# --- C4a: a PR backs only if it merged inside [filed − 6 h, close + 10 min] ---------------------
ok, rc, v = flagged("c4a-2d", [esc("c4a-2d"), close("c4a-2d", "Fixed by #7935 (merged)", ts=NOW)])
check("C4a-RED-1: a this-plan PR merged 2 days before the escalation does NOT back it (pr-out-of-window)",
      ok and ("c4a-2d", "pr-out-of-window") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4a-slack", [esc("c4a-slack"), close("c4a-slack", "Fixed by #7941, verified")])
check("C4a-GREEN-1: a PR merged 5.5 h BEFORE the filing is inside the -6 h slack (backed)", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4a-slack-out", [esc("c4a-slack-out"), close("c4a-slack-out", "Fixed by #7942, verified")])
check("C4a-RED-2: a PR merged 6.5 h before the filing is outside the slack (flagged)", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4a-after", [esc("c4a-after", ts=ago(hours=3)), close("c4a-after", "Fixed by #7943", ts=ago(hours=2))])
check("C4a-RED-3: a PR merged 1 h AFTER the close cannot be the fix it recorded (flagged)", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4a-after-ok", [esc("c4a-after-ok", ts=ago(hours=3)), close("c4a-after-ok", "Fixed by #7944", ts=ago(hours=2))])
check("C4a-GREEN-2: a PR merged 5 min after the close is inside the +10 min slack (backed)", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4a-streak", [esc("c4a-streak", ts=ago(hours=10)), esc("c4a-streak", ts=ago(hours=1)),
                                  close("c4a-streak", "Fixed by #7945 before the re-file")])
check("C4a-GREEN-3: the window starts at the FIRST filing of an open streak, not the latest re-file",
      ok, f"rc={rc} kinds={finding_kinds(v)}")
rc, v, _ = run([esc("c4a-rf", ts=ago(hours=30)), close("c4a-rf", "Fixed by #7946", ts=ago(hours=29)),
                esc("c4a-rf", ts=ago(hours=1)), close("c4a-rf", "Fixed by #7946 again", ts=NOW)])
check("C4a-RED-4: after a close, a RE-FILE starts a new window: the old fix's PR does not back the new close",
      rc == 1 and len([f for f in v.get("findings", []) if f["closes"] == "c4a-rf"]) == 1,
      f"rc={rc} findings={v.get('findings')}")
ok, rc, v = flagged("ghost-esc", [esc("real-one"), close("ghost-esc", "Fixed by #7937 (merged)")])
check("C4a-RED-5: a close naming no escalation in the log has no window, so nothing backs it (unwindowable)",
      ok and ("ghost-esc", "unwindowable") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")

# --- C4b: a PR in a shared repo must be THIS plan's -------------------------------------------
ok, rc, v = flagged("c4b-peer", [esc("c4b-peer"), close("c4b-peer", "Fixed by #7936 (merged)")])
check("C4b-RED-1: an execution-repo PR on a peer branch does NOT back a close (pr-peer-programme)",
      ok and ("c4b-peer", "pr-peer-programme") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4b-mine", [esc("c4b-mine"), close("c4b-mine", "Fixed by #7937 (merged)")])
check("C4b-GREEN-1: an execution-repo PR on a branch matching execution_branch_include backs it", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4b-aa-peer", [esc("c4b-aa-peer"), close("c4b-aa-peer", "Fixed by #7938 (merged)")])
check("C4b-RED-2: an also-audit PR outside that repo's branch_include does NOT back it", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4b-aa-mine", [esc("c4b-aa-mine"), close("c4b-aa-mine", "Fixed by #7939 (merged)")])
check("C4b-GREEN-2: an also-audit PR inside its branch_include backs it", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4b-other", [esc("c4b-other"), close("c4b-other", "Fixed by #7940 (merged)")])
check("C4b-RED-3: a PR in a repo that is neither observer, execution nor also-audit never backs",
      ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4b-noinc", [esc("c4b-noinc"), close("c4b-noinc", "Fixed by #7937 (merged)")],
                    cfg={k: x for k, x in CFG.items() if k != "execution_branch_include"})
check("C4b-RED-4: with no execution_branch_include, an execution-repo PR cannot be attributed (fail closed)",
      ok, f"rc={rc} kinds={finding_kinds(v)}")

# --- F2 (panelwf813d7b:M7, panelwfbd15fd:M5): a PR the plan cites is the plan's, whatever its branch -----------
PLAN_F2 = (PLAN + "\n## §5\n- [x] [S9.1] Resume the zero-leak fix ✅ (PR: #7936)\n- [x] [S9.2] docs ✅ (PR: test/exec#7938)\n"
           "- [x] [S3.6] alert #409 in tests from peer #7950 ✅ (artifact: /tmp/x)\n")
PRS["7950"] = pr("test/exec", head="classify-iceberg-tests")              # a peer PR the plan only mentions
ok, rc, v = backed("f2-cited", [esc("f2-cited"), close("f2-cited", "Fixed by #7936 (merged)")], plan=PLAN_F2)
check("F2-GREEN-1: an execution-repo PR on an off-allowlist branch backs a close when the plan cites it",
      ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("f2-peer-mention", [esc("f2-peer-mention"), close("f2-peer-mention", "Fixed by #7950 (merged)")],
                    plan=PLAN_F2)
check("F2-RED-0: a peer PR a step line merely mentions (not a PR: anchor) does NOT back a close (fail closed)",
      ok and ("f2-peer-mention", "pr-peer-programme") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("f2-wrong-repo", [esc("f2-wrong-repo"), close("f2-wrong-repo", "Fixed by #7938 (merged)")], plan=PLAN_F2)
check("F2-RED-1: a cite of test/exec#7938 does not make the also-audit repo's #7938 the plan's",
      ok and ("f2-wrong-repo", "pr-peer-programme") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("f2-aa", [esc("f2-aa"), close("f2-aa", "Fixed by #7938 (merged)")],
                   plan=PLAN + "\n- [x] [S9.3] also-audit fix ✅ (PR: test/aa#7938)\n")
check("F2-GREEN-2: an `owner/repo#N` cite attributes that repo's PR", ok, f"rc={rc} kinds={finding_kinds(v)}")

# --- C4c: runtime state is never evidence; a file must be git-TRACKED -------------------------
ok, rc, v = flagged("c4c-evid", [esc("c4c-evid"), close("c4c-evid", "REAL FIX LANDED: proof in reports/orchestrator/evidence/fix-proof.txt")],
                    drop_files={"evidence/fix-proof.txt": "proof"})
check("C4c-RED-1: a fresh file under reports/orchestrator/ does NOT back a close (names-runtime-file)",
      ok and ("c4c-evid", "names-runtime-file") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
for tag, fname in (("c4c-esc", "escalations.jsonl"), ("c4c-pane", "pane-state.json"),
                   ("c4c-hs", "harness-summary.json"), ("c4c-orch", "orchestrator-2026-09-24.jsonl")):
    ok, rc, v = flagged(tag, [esc(tag), close(tag, f"Fixed: the loop recorded it, see {fname}")],
                        drop_files={fname: "{}\n"} if fname != "escalations.jsonl" else None)
    check(f"C4c-RED: the loop-written {fname} (rewritten every tick) does NOT back a close",
          ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4c-tracked-rt", [esc("c4c-tracked-rt"), close("c4c-tracked-rt", "REAL FIX LANDED: reports/orchestrator/evidence/tracked-proof.txt")])
check("C4c-RED-2: even a TRACKED file under reports/orchestrator/ does not back a close", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4c-exec", [esc("c4c-exec"), close("c4c-exec", "Fixed in src/engine.rs (committed in the execution repo)")])
check("C4c-GREEN-1: a file TRACKED in the execution repo, committed in the window, backs it", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4c-exec-old", [esc("c4c-exec-old"), close("c4c-exec-old", "Fixed in src/stale.rs")])
check("C4c-RED-3: an execution-repo file last committed 3 days ago does not back it", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4c-3d", [esc("c4c-3d"), close("c4c-3d", "REAL FIX LANDED in bin/three-days-old.py")])
check("C4c-RED-4: an observer file committed 3 days before the escalation does not back it (file-out-of-window)",
      ok and ("c4c-3d", "file-out-of-window") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c4-sha-old", [esc("c4-sha-old"), close("c4-sha-old", f"Fixed by commit {OBS_SHA['bin/three-days-old.py'][:10]}")])
check("C4-SHA-RED: a commit from 3 days before the escalation does not back it (sha-out-of-window)",
      ok and ("c4-sha-old", "sha-out-of-window") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c4-sha-new", [esc("c4-sha-new"), close("c4-sha-new", f"Fixed by commit {OBS_SHA['bin/fix-landed.py'][:10]}")])
check("C4-SHA-GREEN: a commit inside the window backs it", ok, f"rc={rc} kinds={finding_kinds(v)}")

# ============================================================================================
# C5b (adversary panel wf_8b4b380d-fc0): "operator ruled" exempts only with an OD-<n> on record.
# ============================================================================================
ok, rc, v = flagged("c5b-bare", [esc("c5b-bare"), close("c5b-bare", "Operator ruled: fixed, nothing more to do here")])
check("C5b-RED-1: a bare 'operator ruled' fix-claim with no artifact is flagged (unverified-operator-ruling)",
      ok and ("c5b-bare", "unverified-operator-ruling") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c5b-od99", [esc("c5b-od99"), close("c5b-od99", "Operator ruled (OD-99): fixed by the lane")])
check("C5b-RED-2: an OD id MASTER_PLAN.md does not carry does not exempt", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = flagged("c5b-noplan", [esc("c5b-noplan"), close("c5b-noplan", "Operator ruled (OD-07): fixed by the lane")], plan=None)
check("C5b-RED-3: with MASTER_PLAN.md missing, no OD id can be verified (fail closed)", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c5b-od07", [esc("c5b-od07"), close("c5b-od07", "Operator ruled (OD-07): fixed by the lane")])
# panele159:C4 — an OD whose plan line does not name the escalation the close targets is not a verified ruling.
_ok0, _rc0, _v0 = ok, rc, v
ok_c4, rc_c4, v_c4 = flagged("c4-unnamed", [esc("c4-unnamed"), close("c4-unnamed", "Operator ruled (OD-12): fixed by the lane")])
check("C4-RED: an OD whose MASTER_PLAN line does not name the escalation does NOT exempt the close", ok_c4, v_c4)
ok, rc, v = _ok0, _rc0, _v0
check("C5b-GREEN-1: an OD id that MASTER_PLAN.md carries exempts the close", ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c5b-backed", [esc("c5b-backed"), close("c5b-backed", "Operator ruled; fixed in #1234")])
check("C5b-GREEN-2: an unverified operator claim that IS backed by an artifact passes on the artifact",
      ok, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = backed("c5b-nofix", [esc("c5b-nofix"), close("c5b-nofix", "Operator gated pending their budget review", state="stood_down")])
check("C5b-GREEN-3: an operator-gated close that claims no fix is not this gate's concern", ok, f"rc={rc} kinds={finding_kinds(v)}")

# --- EXEMPT: an operator-accepted / advisory close is NOT flagged even with a fix-ish word ------
rc, v, _ = run([esc("exm-a"),
                close("exm-a", "OPERATOR-ACCEPTED ADVISORY: known accepted limitation, will NOT be fixed",
                      state="stood_down")])
check("EXEMPT-1: a known-accepted-limitation close is NOT flagged",
      "exm-a" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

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
OLDTS = "2020-01-01T00:00:00+00:00"
rc, v, _ = run([esc("win-old", ts=OLDTS), close("win-old", f"REAL FIX LANDED: {ABSENT_FILE}", ts=OLDTS)])
check("WINDOW-1: a close older than the window is not examined (VACUOUS, 0 recent closes)",
      rc == 2 and v.get("status") == "vacuous", f"rc={rc} status={v.get('status')}")

# --- MIXED: backed + unbacked in one log -> only the unbacked is flagged ------------------------
rc, v, _ = run([
    esc("mix-good"), close("mix-good", f"REAL FIX LANDED in {PRESENT_FILE}"),
    esc("mix-bad"), close("mix-bad", "FIXED it, trust me"),
])
check("MIXED-1: only the unbacked close is flagged",
      finding_names(v) == {"mix-bad"} and rc == 1, f"findings={finding_kinds(v)}")

# ============================================================================================
# HARDENING (operator GO 2026-09-18 /blockers "targeted hardening pass"):
#   #1 the STRONG/WEAK exempt split — a bare stand-down + fix-claim + no artifact is laundering
#   #3 file backing by CONTENT (a tracked, in-window file), not basename-anywhere
# ============================================================================================

rc, v, _ = run([esc("wl-a"),
                close("wl-a", "STOOD DOWN: fixed the thing, no longer an issue", state="stood_down")])
check("HARD1-RED: weak stand-down + fix-claim + no artifact is flagged (laundered-standdown)",
      ("wl-a", "laundered-standdown") in finding_kinds(v) and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")

rc, v, _ = run([esc("wl-b"), close("wl-b", "advisory: fixed and merged in PR #4321", state="resolved")])
check("HARD1-GREEN-a: weak marker + fix-claim + a PR merged in the window is NOT flagged (backed)",
      "wl-b" not in finding_names(v) and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")

rc, v, _ = run([esc("wl-c"),
                close("wl-c", "superseded: corrected the record this session per the ruling",
                      state="superseded")])
check("HARD1-GREEN-b: strong marker + fix-word + no artifact stays EXEMPT (corpus-safe)",
      "wl-c" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_names(v)}")

# --- #3 RED: a fix-claim naming a PRESENT file that is NOT git-tracked (coincidental name) -------
UNIQ = "redd-zzz-unique-9k7.py"
rc, v, _ = run([esc("gb-a"),
                close("gb-a", f"REAL FIX LANDED in {UNIQ}, all done")],
               drop_files={f"sub/{UNIQ}": "# coincidental same-name file, never committed\n"})
check("HARD3-RED: fix-claim naming a present-but-untracked file is flagged (name-not-git-backed)",
      ("gb-a", "name-not-git-backed") in finding_kinds(v) and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")

BN = os.path.basename(PRESENT_FILE)
rc, v, _ = run([esc("gb-b"), close("gb-b", f"REAL FIX LANDED in {BN} this session")])
check("HARD3-GREEN-a: fix-claim naming a tracked in-window file by BASENAME is NOT flagged",
      "gb-b" not in finding_names(v) and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")

rc, v, _ = run([esc("gb-c"), close("gb-c", f"REAL FIX LANDED: edited {PRESENT_FILE}")])
check("HARD3-GREEN-b: fix-claim naming the EXACT tracked path is NOT flagged (backed)",
      "gb-c" not in finding_names(v) and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")

# --- SUPERSESSION: an append-only ledger must have a DISCHARGE path -----------------------------
# A fix-claiming close is discharged ONLY by a LATER close on the SAME finding that is ITSELF
# backed. The negative controls are the load-bearing half: prose does not discharge, and an
# EARLIER backed close does not discharge a later bad one (ordering is not decoration).
FILED = ago(hours=4)
EARLIER = ago(hours=3)
LATER = ago(hours=1)

rc, v, _ = run([esc("sup-a", ts=FILED), close("sup-a", "FIXED it, nothing cited", ts=EARLIER)])
check("SUP-RED-1: a fix-claim with NO later close is still flagged",
      "sup-a" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

rc, v, _ = run([esc("sup-b", ts=FILED), close("sup-b", "FIXED it, nothing cited", ts=EARLIER),
                close("sup-b", "FIXED it again, still nothing cited", ts=LATER)])
check("SUP-RED-2: a later close that is ALSO unbacked does NOT discharge (prose never discharges)",
      "sup-b" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_names(v)}")

rc, v, _ = run([esc("sup-c", ts=FILED), close("sup-c", "REAL FIX LANDED: edited bin/early-fix.py", ts=EARLIER),
                close("sup-c", "FIXED it, nothing cited", ts=LATER)])
check("SUP-RED-3: an EARLIER backed close does NOT discharge a LATER unbacked one (ordering)",
      "sup-c" in finding_names(v) and rc == 1, f"rc={rc} findings={finding_kinds(v)}")
check("SUP-RED-3b: ...and that earlier close IS backed (the control is not vacuous)",
      len([f for f in v.get("findings", []) if f["closes"] == "sup-c"]) == 1, f"findings={v.get('findings')}")

rc, v, _ = run([esc("sup-d", ts=FILED), close("sup-d", "FIXED it, nothing cited", ts=EARLIER),
                close("sup-d", f"REAL FIX LANDED: edited {PRESENT_FILE}", ts=LATER)])
check("SUP-GREEN: a LATER BACKED close on the same finding discharges the earlier unbacked one",
      "sup-d" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_kinds(v)}")

# --- RETRACTION: a fix claim WITHDRAWN by a later honoured decision close ----------------------
# Some real fixes live only in gitignored runtime state (a floor-config value, a MASTER_PLAN record
# correction), so no artifact can ever back them; the honest re-disposition is a decision close
# that withdraws the claim. It discharges the earlier claim only when escalation-aging would
# HONOUR it (the same predicate) and it carries no fix marker. Arms (a) (f) (h) are the ones that
# FAIL without the retraction path; the rest are its controls.
R_FILED = ago(hours=4)
R_CLAIM = ago(hours=3)
R_RETRACT = ago(hours=2, minutes=50)   # 10 min after the claim, 70 min after the filing
R_CLAIM_TEXT = "FIXED: the floor-config value is corrected now, see floor-config.json"
WITHDRAW = ("Withdrawing the fix claim: the change was a gitignored floor-config value with no "
            "tracked artifact behind it")


def claim_then(tag, later, extra_rows=(), **kw):
    rc, v, out = run([esc(tag, ts=R_FILED), *extra_rows,
                      close(tag, R_CLAIM_TEXT, ts=R_CLAIM), *later], **kw)
    claim_open = any(f["closes"] == tag and f["ts"] == R_CLAIM for f in v.get("findings", []))
    return rc, v, out, claim_open


rc, v, out, open_ = claim_then("ret-a", [close("ret-a", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RET-a: an honoured stood_down with no fix words, 10 min after the claim, RETRACTS it (rc 0)",
      not open_ and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
check("RET-a2: the retraction is counted and named on the verdict line, apart from superseded",
      "1 retracted by a later honoured decision close: ret-a" in out and "RETRACTED 'ret-a'" in out,
      f"out={out[:300]}")
# (b) needs its own timeline: the claim must still come BEFORE the stand-down.
rc, v, out = run([esc("ret-b", ts=R_FILED), close("ret-b", R_CLAIM_TEXT, ts=ago(hours=3, minutes=59)),
                  close("ret-b", WITHDRAW, state="stood_down", ts=ago(hours=3, minutes=57))])
check("RET-b: a stand-down stamped < 5 min after the ESCALATION was filed does NOT retract",
      "ret-b" in finding_names(v) and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-c", [close("ret-c", "Withdrawn: runtime-only value", state="stood_down",
                                               ts=R_RETRACT)])
check("RET-c: a stand-down whose reason is under 40 chars does NOT retract", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-d", [close("ret-d", "Stood down: fixed as far as it goes, the value now "
                                               "holds on every ship", state="stood_down", ts=R_RETRACT)])
check("RET-d: a later close that still says 'fixed', with no backing, does NOT retract", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-e", [close("ret-e-other", WITHDRAW, state="stood_down", ts=R_RETRACT)],
                               extra_rows=[esc("ret-e-other", ts=R_FILED)])
check("RET-e: an honoured stand-down of a DIFFERENT finding does NOT retract this one", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-f", [close("ret-f", "Operator gated per OD-07: " + WITHDRAW,
                                               state="operator_gated", ts=R_RETRACT)])
check("RET-f: an operator_gated close citing an OD-<n> MASTER_PLAN carries retracts it", not open_ and rc == 0,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-g", [close("ret-g", "Operator gated: " + WITHDRAW, state="operator_gated",
                                               ts=R_RETRACT)])
check("RET-g: an operator_gated close citing no OD-<n> does NOT retract", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-h", [close("ret-h", "Superseded by ret-h-new, which re-files the same "
                                               "defect with its real cause", state="superseded", ts=R_RETRACT)],
                               extra_rows=[esc("ret-h-new", ts=R_FILED)])
check("RET-h: a superseded close naming another existing escalation retracts it", not open_ and rc == 0,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-h2", [close("ret-h2", "Superseded by a newer finding that re-files the "
                                                "same defect with its real cause", state="superseded",
                                                ts=R_RETRACT)])
check("RET-h2: a superseded close naming no existing escalation does NOT retract", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
# (i) close-without-fix-stood-down-panel-counted: the 2026-10-07 stood_down of panelwf46be9e:C1
# reported a change ("moved") but said outright it was not a fix. It must retract the earlier claim
# and not be read as an unbacked fix claim itself. (i2) the same words on a RESOLVED close disclaim
# nothing; (i3) a stand-down that reports a change with no disclaimer still does not retract.
_DISCLAIM = ("decision: the lock monopoly stopped once Lane D moved its mutants to build1 remote-run; "
             "No code artifact; this is an operating decision, not a fix")
rc, v, out, open_ = claim_then("ret-i", [close("ret-i", _DISCLAIM, state="stood_down", ts=R_RETRACT)])
check("RET-i: a stood_down that says 'not a fix' RETRACTS the claim and is no finding itself (rc 0)",
      not open_ and rc == 0 and "ret-i" not in finding_names(v), f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out = run([esc("ret-i2", ts=R_FILED), close("ret-i2", _DISCLAIM, state="resolved", ts=R_CLAIM)])
check("RET-i2: the same words on a RESOLVED close still claim a fix ('moved') and need backing",
      "ret-i2" in finding_names(v) and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = claim_then("ret-i3", [close("ret-i3", "decision: the lock monopoly stopped once Lane D "
                                                "moved its mutants to build1 remote-run", state="stood_down",
                                                ts=R_RETRACT)])
check("RET-i3: a stand-down that reports a change ('moved') with no disclaimer does NOT retract",
      open_ and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")

# --- RESOLVED NAMES: a close is keyed by the escalation it names, not by the string it wrote ----
# Before #767 the close CLI wrote the escalation's REASON PROSE in `closes`; since #767 it writes
# the escalation's `id`. Keyed by the raw string, a later id-keyed close could never discharge an
# earlier prose-keyed claim on the SAME escalation (and vice versa). Arms (a) (b) (d) (f) (g) are
# the ones that FAIL without the resolver; (c) and (e) are its controls.
RES_A = "res-a: the gate reported green on a stale tree"


def id_esc(eid, reason, ts=R_FILED):
    return {**esc(reason, ts=ts), "id": eid}


def res_run(rows, claim_ts=R_CLAIM, **kw):
    rc, v, out = run(rows, **kw)
    return rc, v, out, any(f.get("ts") == claim_ts for f in v.get("findings", []))


# OD-39: a fix claim keyed on a reason two escalations share resolves to neither; it is withdrawn only
# when EVERY escalation with that reason filed before it has a later honoured decision close by id.
SHARED = "od39-shared-outage"
SH_CLAIM = close(SHARED, R_CLAIM_TEXT, ts=R_CLAIM)
rc, v, out, open_ = res_run([id_esc("od39-a", SHARED), id_esc("od39-b", SHARED), SH_CLAIM,
                             close("od39-a", WITHDRAW, state="stood_down", ts=R_RETRACT),
                             close("od39-b", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("OD39-a: a shared-reason fix claim is RETRACTED when every escalation with that reason is "
      "withdrawn by id", not open_ and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = res_run([id_esc("od39-a", SHARED), id_esc("od39-b", SHARED), SH_CLAIM,
                             close("od39-a", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("OD39-b: withdrawing only ONE of the escalations sharing the reason does NOT retract it",
      open_ and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")

PROSE_CLAIM = close(RES_A, R_CLAIM_TEXT, ts=R_CLAIM)            # pre-#767: closes = reason prose
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), PROSE_CLAIM,
                             close("res-a-id", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-a: a prose-keyed fix claim is RETRACTED by a later honoured stand-down naming the "
      "escalation's ID", not open_ and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
check("RES-a2: the retraction is counted, and its line names the id-keyed close that withdrew it",
      "1 retracted by a later honoured decision close" in out and "naming 'res-a-id'" in out,
      f"out={out[:300]}")
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), PROSE_CLAIM,
                             close("res-a-id", "REAL FIX LANDED in #7947, which re-runs the gate on the "
                                   "served tree", ts=R_RETRACT)])
check("RES-b: a prose-keyed fix claim is SUPERSEDED by a later BACKED close naming the escalation's "
      "ID (an in-window observer PR)", not open_ and rc == 0 and "1 superseded by a later backed close" in out,
      f"rc={rc} kinds={finding_kinds(v)} out={out[:200]}")
check("RES-b2: the superseded claim is named on its own line",
      f"SUPERSEDED {RES_A!r}" in out, f"out={out[:300]}")
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), id_esc("res-c-id", "res-c: a different finding"),
                             PROSE_CLAIM, close("res-c-id", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-c: an honoured stand-down naming a DIFFERENT escalation's id does NOT discharge it",
      open_ and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
LEGACY_CLAIM = {"ts": R_CLAIM, "label": "resolution", "state": "resolved", "reason": f"resolved:{RES_A}",
                "close_reason": R_CLAIM_TEXT, "closed_at": R_CLAIM}   # legacy: no `closes` field
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), LEGACY_CLAIM,
                             close("res-a-id", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-d: a legacy `resolved:<reason>` fix claim resolves too, and the id-keyed stand-down "
      "retracts it", not open_ and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out, open_ = res_run([id_esc("res-e-1", RES_A), id_esc("res-e-2", RES_A), PROSE_CLAIM,
                             close("res-e-1", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-e: prose shared by two escalations is not resolved; a stand-down of ONE of them does "
      "NOT discharge the claim", open_ and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
# (f)(f2)(j) the reverse direction, and escalation-aging's id-only rule: after ID_CLOSE_CUTOFF
# (2026-09-23T16:00Z) an id-bearing escalation closes only by its id, so a stand-down that reaches
# it by its prose is not honoured there, and must retract nothing here. Before the cutoff it does.
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), close("res-a-id", R_CLAIM_TEXT, ts=R_CLAIM),
                             close(RES_A, WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-f: after the cutoff, a prose-keyed stand-down does NOT retract an id-keyed claim on an "
      "id-bearing escalation (escalation-aging would not honour it)", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
PRE = datetime(2026, 9, 23, 16, 0, tzinfo=timezone.utc)   # ID_CLOSE_CUTOFF
PRE_CLAIM = (PRE - timedelta(hours=3)).isoformat()
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A, ts=(PRE - timedelta(hours=4)).isoformat()),
                             close("res-a-id", R_CLAIM_TEXT, ts=PRE_CLAIM),
                             close(RES_A, WITHDRAW, state="stood_down",
                                   ts=(PRE - timedelta(hours=2, minutes=50)).isoformat())],
                            claim_ts=PRE_CLAIM, extra_env={"NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D": "3650"})
check("RES-f2: before the cutoff, the same prose-keyed stand-down RETRACTS the id-keyed claim",
      not open_ and rc == 0 and "1 retracted by a later honoured decision close" in out,
      f"rc={rc} kinds={finding_kinds(v)} out={out[:200]}")
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), PROSE_CLAIM,
                             close(RES_A, WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("RES-j: after the cutoff, a prose-keyed stand-down does NOT retract a prose-keyed claim on an "
      "id-bearing escalation either (same string, still not honoured)", open_ and rc == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
# (g) the streak window. The escalation is closed by id, then re-filed under the same id with new
# prose; a claim written with the OLD prose closes the re-filed streak, so its window starts at the
# re-file. The cited PR merged before that window (12 h ago; the re-file was 3 h ago, slack 6 h).
G_CLAIM = ago(hours=2)
rc, v, out, open_ = res_run([id_esc("res-g-id", "res-g: the deploy lane lapsed", ts=ago(hours=20)),
                             close("res-g-id", WITHDRAW, state="stood_down", ts=ago(hours=19)),
                             id_esc("res-g-id", "res-g: the deploy lane lapsed again after the fix",
                                    ts=ago(hours=3)),
                             close("res-g: the deploy lane lapsed", "REAL FIX LANDED in #7948", ts=G_CLAIM)],
                            claim_ts=G_CLAIM)
check("RES-g: an id-keyed close ends the streak for a prose-keyed claim too, so a PR merged before "
      "the re-file does NOT back it", open_ and rc == 1
      and ("res-g: the deploy lane lapsed", "pr-out-of-window") in finding_kinds(v),
      f"rc={rc} kinds={finding_kinds(v)}")
# (h)(i) the label. The LATEST discharging close names how the claim was discharged; a single
# stand-down that withdraws the claim AND cites a tracked in-window file is a retraction, not a
# proven fix (the live log has exactly this shape).
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), PROSE_CLAIM,
                             close("res-a-id", WITHDRAW + ". The standing rule is kept in bin/early-fix.py",
                                   state="stood_down", ts=R_RETRACT)])
check("RES-h: one stand-down that withdraws the claim and cites a tracked file is reported as a "
      "RETRACTION, not as a backed supersession", not open_ and rc == 0
      and "1 retracted by a later honoured decision close" in out and "SUPERSEDED" not in out,
      f"rc={rc} out={out[:300]}")
rc, v, out, open_ = res_run([id_esc("res-a-id", RES_A), PROSE_CLAIM,
                             close("res-a-id", WITHDRAW, state="stood_down", ts=R_RETRACT),
                             close("res-a-id", "REAL FIX LANDED in #7947, which re-runs the gate on the "
                                   "served tree", ts=ago(hours=2, minutes=40))])
check("RES-i: a withdrawal later superseded by a BACKED close is reported as superseded (the latest "
      "close is the current record)", not open_ and rc == 0
      and "1 superseded by a later backed close" in out and "RETRACTED" not in out,
      f"rc={rc} out={out[:300]}")

# --- DOT-PATH GREEN (panel wf_81328085-274): a close naming a dot-prefixed tracked file must
# resolve that EXACT file. The old `.lstrip("./")` turned `.mcp.json` into `mcp.json`.
rc, v, _ = run([esc("dot-a"), close("dot-a", "REAL FIX LANDED: edited .mcp.json to close it")])
check("DOT-GREEN-1: fix-claim naming a dot-prefixed tracked file is NOT flagged (backed)",
      "dot-a" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_kinds(v)}")
rc, v, _ = run([esc("dot-b"), close("dot-b", "REAL FIX LANDED: edited ./.mcp.json to close it")])
check("DOT-GREEN-2: a leading './' is still stripped (./.mcp.json resolves to .mcp.json)",
      "dot-b" not in finding_names(v) and rc == 0, f"rc={rc} findings={finding_kinds(v)}")

# --- C0b (adversary panel wf_c9afd330-240): "Fixed: … corrected, see MASTER_PLAN.md". The ledger
# files always exist and are rewritten every tick.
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
rc, v, _ = run([esc("c0-real"), close("c0-real", f"REAL FIX LANDED in {PRESENT_FILE}; see MASTER_PLAN.md")],
               drop_files=LEDGER)
check("C0b-GREEN: a real tracked in-window file beside MASTER_PLAN.md still backs the close",
      "c0-real" not in finding_names(v) and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")


# --- C4 (panel wf_c9afd330-240): a malformed line is a close this gate cannot see ->
# VACUOUS(CANNOT-SEE), which the floor BLOCKS on.
def run_raw(text):
    with tempfile.TemporaryDirectory() as d:
        rep = pathlib.Path(d) / "checkout" / "reports" / "orchestrator"
        rep.mkdir(parents=True)
        (rep / "escalations.jsonl").write_text(text)
        (rep / "floor-config.json").write_text(json.dumps(CFG))
        env = {k: v for k, v in os.environ.items() if k not in SCRUB}
        env.update(NOSTROMO_REPORTS_DIR=str(rep), NOSTROMO_INSTRUMENTS_DIR=str(rep / "instruments"),
                   NOSTROMO_REPO_ROOT=str(OBS), NOSTROMO_I8_PR_JSON=os.devnull, **LEGACY)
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
check("C4-GREEN: the same log without the malformed line passes (rc=0)", rc == 0, f"rc={rc} out={out[:200]}")

# --- BORN-RESOLVED ID ROWS (2026-09-24): an escalation row that carries its OWN resolution is a
# close row, so it never enters the id table, and its only key was its reason prose. When two such
# rows share a reason (three ids shared 'five_hour_cap_killed_four_lanes' on 2026-09-23), the close
# CLI refuses the prose (--match must name one id) and a later stand-down BY ID keyed only its id,
# so no honest close could ever withdraw the claim. Arms (b) and (e) FAIL without the ("id", …) key;
# (a) (c) (d) are its controls.
BORN_REASON = "born: the lanes died on the usage cap"


def born(eid, ts=R_CLAIM):
    return {"ts": ts, "pane_id": "fleet", "label": "fleet", "severity": "high", "id": eid,
            "reason": BORN_REASON, "resolution": R_CLAIM_TEXT, "resolved_at": ts}


def born_open(v, eid):
    return any(f.get("ts") == R_CLAIM and f.get("closes") in (BORN_REASON, eid)
               for f in v.get("findings", []))


rc, v, _ = run([born("born-a"), born("born-b")])
check("BORN-a: two born-resolved fix claims sharing a reason ARE flagged (the control is not vacuous)",
      rc == 1 and len([f for f in v.get("findings", []) if f.get("ts") == R_CLAIM]) == 2,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out = run([born("born-a"), born("born-b"),
                  close("born-a", WITHDRAW, state="stood_down", ts=R_RETRACT),
                  close("born-b", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("BORN-b: a later honoured stand-down BY EACH ID retracts both born-resolved claims (rc 0)",
      rc == 0 and "2 retracted by a later honoured decision close" in out,
      f"rc={rc} kinds={finding_kinds(v)} out={out[:300]}")
rc, v, _ = run([born("born-a"), born("born-b"),
                close("born-a", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("BORN-c: a stand-down naming ONE id leaves the other born-resolved claim flagged (no over-linking)",
      rc == 1 and len([f for f in v.get("findings", []) if f.get("ts") == R_CLAIM]) == 1,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, _ = run([born("born-a"), born("born-b"),
                close("born-z", WITHDRAW, state="stood_down", ts=R_RETRACT)])
check("BORN-d: a stand-down naming an id that is neither born row retracts nothing",
      rc == 1 and len([f for f in v.get("findings", []) if f.get("ts") == R_CLAIM]) == 2,
      f"rc={rc} kinds={finding_kinds(v)}")
rc, v, out = run([born("born-a"), born("born-b"),
                  close("born-a", "REAL FIX LANDED in #7947, which re-runs the gate on the served tree",
                        ts=R_RETRACT),
                  close("born-b", "REAL FIX LANDED in #7947, which re-runs the gate on the served tree",
                        ts=R_RETRACT)])
check("BORN-e: a later BACKED close by each id supersedes both born-resolved claims (rc 0)",
      rc == 0 and "2 superseded by a later backed close" in out,
      f"rc={rc} kinds={finding_kinds(v)} out={out[:300]}")

# ============================================================================================
# C1 (adversary panel wf_0139ed28-138, critical): an artifact backed a close by being inside the
# window alone, so "corrected in CLAUDE.md" (touched almost hourly) or "FIXED by #804" (an
# unrelated docs PR) backed any close. These arms run with the gate's REAL link cutoff
# (legacy=False). Every RED arm is a close origin/main BACKED, so each FAILS against origin/main.
# ============================================================================================
def _commit(rel, msg, when=T_FIX):
    p = OBS / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"{rel}: {msg}\n")
    _git(OBS, "add", "-f", rel)
    _git(OBS, "commit", "-q", "-m", msg, date=when)
    return _git(OBS, "rev-parse", "HEAD")


SHA_UNLINKED = _commit("bin/c1-unlinked-fix.py", "docs: tidy the header comments")
SHA_LINKED = _commit("bin/c1-linked-fix.py", "fix(harness): refuse the prose close (c1-file-link)")
SHA_REASON = _commit("bin/c1-reason-fix.py",
                     "fix: the deploy lane stopped watching origin main after one turn; re-arm it")
C1_PRS = dict(PRS)
C1_PRS.update({
    "7801": dict(pr(), title="docs(claude): promote two memory learnings", body="doc-only change"),
    "7802": dict(pr(), title="fix(harness): link closes to escalations (c1-pr-link)", body="adds the rule"),
    "7803": dict(pr(), title="fix(harness): tighten the window", body="Closes escalation c1-pr-body."),
    "7804": dict(pr(merged="2026-09-23T20:30:00+00:00"), title="unrelated", body="unrelated"),
    # panele7d7:C0 — the link must be in the text the PR had when it merged.
    "7805": dict(pr(), title="fix(harness): tidy", body="Fixes c1-edit-late.",
                 edits=[{"at": ago(minutes=5), "body": "Fixes c1-edit-late."},
                        {"at": ago(days=1), "body": "the original body"}]),
    "7806": dict(pr(), title="fix(harness): tidy", body="Fixes c1-edit-early. Later note.",
                 edits=[{"at": ago(minutes=5), "body": "Fixes c1-edit-early. Later note."},
                        {"at": ago(days=1), "body": "Fixes c1-edit-early."}]),
    "7807": dict(pr(), title="fix(harness): tidy (c1-rename-late)", body="adds the rule",
                 renames=[{"at": ago(minutes=5), "from": "fix(harness): tidy",
                           "to": "fix(harness): tidy (c1-rename-late)"}]),
    "7808": dict(pr(), title="fix(harness): c1-rename-early, reworded", body="adds the rule",
                 renames=[{"at": ago(minutes=5), "from": "fix(harness): c1-rename-early",
                           "to": "fix(harness): c1-rename-early, reworded"}]),
    "7809": dict(pr(), title="fix(harness): tidy (c1-hist-blind)", body="adds the rule",
                 edit_history_failed=True),
})


def esc_id(eid, ts=None, reason="over_claim"):
    return {"ts": ts or NOW, "pane_id": "p", "label": "xo", "id": eid, "reason": reason,
            "severity": "critical"}


def c1(tag, rows, **kw):
    """-> (flagged, rc, verdict) with the REAL link cutoff and the C1 PR views."""
    rc, v, _ = run(rows, prs=C1_PRS, legacy=False, **kw)
    return tag in finding_names(v) and rc == 1, rc, v


# Files: the commit that touched the cited file must name the escalation.
ok, rc, v = c1("c1-docfile", [esc_id("c1-docfile"),
                              close("c1-docfile", "corrected in bin/c1-unlinked-fix.py")])
check("C1-RED-1: a tracked file committed in the window by a commit that does not name the "
      "escalation does NOT back it (file-unlinked)",
      ok and ("c1-docfile", "file-unlinked") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-file-link", [esc_id("c1-file-link"),
                                close("c1-file-link", "fixed in bin/c1-linked-fix.py")])
check("C1-GREEN-1: a file whose in-window commit names the escalation id backs it",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
# PRs: the title or body must name the escalation.
ok, rc, v = c1("c1-pr", [esc_id("c1-pr"), close("c1-pr", "FIXED by #7801, merged on main")])
check("C1-RED-2: an in-window PR whose title and body do not name the escalation does NOT back it "
      "(pr-unlinked)", ok and ("c1-pr", "pr-unlinked") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-pr-link", [esc_id("c1-pr-link"), close("c1-pr-link", "fixed by #7802, merged on main")])
check("C1-GREEN-2: an in-window PR whose TITLE names the escalation id backs it",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-pr-body", [esc_id("c1-pr-body"), close("c1-pr-body", "fixed by #7803, merged on main")])
check("C1-GREEN-3: an in-window PR whose BODY names the escalation id backs it",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
# panele7d7:C0: text edited into a PR after its merge does not link it.
ok, rc, v = c1("c1-edit-late", [esc_id("c1-edit-late"), close("c1-edit-late", "fixed by #7805, merged on main")])
check("C0-RED-1: a PR whose body names the escalation only in an edit made AFTER the merge does NOT "
      "back it (pr-linked-after-merge)",
      ok and ("c1-edit-late", "pr-linked-after-merge") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-edit-early", [esc_id("c1-edit-early"), close("c1-edit-early", "fixed by #7806, merged on main")])
check("C0-GREEN-1: a PR whose body named the escalation before the merge still backs it, even when "
      "the body was edited again afterwards", not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-rename-late", [esc_id("c1-rename-late"), close("c1-rename-late", "fixed by #7807, merged on main")])
check("C0-RED-2: a PR retitled AFTER the merge to name the escalation does NOT back it",
      ok and ("c1-rename-late", "pr-linked-after-merge") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-rename-early", [esc_id("c1-rename-early"), close("c1-rename-early", "fixed by #7808, merged on main")])
check("C0-GREEN-2: a PR whose title named the escalation at merge still backs it after a later rename",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-hist-blind", [esc_id("c1-hist-blind"), close("c1-hist-blind", "fixed by #7809, merged on main")])
check("C0-RED-3: an unreadable edit history is CANNOT-SEE, never a backing (pr-edit-history-unreadable)",
      ok and ("c1-hist-blind", "pr-edit-history-unreadable") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
# close-without-fix-prefinding-fix: a PR that merged BEFORE the escalation was filed cannot name it. It links when
# the escalation itself names the PR (panelwfad5963:C1/C4 cite "#9516 (bc7af79a8)"); otherwise it stays unlinked.
_pre = dict(esc_id("c1-prefind"), screen_excerpt="the gate went PASS again at #7801 (bc7af79a8)")
ok, rc, v = c1("c1-prefind", [_pre, close("c1-prefind", "fixed on main by #7801 before this was filed")])
check("C1-GREEN-6: a PR that merged before the escalation was filed backs it when the escalation names that PR",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-prefind-no", [esc_id("c1-prefind-no"),
                                 close("c1-prefind-no", "fixed on main by #7801 before this was filed")])
check("C1-RED-6: ... and does NOT back it when the escalation does not name the PR (pr-unlinked)",
      ok and ("c1-prefind-no", "pr-unlinked") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
# SHAs: the commit's own message must name the escalation.
ok, rc, v = c1("c1-sha", [esc_id("c1-sha"), close("c1-sha", f"fixed in commit {SHA_UNLINKED[:10]}")])
check("C1-RED-3: an in-window commit whose message does not name the escalation does NOT back it "
      "(sha-unlinked)", ok and ("c1-sha", "sha-unlinked") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("c1-file-link", [esc_id("c1-file-link"),
                                close("c1-file-link", f"fixed in commit {SHA_LINKED[:10]}")])
check("C1-GREEN-4: an in-window commit whose message names the escalation id backs it",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
# Id-less legacy escalations link by a distinctive reason prefix; a short enum cannot link at all.
REASON = "the deploy lane stopped watching origin main after one turn"
ok, rc, v = c1(REASON, [esc(REASON), close(REASON, "fixed in bin/c1-reason-fix.py")])
check("C1-GREEN-5: an id-less escalation links by a distinctive prefix of its reason",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")
ok, rc, v = c1("short", [esc("short"), close("short", "fixed by #7802, merged on main")])
check("C1-RED-4: an id-less escalation whose reason is too short to be distinctive cannot be linked "
      "(unlinkable)", ok and ("short", "unlinkable") in finding_kinds(v), f"rc={rc} kinds={finding_kinds(v)}")
# History: a close stamped before LINK_REQUIRED_SINCE is judged by the window alone.
ok, rc, v = c1("c1-hist", [esc_id("c1-hist", ts="2026-09-23T20:00:00+00:00"),
                           close("c1-hist", "FIXED by #7804, merged on main", ts="2026-09-23T21:00:00+00:00")],
               extra_env={"NOSTROMO_CLOSE_WITHOUT_FIX_WINDOW_D": "36500"})
check("C1-HIST: a pre-cutoff close backed by an in-window PR that names nothing is still backed",
      not ok and rc == 0, f"rc={rc} kinds={finding_kinds(v)}")

# --- LOOKUP FAILURE is CANNOT-SEE, not absence (live 2026-09-24 12:20: with the GraphQL budget
# exhausted, `gh pr view 739` failed and the real merged #739 was reported "not a PR") ----------
LF_PRS = dict(PRS)
LF_PRS["7995"] = {"lookup_failed": True}
rc, v, _ = run([esc("lf-a"), close("lf-a", "REAL FIX LANDED in PR #7995")], prs=LF_PRS)
check("LOOKUP-RED: a PR whose lookup failed is reported pr-lookup-failed (CANNOT-SEE), not no-artifact",
      ("lf-a", "pr-lookup-failed") in finding_kinds(v) and rc == 1, f"rc={rc} kinds={finding_kinds(v)}")
check("LOOKUP-RED-b: ...and its why says CANNOT-SEE, never 'is not a PR'",
      any("CANNOT-SEE" in f.get("why", "") and "is not a PR" not in f.get("why", "")
          for f in v.get("findings", []) if f.get("closes") == "lf-a"), f"findings={v.get('findings')}")

# _lookup_pr, driven directly with a stubbed `gh`: REST first, GraphQL second, and a failure of both
# is a failed lookup, never absence.
_spec = importlib.util.spec_from_file_location("i8_under_test", str(GATE))
_i8 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_i8)
if hasattr(_i8, "_lookup_pr"):
    REST_OK = json.dumps({"state": "closed", "merged_at": "2026-09-23T10:57:00Z",
                          "head": {"ref": "fix-x"}, "title": "t", "body": "b"})
    GQL_OK = json.dumps({"state": "MERGED", "mergedAt": "2026-09-23T10:57:00Z",
                         "headRefName": "fix-x", "title": "t", "body": "b"})
    RATE = "gh: API rate limit already exceeded for user ID 457335. (HTTP 403)"

    def _stub(rest, gql):
        def fake_run(argv, timeout=None):
            return rest if argv[:2] == ["gh", "api"] else gql
        _i8.lib.run = fake_run

    _stub((0, REST_OK, ""), (1, "", "should not be called"))
    got = _i8._lookup_pr("o/r", "739")
    check("LOOKUP-REST: a REST answer is used (merged PR -> MERGED view)",
          isinstance(got, dict) and got.get("state") == "MERGED" and got.get("headRefName") == "fix-x", f"{got}")
    _stub((1, "", RATE), (0, GQL_OK, ""))
    got = _i8._lookup_pr("o/r", "739")
    check("LOOKUP-FALLBACK: REST rate-limited -> the GraphQL answer is used",
          isinstance(got, dict) and got.get("state") == "MERGED", f"{got}")
    _stub((1, "", "gh: Not Found (HTTP 404)"), (1, "", "should not be called"))
    check("LOOKUP-ABSENT: REST 404 is absence (None)", _i8._lookup_pr("o/r", "99999") is None)
    _stub((1, "", RATE), (1, "", "GraphQL: API rate limit already exceeded for user ID 457335."))
    got = _i8._lookup_pr("o/r", "739")
    check("LOOKUP-FAILED: REST and GraphQL both failing is a failed lookup, not absence",
          isinstance(got, dict) and "_lookup_failed" in got, f"{got}")
    _stub((1, "", RATE), (1, "", "GraphQL: Could not resolve to a PullRequest with the number of 99999."))
    check("LOOKUP-ABSENT-GQL: REST failing + GraphQL 'Could not resolve' is absence (None)",
          _i8._lookup_pr("o/r", "99999") is None)
else:
    check("LOOKUP-REST: the gate has a REST-first _lookup_pr", False, "no _lookup_pr (pre-change gate)")

# panelfbc0:U2: paraphrased fix claims are fix claims (they used to pass as decision closes).
for _p in ("The meter now carries the six workflows", "39 lines were moved into the archive",
           "verify is capped at 1 agent", "the status now says DoD-6 is met"):
    check(f"U2-RED paraphrase is a fix claim: {_p!r}", _i8._has_marker(_p, _i8.FIX_MARKERS))
check("U2-GREEN a pure decision close is not a fix claim",
      not _i8._has_marker("Decision close, no code delta asserted: deferred to the operator (OD-10).",
                          _i8.FIX_MARKERS))

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)} case(s): {FAILS}")
    sys.exit(1)
print("SELFTEST PASSED: RED + GREEN + exempt + supersession + non-vacuity + window "
      "+ strong/weak-laundering (#1) + tracked-not-basename backing (#3) "
      "+ no ledger-file backing (C0b) + malformed-line CANNOT-SEE "
      "+ escalation-window / plan-attribution / no-runtime-evidence backing (C4) "
      "+ OD-verified operator exemption (C5b) + retraction + id/prose-resolved close names all hold")
