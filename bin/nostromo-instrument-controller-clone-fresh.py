#!/usr/bin/env python3
"""I5 `controller-clone-fresh` — is the controller's own clone actually current?

WHAT IT DETECTS
    For each controller-side git clone: (a) HEAD sitting behind `origin/main` by
    more than NOSTROMO_BEHIND_MAX commits, and (b) a dirty working tree on a
    clone that is ALSO behind — i.e. a tree where `git pull` will refuse or
    conflict, so the staleness cannot self-heal.

THE REAL FAILURE IT COMES FROM
    The controller's own clone was **149 commits behind origin/main**, and it
    was found BY ACCIDENT. Nothing in the loop ever measured it. The controller
    reads MASTER_PLAN.md, CLAUDE.md, the skills and the doctrine out of THAT
    tree, so a stale controller clone means every tick reasons from a plan that
    the fleet has already moved past — silently, with no symptom on any screen.
    A dirty index makes it worse: the pull that would fix it never lands.

WHY IT CANNOT GO GREEN BY DRYING UP
    `checked` counts ONLY repos that were successfully fetched AND measured.
    A missing path, a non-repo directory, a failed `git fetch` (offline, bad
    remote, auth) or an uncountable revision range all REMOVE that repo from
    `checked` rather than scoring it as clean. If no repo survives, the
    instrument is VACUOUS (exit 2) — per spec, "fails if fetch fails". There is
    no code path where an unmeasurable repo reads as a pass.

TARGETS
    lib.repo_root() — THIS controller repo — always. NOSTROMO_CONTROLLER_REPO
    adds a second target when set. There is NO hardcoded default clone: a fixed
    /home/reviewer path was unreadable from any other unix user and made this
    instrument CRASH to vacuous on every non-operator2 clone (operator "Fix now"
    2026-09-08; adversary panel wx8tt0xb0). Each repo is its own `checked` item
    and its own finding.

ENV KNOBS
    NOSTROMO_CONTROLLER_REPO   extra controller clone to check   (default: none)
    NOSTROMO_REPO_ROOT         second target, via lib.repo_root()
    NOSTROMO_BEHIND_MAX        commits behind tolerated    (default 0)
    NOSTROMO_FETCH_TIMEOUT     seconds for `git fetch`     (default 60)
    NOSTROMO_INSTRUMENTS_DIR   where the verdict JSON lands (via lib)

READ-ONLY: `git fetch` / `rev-list` / `status` / `rev-parse` only. This
instrument never checks out, stashes, resets, commits or pulls anything.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I5"
SLUG = "controller-clone-fresh"
# No hardcoded default clone. The controller repo to measure is lib.repo_root()
# (added unconditionally in _targets); NOSTROMO_CONTROLLER_REPO adds an optional
# extra. A former /home/reviewer hardcode was unreadable as any other unix user
# and crashed the instrument to vacuous every tick (operator "Fix now" 2026-09-08).
DEFAULT_CONTROLLER_REPO = os.environ.get("NOSTROMO_CONTROLLER_REPO") or None


def _resolve(p) -> pathlib.Path:
    """Best-effort absolute path; never raises."""
    try:
        return pathlib.Path(p).expanduser().resolve()
    except Exception:
        try:
            return pathlib.Path(str(p))
        except Exception:
            return pathlib.Path(".")


def _targets() -> list:
    """The controller repos to measure, de-duplicated by resolved path."""
    out, seen = [], set()

    def add(raw, why):
        if not raw:
            return
        path = _resolve(raw)
        key = str(path)
        if key in seen:
            return
        seen.add(key)
        out.append({"path": path, "why": why})

    add(DEFAULT_CONTROLLER_REPO, "controller-repo")  # None unless env set → skipped
    try:
        add(lib.repo_root(), "repo-root")
    except Exception:
        pass
    return out


def _first_line(text: str, limit: int = 120) -> str:
    try:
        for line in (text or "").splitlines():
            line = line.strip()
            if line:
                return line[:limit]
    except Exception:
        pass
    return ""


def _behind_count(repo: pathlib.Path):
    """Commits on origin/main not on HEAD. (count, ref_used) or (None, reason)."""
    for ref in ("origin/main", "FETCH_HEAD"):
        rc, out, _err = lib.run(
            ["git", "rev-list", "--count", "HEAD..%s" % ref], cwd=repo, timeout=30
        )
        if rc != 0:
            continue
        try:
            return int((out or "").strip()), ref
        except Exception:
            continue
    return None, "no countable origin/main or FETCH_HEAD ref"


def _measure(repo: pathlib.Path, why: str, fetch_timeout: int) -> dict:
    """Measure one repo. `ok` False means it does NOT count toward `checked`."""
    res = {"repo": str(repo), "why": why, "ok": False, "reason": "",
           "behind": None, "dirty": None, "dirty_files": None, "ref": ""}

    try:
        _is_dir = repo.is_dir()
    except OSError as exc:
        # is_dir() RAISES (not False) when the path EXISTS but is unreadable —
        # e.g. another unix user's clone → PermissionError. Skip it as
        # unmeasurable rather than letting it crash the whole instrument
        # (the operator2-hardcode crash this fix removes; belt-and-braces so a
        # bad NOSTROMO_CONTROLLER_REPO can never re-introduce it).
        res["reason"] = "path not readable: %s" % type(exc).__name__
        return res
    if not _is_dir:
        res["reason"] = "path is not a directory"
        return res

    rc, out, _err = lib.run(["git", "rev-parse", "--git-dir"], cwd=repo, timeout=20)
    if rc != 0:
        res["reason"] = "not a git repository"
        return res

    rc, _out, err = lib.run(
        ["git", "fetch", "origin", "main"], cwd=repo, timeout=fetch_timeout
    )
    if rc != 0:
        res["reason"] = "git fetch origin main failed: %s" % (_first_line(err) or "rc=%d" % rc)
        return res

    behind, ref = _behind_count(repo)
    if behind is None:
        res["reason"] = ref
        return res
    res["behind"] = behind
    res["ref"] = ref

    rc, out, _err = lib.run(["git", "status", "--porcelain"], cwd=repo, timeout=30)
    if rc == 0:
        lines = [ln for ln in (out or "").splitlines() if ln.strip()]
        res["dirty"] = bool(lines)
        res["dirty_files"] = len(lines)
    else:
        res["dirty"] = None  # unknown; the behind-count still measures the repo

    res["ok"] = True
    return res


def main() -> None:
    behind_max = lib.env_int("NOSTROMO_BEHIND_MAX", 0)
    fetch_timeout = lib.env_int("NOSTROMO_FETCH_TIMEOUT", 60)

    targets = _targets()
    if not targets:
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason="no controller repo to measure (NOSTROMO_CONTROLLER_REPO and repo_root both unset)",
            inputs=[],
        )

    results = [_measure(t["path"], t["why"], fetch_timeout) for t in targets]
    inputs = ["%s (%s)" % (t["path"], t["why"]) for t in targets] + ["git:origin/main"]

    measured = [r for r in results if r["ok"]]
    unmeasured = [r for r in results if not r["ok"]]

    if not measured:
        why = "; ".join(
            "%s: %s" % (pathlib.Path(r["repo"]).name, r["reason"] or "unknown")
            for r in unmeasured
        ) or "no repo could be fetched"
        lib.vacuous(
            ident=IDENT, slug=SLUG,
            reason="no controller repo could be fetched+measured — %s" % why[:220],
            inputs=inputs,
        )

    findings = []
    for r in measured:
        behind, dirty = r["behind"], r["dirty"]
        if behind > behind_max:
            findings.append({
                "issue": "behind_origin_main",
                "repo": r["repo"],
                "behind": behind,
                "behind_max": behind_max,
                "ref": r["ref"],
            })
        # A dirty tree with behind == 0 is informational only, never a finding.
        if dirty and behind > 0:
            findings.append({
                "issue": "dirty_tree_blocks_pull",
                "repo": r["repo"],
                "dirty": True,
                "blocks_pull": True,
                "behind": behind,
                "dirty_files": r["dirty_files"],
            })

    worst = max((r["behind"] for r in measured), default=0)
    stale = sorted({f["repo"] for f in findings})
    skipped = " %d unmeasurable." % len(unmeasured) if unmeasured else ""

    if findings:
        names = ", ".join(pathlib.Path(p).name for p in stale)
        blocked = any(f["issue"] == "dirty_tree_blocks_pull" for f in findings)
        detail = "%d of %d controller clone(s) stale: %s up to %d behind origin/main%s.%s" % (
            len(stale), len(measured), names, worst,
            "; dirty tree blocks the pull" if blocked else "", skipped,
        )
    else:
        dirty_ok = sum(1 for r in measured if r["dirty"])
        detail = "%d controller clone(s) current with origin/main (max %d behind, limit %d)%s.%s" % (
            len(measured), worst, behind_max,
            "; %d dirty but not behind" % dirty_ok if dirty_ok else "", skipped,
        )

    lib.emit(
        ident=IDENT, slug=SLUG,
        checked=len(measured),
        findings=findings,
        detail=detail[:140],
        inputs=inputs,
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous exit through here
    except BaseException as exc:  # noqa: BLE001 — an instrument must never raise
        try:
            lib.vacuous(
                ident=IDENT, slug=SLUG,
                reason="instrument crashed: %s: %s" % (type(exc).__name__, str(exc)[:160]),
                inputs=[],
            )
        except SystemExit:
            raise
        except BaseException:
            import sys as _sys
            print("[I5 controller-clone-fresh] VACUOUS checked=0 findings=0 :: crashed")
            _sys.exit(2)
