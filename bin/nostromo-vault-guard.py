#!/usr/bin/env python3
"""PreToolUse hook: keep Claude account tokens out of every session started in this repo.

The account vault (~/.observer-term-review/usage-accounts.json), the credguard backup
(~/.observer-term-review/nostromo-cred-backup.json) and the live login (~/.nostromo-review-agent/.review-fixture.json) hold
OAuth tokens. The XO never needs to read them: the broker and the helpers (bin/nostromo-usage.py,
bin/sync-claude-accounts.py, bin/nostromo-credguard.sh) read them in their own process and print
no values. Adversary-panel agents could read them and copy tokens into their transcripts (backlog
panel-agent-reads-account-vault-2026-11-04), so this hook refuses (exit 2, reason on stderr):
  * Read / Edit / Write / NotebookEdit of a protected file;
  * Grep / Glob whose search path is a protected file or a directory that contains one (~, ~/.nostromo-review-agent,
    ~/.observer-term-review or an ancestor);
  * Bash naming an ~/.observer-term-review token file together with its directory
    (`cat ~/.observer-term-review/usage-accounts.json`), or the whole ~/.observer-term-review directory
    (`grep -r tok ~/.observer-term-review`, `tar … ~/.observer-term-review`).
Allowed: the helpers by name, single named files such as ~/.observer-term-review/token used in a command
substitution, and code searches for the file name inside the repo (`grep -rn usage-accounts .`).
Long-lived tokens (operator, 23 Dec 2026, plan item f): NOTTRACKED/claude-oauth-*.txt holds one-year
bearer tokens, so it is refused too: Read/Edit/Write of such a file, Grep/Glob over it or over a
NOTTRACKED directory, Bash naming NOTTRACKED/claude-oauth-*, a NOTTRACKED/* glob or a read-type command
over a whole NOTTRACKED directory, and `ssm-secrets get` of a claude-oauth parameter. The loader
(bin/nostromo-long-lived-load.py) reads them from SSM in its own process and prints no value.
It stops the plain paths, not a determined obfuscation (a base64-built path); SECURITY.md has the threat model.
Hooks also run for subagents and Workflow agents, which is the point.
Off switch for the operator: start Claude Code with NOSTROMO_VAULT_GUARD_OFF=1.
Install: .nostromo-review-agent/settings.json in this repo. Selftest: bin/nostromo-vault-guard-selftest.py.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import sys

PROTECTED_REL = (".observer-term-review/usage-accounts.json", ".observer-term-review/nostromo-cred-backup.json",
                 ".nostromo-review-agent/.review-fixture.json")
# Bash covers only the ~/.observer-term-review files: /account-usage documents a shell read of
# ~/.nostromo-review-agent/.review-fixture.json that sends the token to the API without printing it.
SHELL_NAMES = ("usage-accounts.json", "nostromo-cred-backup.json")
# `.observer-term-review` as a whole directory: followed by end, a slash then end/space/quote, or a glob.
WHOLE_DIR = re.compile(r"\.observer-term(?:/?(?=$|[\s'\";|&)])|/\*)")
# Long-lived token files in a repo's NOTTRACKED directory (plan item f).
OAUTH_FILE = re.compile(r"(^|/)NOTTRACKED/+claude-oauth-[^/]*$")
SHELL_OAUTH = re.compile(r"NOTTRACKED/+(claude-oauth|\*|claude-\*)")
SHELL_NOTTRACKED_DIR = re.compile(
    r"\b(cat|grep|rg|egrep|fgrep|head|tail|less|more|strings|xxd|od|hexdump|base64|tar|zip|cp|rsync|scp|"
    r"find|awk|sed|jq)\b[^|;&]*NOTTRACKED/?(?=$|[\s'\";|&)])")
SSM_GET_OAUTH = re.compile(r"ssm-secrets(\.py)?\b[^|;&]*\bget\b[^|;&]*claude-oauth")


def home():
    return os.environ.get("NOSTROMO_VAULT_GUARD_HOME") or os.path.expanduser("~")


def protected():
    h = home()
    return [os.path.realpath(os.path.join(h, p)) for p in PROTECTED_REL]


def resolve(p):
    h = home()
    if p.startswith("~"):
        p = h + p[1:]
    p = p.replace("$HOME", h).replace("${HOME}", h)
    return os.path.realpath(p)


def refuse(why):
    sys.stderr.write(f"nostromo-vault-guard: refused: {why}. Account tokens stay out of transcripts; "
                     "use bin/nostromo-usage.py or /account-usage, which print no values.\n")
    sys.exit(2)


def check(tool, inp):
    files = protected()
    if tool in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        p = inp.get("file_path") or inp.get("notebook_path") or ""
        if p and resolve(p) in files:
            refuse(f"{tool} of {p}")
        if p and (OAUTH_FILE.search(p) or OAUTH_FILE.search(resolve(p))):
            refuse(f"{tool} of {p}, a long-lived Claude token file")
    elif tool in ("Grep", "Glob"):
        p = inp.get("path") or ""
        if p:
            r = resolve(p)
            if r in files or any(f.startswith(r.rstrip("/") + "/") for f in files):
                refuse(f"{tool} over {p}, which holds an account-token file")
            if OAUTH_FILE.search(r) or os.path.basename(r.rstrip("/")) == "NOTTRACKED":
                refuse(f"{tool} over {p}, which holds long-lived Claude token files")
        pat = inp.get("pattern") or ""
        if tool == "Glob" and "NOTTRACKED" in pat and "claude-oauth" in pat:
            refuse("Glob for long-lived Claude token files")
    elif tool == "Bash":
        cmd = inp.get("command") or ""
        if SHELL_OAUTH.search(cmd) or SHELL_NOTTRACKED_DIR.search(cmd) or SSM_GET_OAUTH.search(cmd):
            refuse("a shell command that names a long-lived Claude token file (allowed by name: "
                   "bin/nostromo-long-lived-load.py loads them, bin/nostromo-remote-follow.py puts the active "
                   "account on the remote servers)")
        if any(n in cmd for n in SHELL_NAMES) and (".observer-term-review" in cmd or "NOSTROMO_REVIEW_OBSERVER_TERM_DIR" in cmd):
            refuse("a shell command that names an account-token file")
        if WHOLE_DIR.search(cmd):
            refuse("a shell command over the whole ~/.observer-term-review directory")


def main():
    if os.environ.get("NOSTROMO_VAULT_GUARD_OFF") == "1":
        return 0
    try:
        ev = json.load(sys.stdin)
    except Exception:
        return 0
    check(ev.get("tool_name") or "", ev.get("tool_input") or {})
    return 0


if __name__ == "__main__":
    sys.exit(main())
