#!/usr/bin/env python3
"""Size and validity report for the instructions Claude Code loads in this repo.

Ported from sampleproject6 scripts/check-claude-instructions.py (2026-09-29) for the CLAUDE.md shrink
programme (Documentation/harness/claude-md-shrink-plan.md). It is an authoring aid, run by hand and by
/harness-review; it is not a /tick or floor gate.

What it measures, and why:
  * CLAUDE.md: lines, characters and *injected* bytes. Claude Code strips block-level HTML comments
    before injection, so the injected figure is what every session pays. Warns above 200 lines or
    20,000 characters (this repo's budget for the index).
  * .nostromo-review-agent/rules/*.md: size, and whether each has `paths:` frontmatter (a rule without it loads in
    every session, like CLAUDE.md).
  * .nostromo-review-agent/skills/*/SKILL.md and .nostromo-review-agent/commands/*.md: whether the YAML frontmatter parses,
    description length, SKILL.md length. A description that strict YAML rejects, or that YAML silently
    truncates at an unquoted ' #', degrades the skill's selection with no error anywhere, so invalid
    frontmatter is the ONE condition that fails this check. Everything else only warns.
  * The skill listing, computed the way Claude Code 2.1.285 computes it: one entry per skill of
    name + 4 + min(len(description [+ " - " + when_to_use]), 1536). The listing budget is about 1% of
    the context window x 4 characters (8,000 characters on a 200K model, 40,000 on a 1M model), shared
    with user and plugin skills; over budget, Claude Code lists the least-used skills by name only.
    `--user` adds ~/.nostromo-review-agent/skills and ~/.nostromo-review-agent/commands. Plugin skills are never counted here.
  * Every skill mapped in .nostromo-review-agent/hooks/skillgate-map.json (if one exists) has a SKILL.md with a
    "Keeping this skill current" section.

Exit codes: 0 = no failures (warnings may be printed); 1 = at least one frontmatter parse failure;
2 = could not look (PyYAML missing, repo not found). "Could not look" never shares an exit code with
"nothing wrong".

usage: check-claude-instructions.py [--root DIR] [--user] [--quiet] [--self-test]
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import subprocess
import sys
import tempfile

CLAUDE_MD_LINE_WARN = 200
CLAUDE_MD_CHAR_WARN = 20000
SKILL_LINE_WARN = 500
DESC_HARD_WARN = 1024
DESC_NOTE = 400
LISTING_DESC_CAP = 1536          # Claude Code 2.1.285: skillListingMaxDescChars default
FIRST_LINE_CAP = 100             # first-line fallback for a command with no description
LISTING_BUDGETS = {"200K": 8000, "1M": 40000}
KEEP_CURRENT_HEADING = re.compile(r"^#{2,3}\s+Keeping this skill current", re.M)
FRONTMATTER = re.compile(r"\A---\n(.*?)\n---\n", re.S)
HTML_COMMENT_BLOCK = re.compile(r"^[ \t]*<!--.*?-->[ \t]*\n?", re.S | re.M)

try:
    import yaml  # PyYAML
except ImportError:  # pragma: no cover - environment dependent
    yaml = None


def repo_root(explicit):
    if explicit:
        return explicit
    try:
        out = subprocess.check_output(["git", "rev-parse", "--show-toplevel"],
                                      stderr=subprocess.DEVNULL)
        return out.decode().strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def injected(text):
    """CLAUDE.md as Claude Code injects it: block HTML comments removed."""
    return HTML_COMMENT_BLOCK.sub("", text)


def frontmatter(path):
    """Return (mapping or None, error string or None, raw frontmatter)."""
    text = open(path, encoding="utf-8", errors="replace").read()
    m = FRONTMATTER.match(text)
    if not m:
        return None, None, ""
    raw = m.group(1)
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        first = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        return None, first, raw
    if not isinstance(data, dict):
        return None, "frontmatter is not a mapping", raw
    return data, None, raw


def comment_truncation(raw, key):
    """True if the plain (unquoted, non-block) scalar for `key` contains a YAML comment: '#' after
    whitespace, on its first line or on any continuation line. YAML silently drops the rest."""
    lines = raw.split("\n")
    for i, line in enumerate(lines):
        m = re.match(r"^" + re.escape(key) + r":[ \t]*(.*)$", line)
        if not m:
            continue
        first = m.group(1)
        cont = []
        for nxt in lines[i + 1:]:
            if nxt[:1] in (" ", "\t"):
                cont.append(nxt.strip())
            else:
                break
        start = first if first.strip() else (cont[0] if cont else "")
        if start[:1] in ("'", '"', "|", ">"):
            return False
        if first.strip() and re.search(r"(^|\s)#", first):
            return True
        return any(re.search(r"(^|\s)#", c) for c in cont)
    return False


POSITIONAL = re.compile(r"\$[0-9]")


def positional_args(text):
    """(1-based line, line) for every line with `$` directly before a digit. Claude Code substitutes $0, $1, ... into
    a command or SKILL.md body invoked with arguments (samplecluster #665, 5 Nov 2026: /check-security <args> rendered awk
    `substr($0,7)` as `substr(<arg0>,7)` and its detectors passed vacuously). ${1}, $(1) and $ARGUMENTS are safe."""
    return [(i, ln) for i, ln in enumerate(text.splitlines(), 1) if POSITIONAL.search(ln)]


def skill_files(base):
    """Yield (name, path, kind) for skills (dir/SKILL.md) and commands (*.md) under a .nostromo-review-agent dir."""
    sk = os.path.join(base, "skills")
    if os.path.isdir(sk):
        for entry in sorted(os.listdir(sk)):
            p = os.path.join(sk, entry, "SKILL.md")
            if os.path.isfile(p):
                yield entry, p, "skill"
    cm = os.path.join(base, "commands")
    if os.path.isdir(cm):
        for entry in sorted(os.listdir(cm)):
            p = os.path.join(cm, entry)
            if os.path.isfile(p) and entry.endswith(".md"):
                yield entry[:-3], p, "command"


def check(root, quiet=False, user=False):
    report = {"fail": [], "warn": [], "info": []}
    fail, warn, info = report["fail"], report["warn"], report["info"]

    cm = os.path.join(root, "CLAUDE.md")
    if os.path.exists(cm):
        text = open(cm, encoding="utf-8", errors="replace").read()
        inj = injected(text)
        lines = inj.count("\n") + (0 if inj.endswith("\n") else 1)
        b_file, b_inj = len(text.encode()), len(inj.encode())
        info.append(f"CLAUDE.md: {lines} lines injected, {len(inj):,} characters, {b_inj:,} bytes "
                    f"injected (~{b_inj // 4:,} tokens); file {b_file:,} bytes")
        if lines > CLAUDE_MD_LINE_WARN:
            warn.append(f"CLAUDE.md is {lines} lines (budget: {CLAUDE_MD_LINE_WARN}); "
                        f"move area-specific content to a skill or a .nostromo-review-agent/rules/ file")
        if len(inj) > CLAUDE_MD_CHAR_WARN:
            warn.append(f"CLAUDE.md is {len(inj):,} characters (budget: {CLAUDE_MD_CHAR_WARN:,})")

    rules_dir = os.path.join(root, ".nostromo-review-agent", "rules")
    if os.path.isdir(rules_dir):
        total = 0
        for dp, _dn, fns in os.walk(rules_dir):
            for fn in sorted(fns):
                if not fn.endswith(".md"):
                    continue
                p = os.path.join(dp, fn)
                rel = os.path.relpath(p, root)
                fm, err, _raw = frontmatter(p)
                size = os.path.getsize(p)
                total += size
                if err:
                    fail.append(f"{rel}: frontmatter does not parse ({err}); "
                                f"the rule loads as if it had no paths")
                elif not fm or not fm.get("paths"):
                    warn.append(f"{rel}: no `paths:` frontmatter, so it loads in every session")
        info.append(f".nostromo-review-agent/rules: {total:,} bytes")

    sources = [("repo", os.path.join(root, ".nostromo-review-agent"))]
    if user:
        sources.append(("user", os.path.expanduser("~/.nostromo-review-agent")))
    for label, base in sources:
        listing = 0
        entries = 0          # Claude Code adds one separator between entries: + (entries - 1)
        for name, p, kind in skill_files(base):
            rel = os.path.relpath(p, root) if label == "repo" else p
            for i, ln in positional_args(open(p, encoding="utf-8", errors="replace").read()):
                fail.append(f"{rel}:{i}: `$` before a digit, which Claude Code replaces with an argument when "
                            f"the {kind} is invoked with one; write awk fields as $(1), shell positionals as "
                            f"${{1}}, prices without the $: {ln.strip()[:80]}")
            fm, err, raw = frontmatter(p)
            if err:
                fail.append(f"{rel}: frontmatter does not parse ({err}); strict YAML "
                            f"parsers reject it, and this {kind}'s description may be "
                            f"dropped or misread; quote the value")
                continue
            desc = (fm or {}).get("description")
            if kind == "skill" and not desc:
                warn.append(f"{rel}: no description")
                continue
            if desc is None:
                # A command without one is listed with its first non-empty line, '#' stripped,
                # cut to about 100 characters (observed in a 2.1.285 session listing).
                body = open(p, encoding="utf-8", errors="replace").read()
                m = FRONTMATTER.match(body)
                body = body[m.end():] if m else body
                first = next((l.strip().lstrip("#").strip() for l in body.splitlines() if l.strip()), "")
                listing += len(name) + 4 + min(len(first), FIRST_LINE_CAP)
                entries += 1
                continue
            desc = str(desc).strip()
            when = (fm or {}).get("when_to_use")
            shown = f"{desc} - {str(when).strip()}" if when else desc
            listing += len(name) + 4 + min(len(shown), LISTING_DESC_CAP)
            entries += 1
            for key in ("description", "when_to_use"):
                if comment_truncation(raw, key):
                    fail.append(f"{rel}: unquoted {key} contains a YAML comment (' #'); "
                                f"the rest of the {key} is dropped; quote the value")
            if len(desc) > DESC_HARD_WARN:
                warn.append(f"{rel}: description is {len(desc)} chars "
                            f"(guidance: at most {DESC_HARD_WARN}, aim for {DESC_NOTE})")
            if kind == "skill":
                n = sum(1 for _ in open(p, encoding="utf-8", errors="replace"))
                if n > SKILL_LINE_WARN:
                    warn.append(f"{rel}: {n} lines (guidance: under {SKILL_LINE_WARN}; "
                                f"move detail into context files)")
        budgets = ", ".join(f"{k} model {v:,}" for k, v in LISTING_BUDGETS.items())
        listing += max(0, entries - 1)
        info.append(f"{label} skill listing: {entries} entries, {listing:,} chars "
                    f"(whole-listing budget incl. plugins: {budgets})")

    smap = os.path.join(root, ".nostromo-review-agent", "hooks", "skillgate-map.json")
    if os.path.exists(smap):
        try:
            entries = json.load(open(smap))
        except ValueError as exc:
            fail.append(f".nostromo-review-agent/hooks/skillgate-map.json does not parse ({exc})")
            entries = []
        for e in entries if isinstance(entries, list) else []:
            name = e.get("skill") if isinstance(e, dict) else None
            if not name or name.startswith("_"):
                continue
            sk = os.path.join(root, ".nostromo-review-agent", "skills", name, "SKILL.md")
            if not os.path.exists(sk):
                fail.append(f"skillgate-map.json maps '{name}' but {os.path.relpath(sk, root)} "
                            f"does not exist; the gate can never be satisfied")
            elif not KEEP_CURRENT_HEADING.search(open(sk, encoding="utf-8", errors="replace").read()):
                warn.append(f"{os.path.relpath(sk, root)}: no 'Keeping this skill current' "
                            f"section (says which files to update when the surface changes)")

    if not quiet:
        for line in info:
            print(f"INFO  {line}")
        for line in warn:
            print(f"WARN  {line}")
        for line in fail:
            print(f"FAIL  {line}")
        print(f"check-claude-instructions: {len(fail)} failure(s), {len(warn)} warning(s)")
    return report


def self_test():
    """Five arms: a healthy baseline must pass (and its listing total must match Claude Code's
    formula); the listing caps and when_to_use must count as Claude Code counts them; a broken
    fixture must fail for each stated reason; an oversized fixture must warn but not fail; a `$` before a digit in a body must fail."""
    def mk(tree):
        d = tempfile.mkdtemp(prefix="cci-selftest-")
        for rel, content in tree.items():
            p = os.path.join(d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as fh:
                fh.write(content)
        return d

    ok_skill = ("---\nname: demo\ndescription: \"Does a thing. Use when doing the thing.\"\n"
                "---\n# Demo\n\n## Keeping this skill current\nUpdate me.\n")
    good = mk({
        "CLAUDE.md": "# x\n<!-- a maintainer note\nspanning lines -->\nrule\n",
        ".nostromo-review-agent/skills/demo/SKILL.md": ok_skill,
        ".nostromo-review-agent/commands/cmd.md": "---\ndescription: \"A command.\"\n---\nbody\n",
        ".nostromo-review-agent/commands/bare.md": "# /bare - a command with no frontmatter\nbody\n",
        ".nostromo-review-agent/rules/r.md": "---\npaths:\n  - \"src/**\"\n---\nrule\n",
        ".nostromo-review-agent/hooks/skillgate-map.json": json.dumps([{"skill": "demo", "paths": []}]),
    })
    r = check(good, quiet=True)
    assert not r["fail"] and not r["warn"], f"baseline arm: {r}"
    assert any("2 lines injected" in i for i in r["info"]), f"comment stripping: {r['info']}"
    # listing: name + 4 + description per entry, plus one separator between entries
    want = (len("demo") + 4 + len("Does a thing. Use when doing the thing.")
            + len("cmd") + 4 + len("A command.")
            + len("bare") + 4 + len("/bare - a command with no frontmatter") + 2)
    assert any(f"3 entries, {want:,} chars" in i for i in r["info"]), f"listing formula: {r['info']}"

    caps = mk({
        "CLAUDE.md": "x\n",
        ".nostromo-review-agent/commands/long.md": "---\ndescription: \"" + "d" * 2000 + "\"\n---\n",
        ".nostromo-review-agent/skills/when/SKILL.md": "---\nname: when\ndescription: \"Does X.\"\nwhen_to_use: \"Use when Y.\"\n---\n",
        ".nostromo-review-agent/commands/firstline.md": "# " + "f" * 150 + "\nbody\n",
    })
    r = check(caps, quiet=True)
    want = (len("long") + 4 + LISTING_DESC_CAP
            + len("when") + 4 + len("Does X. - Use when Y.")
            + len("firstline") + 4 + FIRST_LINE_CAP + 2)
    assert any(f"3 entries, {want:,} chars" in i for i in r["info"]), f"caps and when_to_use: {r['info']}"

    bad = mk({
        "CLAUDE.md": "x\n",
        ".nostromo-review-agent/skills/colon/SKILL.md": "---\nname: c\ndescription: Loads when: things\n---\n",
        ".nostromo-review-agent/skills/hash/SKILL.md": "---\nname: h\ndescription: Covers seal #3415 and more\n---\n",
        ".nostromo-review-agent/skills/cont/SKILL.md": "---\nname: c\ndescription: A plain value that\n  goes on with #hash here\n---\n",
        ".nostromo-review-agent/skills/wtu/SKILL.md": "---\nname: w\ndescription: \"fine\"\nwhen_to_use: when #1 happens\n---\n",
        ".nostromo-review-agent/skills/nokeep/SKILL.md": "---\nname: n\ndescription: \"No keep-current section.\"\n---\nbody\n",
        ".nostromo-review-agent/rules/broken.md": "---\npaths: [unclosed\n---\nrule\n",
        ".nostromo-review-agent/hooks/skillgate-map.json": json.dumps([{"skill": "missing"}, {"skill": "nokeep"}]),
    })
    r = check(bad, quiet=True)
    msgs = "\n".join(r["fail"])
    assert "colon/SKILL.md: frontmatter does not parse" in msgs, msgs
    assert "hash/SKILL.md: unquoted description contains a YAML comment" in msgs, msgs
    assert "cont/SKILL.md: unquoted description contains a YAML comment" in msgs, msgs
    assert "wtu/SKILL.md: unquoted when_to_use contains a YAML comment" in msgs, msgs
    assert "rules/broken.md: frontmatter does not parse" in msgs, msgs
    assert "maps 'missing'" in msgs, msgs
    assert any("nokeep/SKILL.md: no 'Keeping this skill current'" in w for w in r["warn"]), r["warn"]
    pos = mk({
        "CLAUDE.md": "x\n",
        ".nostromo-review-agent/commands/awk.md": "---\ndescription: \"A.\"\n---\nawk '{print $0}'\nd=$(dirname \"$1\")\n"
                                   "ok ${1} $(0) $ARGUMENTS\n",
        ".nostromo-review-agent/skills/price/SKILL.md": "---\nname: p\ndescription: \"P.\"\n---\ncosts $500\n",
    })
    r = check(pos, quiet=True)
    msgs = "\n".join(r["fail"])
    assert ".nostromo-review-agent/commands/awk.md:4:" in msgs and ".nostromo-review-agent/commands/awk.md:5:" in msgs, msgs
    assert ".nostromo-review-agent/skills/price/SKILL.md:5:" in msgs, msgs
    assert ".nostromo-review-agent/commands/awk.md:6:" not in msgs, f"${{1}}, $(0) and $ARGUMENTS are safe: {msgs}"

    big = mk({
        "CLAUDE.md": ("line " + "x" * 100 + "\n") * 250,
        ".nostromo-review-agent/skills/big/SKILL.md": "---\nname: b\ndescription: \"" + "d" * 1100 + "\"\n---\n"
                                       + "x\n" * 600,
        ".nostromo-review-agent/rules/always.md": "no frontmatter rule\n",
    })
    r = check(big, quiet=True)
    assert not r["fail"], f"oversized arm must not fail: {r['fail']}"
    w = "\n".join(r["warn"])
    for needle in ("CLAUDE.md is 250 lines", "CLAUDE.md is 26,500 characters",
                   "description is 1100 chars", "lines (guidance: under 500",
                   "loads in every session"):
        assert needle in w, f"missing warning {needle!r} in:\n{w}"
    print("check-claude-instructions self-test: 5/5 arms PASS")
    return 0


def main(argv):
    if yaml is None:
        print("COULD-NOT-LOOK: PyYAML is not installed (pip install pyyaml); "
              "frontmatter validity was not checked")
        return 2
    if "--self-test" in argv:
        return self_test()
    root = None
    if "--root" in argv:
        i = argv.index("--root")
        if i + 1 >= len(argv):
            print("COULD-NOT-LOOK: --root needs a directory")
            return 2
        root = argv[i + 1]
    root = repo_root(root)
    if not root or not os.path.isdir(root):
        print("COULD-NOT-LOOK: repository root not found")
        return 2
    r = check(root, quiet="--quiet" in argv, user="--user" in argv)
    return 1 if r["fail"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
