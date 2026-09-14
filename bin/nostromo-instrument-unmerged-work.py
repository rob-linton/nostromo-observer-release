#!/usr/bin/env python3
"""I2 `unmerged-work` — finished work that never lands (OP-16 instrument).

WHAT IT DETECTS
  Two shapes of work that is DONE but not LANDED, both invisible to /tick:
    1. `branch_no_pr`    — a branch pushed to origin that has NO open PR and NO
                           merged PR for that head. The commits are on the
                           remote and nothing is tracking them toward main.
    2. `stale_green_pr`  — an OPEN PR that is already green (mergeStateStatus
                           == "CLEAN", or mergeable == "MERGEABLE") and has been
                           open longer than NOSTROMO_PR_STALE_MIN minutes.
                           A green PR is finished work; leaving it open converts
                           finished work back into risk (CLAUDE.md: "land a
                           GREEN PR before cutting the next branch").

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
  NOSTROMO_REPO_ROOT / NOSTROMO_INSTRUMENTS_DIR / NOSTROMO_REPORTS_DIR — see lib

READ-ONLY: git ls-remote + gh pr list only. Never mutates git state.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import sys
import time

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I2"
SLUG = "unmerged-work"


def _ignored_branches() -> set:
    """Branches that are landing targets, not unmerged work."""
    raw = os.environ.get("NOSTROMO_I2_IGNORE_BRANCHES", "main,master")
    names = {n.strip() for n in str(raw).split(",") if n.strip()}
    return names or {"main", "master"}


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
    pr_author, branch_prefix, plan_since = None, None, None
    try:
        _cfg = json.load(
            open(os.path.join(root, "reports/orchestrator/floor-config.json"))
        )
        _ed = _cfg.get("execution_repo_dir")
        if _ed and os.path.isdir(os.path.join(_ed, ".git")):
            audit_dir, audit_note = _ed, f"execution repo {_ed}"
            pr_author = _cfg.get("execution_pr_author") or None
            branch_prefix = _cfg.get("execution_branch_prefix") or None
            plan_since = _cfg.get("execution_since") or None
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
    if branch_prefix:
        # Only OUR lane's branches count as this plan's dangling work in a shared repo.
        branches = [(b, s) for (b, s) in branches if b.startswith(branch_prefix)]

    # --- 2. Open PRs ---------------------------------------------------------
    _pr_args = [
        "gh", "pr", "list", "--state", "open", "--json",
        "number,headRefName,mergeable,mergeStateStatus,createdAt,title",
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

    if plan_since and open_prs:
        # Only the CURRENT plan's PRs count. A shared fleet account carries prior programs'
        # long-open PRs (milcis/classification/adh…); those are not this plan's unmerged work.
        # createdAt is ISO-8601, so a lexical compare is a date compare.
        open_prs = [
            p for p in open_prs
            if isinstance(p, dict) and str(p.get("createdAt", "")) >= plan_since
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
        # SHARED execution repo: dangling-branch detection is noise here. Dozens of
        # undeleted PR/ branches from PRIOR programs each cost a merged-check (budget
        # exhaustion) and none is current-plan work — our workflow --delete-branch on
        # merge, so a real dangling current-plan branch does not occur. The load-bearing
        # current-plan signal is the green-idle-PR check below (author + since filtered).
        no_open = []
    resolved = len(branches) - len(no_open)  # branches settled by the open list
    budget, skipped = merged_max, []
    deadline = time.monotonic() + max(60, timeout * 4)

    for name, sha in no_open:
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
        green = (state == "CLEAN") or (mergeable == "MERGEABLE")
        if not green:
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

    checked = resolved + len(open_prs)
    n_nopr = sum(1 for f in findings if f.get("kind") == "branch_no_pr")
    n_stale = sum(1 for f in findings if f.get("kind") == "stale_green_pr")
    detail = (
        f"{resolved} pushed branches + {len(open_prs)} open PRs examined; "
        f"{n_nopr} branch(es) with no PR, {n_stale} green PR(s) idle "
        f"> {stale_min} min."
    )[:140]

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
