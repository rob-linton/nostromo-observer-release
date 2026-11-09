#!/usr/bin/env python3
"""Selftest for I2 unmerged-work.

  * execution-repo dangling-branch check (panel wf_38331e09-051 C3);
  * landed-on-main, allowlist and green-PR scoping (panel wf_0139ed28-138 C5, panelwf0139:C5):
    a branch whose work is already on main (patch-equivalent commits, or a squash of them) is
    LANDED, not dangling; a branch with a genuine unmerged commit is still reported; the
    `execution_branch_include` allowlist supersedes `execution_branch_prefix`; peer programmes'
    open PRs are out of scope; MERGEABLE-but-not-CLEAN is not green.

Builds throwaway git repos (a bare `origin` with plan and peer branches, a clone as the
execution repo, a controller root holding floor-config.json) and a fake `gh` on PATH, then
runs the REAL gate. Hermetic: no network, no GitHub, no live reports dir is written.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, pathlib, subprocess, sys, tempfile

HERE = pathlib.Path(__file__).resolve().parent
I2 = HERE / "nostromo-instrument-unmerged-work.py"
FAILS = []
GIT_ID = ["-c", "user.email=t@t", "-c", "user.name=t"]


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def sh(*a, cwd=None):
    return subprocess.run(list(a), cwd=cwd, check=True, capture_output=True, text=True).stdout


def git(repo, *a):
    return sh("git", *GIT_ID, *a, cwd=repo).strip()


def commit_file(repo, path, text, msg):
    p = pathlib.Path(repo) / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    git(repo, "add", path)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


GH = r'''#!/usr/bin/env python3
import os, sys
a = sys.argv[1:]
if os.environ.get("I2_GH_LOG"):
    with open(os.environ["I2_GH_LOG"], "a") as fh:
        fh.write(" ".join(a) + "\n")
if a[:2] == ["api", "rate_limit"]:
    print('{"resources": {"core": {"remaining": %d}}}' % int(os.environ.get("I2_FAKE_CORE", "5000")))
elif a[:1] == ["api"] and "/commits/" in a[1]:
    sha = a[1].split("/commits/")[1].split("/")[0]
    merged = os.environ.get("I2_FAKE_MERGED_HEADS", "").split()
    print('[{"number": 130, "merged_at": "2026-11-01T02:32:15Z", "head": {"sha": "%s"}}]' % sha
          if sha in merged else "[]")
elif "--state" in a and a[a.index("--state") + 1] == "merged":
    head = a[a.index("--head") + 1] if "--head" in a else ""
    print('[{"number": 1}]' if head == "sampleorg/merged" else "[]")
else:
    print(os.environ.get("I2_FAKE_OPEN", "[]"))
'''

OLD = "2020-01-01T00:00:00Z"  # far older than NOSTROMO_PR_STALE_MIN
OPEN_PRS = [
    # peer programme, same author, CLEAN and old: out of this plan's scope
    {"number": 7916, "headRefName": "PR/ice-l1-zero-leak-floor", "mergeable": "MERGEABLE",
     "mergeStateStatus": "CLEAN", "createdAt": OLD, "title": "peer", "isDraft": False},
    # this plan, conflict-free but checks failing: mergeable, NOT green
    {"number": 10, "headRefName": "PR/g010-unstable", "mergeable": "MERGEABLE",
     "mergeStateStatus": "UNSTABLE", "createdAt": OLD, "title": "unstable", "isDraft": False},
    # this plan, CLEAN and old: a real stale green PR
    {"number": 11, "headRefName": "PR/g011-clean", "mergeable": "MERGEABLE",
     "mergeStateStatus": "CLEAN", "createdAt": OLD, "title": "clean", "isDraft": False},
]


_RUNS = [0]


def run(tmp, include, prefix=None, open_prs=None, extra_env=None, extra_cfg=None):
    _RUNS[0] += 1
    ctl = tmp / "ctl"
    (ctl / "reports" / "orchestrator").mkdir(parents=True, exist_ok=True)
    cfg = dict({"execution_repo_dir": str(tmp / "exec")}, **(extra_cfg or {}))
    if include is not None:
        cfg["execution_branch_include"] = include
    if prefix is not None:
        cfg["execution_branch_prefix"] = prefix
    (ctl / "reports" / "orchestrator" / "floor-config.json").write_text(json.dumps(cfg))
    env = dict(os.environ, PATH=f"{tmp / 'bin'}:{os.environ.get('PATH', '')}",
               NOSTROMO_REPO_ROOT=str(ctl), NOSTROMO_REPORTS_DIR=str(ctl / "reports" / "orchestrator"),
               NOSTROMO_INSTRUMENTS_DIR=str(tmp / "inst"), I2_FAKE_OPEN=json.dumps(open_prs or []),
               # each run gets its own REST cache unless a case shares one on purpose
               NOSTROMO_FLOOR_REST_CACHE=str(tmp / f"restcache-{_RUNS[0]}.json"))
    env.pop("NOSTROMO_I2_NO_FETCH", None)
    env.update(extra_env or {})
    r = subprocess.run([sys.executable, str(I2)], capture_output=True, text=True, env=env)
    reported = set()
    try:
        doc = json.loads((tmp / "inst" / "unmerged-work.json").read_text())
        for f in doc.get("findings", []):
            reported.add(f.get("branch") or f.get("kind"))
    except Exception:
        pass
    return r.returncode, r.stdout, reported


with tempfile.TemporaryDirectory() as d:
    tmp = pathlib.Path(d)
    (tmp / "bin").mkdir()
    (tmp / "bin" / "gh").write_text(GH)
    (tmp / "bin" / "gh").chmod(0o755)
    origin = tmp / "origin.git"
    sh("git", "init", "-q", "--bare", str(origin))
    seed = tmp / "seed"
    sh("git", "init", "-q", "-b", "main", str(seed))
    git(seed, "commit", "-q", "--allow-empty", "-m", "base")
    git(seed, "remote", "add", "origin", str(origin))
    base = git(seed, "rev-parse", "HEAD")

    def branch_from_base(name, files):
        git(seed, "checkout", "-q", "-b", name, base)
        for i, (path, text) in enumerate(files):
            commit_file(seed, path, text, f"{name} {i}")
        git(seed, "push", "-q", "origin", f"HEAD:refs/heads/{name}")
        git(seed, "checkout", "-q", "main")
        return git(seed, "rev-parse", name)

    # branch tips at base (legacy C3 arms): identical to main, so trivially landed
    for b in ("sampleorg/merged", "dod7-peer-programme"):
        git(seed, "push", "-q", "origin", f"{base}:refs/heads/{b}")
    # RED: a genuine unmerged commit
    branch_from_base("sampleorg/dangling", [("dangling.txt", "real unmerged work\n")])
    # GREEN (git cherry '-'): the same commit re-shipped onto main under another branch
    copy_tip = branch_from_base("sampleorg/copy", [("copy.txt", "shipped twice\n")])
    git(seed, "cherry-pick", "-x", copy_tip)
    # GREEN (content arm): two commits landed on main as ONE squash commit
    branch_from_base("sampleorg/squashed", [("sq/a.txt", "a\n"), ("sq/b.txt", "b\n")])
    git(seed, "merge", "-q", "--squash", "sampleorg/squashed")
    git(seed, "commit", "-q", "-m", "squash of sampleorg/squashed (#99)")
    # RED: half of the branch landed, the other half did not
    part_tip = branch_from_base("sampleorg/partial", [("pt/a.txt", "landed half\n"), ("pt/b.txt", "missing half\n")])
    git(seed, "cherry-pick", "-x", f"{part_tip}~1")
    # GREEN (landed, then edited; 9 Nov PR/lg-ingest-lake-s3-label-leg): squash-merged, then later main work
    # changed one of its files, so main no longer equals the branch on every path it touched
    branch_from_base("sampleorg/landed-edited", [("le/a.txt", "v1\n"), ("le/b.txt", "b\n")])
    git(seed, "merge", "-q", "--squash", "sampleorg/landed-edited")
    git(seed, "commit", "-q", "-m", "squash of sampleorg/landed-edited (#120)")
    commit_file(seed, "le/a.txt", "v2 by later work\n", "later work edits le/a.txt (#121)")
    # RED (control): main wrote the same path with content the branch never had there
    branch_from_base("sampleorg/overwritten", [("ow.txt", "the branch's version\n")])
    commit_file(seed, "ow.txt", "main's own version\n", "main writes ow.txt")
    # RED: the lanes' real ship convention, outside the old prd-style prefix
    branch_from_base("PR/g005a-rest-withhold", [("g005a.txt", "phase A slice\n")])
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/main")
    sh("git", "clone", "-q", str(origin), str(tmp / "exec"))
    # pushed AFTER the clone: the execution repo lacks these objects
    late_tip = branch_from_base("sampleorg/late-copy", [("late.txt", "late copy\n")])
    git(seed, "cherry-pick", "-x", late_tip)
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/main")

    # --- legacy C3 arms (still hold) -------------------------------------------------
    rc, out, rep = run(tmp, "^sampleorg/")
    doc1 = json.loads((tmp / "inst" / "unmerged-work.json").read_text())
    check("C3: a pushed plan branch with no PR is reported (rc=1)", rc == 1 and "sampleorg/dangling" in rep)
    check("C3: a plan branch whose PR merged is NOT reported", "sampleorg/merged" not in rep)
    check("C3: a branch outside the plan allowlist is NOT reported", "dod7-peer-programme" not in rep)
    rc2, out2, rep2 = run(tmp, None)
    check("C3: control - with no allowlist the old (check-off) behaviour stands (rc=0)",
          rc2 == 0 and "sampleorg/dangling" not in rep2)

    # --- C5: landed-on-main ----------------------------------------------------------
    check("C5 RED: a branch with a genuine unmerged commit is still reported", "sampleorg/dangling" in rep)
    check("C5 RED: a branch only half of whose work reached main is still reported", "sampleorg/partial" in rep)
    check("C5 GREEN: a patch-equivalent copy already on main is NOT reported (git cherry '-')",
          "sampleorg/copy" not in rep)
    check("C5 GREEN: a branch squash-merged into main is NOT reported (content arm)",
          "sampleorg/squashed" not in rep)
    check("C5 GREEN: a copy pushed after the clone is judged landed after an objects-only fetch",
          "sampleorg/late-copy" not in rep)
    check("LE GREEN: a branch squash-landed and then edited on main is NOT reported (each blob sat on main)",
          "sampleorg/landed-edited" not in rep)
    check("LE RED: a branch whose content main overwrote with its own (never the branch's) is still reported",
          "sampleorg/overwritten" in rep)
    _ow = [f for f in doc1["findings"] if f.get("branch") == "sampleorg/overwritten"]
    check("LE RED: ...and its landed_check says how many differing paths never held its content on main",
          bool(_ow) and "1 of 1 differing path(s) never held the branch's content on main" in _ow[0].get("landed_check", ""))
    refs = git(tmp / "exec", "for-each-ref", "--format=%(refname)")
    check("C5: the objects-only fetch created no ref and no FETCH_HEAD in the execution clone",
          "late-copy" not in refs and not (tmp / "exec" / ".git" / "FETCH_HEAD").exists())
    # fail closed: without the fetch the late copy cannot be judged, so it stays a finding
    # a --no-local single-branch clone holds main's objects but none of the branch tips
    # (a plain local clone hardlinks the WHOLE object store)
    (tmp / "exec").rename(tmp / "exec-fetched")
    sh("git", "clone", "-q", "--no-local", "--single-branch", "-b", "main", str(origin), str(tmp / "exec"))
    rc3, out3, rep3 = run(tmp, "^sampleorg/", extra_env={"NOSTROMO_I2_NO_FETCH": "1"})
    check("C5 fail-closed: with NOSTROMO_I2_NO_FETCH=1 an unfetchable branch stays a finding",
          rc3 == 1 and "sampleorg/dangling" in rep3 and "sampleorg/copy" in rep3)
    (tmp / "exec").rename(tmp / "exec-single")
    (tmp / "exec-fetched").rename(tmp / "exec")

    # --- C5: allowlist supersedes the prefix; open-PR scope; green = CLEAN ------------
    rc4, out4, rep4 = run(tmp, "^(?:sampleorg/|PR/g)", prefix="prd-", open_prs=OPEN_PRS)
    check("C5: a PR/gNNN branch the allowlist admits is examined even with prefix 'prd-'",
          "PR/g005a-rest-withhold" in rep4)
    stale = {f.get("pr") for f in json.loads((tmp / "inst" / "unmerged-work.json").read_text())["findings"]
             if f.get("kind") == "stale_green_pr"}
    check("C5 RED: an old CLEAN PR of this plan is reported as stale green", 11 in stale)
    check("C5 GREEN: a peer programme's open PR outside the allowlist is NOT reported", 7916 not in stale)
    check("C5 GREEN: a MERGEABLE-but-UNSTABLE PR is not green", 10 not in stale)
    rc5, _, rep5 = run(tmp, None, prefix="prd-", open_prs=[])
    check("C5 control: with no allowlist the prefix still scopes branches (no PR/g finding)",
          "PR/g005a-rest-withhold" not in rep5)

    # --- F2 (panelwfd58218:M0): a plan PR on a branch the allowlist misses ------------
    # #9289 sat open on PR/l6-lake-coi-row-9241 while the gate said '0 open PRs'. The plan cites it, so it is
    # this plan's; #9290 is cited only as another repo's PR, so it stays out.
    plan = tmp / "plan.md"
    plan.write_text("# plan\n- [x] [S9.1] Resume #9289 (zero-leak) ✅ (PR: #9289)\n"
                    "- [x] [S9.2] docs ✅ (PR: someone/else#9290)\n")
    cited = OPEN_PRS + [
        {"number": 9289, "headRefName": "PR/l6-lake-coi-row-9241", "mergeable": "MERGEABLE",
         "mergeStateStatus": "CLEAN", "createdAt": OLD, "title": "lake coi", "isDraft": False},
        {"number": 9290, "headRefName": "PR/other-repo-cite", "mergeable": "MERGEABLE",
         "mergeStateStatus": "CLEAN", "createdAt": OLD, "title": "other", "isDraft": False}]
    run(tmp, "^(?:sampleorg/|PR/g)", open_prs=cited, extra_env={"NOSTROMO_MASTER_PLAN": str(plan)})
    stale_f2 = {f.get("pr") for f in json.loads((tmp / "inst" / "unmerged-work.json").read_text())["findings"]
                if f.get("kind") == "stale_green_pr"}
    check("F2 RED: an open PR the plan cites is this plan's even on an off-allowlist branch", 9289 in stale_f2)
    check("F2 GREEN: a PR cited only for another repo stays out of scope", 9290 not in stale_f2)
    check("F2 GREEN: the uncited peer PR stays out of scope", 7916 not in stale_f2)

    # --- K3 (panelwf7eb:K3): unpushed local work, clones derived when unconfigured -----
    # floor-config here has no worker_clone_paths, so before the fix step 4b never ran.
    ex = tmp / "exec"
    git(ex, "checkout", "-q", "-b", "PR/prd-local-unpushed", "origin/main")
    (ex / "local.txt").write_text("local only\n")
    git(ex, "add", "local.txt")
    old_env = dict(os.environ, GIT_AUTHOR_DATE="2020-01-01T00:00:00", GIT_COMMITTER_DATE="2020-01-01T00:00:00")
    subprocess.run(["git", *GIT_ID, "commit", "-q", "-m", "never pushed"], cwd=ex, env=old_env, check=True)
    git(ex, "checkout", "-q", "-b", "scratch/outside-plan")
    git(ex, "checkout", "-q", "main")
    rc6, out6, rep6 = run(tmp, r"^(?:prd-|PR/g[01]\d\d[a-z]?-)", open_prs=[])
    doc6 = json.loads((tmp / "inst" / "unmerged-work.json").read_text())
    ins6 = " ".join(str(x) for x in doc6.get("inputs", []))
    check("K3 RED: with no worker_clone_paths the clones are derived and the scan runs",
          "(derived)" in ins6 and "scan NOT run" not in ins6)
    check("K3 RED: an unpushed PR/prd-… local branch (allowlist matched without 'PR/') is reported",
          "PR/prd-local-unpushed" in rep6)
    check("K3 GREEN: an unpushed branch outside the plan allowlist is NOT reported",
          "scratch/outside-plan" not in rep6)

    # --- M9 (panelwf8cf64f:M9): a local branch whose tip IS a merged PR's head is landed ----------
    # The remote branch is deleted at merge (upstream [gone]), so its commits sit on no origin ref;
    # on 3 Nov all 10 'unpushed' flags were tips of merged PRs (#130, #136, #149, ...).
    git(ex, "checkout", "-q", "-b", "PR/prd-squash-merged", "origin/main")
    (ex / "merged.txt").write_text("merged as a squash\n")
    git(ex, "add", "merged.txt")
    subprocess.run(["git", *GIT_ID, "commit", "-q", "-m", "squash-merged upstream"], cwd=ex, env=old_env, check=True)
    _mtip = git(ex, "rev-parse", "HEAD")
    git(ex, "checkout", "-q", "main")
    rc9, out9, rep9 = run(tmp, r"^(?:prd-|PR/g[01]\d\d[a-z]?-)", open_prs=[],
                          extra_env={"I2_FAKE_MERGED_HEADS": _mtip})
    check("M9 GREEN: a local branch whose tip is a merged PR's head is NOT reported as unpushed",
          "PR/prd-squash-merged" not in rep9)
    check("M9 RED: a local branch whose tip is no merged PR's head is still reported",
          "PR/prd-local-unpushed" in rep9)
    rc9b, out9b, rep9b = run(tmp, r"^(?:prd-|PR/g[01]\d\d[a-z]?-)", open_prs=[])
    check("M9 RED2: with no merged PR at that tip the same branch IS reported",
          "PR/prd-squash-merged" in rep9b)

    # --- LE-local (9 Nov lg-pulse-desktop-sse-backup-final2): a local backup of work that landed --------
    # Two local commits of le/a.txt v1 and le/b.txt (main squash-landed them, then edited le/a.txt): on no
    # origin ref, not a merged PR's head, yet every blob sat on origin/main. No REST call is needed.
    git(ex, "checkout", "-q", "-b", "PR/prd-backup-landed", base)
    for _p, _t in (("le/a.txt", "v1\n"), ("le/b.txt", "b\n")):
        (ex / _p).parent.mkdir(parents=True, exist_ok=True)
        (ex / _p).write_text(_t)
        git(ex, "add", _p)
        subprocess.run(["git", *GIT_ID, "commit", "-q", "-m", f"backup {_p}"], cwd=ex, env=old_env, check=True)
    git(ex, "checkout", "-q", "main")
    _logL = tmp / "ghL.log"
    rcL, outL, repL = run(tmp, r"^(?:prd-|PR/g[01]\d\d[a-z]?-)", open_prs=[], extra_env={"I2_GH_LOG": str(_logL)})
    _bl = git(ex, "rev-parse", "PR/prd-backup-landed")
    check("LE-local GREEN: a local backup branch whose every blob sat on origin/main is NOT reported unpushed",
          "PR/prd-backup-landed" not in repL)
    check("LE-local GREEN: ...judged locally, with no REST call for its tip",
          f"/commits/{_bl}/pulls" not in (_logL.read_text() if _logL.exists() else ""))
    check("LE-local RED: genuinely unpushed work beside it is still reported", "PR/prd-local-unpushed" in repL)

    # --- PRX (9 Nov PR/lg-dod11-step0b-repin): an also-audit repo's allowlist sees the PR/ ship prefix ---
    dorigin = tmp / "deploy.git"
    sh("git", "init", "-q", "--bare", str(dorigin))
    dseed = tmp / "dseed"
    sh("git", "init", "-q", "-b", "main", str(dseed))
    git(dseed, "commit", "-q", "--allow-empty", "-m", "deploy base")
    git(dseed, "remote", "add", "origin", str(dorigin))
    git(dseed, "push", "-q", "origin", "HEAD:refs/heads/main")
    for _b in ("lg-rel-dangling", "PR/lg-dod11-step0b-repin", "PR/Lg-mixed-case", "PR/sampleorg-other-programme"):
        git(dseed, "checkout", "-q", "-b", _b, "main")
        commit_file(dseed, f"{_b.replace('/', '_')}.txt", "unmerged\n", _b)
        git(dseed, "push", "-q", "origin", f"HEAD:refs/heads/{_b}")
        git(dseed, "checkout", "-q", "main")
    sh("git", "clone", "-q", str(dorigin), str(tmp / "deploy"))
    rcP, outP, repP = run(tmp, "^sampleorg/", open_prs=[],
                          extra_cfg={"also_audit_repos": [{"dir": str(tmp / "deploy"), "branch_include": "^lg-"}]})
    _dep = {f.get("branch") for f in json.loads((tmp / "inst" / "unmerged-work.json").read_text())["findings"]
            if f.get("repo") == "deploy"}
    check("PRX: an also-audit repo's plain lg- branch with no PR is reported (control)", "lg-rel-dangling" in _dep)
    check("PRX RED: a PR/lg-… branch with no PR is examined and reported under branch_include '^lg-'",
          "PR/lg-dod11-step0b-repin" in _dep)
    check("PRX: the also-audit allowlist is case-insensitive like the execution repo's", "PR/Lg-mixed-case" in _dep)
    check("PRX GREEN: a PR/ branch of another programme stays out of scope", "PR/sampleorg-other-programme" not in _dep)

    # --- REST cache + guard (backlog floor-instruments-burn-github-rest-quota, 2026-11-04) --------
    _inc = r"^(?:prd-|PR/g[01]\d\d[a-z]?-)"
    _shared = str(tmp / "restcache-shared.json")
    _log1, _log2 = tmp / "gh1.log", tmp / "gh2.log"
    run(tmp, _inc, open_prs=[], extra_env={"I2_FAKE_MERGED_HEADS": _mtip, "NOSTROMO_FLOOR_REST_CACHE": _shared,
                                          "I2_GH_LOG": str(_log1)})
    _rcC, _outC, repC = run(tmp, _inc, open_prs=[], extra_env={"NOSTROMO_FLOOR_REST_CACHE": _shared,
                                                               "I2_GH_LOG": str(_log2)})
    _q1 = [l for l in _log1.read_text().splitlines() if f"/commits/{_mtip}/pulls" in l]
    _q2 = [l for l in _log2.read_text().splitlines() if f"/commits/{_mtip}/pulls" in l]
    check("REST-CACHE the first run asks GitHub about the merged tip", len(_q1) >= 1)
    check("REST-CACHE the next run answers from the cache: no call for that tip", len(_q2) == 0)
    check("REST-CACHE ...and still treats the merged tip as landed", "PR/prd-squash-merged" not in repC)
    check("REST-CACHE the run prints its REST tally", "REST guard:" in _outC)

    def _unp_detail(branch):
        doc = json.loads((tmp / "inst" / "unmerged-work.json").read_text())
        return " ".join(str(f.get("detail")) for f in doc.get("findings", []) if f.get("branch") == branch)

    _rcB, _outB, repB = run(tmp, _inc, open_prs=[], extra_env={"I2_FAKE_MERGED_HEADS": _mtip,
                                                               "NOSTROMO_FLOOR_REST_BUDGET": "0"})
    check("REST-GUARD a spent budget keeps the finding (never a silent pass)", "PR/prd-squash-merged" in repB)
    check("REST-GUARD ...and the finding says it was UNCHECKED", "UNCHECKED" in _unp_detail("PR/prd-squash-merged"))
    _rcQ, _outQ, repQ = run(tmp, _inc, open_prs=[], extra_env={"I2_FAKE_MERGED_HEADS": _mtip,
                                                               "I2_FAKE_CORE": "100"})
    check("REST-GUARD core quota under the reserve keeps the finding UNCHECKED",
          "PR/prd-squash-merged" in repQ and "UNCHECKED" in _unp_detail("PR/prd-squash-merged"))
    check("REST-GUARD the tally names the reserve", "reserve 1500" in _outQ)

print()
if FAILS:
    print(f"SELFTEST FAILED: {len(FAILS)}: {FAILS}")
    sys.exit(1)
print("unmerged-work selftest: ALL PASS")
