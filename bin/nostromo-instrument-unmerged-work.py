#!/usr/bin/env python3
"""I2 `unmerged-work` — finished work that never lands (OP-16 instrument).

WHAT IT DETECTS
  Two shapes of work that is DONE but not LANDED, both invisible to /tick:
    1. `branch_no_pr`    — a branch pushed to origin that has NO open PR and NO
                           merged PR for that head, AND whose work is not
                           already on main (see _landed_on_main: a branch whose
                           commits are all patch-equivalent to main's, or whose
                           changed paths already hold the same content on main,
                           was re-shipped under another branch and is LANDED).
                           The commits are on the remote and nothing is
                           tracking them toward main.
    2. `stale_green_pr`  — an OPEN PR that is already green (mergeStateStatus
                           == "CLEAN"; mergeable == "MERGEABLE" only while the
                           merge state is not yet computed) and has been
                           open longer than NOSTROMO_PR_STALE_MIN minutes.
                           A green PR is finished work; leaving it open converts
                           finished work back into risk (fleet-coordination skill,
                           Merges.md: "land a green PR before cutting the next
                           branch").
    3. `held_green_draft` — an OPEN DRAFT PR, open > NOSTROMO_PR_STALE_MIN, whose
                           checks all pass and which has no conflicts. A plan that
                           holds finished PRs as drafts (a sequencing gate) made
                           them invisible to (2), which excludes drafts
                           (panelwf_a9db463b:K4: 12 of 13 held lane PRs).
       `draft_conflicting` — an open draft > NOSTROMO_PR_STALE_MIN that GitHub reports
                           CONFLICTING: held work that no longer applies to main.
    4. `unpushed_branch` / `unpushed_commits` — a LOCAL branch in a worker clone
                           (floor-config `worker_clone_paths`, every worktree shares
                           its clone's refs) matching the plan allowlist, carrying
                           commits on no origin ref, last committed more than
                           NOSTROMO_PR_STALE_MIN ago. The remote scan above cannot
                           see these at all (panelwf_a9db463b:K4: L6's S4.5 branch
                           sat unpushed ~8.7 h).

THE REAL FAILURE IT COMES FROM
  Worker w4 pushed 3 commits and then sat for 45 minutes with no pull request
  open. Nothing in the fleet flagged it — /tick reads screens, not the forge —
  so the work simply idled on a remote branch while the pane moved on.

NON-VACUITY GUARD (the deliverable)
  The instrument's input is the forge, not a log file, so it goes VACUOUS when:
    * `git ls-remote --heads origin` fails (no network / no remote / not a repo)
      — the branch list is the whole premise, and a failed fetch must never be
      read as "no branches, all clean"; or
    * it examined zero items (no non-main branches AND no open PRs) — enforced
      by lib.emit's checked==0 rule.
  A DEGRADED run never reads as a pass either: if the `gh` binary is missing or
  errors, PR status is unknowable, so the run reports a `gh_unavailable` finding
  (exit 1) rather than an empty-findings PASS. Same for branches skipped because
  the merged-PR lookup budget ran out — they are NOT counted in `checked` and
  raise a `budget_exhausted` finding.

CHECKED
  (non-main remote branches whose PR status was actually resolved)
  + (open PRs examined).

ENV KNOBS
  NOSTROMO_PR_STALE_MIN    (45)     minutes an open green PR may sit unmerged
  NOSTROMO_GH_MERGED_MAX   (40)     max per-branch `gh pr list --state merged`
                                    lookups per run (one call per branch that
                                    has no open PR)
  NOSTROMO_I2_TIMEOUT_SEC  (45)     per-subprocess timeout
  NOSTROMO_I2_IGNORE_BRANCHES ("main,master")  comma-separated branches to skip
  NOSTROMO_I2_NO_FETCH     (unset)  1 = never fetch a missing branch/main object for
                                    the landed check (the branch then stays a finding)
  NOSTROMO_REPO_ROOT / NOSTROMO_INSTRUMENTS_DIR / NOSTROMO_REPORTS_DIR — see lib

READ-ONLY on refs: git ls-remote, gh pr list, and local git reads (cherry, merge-base,
diff). The one write is an OBJECTS-ONLY fetch of a branch/main commit missing from the
local object store (no ref, FETCH_HEAD or tag changes); NOSTROMO_I2_NO_FETCH=1 disables it.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import re
import sys
import time

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I2"
SLUG = "unmerged-work"


def _ignored_branches() -> set:
    """Branches that are landing targets, not unmerged work, plus any branch this ship's
    floor-config lists under `unmerged_work_ignore_branches` (the floor runs each gate with no
    env, so the env var alone cannot reach it; operator ruling OD-63, 2026-09-28, escalation
    op-pending:K3-info-gates)."""
    raw = os.environ.get("NOSTROMO_I2_IGNORE_BRANCHES", "main,master")
    names = {n.strip() for n in str(raw).split(",") if n.strip()} or {"main", "master"}
    try:
        cfg = json.load(open(os.path.join(lib.repo_root(), "reports/orchestrator/floor-config.json")))
        extra = cfg.get("unmerged_work_ignore_branches") if isinstance(cfg, dict) else None
        if isinstance(extra, list):
            names |= {str(n).strip() for n in extra if str(n).strip()}
    except (OSError, ValueError):
        pass
    return names


def _parse_ls_remote(out: str, ignore: set) -> list:
    """Parse `<sha>\\trefs/heads/<name>` lines into [(branch, sha), ...]."""
    seen, branches = set(), []
    for line in (out or "").splitlines():
        line = line.strip()
        if not line or "refs/heads/" not in line:
            continue
        parts = line.split("\t") if "\t" in line else line.split(None, 1)
        if len(parts) < 2:
            continue
        sha, ref = parts[0].strip(), parts[1].strip()
        if not ref.startswith("refs/heads/"):
            continue
        name = ref[len("refs/heads/"):].strip()
        if not name or name in ignore or name in seen:
            continue
        seen.add(name)
        branches.append((name, sha))
    branches.sort()
    return branches


def _remote_head(out: str, names=("main", "master")):
    """-> (name, sha) of the first landing branch found in `git ls-remote --heads` output."""
    heads = {}
    for line in (out or "").splitlines():
        parts = line.strip().split("\t") if "\t" in line else line.strip().split(None, 1)
        if len(parts) == 2 and parts[1].strip().startswith("refs/heads/"):
            heads[parts[1].strip()[len("refs/heads/"):]] = parts[0].strip()
    for n in names:
        if heads.get(n):
            return n, heads[n]
    return None, None


def _have_commit(repo, sha: str, timeout: int) -> bool:
    rc, _, _ = lib.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=repo, timeout=timeout)
    return rc == 0


def _ensure_commit(repo, ref: str, sha: str, timeout: int) -> bool:
    """Make `sha` available locally. A missing object is fetched OBJECTS-ONLY: no refspec
    destination, --no-write-fetch-head, --no-tags, so no ref, FETCH_HEAD or tag in the (live,
    worker-owned) execution clone changes. NOSTROMO_I2_NO_FETCH=1 disables the fetch; the
    branch then cannot be judged landed and stays a finding (never a silent pass)."""
    if _have_commit(repo, sha, timeout):
        return True
    if os.environ.get("NOSTROMO_I2_NO_FETCH", "").strip() not in ("", "0"):
        return False
    lib.run(["git", "fetch", "--quiet", "--no-tags", "--no-write-fetch-head", "--refmap=", "origin", ref],
            cwd=repo, timeout=timeout)
    return _have_commit(repo, sha, timeout)


def _landed_on_main(repo, main_ref: str, main_sha: str, branch: str, sha: str, timeout: int):
    """-> (landed: bool, why: str). Is the branch's work already on main, under any PR/branch?

    Adversary panel wf_0139ed28-138 C5 (panelwf0139:C5): lanes re-ship work under a new branch
    name (prd-ws11-g028-... landed as PR/g028-..., #7956), so "no PR for THIS head" reported
    finished, merged work as dangling on every floor run. A branch counts as LANDED when:
      1. `git cherry <main> <branch>` prints no `+` line — every commit is already on main or
         patch-equivalent to one there (a rebase / cherry-pick landed it); or
      2. for every path the branch changed since its merge-base, main holds the SAME content
         (`git diff --quiet <main> <branch> -- <paths>`). This is the squash-merge case, where
         no single main commit has the branch commits' patch-ids; an empty whole-tree diff
         against main is the special case of it; or
      3. every such path whose content main no longer matches held the branch's exact content
         (blob, or deletion) at some commit of main's first-parent history since the merge-base:
         squash-landed, then edited on main by later work ([_landed_then_edited]). On 9 Nov
         PR/lg-ingest-lake-s3-label-leg and lg-pulse-desktop-sse-backup-final2 read as unmerged
         although every blob they carry had sat on main.
    Anything else — a `+` commit whose content main lacks — stays a finding. Every failure to
    decide (objects missing, a git error) answers NOT landed, so the gate fails closed."""
    if not main_sha:
        return False, "no origin main head to compare against"
    if not _ensure_commit(repo, f"refs/heads/{main_ref}", main_sha, timeout):
        return False, "origin main commit not available locally"
    if not _ensure_commit(repo, f"refs/heads/{branch}", sha, timeout):
        return False, "branch commit not available locally"
    rc, out, _ = lib.run(["git", "cherry", main_sha, sha], cwd=repo, timeout=timeout)
    if rc != 0:
        return False, "git cherry failed"
    plus = [l for l in out.splitlines() if l.startswith("+")]
    if not plus:
        return True, "every commit is on main or patch-equivalent to one there (git cherry: no '+')"
    rc, mb, _ = lib.run(["git", "merge-base", main_sha, sha], cwd=repo, timeout=timeout)
    mb = mb.strip()
    if rc != 0 or not mb:
        return False, f"{len(plus)} commit(s) not on main (no merge-base)"
    rc, names, _ = lib.run(["git", "diff", "--no-renames", "--name-only", "-z", mb, sha],
                           cwd=repo, timeout=timeout)
    paths = [p for p in (names or "").split("\0") if p]
    if rc != 0 or not paths or len(paths) > 2000:
        return False, f"{len(plus)} commit(s) not on main"
    rc, _, _ = lib.run(["git", "--literal-pathspecs", "diff", "--quiet", main_sha, sha, "--", *paths],
                       cwd=repo, timeout=timeout)
    if rc == 0:
        return True, (f"all {len(paths)} path(s) it changed already hold the same content on main "
                      "(squash-landed)")
    landed, why = _landed_then_edited(repo, main_sha, mb, sha, paths, timeout)
    if landed:
        return True, why
    return False, f"{len(plus)} commit(s) whose content is not on main" + (f" ({why})" if why else "")


_ZERO_OID = "0" * 40
_RAW_RX = re.compile(r"^:\d{6} \d{6} [0-9a-f]{40} ([0-9a-f]{40}) [A-Z]\d*\t(.+)$")


def _landed_then_edited(repo, main_sha: str, mb: str, sha: str, paths: list, timeout: int):
    """-> (landed, why). Case 3 of [_landed_on_main]: each path where main's content differs from the
    branch's held the branch's blob (or, for a path the branch deleted, was deleted) at some commit
    of main's first-parent history since the merge-base. Read from one `git log --raw` of those
    paths (merges diffed against their first parent) and one `git ls-tree` of the branch. More than
    200 differing paths, a git error, or a path name git quotes (tab, newline) answers not landed."""
    rc, dn, _ = lib.run(["git", "--literal-pathspecs", "diff", "--no-renames", "--name-only", "-z",
                         main_sha, sha, "--", *paths], cwd=repo, timeout=timeout)
    differ = [p for p in (dn or "").split("\0") if p]
    if rc != 0 or not differ:
        return False, ""
    if len(differ) > 200:
        return False, f"{len(differ)} path(s) differ from main"
    rc, tree, _ = lib.run(["git", "--literal-pathspecs", "ls-tree", "-r", "-z", sha, "--", *differ],
                          cwd=repo, timeout=timeout)
    if rc != 0:
        return False, ""
    want = {p: _ZERO_OID for p in differ}
    for ent in (tree or "").split("\0"):
        meta, _, p = ent.partition("\t")
        f = meta.split()
        if p in want and len(f) == 3 and f[1] == "blob":
            want[p] = f[2]
    rc, raw, _ = lib.run(["git", "-c", "core.quotePath=false", "--literal-pathspecs", "log", "--first-parent",
                          "--diff-merges=first-parent", "--raw", "--no-renames", "--no-abbrev", "--format=",
                          f"{mb}..{main_sha}", "--", *differ], cwd=repo, timeout=timeout)
    if rc != 0:
        return False, ""
    seen = set()
    for ln in (raw or "").splitlines():
        m = _RAW_RX.match(ln)
        if m:
            seen.add((m.group(2), m.group(1)))
    missing = [p for p, oid in want.items() if (p, oid) not in seen]
    if missing:
        return False, f"{len(missing)} of {len(differ)} differing path(s) never held the branch's content on main"
    return True, (f"squash-landed, then edited on main: each of the {len(differ)} path(s) that differ "
                  "from main held the branch's content on main after the merge-base")


def _is_green(pr: dict) -> bool:
    """A PR is green only when GitHub says CLEAN (mergeable AND checks passing). `mergeable ==
    MERGEABLE` means only "no conflicts" — an UNSTABLE / BLOCKED PR is mergeable but not green
    (panel wf_0139ed28-138 C5). mergeable is used only when the merge state is not computed yet."""
    if pr.get("isDraft"):
        return False
    state = str(pr.get("mergeStateStatus") or "").upper()
    if state and state != "UNKNOWN":
        return state == "CLEAN"
    return pr.get("mergeable") == "MERGEABLE"


_PASS = {"SUCCESS", "NEUTRAL", "SKIPPED"}


def _draft_state(pr: dict):
    """-> 'green' | 'conflicting' | None for an open DRAFT PR (panelwf_a9db463b:K4).

    GitHub reports mergeStateStatus DRAFT for every draft, so the CLEAN test cannot see a
    finished held draft. Green = no conflicts and a non-empty check rollup that all passed."""
    if not pr.get("isDraft"):
        return None
    if str(pr.get("mergeable") or "").upper() == "CONFLICTING":
        return "conflicting"
    roll = pr.get("statusCheckRollup") or []
    outs = [str((c or {}).get("conclusion") or (c or {}).get("state") or "").upper()
            for c in roll if isinstance(c, dict)]
    if outs and all(o in _PASS for o in outs):
        return "green"
    return None


def _draft_findings(open_prs, stale_min, repo_tag=None):
    out = []
    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        st = _draft_state(pr)
        if st is None:
            continue
        age = lib.age_minutes(pr.get("createdAt"))
        if age is None or age <= stale_min:
            continue
        f = {"kind": "held_green_draft" if st == "green" else "draft_conflicting",
             "pr": pr.get("number"), "branch": pr.get("headRefName"), "age_min": int(age),
             "detail": (f"draft PR open {int(age)} min with all checks passing: finished work held"
                        if st == "green" else
                        f"draft PR open {int(age)} min is CONFLICTING with main: held work no longer applies")}
        if repo_tag:
            f["repo"] = repo_tag
        out.append(f)
    return out


def _derive_worker_clones(repo_dir, timeout):
    """Clones beside `repo_dir` (its siblings, and itself) whose origin URL equals its own.
    Used when floor-config has no `worker_clone_paths` (panelwf7eb:K3). Never raises."""
    if not repo_dir or not os.path.isdir(os.path.join(str(repo_dir), ".git")):
        return []
    rc, url, _ = lib.run(["git", "remote", "get-url", "origin"], cwd=repo_dir, timeout=timeout)
    url = (url or "").strip()
    if rc != 0 or not url:
        return []
    parent, out = os.path.dirname(str(repo_dir).rstrip("/")), []
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return []
    for n in names:
        d = os.path.join(parent, n)
        if not os.path.isdir(os.path.join(d, ".git")):
            continue
        rc2, u2, _ = lib.run(["git", "remote", "get-url", "origin"], cwd=d, timeout=timeout)
        if rc2 == 0 and (u2 or "").strip() == url:
            out.append(d)
    return out


_REST = None              # lib.RestGuard for this run (cache + budget); created on first use
_REST_UNREAD: set = set()  # (clone tag, branch) whose merged-PR check the guard refused
_MERGED_HEAD_NEG_TTL_S = 3600   # "not a merged PR head" can change when the PR merges: re-ask hourly


def _rest():
    global _REST
    if _REST is None:
        _REST = lib.RestGuard()
    return _REST


def _rest_flush() -> None:
    """Persist this run's cache entries and print the guard's tally (called before each emit)."""
    if _REST is not None:
        _REST.save()
        print(f"    {_REST.note()}" + (f" — {len(_REST_UNREAD)} unpushed finding(s) kept UNCHECKED"
                                       " against merged PR heads" if _REST_UNREAD else ""))


def _tip_is_merged_pr_head(clone, branch: str, timeout: int) -> bool:
    """True when local `branch`'s tip commit is the head of a MERGED PR of the clone's GitHub repo
    (`gh api repos/{owner}/{repo}/commits/<sha>/pulls`, REST). Any failure answers False.

    Backlog floor-instruments-burn-github-rest-quota (2026-11-04): the answer is cached by tip sha
    (a merged head stays merged; a "no" is re-asked after an hour), and the call goes through the
    run's RestGuard. A refused call answers False, keeping the finding, and is recorded in
    _REST_UNREAD so the finding says it was not checked."""
    rc, tip, _ = lib.run(["git", "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}"],
                         cwd=clone, timeout=timeout)
    tip = (tip or "").strip().lower()
    if rc != 0 or not re.fullmatch(r"[0-9a-f]{40}", tip):
        return False
    g = _rest()
    key = f"mergedhead:{tip}"
    hit = g.get(key)
    if isinstance(hit, bool):
        return hit
    if not g.allow():
        _REST_UNREAD.add((os.path.basename(str(clone).rstrip("/")), branch))
        return False
    ok, pulls, _note = _gh_json(["gh", "api", f"repos/{{owner}}/{{repo}}/commits/{tip}/pulls"],
                                cwd=clone, timeout=timeout)
    if not ok or not isinstance(pulls, list):
        return False
    merged = any(isinstance(p, dict) and p.get("merged_at")
                 and str((p.get("head") or {}).get("sha") or "").lower() == tip for p in pulls)
    g.put(key, merged, ttl_s=None if merged else _MERGED_HEAD_NEG_TTL_S)
    return merged


def _local_branch_landed(clone, branch: str, timeout: int) -> bool:
    """True when local `branch`'s work is on the clone's origin/main (or origin/master) by
    [_landed_on_main]. Local refs only: nothing is fetched (NOSTROMO_I2_NO_FETCH semantics), and any
    failure answers False, keeping the finding."""
    tips = []
    for ref in (f"refs/heads/{branch}", "refs/remotes/origin/main", "refs/remotes/origin/master"):
        rc, out, _ = lib.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=clone, timeout=timeout)
        tips.append((out or "").strip().lower() if rc == 0 else "")
    tip, main_sha = tips[0], tips[1] or tips[2]
    if not re.fullmatch(r"[0-9a-f]{40}", tip) or not re.fullmatch(r"[0-9a-f]{40}", main_sha):
        return False
    if not (_have_commit(clone, tip, timeout) and _have_commit(clone, main_sha, timeout)):
        return False
    return _landed_on_main(clone, "main", main_sha, branch, tip, timeout)[0]


def _unpushed_findings(clone_paths, include, stale_min, timeout):
    """Local branches carrying commits on no origin ref (panelwf_a9db463b:K4).
    Returns (findings, branches_examined, notes). Never raises."""
    findings, examined, notes = [], 0, []
    now = time.time()
    for clone in clone_paths or []:
        tag = os.path.basename(str(clone).rstrip("/"))
        if not os.path.isdir(os.path.join(str(clone), ".git")):
            notes.append(f"{tag}:not-a-repo")
            continue
        rc, out, _ = lib.run(["git", "for-each-ref", "refs/heads",
                              "--format=%(refname:short)|%(upstream:short)|%(committerdate:unix)"],
                             cwd=clone, timeout=timeout)
        if rc != 0:
            findings.append({"kind": "unpushed_scan_failed", "repo": tag,
                             "detail": f"git for-each-ref failed in {clone} (rc={rc}): local branches NOT examined"})
            continue
        for line in (out or "").splitlines():
            parts = line.split("|")
            if len(parts) != 3:
                continue
            name, upstream, cdate = parts
            # A lane's ship branch is often `PR/<plan branch>`; match the allowlist on the
            # name without that prefix too (panelwf7eb:K3: `PR/prd-chat-1-…` was skipped).
            if include is not None and not lib.plan_branch_matches(include, name):
                continue
            examined += 1
            rc2, cnt, _ = lib.run(["git", "rev-list", "--count", name, "--not", "--remotes=origin"],
                                  cwd=clone, timeout=timeout)
            try:
                n = int((cnt or "0").strip()) if rc2 == 0 else -1
            except ValueError:
                n = -1
            if n == 0:
                continue
            try:
                age = (now - int(cdate)) / 60.0
            except ValueError:
                age = None
            if n > 0 and age is not None and age <= stale_min:
                continue
            # A local branch whose work is already on the clone's origin/main (a backup kept from
            # before a rebase, or a squash-landed copy) is not unpushed work: the same local test
            # the pushed branches get, before any REST call (lg-pulse-desktop-sse-backup-final2,
            # 9 Nov). A stale origin/main can only make fewer branches landed.
            if n > 0 and _local_branch_landed(clone, name, timeout):
                continue
            # panelwf8cf64f:M9: a branch whose tip IS the head of a merged PR is landed work whose
            # remote branch was deleted at merge (upstream [gone]), not unpushed work: all 10 such
            # flags on 3 Nov were tips of merged PRs (#130, #136, #149, ...). One REST call per
            # candidate; an unreadable answer leaves the finding in place.
            if n > 0 and _tip_is_merged_pr_head(clone, name, timeout):
                continue
            findings.append({
                "kind": "unpushed_commits" if upstream else "unpushed_branch",
                "repo": tag, "branch": name, "commits": n,
                "age_min": int(age) if age is not None else None,
                "detail": (f"{tag}: {n if n >= 0 else '?'} commit(s) on no origin ref"
                           + ("" if upstream else ", branch has no upstream")
                           + (f", last commit {int(age)} min ago" if age is not None else "")
                           + (", merged-PR check skipped by the REST guard (UNCHECKED)"
                              if (tag, name) in _REST_UNREAD else ""))})
    return findings, examined, notes


def _gh_json(args: list, cwd, timeout: int):
    """Run a gh command expecting JSON. Returns (ok, parsed, note)."""
    rc, out, err = lib.run(args, cwd=cwd, timeout=timeout)
    if rc != 0:
        msg = (err or out or "").strip().splitlines()
        return False, None, (msg[0][:160] if msg else f"gh exited {rc}")
    try:
        return True, json.loads(out or "[]"), ""
    except Exception as exc:
        return False, None, f"unparseable gh JSON: {exc!r}"[:160]


def _scan_extra_repo(repo_dir, pr_author, stale_min, merged_max, timeout, branch_include=None):
    """Scan ONE additional plan repo for the two unmerged-work signals.

    Harness v2 (panel wlrycysvr, 2026-09-16): the gate's default subject is the
    controller repo (or floor-config's single `execution_repo_dir`), so a plan
    that lands work in OTHER repos — e.g. ExampleOrg-deployment PR #41, the licence
    headline deliverable — is invisible to the floor. This is a COMPACT, additive
    second pass (the primary scan in main() is untouched, so no regression): it
    reuses `_parse_ls_remote`/`_gh_json` and reports branch_no_pr + stale_green_pr
    for OUR lane (`pr_author`) only. It is deliberately used ONLY for LOW-NOISE
    plan repos (a dedicated lane like ExampleOrg-deployment) — NOT a shared repo such
    as ExampleOrg/sampleproject, which carries 10+ prior-program open PRs the author/since
    filters cannot cleanly isolate (that would make the floor WORSE, not better).
    Returns (findings, checked, note). Never raises — a failed repo is a degraded
    finding, not a crash.
    """
    tag = os.path.basename(str(repo_dir).rstrip("/")) or str(repo_dir)
    if not os.path.isdir(os.path.join(repo_dir, ".git")):
        return ([{"kind": "extra_repo_unavailable", "repo": tag,
                  "detail": f"{repo_dir} is not a git repo — cannot audit"}], 0, "not-a-repo")
    rc, out, _ = lib.run(["git", "ls-remote", "--heads", "origin"], cwd=repo_dir, timeout=timeout)
    if rc != 0:
        return ([{"kind": "extra_repo_unavailable", "repo": tag,
                  "detail": f"git ls-remote failed in {repo_dir} (rc={rc}) — DEGRADED, not clean"}], 0, "ls-remote-fail")
    branches = _parse_ls_remote(out, _ignored_branches())
    main_ref, main_sha = _remote_head(out)
    # panel wz0tylq5d-F4 (2026-09-19): scope a SHARED also_audit repo (e.g. ExampleOrg/sampleproject)
    # to THIS plan's branches via an optional headRefName allowlist, so prior-program orphans
    # do not flood the floor. A LOW-NOISE dedicated repo passes branch_include=None (unfiltered).
    # Case-insensitive and PR/-prefix-aware, as the execution repo's allowlist and the unpushed
    # scan read theirs: `^lg-` here never examined PR/lg-dod11-step0b-repin (no PR, 2 commits
    # main lacks, 9 Nov).
    import re as _re
    _binc = _re.compile(branch_include, _re.I) if branch_include else None
    if _binc:
        branches = [(b, s) for (b, s) in branches if lib.plan_branch_matches(_binc, b)]
    # --limit: gh defaults to 30 open PRs, and a busy repo has far more, so PRs past the first
    # page read as branch_no_pr and their held/conflicting state is never seen (panel01de:C4).
    pr_args = ["gh", "pr", "list", "--state", "open", "--limit", "1000", "--json",
               "number,headRefName,mergeable,mergeStateStatus,createdAt,title,isDraft,statusCheckRollup"]
    if pr_author:
        pr_args += ["--author", pr_author]
    gh_ok, open_prs, gh_note = _gh_json(pr_args, cwd=repo_dir, timeout=timeout)
    if not isinstance(open_prs, list):
        open_prs = []
    if _binc:
        # A PR MASTER_PLAN cites as `owner/repo#N` for this repo is the plan's whatever its branch
        # (panelwfd58218:M0); a bare `#N` names the execution repo, not this one.
        _slug = lib.origin_slug(repo_dir)
        open_prs = [p for p in open_prs if isinstance(p, dict) and p.get("headRefName")
                    and lib.plan_owns_pr(p.get("number"), p["headRefName"], _binc, _slug, bare=False)]
    if not gh_ok:
        return ([{"kind": "extra_repo_unavailable", "repo": tag,
                  "detail": f"gh unusable in {repo_dir} ({gh_note[:48]}) — {len(branches)} branches unresolved, DEGRADED"}],
                len(branches), "gh-unavailable")
    open_heads = {p.get("headRefName") for p in open_prs if isinstance(p, dict)}
    findings, checked = [], len(open_prs)
    budget = merged_max
    for name, sha in [(b, s) for (b, s) in branches if b not in open_heads]:
        # panelwf0139:C5 — work already on main under another branch/PR is landed, not dangling.
        if _landed_on_main(repo_dir, main_ref, main_sha, name, sha, timeout)[0]:
            checked += 1
            continue
        if budget <= 0:
            break
        budget -= 1
        ok, merged, _ = _gh_json(["gh", "pr", "list", "--state", "merged", "--head", name,
                                  "--json", "number"], cwd=repo_dir, timeout=timeout)
        if not ok or not isinstance(merged, list):
            continue
        checked += 1
        if not merged:
            findings.append({"kind": "branch_no_pr", "repo": tag, "branch": name, "sha": str(sha)[:9],
                             "detail": f"{tag}: pushed to origin with no open PR and no merged PR"})
    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        if not _is_green(pr):
            continue
        age = lib.age_minutes(pr.get("createdAt"))
        if age is None or age <= stale_min:
            continue
        findings.append({"kind": "stale_green_pr", "repo": tag, "pr": pr.get("number"),
                         "branch": pr.get("headRefName"), "age_min": int(age),
                         "detail": f"{tag}: green PR open {int(age)} min (> {stale_min}) and unmerged"})
    findings.extend(_draft_findings(open_prs, stale_min, tag))
    return (findings, checked, f"ok ({len(branches)} branches, {len(open_prs)} open PRs)")


def main() -> None:
    root = lib.repo_root()
    # Harness v2 (2026-09-15): the floor must audit where the CURRENT plan's PRs land,
    # not the controller's own repo. reports/orchestrator/floor-config.json (gitignored,
    # per-plan) may name the execution repo; absent => audit the controller repo (prior
    # behavior, no regression for a controller/flagbridge-plan instance). The audited
    # subject is put in `inputs` so a green can never hide WHICH repo it measured.
    audit_dir, audit_note = root, "controller repo (default)"
    # When the audited repo is a SHARED execution repo (ExampleOrg/sampleproject has 70+ branches
    # and dependabot PRs that are NOT this fleet's work), restrict to OUR lane: PRs by our
    # author, dangling branches under our branch prefix. Without this filter the floor would
    # FAIL every tick on other contributors'/bots' open PRs — over-broad, not wrong-repo.
    pr_author, branch_prefix, plan_since, exec_include = None, None, None, None
    try:
        _cfg = json.load(
            open(os.path.join(root, "reports/orchestrator/floor-config.json"))
        )
        # Accept both spellings: handovers write `execution_repo_path`, while this gate
        # originally read only `execution_repo_dir`, so the key never matched and the
        # branch was dead (panel wf_81328085-274). A repo already listed in
        # `also_audit_repos` is audited there with its own branch_include filter, so it
        # is NOT also made the primary subject here, where no filter would apply and
        # every contributor's branch in a shared repo would be reported.
        _ed = _cfg.get("execution_repo_dir") or _cfg.get("execution_repo_path")
        _also = {
            # `dir` is the key floor-config actually writes (and what section 5 below reads);
            # reading only `path` made this set always empty (panel wf_38331e09-051 C3).
            os.path.realpath(str(a.get("dir") or a.get("path") or ""))
            for a in (_cfg.get("also_audit_repos") or [])
            if isinstance(a, dict) and (a.get("dir") or a.get("path"))
        }
        if _ed and os.path.realpath(_ed) in _also:
            audit_note = f"controller repo (default); execution repo {_ed} audited via also_audit_repos"
            _ed = None
        if _ed and os.path.isdir(os.path.join(_ed, ".git")):
            audit_dir, audit_note = _ed, f"execution repo {_ed}"
            pr_author = _cfg.get("execution_pr_author") or None
            branch_prefix = _cfg.get("execution_branch_prefix") or None
            plan_since = _cfg.get("execution_since") or None
            _inc = _cfg.get("execution_branch_include") or None
            if _inc:
                try:
                    import re as _re_inc
                    exec_include = _re_inc.compile(_inc, _re_inc.I)
                    audit_note += ", branch_include set"
                except Exception:
                    audit_note += ", branch_include INVALID (dangling-branch check off)"
            if pr_author:
                audit_note += f", author={pr_author}"
            if branch_prefix:
                audit_note += f", branch~{branch_prefix}*"
            if plan_since:
                audit_note += f", since={plan_since}"
    except Exception:
        pass
    stale_min = lib.env_int("NOSTROMO_PR_STALE_MIN", 45)
    merged_max = max(0, lib.env_int("NOSTROMO_GH_MERGED_MAX", 40))
    timeout = max(5, lib.env_int("NOSTROMO_I2_TIMEOUT_SEC", 45))
    inputs = [audit_dir, "git ls-remote --heads origin", "gh pr list",
              f"subject={audit_note}"]

    # --- 1. Branch list. This is the premise: a failed fetch is VACUOUS, ------
    #        never "no branches, therefore clean".
    rc, out, err = lib.run(
        ["git", "ls-remote", "--heads", "origin"], cwd=audit_dir, timeout=timeout
    )
    if rc != 0:
        why = (err or out or "").strip().splitlines()
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"git ls-remote --heads origin failed (rc={rc}) in {audit_dir}: "
                + (why[0][:160] if why else "no output")
            ),
            inputs=inputs,
        )

    branches = _parse_ls_remote(out, _ignored_branches())
    main_ref, main_sha = _remote_head(out)
    if exec_include is not None and audit_dir != root:
        branches = [(b, s) for (b, s) in branches if lib.plan_branch_matches(exec_include, b)]
    elif branch_prefix:
        # Only OUR lane's branches count as this plan's dangling work in a shared repo.
        # When the plan's `execution_branch_include` allowlist is set it SUPERSEDES the
        # single prefix: the prefix-first filter dropped every branch in the lanes' actual
        # ship convention (PR/gNNN-...), so PR/g005a-... sat pushed with no PR and the gate
        # never examined it (panel wf_0139ed28-138 C5, panelwf0139:C5).
        branches = [(b, s) for (b, s) in branches if b.startswith(branch_prefix)]

    # --- 2. Open PRs ---------------------------------------------------------
    _pr_args = [
        "gh", "pr", "list", "--state", "open", "--limit", "1000", "--json",
        "number,headRefName,mergeable,mergeStateStatus,createdAt,title,isDraft,statusCheckRollup",
    ]
    if pr_author:
        # Restrict to our fleet's PRs (e.g. "@me"); excludes dependabot/other contributors.
        _pr_args += ["--author", pr_author]
    gh_ok, open_prs, gh_note = _gh_json(
        _pr_args,
        cwd=audit_dir,
        timeout=timeout,
    )
    if not isinstance(open_prs, list):
        if gh_ok:
            gh_ok, gh_note = False, "gh returned a non-list payload"
        open_prs = []

    audit_slug = lib.origin_slug(audit_dir) if audit_dir != root else ""
    if audit_dir != root and exec_include is not None and open_prs:
        # A SHARED execution repo carries peer programmes' open PRs under the same author
        # (PR/ice-l1-... #7916 was reported as this plan's stale green PR). Scope open PRs by
        # the same allowlist as the dangling-branch check (panelwf0139:C5). A PR MASTER_PLAN
        # cites is this plan's whatever its branch: #9289 sat open on PR/l6-lake-coi-row-9241
        # while this gate said '0 open PRs' (panelwfd58218:M0).
        open_prs = [
            p for p in open_prs
            if isinstance(p, dict) and isinstance(p.get("headRefName"), str)
            and lib.plan_owns_pr(p.get("number"), p["headRefName"], exec_include, audit_slug)
        ]

    if plan_since and open_prs:
        # Only the CURRENT plan's PRs count. A shared fleet account carries prior programs'
        # long-open PRs (milcis/classification/adh…); those are not this plan's unmerged work.
        # createdAt is ISO-8601, so a lexical compare is a date compare. A PR the plan cites is
        # its own even when an earlier plan opened it (#9289, resumed by this plan).
        open_prs = [
            p for p in open_prs
            if isinstance(p, dict) and (str(p.get("createdAt", "")) >= plan_since
                                        or lib.plan_cites_pr(p.get("number"), audit_slug))
        ]

    findings = []

    # gh unavailable -> PR status is unknowable. Examine the branches we can see
    # (per spec: only vacuous if we examined nothing), but report the degradation
    # as a FINDING so a blind run can never be mistaken for a clean fleet.
    if not gh_ok:
        if branches:
            findings.append(
                {
                    "kind": "gh_unavailable",
                    "branches_unresolved": len(branches),
                    "gh_error": gh_note,
                    "detail": (
                        f"cannot resolve PR status for {len(branches)} pushed "
                        "branches; this run is DEGRADED, not clean"
                    ),
                }
            )
        _rest_flush()
        lib.emit(
            ident=IDENT,
            slug=SLUG,
            checked=len(branches),
            findings=findings,
            detail=(
                f"gh CLI unusable ({gh_note[:48]}); saw {len(branches)} pushed "
                "branches but cannot tell which have PRs."
            )[:140],
            inputs=inputs,
            vacuous_reason="no non-main remote branches and gh unusable",
        )

    open_heads = {}
    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        head = pr.get("headRefName")
        if isinstance(head, str) and head:
            open_heads.setdefault(head, []).append(pr)

    # --- 3. FINDING: pushed branch with no open PR and no merged PR ----------
    no_open = [(b, sha) for (b, sha) in branches if b not in open_heads]
    if audit_dir != root:
        # SHARED execution repo: undeleted branches from PRIOR programmes each cost a
        # merged-check and none is this plan's work. This used to drop EVERY branch
        # (`no_open = []`), which made a pushed-but-never-PR'd THIS-plan branch invisible:
        # feat/revoke-125335 sat with no PR and the gate read clean (adversary panel
        # wf_38331e09-051 C3). Scope the check with the plan's own allowlist instead —
        # the same `execution_branch_include` claim-vs-rerun uses. With no allowlist the
        # old behaviour stands (and the subject note says the check is off).
        if exec_include is not None:
            no_open = [(b, sha) for (b, sha) in no_open if lib.plan_branch_matches(exec_include, b)]
        else:
            no_open = []
    resolved = len(branches) - len(no_open)  # branches settled by the open list
    budget, skipped, landed = merged_max, [], []
    deadline = time.monotonic() + max(60, timeout * 4)

    for name, sha in no_open:
        # panelwf0139:C5 — a branch whose work is already on main (an earlier copy re-shipped
        # under another branch/PR, or a squash-merge) is LANDED, not dangling. Local only,
        # so it costs no GitHub API call; a genuine unmerged commit still falls through.
        is_landed, _why = _landed_on_main(audit_dir, main_ref, main_sha, name, sha, timeout)
        if is_landed:
            resolved += 1
            landed.append(name)
            continue
        if budget <= 0 or time.monotonic() > deadline:
            skipped.append(name)
            continue
        budget -= 1
        ok, merged, note = _gh_json(
            ["gh", "pr", "list", "--state", "merged", "--head", name,
             "--json", "number"],
            cwd=audit_dir,
            timeout=timeout,
        )
        if not ok or not isinstance(merged, list):
            # Could not resolve THIS branch — don't count it as examined and
            # don't invent a violation for it.
            skipped.append(name)
            continue
        resolved += 1
        if not merged:
            findings.append(
                {
                    "kind": "branch_no_pr",
                    "branch": name,
                    "sha": str(sha)[:9],
                    "landed_check": _why,
                    "detail": (
                        "pushed to origin with no open PR and no merged PR — "
                        "the commits are not tracking toward main"
                    ),
                }
            )

    if skipped:
        findings.append(
            {
                "kind": "budget_exhausted",
                "unresolved_branches": len(skipped),
                "examples": sorted(skipped)[:8],
                "detail": (
                    f"merged-PR lookup budget ({merged_max}) or time ran out; "
                    f"{len(skipped)} branches were NOT examined — raise "
                    "NOSTROMO_GH_MERGED_MAX"
                ),
            }
        )

    # --- 4. FINDING: open, green, and sitting ------------------------------
    for pr in open_prs:
        if not isinstance(pr, dict):
            continue
        state = pr.get("mergeStateStatus")
        mergeable = pr.get("mergeable")
        if not _is_green(pr):
            continue
        age = lib.age_minutes(pr.get("createdAt"))
        if age is None or age <= stale_min:
            continue
        title = pr.get("title")
        findings.append(
            {
                "kind": "stale_green_pr",
                "pr": pr.get("number"),
                "branch": pr.get("headRefName"),
                "age_min": int(age),
                "mergeStateStatus": state,
                "mergeable": mergeable,
                "title": (title[:70] if isinstance(title, str) else ""),
                "detail": (
                    f"green PR open {int(age)} min (> {stale_min}) and still "
                    "unmerged — finished work left as risk"
                ),
            }
        )

    findings.extend(_draft_findings(open_prs, stale_min))

    # --- 4b. Unpushed local work in the worker clones (panelwf_a9db463b:K4) ----
    unpushed_examined = 0
    try:
        _cfgu = json.load(open(os.path.join(root, "reports/orchestrator/floor-config.json")))
        _clones = _cfgu.get("worker_clone_paths") or []
        _uinc = _cfgu.get("execution_branch_include")
        import re as _re_u
        _uinc = _re_u.compile(_uinc, _re_u.I) if _uinc else None
        _clone_src = "floor-config"
        if not _clones:
            _clones = _derive_worker_clones(_cfgu.get("execution_repo_dir"), timeout)
            _clone_src = "derived"
    except Exception:
        _clones, _uinc, _clone_src = [], None, "unreadable-config"
    if _clones:
        _uf, unpushed_examined, _un = _unpushed_findings(_clones, _uinc, stale_min, timeout)
        findings.extend(_uf)
        inputs.append(f"worker_clones={len(_clones)} ({_clone_src}) local_branches={unpushed_examined}"
                      + (f" notes={','.join(_un)}" if _un else ""))
    else:
        # Say so loudly: a scan that did not run must not read as "0 unpushed"
        # (panelwf7eb:K3: the verdict printed "0 local branches … 0 unpushed" with no clones).
        inputs.append(f"worker_clones=0 ({_clone_src}): local-branch scan NOT run")
        findings.append({"kind": "unpushed_scan_off", "repo": "-",
                         "detail": "no worker clones configured (floor-config worker_clone_paths) "
                                   "or derivable from execution_repo_dir: unpushed local work is NOT examined"})

    # --- 5. ALSO-AUDIT extra plan repos (panel wlrycysvr fix) ---------------
    # floor-config.json `also_audit_repos` (list of absolute dirs) names LOW-NOISE
    # plan repos the fleet lands work in besides the primary subject (e.g.
    # ExampleOrg-deployment). Additive: the primary scan above is unchanged.
    extra_checked = 0
    try:
        _cfg2 = json.load(open(os.path.join(root, "reports/orchestrator/floor-config.json")))
        _extra = _cfg2.get("also_audit_repos") or []
        _extra_author = _cfg2.get("also_audit_pr_author") or "@me"
    except Exception:
        _extra, _extra_author = [], "@me"
    for _entry in (_extra if isinstance(_extra, list) else []):
        if isinstance(_entry, dict):
            _rd = _entry.get("dir") or _entry.get("path"); _binc = _entry.get("branch_include")
        else:
            _rd, _binc = _entry, None
        if not _rd:
            continue
        _ef, _ec, _en = _scan_extra_repo(_rd, _extra_author, stale_min, merged_max, timeout, _binc)
        findings.extend(_ef)
        extra_checked += _ec
        inputs.append(f"also_audit={os.path.basename(str(_rd).rstrip('/'))}:{_en}")

    checked = resolved + len(open_prs) + extra_checked + unpushed_examined
    n_nopr = sum(1 for f in findings if f.get("kind") == "branch_no_pr")
    n_stale = sum(1 for f in findings if f.get("kind") == "stale_green_pr")
    n_draft = sum(1 for f in findings if f.get("kind") in ("held_green_draft", "draft_conflicting"))
    n_unp = sum(1 for f in findings if f.get("kind") in ("unpushed_branch", "unpushed_commits"))
    n_off = sum(1 for f in findings if f.get("kind") == "unpushed_scan_off")
    detail = (
        f"{resolved} pushed branches ({len(landed)} already on main) + {len(open_prs)} open PRs "
        f"+ {unpushed_examined} local branches; {n_nopr} no-PR, {n_stale} green idle, "
        f"{n_draft} held/conflicting drafts, {n_unp} unpushed (> {stale_min} min)"
        + ("; LOCAL SCAN OFF." if n_off else ".")
    )[:200]
    if landed:
        inputs.append("landed_on_main=" + ",".join(sorted(landed))[:600])

    _rest_flush()
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail,
        inputs=inputs,
        vacuous_reason=(
            "origin has no non-main branches and no open PRs — nothing to "
            "measure (or every branch lookup failed)"
        ),
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 — an instrument must never raise
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument crashed before measuring: {exc!r}"[:200],
                inputs=["git ls-remote --heads origin", "gh pr list"],
            )
        except SystemExit:
            raise
        except BaseException:
            sys.exit(2)
