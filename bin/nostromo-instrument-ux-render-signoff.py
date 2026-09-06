#!/usr/bin/env python3
"""I3 `ux-render-signoff` — a merged UI PR with NO controller render artifact.

WHAT IT DETECTS
    Every PR merged in the last NOSTROMO_RENDER_WINDOW_H hours whose changed
    files include a UI path, but for which NO render/screenshot artifact exists
    on disk with an mtime within +/- NOSTROMO_RENDER_SLACK_H hours of the merge.
    Each such PR is a finding: {pr, title, mergedAt, ui_files:[..3]}.

THE REAL FAILURE IT COMES FROM
    The operator hit the false-"done" repeatedly: a UI change ships GREEN on
    unit tests + `flutter analyze` + a worker's own "verified" claim, and nobody
    ever LOOKS at the rendered surface. `trust the box, not the green` — a gate
    that never renders the pixels cannot see a clipped card, a 12px text floor
    violation, a stub page, or a blank LCARS panel. The controller's own
    chrome-verify / render pass IS that missing channel, and its absence is
    silent by construction: no artifact is written, so nothing goes red.
    This instrument makes the absence mechanical and loud.

MECHANICAL DEFINITIONS (chosen here, so the check cannot drift into judgement)
    SCAN ROOTS — the controller's reports dir AND every sibling clone's
                 reports/orchestrator (w1/w4 render in their OWN trees; a
                 controller-only walk sees 3 artifact files against 1601).
                 Override with NOSTROMO_RENDER_ROOTS (colon-separated).
    PROVENANCE — a render signs off ONLY if it records WHICH COMMIT it shows:
                 a `commit`/`sha`/`head` key in any json beside the images, a
                 `commit` sidecar file, or a `...-<sha>` directory name. A render
                 with no recorded commit signs off NOTHING and is counted and
                 named, so the gap reads as missing provenance rather than as
                 missing work.
    UI PR      — any changed file path from `gh pr list --json files` that
                 startswith "term/lib/" OR contains "/ui/" OR contains
                 "viewer/" OR ends with .dart/.html/.css/.js/.mjs.
                 Paths are PATTERN-MATCHED only; no file is opened or edited.
    render     — any regular file under lib.reports_dir() whose path contains
    artifact     "chrome-verify" or "render" (case-insensitive) and whose
                 suffix is .png/.jpg/.jpeg/.webp. Example on the live box:
                 <reports>/chrome-verify-2026-09-06/01-xo-wall.png
    signed off — at least one artifact mtime lands within +/- SLACK hours of
                 the PR's mergedAt (epoch-vs-epoch, so timezone-proof).

NON-VACUITY GUARD (the deliverable)
    checked == the number of UI PRs actually found in the window. It goes
    VACUOUS (exit 2) — never green — when gh is missing/failing, when gh
    returns no merged PRs, when gh returns PRs but no `files` arrays (so UI
    classification is impossible), or when the window contains no UI PR at all.
    An EMPTY artifacts directory is NOT vacuous: that is the violation itself,
    and it reports FAIL.

ENV KNOBS
    NOSTROMO_RENDER_WINDOW_H   merge window in hours          (default 24)
    NOSTROMO_RENDER_SLACK_H    artifact-vs-merge slack, hours (default 12)
    NOSTROMO_RENDER_PR_LIMIT   `gh pr list --limit`           (default 40)
    NOSTROMO_GH_TIMEOUT_S      gh subprocess timeout, seconds (default 60)
    NOSTROMO_REPO_ROOT / NOSTROMO_REPORTS_DIR / NOSTROMO_INSTRUMENTS_DIR
                               (see nostromo-instrument-lib.py)

EXIT: 0 pass, 1 fail (unrendered UI PRs), 2 vacuous (stopped measuring).
Read-only: it runs `gh pr list` and walks the reports dir. No git mutation.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import re
import os
import pathlib
import sys

IDENT = "I3"
SLUG = "ux-render-signoff"

# ---- load the shared library BY PATH (hyphenated filename => no normal import)
try:
    _p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s)
    _s.loader.exec_module(lib)
except BaseException as exc:  # library itself unusable -> can only fail loudly
    print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: cannot load "
          f"nostromo-instrument-lib.py ({exc})")
    sys.exit(2)


IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
UI_SUFFIXES = (".dart", ".html", ".css", ".js", ".mjs")
ARTIFACT_TOKENS = ("chrome-verify", "render")
MAX_WALK_FILES = 200_000  # bound the walk so a pathological tree cannot hang


def is_ui_path(path) -> bool:
    """Pattern-match only — the file is never opened."""
    if not isinstance(path, str) or not path:
        return False
    p = path.strip()
    if not p:
        return False
    return (
        p.startswith("term/lib/")
        or "/ui/" in p
        or "viewer/" in p
        or p.lower().endswith(UI_SUFFIXES)
    )


RX_ART_SHA = re.compile(r"[-_/]([0-9a-f]{7,40})(?:[-_/]|$)", re.I)
MOCKUP_TOKENS = ("mockup", "mock-up", "design-spec")


def collect_render_commits(roots):
    """[(commit, path)] for render artifacts that RECORD WHICH COMMIT THEY SHOW.

    The old binding was an artifact mtime within +/-12h of a PR's mergedAt — no
    content, no commit, no surface. One screenshot signed off every UI PR in a
    24-hour span, and the newest artifact on disk was a render of the MOCKUP, so
    UI PRs that nobody rendered inherited a green sign-off from it. That is the
    machine backing of the exact claim the operator rejected in person ("this is
    the mockup ... this is the actual ... they are not the same").

    A render only signs off a change it could actually have SHOWN, so the binding
    is the commit: an artifact taken at C signs off a PR whose merge commit is an
    ANCESTOR of C. Provenance comes from a sibling `verdict.json` carrying a
    `commit`, or from a directory named `...-<sha>`. Artifacts that record no
    commit sign off nothing — they are counted and reported, never trusted.

    Mockup renders are excluded outright: they are pictures of the design, not of
    the built surface.
    """
    found = []
    unprovenanced = 0
    scanned = 0
    newest_unprov = [0.0, ""]
    for root in roots:
        try:
            if not root.is_dir():
                continue
        except Exception:
            continue
        try:
            for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda e: None):
                low_dir = dirpath.lower()
                if any(t in low_dir for t in MOCKUP_TOKENS):
                    continue
                imgs = [n for n in filenames if n.lower().endswith(IMAGE_SUFFIXES)
                        and not any(t in n.lower() for t in MOCKUP_TOKENS)]
                if not imgs:
                    continue
                scanned += len(imgs)
                if scanned > MAX_WALK_FILES:
                    break
                commit = None
                # ANY json beside the images may record it — the gate writes
                # verdict.json, an ad-hoc render writes findings.json. Also accept a
                # plain `commit` sidecar, which is the cheapest thing a render script
                # can drop (`git rev-parse HEAD > commit`).
                for cand in sorted(n for n in filenames if n.lower().endswith(".json")):
                    try:
                        with open(os.path.join(dirpath, cand), encoding="utf-8") as fh:
                            v = json.load(fh)
                    except Exception:
                        continue
                    if not isinstance(v, dict):
                        continue
                    for k in ("commit", "sha", "head", "commit_sha", "git_head", "built_from"):
                        val = v.get(k)
                        if isinstance(val, str) and val.strip():
                            commit = val.strip().lower()
                            break
                    if commit:
                        break
                if commit is None:
                    for side in ("commit", "COMMIT", ".commit"):
                        sp = os.path.join(dirpath, side)
                        if os.path.isfile(sp):
                            try:
                                txt = open(sp, encoding="utf-8").read().strip().lower()
                            except Exception:
                                continue
                            if txt and RX_ART_SHA.search("/" + txt + "/"):
                                commit = txt.split()[0]
                                break
                if commit is None:
                    m = RX_ART_SHA.search(dirpath)
                    if m and any(c in m.group(1).lower() for c in "abcdef"):
                        commit = m.group(1).lower()
                if commit:
                    found.append((commit, dirpath))
                else:
                    unprovenanced += 1
                    try:
                        mt = max(os.stat(os.path.join(dirpath, n)).st_mtime for n in imgs)
                    except Exception:
                        mt = 0.0
                    if mt > newest_unprov[0]:
                        newest_unprov[0], newest_unprov[1] = mt, dirpath
        except Exception:
            continue
    return found, scanned, unprovenanced, newest_unprov[1]


def _shows(repo, artifact_commit: str, pr_sha: str) -> bool:
    """True when a render taken at `artifact_commit` INCLUDED `pr_sha`."""
    if not artifact_commit or not pr_sha:
        return False
    # lib.run returns a TUPLE (returncode, stdout, stderr) — NOT an object with
    # .returncode. Reading the attribute raised, the except swallowed it, and this
    # returned False for every pair: the check could never say "yes", so every UI
    # PR would have been reported unsigned forever. Caught only by insisting on a
    # GREEN proof after the RED one.
    rc = lib.run(["git", "merge-base", "--is-ancestor", pr_sha, artifact_commit], cwd=repo)
    if isinstance(rc, tuple):
        return rc[0] == 0
    return getattr(rc, "returncode", 1) == 0


def merged_epoch(value):
    """mergedAt -> epoch seconds (UTC-assumed when naive). None when unusable."""
    ts = lib.parse_ts(value)
    if ts is None:
        return None
    try:
        if ts.tzinfo is None:
            from datetime import timezone

            ts = ts.replace(tzinfo=timezone.utc)
        return ts.timestamp()
    except Exception:
        return None


def main() -> None:
    window_h = max(0, lib.env_int("NOSTROMO_RENDER_WINDOW_H", 24))
    pr_limit = max(1, lib.env_int("NOSTROMO_RENDER_PR_LIMIT", 40))
    gh_timeout = max(5, lib.env_int("NOSTROMO_GH_TIMEOUT_S", 60))

    repo = lib.repo_root()
    reports = lib.reports_dir()
    cmd = [
        "gh", "pr", "list", "--state", "merged", "--limit", str(pr_limit),
        "--json", "number,title,mergedAt,files,mergeCommit",
    ]
    inputs = [f"gh:{' '.join(cmd)} (cwd={repo})", f"artifacts:{reports}"]

    rc, out, err = lib.run(cmd, cwd=repo, timeout=gh_timeout)
    if rc != 0:
        reason = (err or out or "no output").strip().replace("\n", " ")[:180]
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=f"gh pr list failed (rc={rc}): {reason}",
        )

    try:
        prs = json.loads(out)
    except Exception as exc:
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=f"gh returned unparseable JSON ({exc})",
        )
    if not isinstance(prs, list) or not prs:
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason="gh returned 0 merged PRs — nothing to classify",
        )

    # --- classify: which merged PRs are UI PRs inside the window?
    import time

    now = time.time()
    cutoff = now - window_h * 3600.0
    with_files = 0
    ui_prs = []
    for pr in prs:
        if not isinstance(pr, dict):
            continue
        files = pr.get("files")
        if not isinstance(files, list) or not files:
            continue
        with_files += 1
        paths = []
        for f in files:
            if isinstance(f, dict):
                p = f.get("path") or f.get("Path")
            else:
                p = f
            if isinstance(p, str) and p.strip():
                paths.append(p.strip())
        ui_files = [p for p in paths if is_ui_path(p)]
        if not ui_files:
            continue
        when = merged_epoch(pr.get("mergedAt"))
        if when is None or when < cutoff:
            continue
        ui_prs.append((pr, ui_files, when))

    if with_files == 0:
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=(f"gh returned {len(prs)} merged PRs but no `files` arrays — "
                    "UI classification impossible"),
        )
    if not ui_prs:
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=(f"no UI PR among {with_files} merged PRs in the last "
                    f"{window_h}h — nothing to sign off"),
        )

    # --- render artifacts that record WHICH COMMIT they show ----------------
    # The clones are in the scan set: w1/w4 render in their OWN trees, so a walk
    # of the controller reports dir alone contains no production render at all
    # (measured 2026-09-07: 3 artifact files here vs 1601 across the clones).
    roots = [reports]
    extra = os.environ.get("NOSTROMO_RENDER_ROOTS")
    if extra:
        roots += [pathlib.Path(x) for x in extra.split(":") if x.strip()]
    else:
        roots += sorted(pathlib.Path(repo).resolve().parent.glob("*/reports/orchestrator"))
    art, scanned, unprovenanced, newest_unprov = collect_render_commits(roots)
    inputs.append(
        f"render_artifacts_with_commit={len(art)} of {scanned} images scanned; "
        f"{unprovenanced} artifact dir(s) recorded no commit"
    )

    if not art:
        # NON-VACUITY: no artifact records a commit, so nothing can legitimately
        # sign off anything. Reporting a pass here is the original defect.
        lib.vacuous(
            ident=IDENT, slug=SLUG, inputs=inputs,
            reason=(f"{scanned} render image(s) scanned across {len(roots)} root(s) but "
                    f"NONE records the commit it shows ({unprovenanced} dir(s) without "
                    "provenance) — no UI PR can be signed off"),
        )

    findings = []
    for pr, ui_files, when in ui_prs:
        mc = pr.get("mergeCommit")
        pr_sha = mc.get("oid") if isinstance(mc, dict) else None
        if pr_sha and any(_shows(repo, c, pr_sha) for c, _p in art):
            continue
        title = pr.get("title")
        findings.append({
            "pr": pr.get("number"),
            "title": (title if isinstance(title, str) else str(title))[:110],
            "mergedAt": pr.get("mergedAt"),
            "ui_files": ui_files[:3],
            "why": (
                "no render artifact records a commit that includes this PR "
                "(mockup renders excluded)"
                + (f" — NOTE: {unprovenanced} render dir(s) in the scan record NO "
                   f"commit at all, newest {os.path.basename(newest_unprov)}; a render "
                   "may well exist for this PR but nothing says which commit it shows"
                   if unprovenanced else "")
            ),
        })

    checked = len(ui_prs)
    if findings:
        detail = (f"{len(findings)}/{checked} UI PRs merged in the last {window_h}h have "
                  "NO render recording a commit that INCLUDES the PR "
                  f"({unprovenanced} render dir(s) record no commit)")
    else:
        detail = (f"all {checked} UI PRs merged in the last {window_h}h have a render "
                  f"render recording a commit that includes it "
                  f"({len(art)} commit-bearing artifact(s) across {len(roots)} root(s))")

    lib.emit(
        ident=IDENT, slug=SLUG, checked=checked, findings=findings,
        detail=detail[:140], inputs=inputs,
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # NOTHING escapes: an instrument never crashes
        try:
            lib.vacuous(
                ident=IDENT, slug=SLUG,
                reason=f"unhandled error: {type(exc).__name__}: {exc}"[:200],
                inputs=["gh pr list --state merged", str(lib.reports_dir())],
            )
        except SystemExit:
            raise
        except BaseException:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: {exc}")
            sys.exit(2)
