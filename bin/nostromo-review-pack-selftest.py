#!/usr/bin/env python3
"""Selftest for bin/nostromo-review-pack.py on a throwaway git repo: sections, numbered changed regions, deleted
and binary files, reuse by head and plan, --force, and the exit code outside a repository."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import pathlib
import subprocess
import sys
import tempfile

TOOL = pathlib.Path(__file__).resolve().with_name("nostromo-review-pack.py")
T = pathlib.Path(tempfile.mkdtemp(prefix="pack-selftest-"))
REPO, OUT = T / "repo", T / "packs"
ENV = dict(os.environ, NOSTROMO_REVIEW_PACK_DIR=str(OUT), GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
           GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


def git(*a):
    subprocess.run(["git", "-C", str(REPO), *a], check=True, capture_output=True, env=ENV)


def pack(*a, cwd=None):
    return subprocess.run([sys.executable, str(TOOL), *a], capture_output=True, text=True, env=ENV,
                          cwd=cwd or REPO, timeout=60)


REPO.mkdir()
git("init", "-q", "-b", "main")
(REPO / "a.py").write_text("".join(f"line {i}\n" for i in range(1, 201)))
(REPO / "gone.txt").write_text("bye\n")
(REPO / "img.bin").write_bytes(b"\x00\x01")
git("add", "-A")
git("commit", "-qm", "base")
git("checkout", "-qb", "feature")
lines = (REPO / "a.py").read_text().splitlines()
lines[99] = "line 100 CHANGED"
(REPO / "a.py").write_text("\n".join(lines) + "\n")
(REPO / "new.rs").write_text("fn main() {}\n")
(REPO / "gone.txt").unlink()
(REPO / "img.bin").write_bytes(b"\x00\x02\x03")
git("add", "-A")
git("commit", "-qm", "feature work")
plan = T / "plan.md"
plan.write_text("# Plan\n### Task 1\nchange line 100\n")

r = pack("--base", "main", "--plan", str(plan), "--context", "5")
check("builds a pack and prints its path", r.returncode == 0 and r.stdout.startswith("REVIEW PACK ") and "files=4" in r.stdout)
p = pathlib.Path(r.stdout.split()[2])
text = p.read_text()
for sec in ("## Plan:", "## Commits", "## Diff stat", "## Diff", "## Changed regions at HEAD"):
    check(f"section {sec!r} present", sec in text)
check("the plan is included", "change line 100" in text)
check("a changed region is numbered and widened by --context", "    95  line 95" in text and "   100  line 100 CHANGED" in text
      and "   105  line 105" in text and "   106  line 106" not in text)
check("a new file is included", "### new.rs (A" in text and "fn main() {}" in text)
check("a deleted file is listed", "### gone.txt (deleted)" in text)
check("a binary file is not dumped", "### img.bin (binary)" in text)

r2 = pack("--base", "main", "--plan", str(plan), "--context", "5")
check("a second call on the same head and plan reuses the pack", "(reused)" in r2.stdout and "files=4" in r2.stdout
      and r2.stdout.split()[2] == str(p))
plan.write_text("# Plan\n### Task 1\nchange line 100, edited\n")
r2b = pack("--base", "main", "--plan", str(plan), "--context", "5")
check("an edited plan gets a fresh pack", "(reused)" not in r2b.stdout and "edited" in pathlib.Path(r2b.stdout.split()[2]).read_text())
r3 = pack("--base", "main")
check("a different plan argument gets its own pack", r3.stdout.split()[2] != str(p) and "(reused)" not in r3.stdout)
r4 = pack("--base", "main", "--plan", str(plan), "--force")
check("--force rebuilds", r4.returncode == 0 and "(reused)" not in r4.stdout)
r5 = pack(cwd=T)
check("outside a git repository: exit 2", r5.returncode == 2)
r6 = pack("--base", "no-such-ref")
check("an unknown base ref: exit 2", r6.returncode == 2)
OUT.mkdir(exist_ok=True)
stale = OUT / "old-pack.md"
stale.write_text("x")
os.utime(stale, (0, 0))
r7 = pack()
check("packs older than 7 days are pruned when a new one is built", not stale.exists())
check("the default base is found from main", r7.returncode == 0 and "files=4" in r7.stdout)

print(f"\n{len(FAILS)} FAIL(s)" if FAILS else "\nALL PASS")
sys.exit(1 if FAILS else 0)
