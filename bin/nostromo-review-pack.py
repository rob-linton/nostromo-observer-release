#!/usr/bin/env python3
"""nostromo-review-pack.py — one review pack per commit, shared by every review gate that checks it.

Each review gate (plan, work, gaps, security, in any repo) runs in a fresh subagent that rediscovers the same diff
and code with grep, sed and cat. Measured 2026-11-04: about 6 gate runs per merged PR, each 20-35 calls, re-reading
a growing context (Documentation/harness/loop-rationale.md, "Token cost"). The pack puts what they all start from
in one file: the plan, the diff stat, the diff, and every changed region of every changed file with line numbers
and surrounding context. The gates' own procedures are unchanged; they read the pack first and the tree only for
what it lacks. Generic: plain git, no language assumptions.

  nostromo-review-pack.py [--repo DIR] [--base REF] [--plan FILE] [--context N] [--out FILE] [--force]

--base defaults to the merge-base with origin/HEAD (else origin/main, else main). The pack is keyed by HEAD and
base, so a second gate on the same commit reuses it (prints the same path; --force rebuilds). Prints one line:
`REVIEW PACK <path> head=<sha> base=<sha> files=<n> ~<k>K tokens`, plus a WARNING line when tracked files have
uncommitted changes: the pack covers base..HEAD only, so commit before building it. Exit 2 when the repo or refs
cannot be read.
Env: NOSTROMO_REVIEW_PACK_DIR (default ~/.observer-term-review/review-packs)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import argparse
import hashlib
import os
import pathlib
import re
import subprocess
import sys
import time

OUT_DIR = pathlib.Path(os.environ.get("NOSTROMO_REVIEW_PACK_DIR") or os.path.expanduser("~/.observer-term-review/review-packs"))
DIFF_MAX = 400_000      # bytes of raw diff included before it is cut (the regions below still cover every file)
PLAN_MAX = 60_000
REGIONS_MAX = 600_000
PRUNE_DAYS = 7


def prune(d):
    """Packs are per commit; drop ones older than PRUNE_DAYS so the directory stays small."""
    cutoff = time.time() - PRUNE_DAYS * 86400
    for f in [*d.glob("*.md"), *d.glob("*.tmp")]:
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def git(repo, *args, check=True):
    r = subprocess.run(["git", "-c", "core.quotePath=false", "-C", str(repo), *args], capture_output=True, text=True,
                       errors="replace")
    if check and r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()[:300]}")
    return r.stdout


def default_base(repo):
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        r = subprocess.run(["git", "-C", str(repo), "merge-base", "HEAD", ref], capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip(), ref
    raise RuntimeError("no merge-base with origin/HEAD, origin/main, origin/master, main or master: pass --base")


def regions(repo, base, path, ctx):
    """Changed line ranges of `path` at HEAD (from the zero-context diff), widened by ctx and merged."""
    d = git(repo, "diff", "-U0", base, "HEAD", "--", path)
    spans = []
    for m in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", d, re.M):
        start, n = int(m.group(1)), int(m.group(2) or 1)
        end = start + max(n, 1) - 1
        spans.append((max(1, start - ctx), end + ctx))
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".")
    ap.add_argument("--base")
    ap.add_argument("--plan")
    ap.add_argument("--context", type=int, default=40)
    ap.add_argument("--out")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    try:
        repo = pathlib.Path(git(a.repo, "rev-parse", "--show-toplevel").strip())
        head = git(repo, "rev-parse", "HEAD").strip()
        if a.base:
            base, base_ref = git(repo, "rev-parse", a.base).strip(), a.base
        else:
            base, base_ref = default_base(repo)
    except RuntimeError as e:
        print(f"nostromo-review-pack: {e}", file=sys.stderr)
        return 2
    plan = pathlib.Path(a.plan).resolve() if a.plan else None
    names = git(repo, "diff", "--name-status", base, "HEAD").splitlines()
    try:   # keyed by the plan's path AND content, so an edited plan gets a fresh pack
        pkey = hashlib.sha1(str(plan).encode() + plan.read_bytes()).hexdigest()[:6] if plan else "noplan"
    except OSError:
        pkey = hashlib.sha1(str(plan).encode()).hexdigest()[:6]
    out = pathlib.Path(a.out) if a.out else OUT_DIR / f"{repo.name}-{head[:12]}-{base[:8]}-{pkey}.md"
    prune(OUT_DIR)
    dirty = len(git(repo, "status", "--porcelain", "--untracked-files=no", check=False).splitlines())
    if dirty:
        print(f"WARNING: {dirty} tracked file(s) have uncommitted changes; this pack covers {base[:12]}..HEAD only. "
              "Commit, then rebuild, before a gate reads it.")
    if out.exists() and not a.force:
        size = out.stat().st_size
        m = re.search(r"^- files changed: (\d+)$", out.read_text(errors="replace"), re.M)
        files = m.group(1) if m else "?"
        print(f"REVIEW PACK {out} head={head[:12]} base={base[:12]} files={files} ~{size // 3500}K tokens (reused)")
        return 0
    L = [f"# Review pack: {repo.name} @ {head[:12]}",
         "",
         f"- head: {head}  ({git(repo, 'log', '-1', '--format=%s', head).strip()[:120]})",
         f"- base: {base}  (merge-base with {base_ref})",
         f"- branch: {git(repo, 'branch', '--show-current').strip() or '(detached)'}",
         f"- files changed: {len(names)}",
         f"- built by bin/nostromo-review-pack.py; a gate reads this first and the tree only for what it lacks",
         ""]
    if plan:
        try:
            ptxt = plan.read_text(errors="replace")
            L += [f"## Plan: {plan}", "", ptxt[:PLAN_MAX] + ("\n[plan cut at 60 KB: read the rest from the file]"
                                                              if len(ptxt) > PLAN_MAX else ""), ""]
        except OSError as e:
            L += [f"## Plan: {plan} UNREADABLE ({e})", ""]
    L += ["## Commits", "", "```", git(repo, "log", "--format=%h %s", f"{base}..HEAD").strip(), "```", "",
          "## Diff stat", "", "```", git(repo, "diff", "--stat=160", base, "HEAD").strip(), "```", ""]
    diff = git(repo, "diff", "--find-renames", base, "HEAD")
    L += ["## Diff", "", "```diff", diff[:DIFF_MAX], "```"]
    if len(diff) > DIFF_MAX:
        L += [f"[diff cut at {DIFF_MAX // 1000} KB of {len(diff) // 1000} KB: the changed regions below cover every file]"]
    L += ["", f"## Changed regions at HEAD (±{a.context} lines, numbered)", ""]
    used = 0
    for row in names:
        parts = row.split("\t")
        status, path = parts[0], parts[-1]
        if status.startswith("D"):
            L += [f"### {path} (deleted)", ""]
            continue
        try:
            text = git(repo, "show", f"HEAD:{path}")
        except RuntimeError:
            continue
        if "\x00" in text[:8000]:
            L += [f"### {path} (binary)", ""]
            continue
        lines = text.splitlines()
        L.append(f"### {path} ({status}, {len(lines)} lines)")
        for s, e in regions(repo, base, path, a.context):
            e = min(e, len(lines))
            chunk = "\n".join(f"{i:6d}  {lines[i - 1]}" for i in range(s, e + 1))
            if used + len(chunk) > REGIONS_MAX:
                L.append(f"[regions cut at {REGIONS_MAX // 1000} KB: read {path}:{s}-{e} from the tree]")
                continue
            used += len(chunk)
            L += [f"lines {s}-{e}:", "```", chunk, "```"]
        L.append("")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(f".{os.getpid()}.tmp")   # per process: two gates may build the same pack at once
    tmp.write_text("\n".join(L))
    tmp.replace(out)
    print(f"REVIEW PACK {out} head={head[:12]} base={base[:12]} files={len(names)} ~{out.stat().st_size // 3500}K tokens")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
