#!/usr/bin/env python3
"""`flag-bridge-plan-execution` — the §5 step ledger measured against origin/main.

Ledger contract: exit 0 = MET, 1 = VIOLATED, anything else = CHECK_BROKEN.

WHY THE PREVIOUS CHECK COULD NOT EVALUATE ITS DIRECTIVE
    There wasn't one. The slot held a python one-liner whose whole body was a
    `stderr.write(...)` + `exit(2)` explaining that the ORIGINAL check had been a
    tautology — it compared MASTER_PLAN's sha to the sha the same loop had just
    written into its own decision row, so it could only ever agree with itself —
    and that the declared observable, "per-stage PRs merged on origin/main vs the
    section-5 stage ledger", was not measured by anything. That note was honest
    and it was also a permanent CHECK_BROKEN. This is the observable it described.

WHAT IT MEASURES
    MASTER_PLAN §5 documents its own grader: each step is `- [ ] [SN.M] …` with a
    badge and an anchor, "SHIPPED when the anchor reads (PR: #NNN…) / (artifact:
    <path>) AND the nearest badge is ✅; NOT-STARTED while (PR: —)". So the ledger
    is machine-checkable against git, and four contradictions are worth failing on:

      1. claimed_pr_not_merged  a step ticked [x] citing (PR: #N) where no commit
         on origin/main carries "(#N)". The plan says shipped; git disagrees.
      2. checked_without_evidence  ticked [x] with neither a PR nor an artifact.
      3. checked_dash_anchor    ticked [x] while the anchor still reads "—",
         which the plan's own grader defines as NOT-STARTED.
      4. badge_box_disagree     the checkbox and the ✅ badge contradict.
      5. missing_artifact       ticked [x] citing an artifact path that is absent.

    "Merged on origin/main" is read from git, not from `gh`: the directive is about
    what is on the branch, and squash merges put "(#N)" in the subject. That also
    keeps the check local and unable to fail on a flaky network.

    A plan can ship work in a second repo (stage-ledger-foreign-repo-anchors: the CSP
    demo's csp-demo-throwaway). A bare `(PR: #N)` names the execution repo, as before;
    `(PR: owner/repo#N)` is graded in THAT repo: the "(#N)" subjects on origin/main of
    its local clone when NOSTROMO_LEDGER_REPOS maps it (or when it is the execution
    repo's own origin), else `gh pr view N --repo owner/repo` (state MERGED). A gh
    failure is CHECK_BROKEN, never VIOLATED.

NON-VACUITY GUARDS
    V1  MASTER_PLAN missing/unreadable                      -> CHECK_BROKEN
    V2  no "## §5 · STEP LEDGER" section                    -> CHECK_BROKEN
    V3  fewer than MIN_STEPS step rows parsed               -> CHECK_BROKEN. A
        format change would otherwise parse to nothing and report a serene MET
        over an empty set — the failure mode this whole family exists to prevent.
    V4  zero ticked steps cite a PR                         -> CHECK_BROKEN
    V5  git produced no "(#N)" merge subjects at all        -> CHECK_BROKEN, never
        "every cited PR is unmerged" (which would be a spectacular false red).

ENV KNOBS
    NOSTROMO_MASTER_PLAN   plan path
    NOSTROMO_REPO_ROOT     repo whose origin/main is the oracle
    NOSTROMO_PLAN_MIN_STEPS  non-vacuity floor for parsed steps (default 20)
    NOSTROMO_LEDGER_REPOS  local clones for owner/repo#N anchors, as
                           "owner/repo=/path/to/clone" items split by commas or spaces
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import pathlib
import re
import subprocess
import sys

PLAN = os.environ.get(
    "NOSTROMO_MASTER_PLAN",
    "/home/reviewer/src/nostromo-observer/MASTER_PLAN.md",
)
REPO = os.environ.get(
    "NOSTROMO_REPO_ROOT", "/home/reviewer/src/nostromo-observer"
)
HEADING = "## §5 · STEP LEDGER"
STEP_RE = re.compile(r"^- \[(?P<box>[ xX])\] \[(?P<id>S\d+\.\d+)\](?P<rest>.*)$", re.M)
PR_RE = re.compile(r"PR:\s*#(\d+)")
FOREIGN_PR_RE = re.compile(r"PR:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+)")
ART_RE = re.compile(r"artifact:\s*([^)]+)\)")
DASH_RE = re.compile(r"\((?:PR|artifact):\s*—\s*\)")


def broken(msg):
    """CHECK_BROKEN. Statements, never `write(...) or exit(2)` — write() returns a
    truthy byte count, so the `or` short-circuits and the exit never fires."""
    sys.stderr.write("CHECK_BROKEN: %s\n" % msg)
    sys.exit(2)


def merged_subjects(repo):
    """(set of N with a "(#N)" subject on origin/main of `repo`, error or None)."""
    rc = subprocess.run(
        ["git", "-C", repo, "log", "origin/main", "--format=%s"],
        capture_output=True, text=True, timeout=120,
    )
    if rc.returncode != 0:
        return set(), "git log origin/main failed in %s: %s" % (repo, rc.stderr.strip()[:200])
    return set(re.findall(r"\(#(\d+)\)", rc.stdout)), None


def origin_slug(repo):
    rc = subprocess.run(["git", "-C", repo, "config", "--get", "remote.origin.url"],
                        capture_output=True, text=True, timeout=20)
    m = re.search(r"[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$", rc.stdout.strip())
    return m.group(1).lower() if rc.returncode == 0 and m else None


class ForeignOracle:
    """Grades `owner/repo#N` in its own repo: a mapped local clone's origin/main, else gh."""

    def __init__(self, exec_slug, exec_merged):
        self.clones = {}
        for item in re.split(r"[,\s]+", os.environ.get("NOSTROMO_LEDGER_REPOS", "").strip()):
            slug, sep, path = item.partition("=")
            if sep and slug and path:
                self.clones[slug.lower()] = path
        self.cache = {exec_slug: exec_merged} if exec_slug else {}

    def merged(self, slug, n):
        slug = slug.lower()
        if slug not in self.cache and slug in self.clones:
            got, err = merged_subjects(self.clones[slug])
            if err:
                broken(err)
            if not got:
                broken("no '(#N)' merge subjects on origin/main of %s (%s) — the oracle is empty"
                       % (slug, self.clones[slug]))
            self.cache[slug] = got
        if slug in self.cache:
            return n in self.cache[slug]
        try:
            rc = subprocess.run(["gh", "pr", "view", n, "--repo", slug, "--json", "state", "--jq", ".state"],
                                capture_output=True, text=True, timeout=60)
        except Exception as exc:  # noqa: BLE001
            broken("gh could not grade %s#%s: %s" % (slug, n, exc))
        if rc.returncode != 0:
            broken("gh could not grade %s#%s: %s" % (slug, n, (rc.stderr or rc.stdout).strip()[:200]))
        return rc.stdout.strip().upper() == "MERGED"


