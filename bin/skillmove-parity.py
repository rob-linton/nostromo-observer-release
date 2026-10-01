#!/usr/bin/env python3
"""skillmove-parity: prove that text removed from CLAUDE.md still exists somewhere.

Ported from sampleproject6 scripts/skillmove-parity.sh (2026-09-29) for the CLAUDE.md shrink programme
(Documentation/harness/claude-md-shrink-plan.md). The failure it closes: a deleted CLAUDE.md line whose
knowledge silently lands nowhere. It extracts every identifier-like token from the lines deleted from
CLAUDE.md since the merge-base of BASE and HEAD, and checks that each still appears, as a whole token,
in the haystack, or is allow-listed.

Tokens (machine-checkable proxies for content; checking the prose is the reviewer's job):
  * backticked single tokens without spaces, 3+ characters (`send_input`, `bin/x.py`, `HAOS_X`)
  * bare ALLCAPS_UNDERSCORE tokens (env keys and the like)
A token counts as found only where it is not glued to more of a name: `tick.md` is not found in
"super-tick.md", and `esc` is not found in "description".

Haystack:
  * default: every line ADDED in the diff (merge-base..working tree), every untracked file, and the
    current CLAUDE.md. Right when the moved text is added in the same diff.
  * --haystack PATH (repeatable; relative paths are taken from the repo root): also the full current
    text of PATH (a file, or every tracked and untracked file under a directory). Use it when the
    destination already held the text, or when the new homes landed in an earlier PR (PR-B before PR-C):
        bin/skillmove-parity.py --base <commit before PR-B> \
            --haystack .nostromo-review-agent/commands --haystack Documentation/harness/tick-reference.md
  * never: this programme's own bookkeeping (the inventory, the plan, the proposed index and the
    committed allow-list), the allow-list file, or an untracked copy of CLAUDE.md (CLAUDE.md.bak and the like). They quote the old
    text, so they would satisfy every token and prove nothing. Paths are compared after resolving
    symlinks, so a different spelling of the same file is still excluded.

Exit: 0 = every token found or allow-listed; 1 = missing tokens (listed); 2 = could not look (bad base,
no merge-base, not a git repo, no CLAUDE.md, a --haystack path that matched nothing, or tokens to check
but an empty haystack).

usage: skillmove-parity.py [--base REF] [--haystack PATH]... [--allow FILE] [--self-test]
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import os
import re
import subprocess
import sys
import tempfile

BOOKKEEPING = {
    "Documentation/harness/claude-md-inventory.tsv",
    "Documentation/harness/claude-md-shrink-plan.md",
    "Documentation/harness/claude-md-proposed-index.md",
    "Documentation/harness/claude-md-parity-allow.txt",  # quotes every allowed token; never evidence
}
BACKTICK = re.compile(r"`([^` \n]{3,})`")
ALLCAPS = re.compile(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]{2,}\b")
# pin git's output whatever the user's config says (colour, prefixes, external or textconv drivers)
DIFF = ["-c", "color.ui=never", "-c", "color.diff=never", "-c", "diff.noprefix=false",
        "-c", "diff.mnemonicPrefix=false", "diff", "--no-color", "--no-ext-diff", "--no-textconv",
        "--src-prefix=a/", "--dst-prefix=b/", "-M", "-U0"]


def tokens(lines):
    out = set()
    for line in lines:
        out.update(BACKTICK.findall(line))
        out.update(ALLCAPS.findall(line))
    return out


def found(tok, text):
    """True if tok occurs where it is not glued to more of a name on either side."""
    if tok not in text:
        return False
    pat = r"(?<![A-Za-z0-9_\-./])" + re.escape(tok) + r"(?![A-Za-z0-9_\-/])"
    return re.search(pat, text) is not None


def git(root, *args):
    return subprocess.run(["git", "-C", root] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, check=False)


def read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def rel(root, path):
    """Root-relative path after resolving symlinks, or None when outside the repo."""
    r = os.path.relpath(os.path.realpath(path), root)
    return None if r == ".." or r.startswith(".." + os.sep) else r.replace(os.sep, "/")


def locate(root, p):
    """A --haystack argument as an absolute path: relative paths are taken from the repo root."""
    return p if os.path.isabs(p) else os.path.join(root, p)


def expand(root, relpath):
    """Files for a haystack path: the file itself, or tracked + untracked files under a directory."""
    full = os.path.join(root, relpath)
    if os.path.isfile(full):
        return [relpath]
    if os.path.isdir(full):
        r = git(root, "ls-files", "-co", "--exclude-standard", "--", relpath)
        return [l for l in r.stdout.decode().splitlines() if l]
    return []


def allowed(path):
    """One token per line: the first field; blank lines and '#' comment lines are skipped."""
    if not path:
        return set()
    out = set()
    for l in read(path).splitlines():
        s = l.strip()
        if s and not s.startswith("#"):
            out.add(s.split()[0])
    return out


def parse_diff(text):
    """Yield (path_after, sign, content) for each added or deleted line. Headers are read only
    outside hunks, so a deleted line that itself starts with '--' is still content."""
    path, remaining = None, 0
    for l in text.splitlines():
        if remaining == 0:
            if l.startswith("diff --git "):
                path = None
            elif l.startswith("+++ "):
                path = l[6:] if l.startswith("+++ b/") else None
            elif l.startswith("@@"):
                m = re.match(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@", l)
                if m:
                    old = int(m.group(1)) if m.group(1) is not None else 1
                    new = int(m.group(2)) if m.group(2) is not None else 1
                    remaining = old + new
            continue
        if l.startswith("\\"):
            continue
        if l[:1] in ("+", "-"):
            yield path, l[0], l[1:]
            remaining -= 1


def is_claude_copy(relpath):
    b = os.path.basename(relpath)
    return b != "CLAUDE.md" and (b.startswith("CLAUDE.md.") or b == "CLAUDE.md~")


def run(root, base, haystack_paths, allow_file):
    root = os.path.realpath(root)
    if git(root, "rev-parse", "--verify", "-q", base).returncode != 0:
        print(f"COULD-NOT-LOOK: base ref '{base}' not found")
        return 2
    mb = git(root, "merge-base", base, "HEAD")
    if mb.returncode != 0:
        print(f"COULD-NOT-LOOK: no merge-base between '{base}' and HEAD")
        return 2
    mb = mb.stdout.decode().strip()
    if not os.path.isfile(os.path.join(root, "CLAUDE.md")):
        print("COULD-NOT-LOOK: no CLAUDE.md at the repo root")
        return 2
    allow_rel = rel(root, os.path.abspath(allow_file)) if allow_file else None
    skip = set(BOOKKEEPING) | {"CLAUDE.md"} | ({allow_rel} if allow_rel else set())

    one = git(root, *DIFF, mb, "--", "CLAUDE.md").stdout.decode("utf-8", "replace")
    deleted = [c for _p, s, c in parse_diff(one) if s == "-"]
    if not deleted:
        print(f"PASS: no CLAUDE.md deletions since {base} (merge-base {mb[:12]}); nothing to check")
        return 0
    want = tokens(deleted)

    hay = []
    full = git(root, *DIFF, mb).stdout.decode("utf-8", "replace")
    for p, s, c in parse_diff(full):
        if s == "+" and p is not None and p not in skip and not is_claude_copy(p):
            hay.append(c)
    files = set(f for f in git(root, "ls-files", "--others", "--exclude-standard").stdout.decode().splitlines() if f)
    for p in haystack_paths:
        r = rel(root, locate(root, p))
        got = expand(root, r) if r else []
        if not got:
            print(f"COULD-NOT-LOOK: --haystack {p} matched no file in the repo")
            return 2
        files.update(got)
    used = 0
    for f in sorted(files):
        if f in skip or is_claude_copy(f):
            continue
        hay.append(read(os.path.join(root, f)))
        used += 1
    hay.append(read(os.path.join(root, "CLAUDE.md")))
    text = "\n".join(hay)
    if want and not text.strip():
        print("COULD-NOT-LOOK: tokens to check but the haystack is empty")
        return 2

    allow = allowed(allow_file)
    missing = sorted(t for t in want if t not in allow and not found(t, text))
    print(f"skillmove-parity: base {base} (merge-base {mb[:12]}), {len(deleted)} deleted CLAUDE.md lines, "
          f"{len(want)} tokens, {used} haystack files + added lines, {len(allow)} allow-listed")
    if missing:
        print(f"FAIL: {len(missing)} of {len(want)} deleted identifiers found nowhere in the haystack:")
        for t in missing:
            print(f"  MISSING: {t}")
        print("Fix: move the text carrying them to its owning skill or rule, or allow-list each one with "
              "a reason (--allow) and name it in the PR body.")
        return 1
    print(f"PASS: all {len(want)} deleted identifiers present in the haystack")
    return 0


# ------------------------------------------------------------------ self-test
def _repo(files):
    d = os.path.realpath(tempfile.mkdtemp(prefix="skillmove-selftest-"))
    subprocess.run(["git", "init", "-q", d], check=True)
    subprocess.run(["git", "-C", d, "checkout", "-q", "-b", "main"], check=True)
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        subprocess.run(["git", "-C", d, "config", k, v], check=True)
    for relpath, content in files.items():
        _write(d, relpath, content)
    _commit(d, "base")
    return d


def _write(d, relpath, content):
    p = os.path.join(d, relpath)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as fh:
        fh.write(content)


def _commit(d, msg):
    subprocess.run(["git", "-C", d, "add", "-A"], check=True)
    subprocess.run(["git", "-C", d, "commit", "-qm", msg], check=True)


def self_test():
    """Twelve arms on throwaway repos; each names the defect it would catch."""
    base_md = "- keep this\n- run `oracle_tool_xyz` with `ORACLE_ENV_KEY` set\n"
    cut_md = "- keep this\n"
    moved = "run `oracle_tool_xyz` with `ORACLE_ENV_KEY` set\n"
    inv = sorted(BOOKKEEPING)[0]
    arms = {}
    devnull = open(os.devnull, "w")
    old = sys.stdout
    sys.stdout = devnull
    try:
        d = _repo({"CLAUDE.md": base_md}); _write(d, "CLAUDE.md", cut_md)
        arms["a deleted token that lands nowhere is caught"] = run(d, "HEAD", [], "") == 1
        _write(d, ".nostromo-review-agent/skills/demo/SKILL.md", moved)
        arms["a token moved into a new skill in the same diff passes"] = run(d, "HEAD", [], "") == 0

        d = _repo({"CLAUDE.md": base_md}); _write(d, "CLAUDE.md", cut_md); _write(d, inv, moved)
        arms["bookkeeping never satisfies a token, however it is spelled"] = all(
            run(d, "HEAD", [spelling], "") in (1, 2) for spelling in (inv, "./" + inv, os.path.join(d, inv)))

        d = _repo({"CLAUDE.md": base_md, inv: "old inventory\n"})
        _write(d, "CLAUDE.md", cut_md); _write(d, inv, "old inventory\n" + moved)
        arms["bookkeeping lines added in the diff do not count"] = run(d, "HEAD", [], "") == 1

        d = _repo({"CLAUDE.md": base_md}); _write(d, "CLAUDE.md", cut_md)
        allow = os.path.join(d, "allow.txt")
        with open(allow, "w") as fh:
            fh.write("# dropped on purpose\noracle_tool_xyz   # example only\nORACLE_ENV_KEY\n")
        arms["the allow-list suppresses named tokens (inline comments allowed)"] = run(d, "HEAD", [], allow) == 0
        with open(allow, "w") as fh:
            fh.write("oracle_tool_xyz\n# ORACLE_ENV_KEY deliberately not excused\n")
        alias = d + "-alias"
        os.symlink(d, alias)
        arms["the allow-list is never haystack, however it is spelled"] = \
            run(d, "HEAD", [], os.path.join(alias, "allow.txt")) == 1

        d = _repo({"CLAUDE.md": base_md, ".nostromo-review-agent/rules/r.md": moved}); _write(d, "CLAUDE.md", cut_md)
        arms["--haystack reaches text that was already there before the diff"] = \
            run(d, "HEAD", [], "") == 1 and run(d, "HEAD", [".nostromo-review-agent/rules"], "") == 0

        d = _repo({"CLAUDE.md": "- press `esc` twice\n"}); _write(d, "CLAUDE.md", "")
        _write(d, "notes.md", "a description of the key\n")
        whole_word_miss = run(d, "HEAD", [], "") == 1
        _write(d, "notes.md", "press `esc` twice\n")
        arms["a token is not found inside a longer word"] = whole_word_miss and run(d, "HEAD", [], "") == 0

        d = _repo({"CLAUDE.md": base_md}); _write(d, "CLAUDE.md", cut_md); _write(d, "CLAUDE.md.bak", base_md)
        arms["an untracked CLAUDE.md copy never counts"] = run(d, "HEAD", [], "") == 1

        d = _repo({"CLAUDE.md": base_md}); _write(d, "CLAUDE.md", cut_md)
        for k, v in (("color.diff", "always"), ("color.ui", "always"), ("diff.noprefix", "true")):
            subprocess.run(["git", "-C", d, "config", k, v], check=True)
        arms["colour and prefix config do not blind it"] = run(d, "HEAD", [], "") == 1

        d = _repo({"CLAUDE.md": "- keep this\n-- see `dashed_tok_q`\n"}); _write(d, "CLAUDE.md", "- keep this\n")
        arms["a deleted line that starts with '--' is still checked"] = run(d, "HEAD", [], "") == 1

        d = _repo({"CLAUDE.md": "- keep this\n"})
        subprocess.run(["git", "-C", d, "checkout", "-q", "-b", "topic"], check=True)
        _write(d, "notes.md", "topic work\n"); _commit(d, "topic")
        subprocess.run(["git", "-C", d, "checkout", "-q", "main"], check=True)
        _write(d, "CLAUDE.md", "- keep this\n- upstream `upstream_tok_z`\n"); _commit(d, "upstream")
        subprocess.run(["git", "-C", d, "checkout", "-q", "topic"], check=True)
        arms["lines added upstream after the branch point are not deletions"] = run(d, "main", [], "") == 0
    finally:
        sys.stdout = old
        devnull.close()
    for name, ok in arms.items():
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    n = sum(1 for ok in arms.values() if ok)
    print(f"skillmove-parity self-test: {n}/{len(arms)} arms {'PASS' if n == len(arms) else 'FAILED'}")
    return 0 if n == len(arms) else 1


def main(argv):
    if "--self-test" in argv:
        return self_test()
    base, allow, hay = "origin/main", "", []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--base", "--allow", "--haystack") and i + 1 < len(argv):
            v = argv[i + 1]
            if a == "--base":
                base = v
            elif a == "--allow":
                allow = v
            else:
                hay.append(v.rstrip("/"))
            i += 2
            continue
        print(__doc__.strip().splitlines()[-1])
        return 2
    r = subprocess.run(["git", "rev-parse", "--show-toplevel"], stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, check=False)
    root = r.stdout.decode().strip()
    if r.returncode != 0 or not root:
        print("COULD-NOT-LOOK: not inside a git repository")
        return 2
    return run(root, base, hay, allow)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
