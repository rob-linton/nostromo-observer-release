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


def collect_artifact_mtimes(root: pathlib.Path):
    """Epoch mtimes of every render artifact under `root`. Never raises."""
    mtimes = []
    scanned = 0
    try:
        if not root.is_dir():
            return mtimes, scanned
    except Exception:
        return mtimes, scanned
    try:
        for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda e: None):
            for name in filenames:
                scanned += 1
                if scanned > MAX_WALK_FILES:
                    return mtimes, scanned
                if not name.lower().endswith(IMAGE_SUFFIXES):
                    continue
                full = os.path.join(dirpath, name)
                low = full.lower()
                if not any(tok in low for tok in ARTIFACT_TOKENS):
                    continue
                try:
                    mtimes.append(os.stat(full).st_mtime)
                except Exception:
                    continue
    except Exception:
        pass
    return mtimes, scanned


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
    slack_h = max(0, lib.env_int("NOSTROMO_RENDER_SLACK_H", 12))
    pr_limit = max(1, lib.env_int("NOSTROMO_RENDER_PR_LIMIT", 40))
    gh_timeout = max(5, lib.env_int("NOSTROMO_GH_TIMEOUT_S", 60))

    repo = lib.repo_root()
    reports = lib.reports_dir()
    cmd = [
        "gh", "pr", "list", "--state", "merged", "--limit", str(pr_limit),
        "--json", "number,title,mergedAt,files",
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

    # --- the render artifacts on disk
    mtimes, scanned = collect_artifact_mtimes(reports)
    inputs.append(f"artifact_files={len(mtimes)} of {scanned} scanned")

    slack_s = slack_h * 3600.0
    findings = []
    for pr, ui_files, when in ui_prs:
        if any(abs(m - when) <= slack_s for m in mtimes):
            continue
        title = pr.get("title")
        findings.append({
            "pr": pr.get("number"),
            "title": (title if isinstance(title, str) else str(title))[:110],
            "mergedAt": pr.get("mergedAt"),
            "ui_files": ui_files[:3],
        })

    checked = len(ui_prs)
    if findings:
        detail = (f"{len(findings)}/{checked} UI PRs merged in the last {window_h}h have "
                  f"NO render artifact within +/-{slack_h}h of merge")
    else:
        detail = (f"all {checked} UI PRs merged in the last {window_h}h have a render "
                  f"artifact within +/-{slack_h}h ({len(mtimes)} artifacts on disk)")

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
