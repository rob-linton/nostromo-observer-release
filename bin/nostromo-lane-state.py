#!/usr/bin/env python3
"""nostromo-lane-state.py — SessionStart hook the term passes to every crew session (term/lib/src/claude_args.dart).

Crew sessions compact at a low ceiling (CLAUDE_CODE_AUTO_COMPACT_WINDOW, default 300K) to keep each call cheap
(Documentation/harness/loop-rationale.md, "Token cost"). A compaction summary can drop what the lane needs next,
so each lane keeps a short state file and this hook puts it back in context after every start, resume, /clear and
compaction. Generic: the file is keyed by the session's cwd and lives outside any repo, so it works in every project.

Reads the hook's JSON on stdin (cwd, source) and prints context for the session. Never fails the session: any error
prints a one-line note and exits 0. Env: NOSTROMO_LANE_STATE_DIR (default ~/.observer-term-review/lane-state).

  nostromo-lane-state.py --archive <clone dir>   /nostromo-reset, before it /clears a lane: move that clone's notes
                                                 to <dir>/archive/ (never deleted), so the next plan starts empty"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import hashlib
import json
import os
import pathlib
import sys
import time

MAX = 6000


def state_dir():
    return pathlib.Path(os.environ.get("NOSTROMO_LANE_STATE_DIR") or os.path.expanduser("~/.observer-term-review/lane-state"))


def state_file(d, cwd):
    return d / f"{pathlib.Path(cwd).name}-{hashlib.sha1(cwd.encode()).hexdigest()[:8]}.md"


def archive(cwd):
    """Move a clone's notes aside; exit 0 when moved or there was nothing to move, 1 on an I/O error."""
    d = state_dir()
    f = state_file(d, os.path.abspath(cwd))
    if not f.exists():
        print(f"lane state: none for {cwd}")
        return 0
    a = d / "archive"
    try:
        a.mkdir(parents=True, exist_ok=True)
        dest = a / f"{f.stem}-{time.strftime('%Y%m%d-%H%M%S')}.md"
        f.replace(dest)
    except OSError as e:
        print(f"lane state: could not archive {f}: {e}", file=sys.stderr)
        return 1
    print(f"lane state: archived {f} -> {dest}")
    return 0


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except (ValueError, OSError):
        data = {}
    cwd = data.get("cwd") or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    src = data.get("source") or "start"
    d = state_dir()
    f = state_file(d, cwd)
    try:
        d.mkdir(parents=True, exist_ok=True)
        text = f.read_text(errors="replace") if f.exists() else ""
    except OSError as e:
        print(f"lane state: unreadable ({e})")
        return 0
    print(f"LANE STATE FILE: {f}")
    if text.strip():
        try:
            age_h = (time.time() - f.stat().st_mtime) / 3600
        except OSError:
            age_h = 0.0
        print(f"Re-injected after {src}: your own notes, last written {age_h:.1f} h ago (a new task in this clone "
              "makes them stale: rewrite them). Trust the repo and tools over them if they disagree.")
        print("-----\n" + text[:MAX] + ("\n[cut at 6 KB: keep it to 40 lines]" if len(text) > MAX else "") + "\n-----")
    else:
        print("Empty. Keep it current, 40 lines at most: the task and PR, plan path, branch and worktree, open "
              "findings, next step. It is re-injected after every compaction.")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--archive"]:
        if len(sys.argv) != 3:
            print("usage: nostromo-lane-state.py --archive <clone dir>", file=sys.stderr)
            sys.exit(2)
        sys.exit(archive(sys.argv[2]))
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001 — a hook must never fail the session
        print(f"lane state: hook error ({type(e).__name__})")
        sys.exit(0)