def main():
    p = pathlib.Path(PLAN)
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:  # noqa: BLE001                                    V1
        broken("MASTER_PLAN unreadable at %s: %s" % (PLAN, exc))
    if HEADING not in text:  # ------------------------------------------------ V2
        broken("MASTER_PLAN has no %r section (%s)" % (HEADING, PLAN))

    start = text.index(HEADING)
    rest = text[start + len(HEADING):]
    nxt = re.search(r"^## ", rest, re.M)
    region = text[start: start + len(HEADING) + (nxt.start() if nxt else len(rest))]

    steps = list(STEP_RE.finditer(region))
    floor = int(os.environ.get("NOSTROMO_PLAN_MIN_STEPS", "20"))
    if len(steps) < floor:  # ------------------------------------------------- V3
        broken(
            "only %d step rows parsed from §5 (floor %d) — the `- [ ] [SN.M]` "
            "format has moved and this check is measuring almost nothing"
            % (len(steps), floor)
        )

    merged, err = merged_subjects(REPO)
    if err:
        broken(err)
    if not merged:  # --------------------------------------------------------- V5
        broken(
            "no '(#N)' merge subjects on origin/main in %s — the oracle is empty, "
            "which is unmeasurable, NOT 'every cited PR is unmerged'" % REPO
        )

    foreign = ForeignOracle(origin_slug(REPO), merged)
    violations = []
    cited = 0
    artifacts_checked = 0
    for m in steps:
        box = m.group("box").lower() == "x"
        sid = m.group("id")
        body = m.group("rest")
        tick = "✅" in body
        prs = PR_RE.findall(body)
        fprs = FOREIGN_PR_RE.findall(body)
        arts = [a.strip() for a in ART_RE.findall(body) if a.strip() and a.strip() != "—"]

        if box != tick:
            violations.append((sid, "badge_box_disagree", "checkbox=%s badge=%s" % (box, tick)))
        if not box:
            continue
        if DASH_RE.search(body):
            violations.append((sid, "checked_dash_anchor", "ticked but anchor reads —"))
        if not prs and not fprs and not arts:
            violations.append((sid, "checked_without_evidence", "no PR and no artifact"))
        for pr in prs:
            cited += 1
            if pr not in merged:
                violations.append((sid, "claimed_pr_not_merged", "#%s" % pr))
        for slug, pr in fprs:
            cited += 1
            if not foreign.merged(slug, pr):
                violations.append((sid, "claimed_pr_not_merged", "%s#%s" % (slug, pr)))
        for art in arts:
            artifacts_checked += 1
            if not os.path.exists(art):
                violations.append((sid, "missing_artifact", art[:100]))

    if cited == 0:  # --------------------------------------------------------- V4
        broken(
            "%d steps parsed but none ticked cite a PR — nothing to verify against "
            "origin/main" % len(steps)
        )

    if violations:
        by_kind = {}
        for _sid, kind, _d in violations:
            by_kind[kind] = by_kind.get(kind, 0) + 1
        sys.stderr.write(
            "VIOLATED: %d contradiction(s) between §5 and origin/main (%s)\n"
            % (len(violations), ", ".join("%s=%d" % kv for kv in sorted(by_kind.items())))
        )
        for sid, kind, detail in violations[:20]:
            sys.stderr.write("  %-8s %-24s %s\n" % (sid, kind, detail))
        sys.exit(1)

    print(
        "MET: %d §5 steps parsed; %d cited PRs all merged (origin/main, or their own repo); "
        "%d cited artifacts all present; no badge/checkbox or anchor contradictions"
        % (len(steps), cited, artifacts_checked)
    )
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # a crash must never read as VIOLATED (exit 1)
        sys.stderr.write("CHECK_BROKEN: unhandled %s: %s\n" % (type(exc).__name__, exc))
        sys.exit(2)
