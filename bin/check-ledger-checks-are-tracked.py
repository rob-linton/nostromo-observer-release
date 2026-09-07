#!/usr/bin/env python3
"""Every script a ledger check_cmd EXECUTES must be tracked on origin/main.

THE DEFECT THIS EXISTS FOR (2026-09-07). Eight mechanical checks backing operator
directives existed ONLY in the controller's working tree. `operator-intent-ledger.json`
named all of them confidently; 7 of 7 pointed at files that were untracked. No worker
could run one, no other clone had them, and a single `git clean` would have erased the
entire instrumentation layer while the ledger kept asserting it existed.

That is a record written where the reader cannot look — the same class as a retirement
stamped in a field nobody reads and a stand-down spelled with an underscore. The eight
files were the instance; this is the guard.

WHAT COUNTS AS "THE SCRIPT IT EXECUTES", and why it is narrow. A check_cmd contains many
path-shaped tokens that are NOT the script:

    curl -sk https://127.0.0.1:8930/assets/settings.mjs | grep -q ...   <- a URL fragment
    grep -q 'x' .../flagbridge/viewer/assets/app.js                     <- a grep ARGUMENT
    python3 -c "import json; ... open('rollup.json')"                   <- inline code

Requiring those to be tracked would fail on a URL and on files a check merely reads. So a
script is only recognised as the FILE ARGUMENT TO AN INTERPRETER (`python3 X`, `bash X`,
`sh X`, `node X`) or as the command's own first word. An interpreter invoked with `-c`
carries inline code and NO script file, so it is skipped entirely. Measured against the
live ledgers: this extracts the 13 real scripts and none of the 5 URL/argument decoys.

TRACKED means ON origin/main, not merely present on disk — "it works here" is exactly the
condition that hid this for a day. The fetch is part of the check: a stale ref can only
produce a false FAIL (loud), never a false pass, but an unfetchable remote means the
question was not actually asked, so it reports CHECK_BROKEN rather than guessing.

NON-VACUITY: if zero executed scripts are extracted, that is CHECK_BROKEN. A ledger whose
cmds are all inline python would otherwise pass this trivially forever, and a check that
reports success exactly when it has stopped measuring is the failure this repo keeps
rediscovering.

EXIT: 0 all tracked · 1 one or more untracked · 2 CHECK_BROKEN (could not measure).
Read-only: it runs `git fetch`/`git cat-file` and writes nothing.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import subprocess
import sys

LEDGER_DIR = os.environ.get(
    "NOSTROMO_ORCH_REPORTS",
    "/home/reviewer/src/nostromo-observer/reports/orchestrator",
)
REPO = os.environ.get(
    "NOSTROMO_LEDGER_REPO", "/home/reviewer/src/nostromo-observer"
)
LEDGERS = ("operator-intent-ledger.json", "directive-ack-ledger.json")
SCRIPT_SUFFIXES = (".sh", ".py", ".mjs", ".js")
INTERPRETERS = ("python3", "python", "bash", "sh", "node")
# `<interpreter> [flags...] <script>` — but never when a flag is -c (inline code).
RX_EXEC = re.compile(
    r"\b(?:" + "|".join(INTERPRETERS) + r")\s+((?:-[^\s]+\s+)*)([\w./~-]+\.(?:sh|py|mjs|js))\b"
)
# A command whose FIRST word is the script itself.
RX_LEAD = re.compile(r"^\s*([\w./~-]+\.(?:sh|py|mjs|js))\b")
# Any clone root under ~/src — used to make an absolute path repo-relative, so a check
# living in a peer's clone is still measured against the SHARED main.
RX_CLONE = re.compile(r"^/home/[^/]+/src/[^/]+/")


def broken(msg):
    """CHECK_BROKEN. Statements, never `write(...) or exit(2)` — write() returns a truthy
    byte count, so the `or` short-circuits and the exit never fires."""
    sys.stderr.write("CHECK_BROKEN: %s\n" % msg)
    sys.exit(2)


def scripts_in(cmd: str):
    """The script file(s) this command EXECUTES. Empty for inline-code commands."""
    out = []
    for flags, path in RX_EXEC.findall(cmd):
        if re.search(r"(^|\s)-c(\s|$)", flags):
            continue  # inline code: the next token is a program, not a file
        out.append(path)
    lead = RX_LEAD.match(cmd)
    if lead:
        out.append(lead.group(1))
    return out


def rel_to_repo(path: str) -> str:
    p = path.strip()
    if p.startswith("~"):
        p = os.path.expanduser(p)
    if p.startswith("/"):
        stripped = RX_CLONE.sub("", p)
        if stripped != p:
            return stripped
        return ""  # absolute but outside any clone — not a repo file
    return p.lstrip("./")


def main():
    entries = []
    read_any = False
    for name in LEDGERS:
        path = os.path.join(LEDGER_DIR, name)
        if not os.path.exists(path):
            continue
        try:
            doc = json.load(open(path, encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            broken("%s is unreadable: %s" % (path, exc))
        read_any = True
        for e in doc.get("directives", []):
            if str(e.get("status", "")).lower() == "superseded":
                continue
            cmd = e.get("check_cmd")
            if not isinstance(cmd, str) or not cmd.strip():
                continue
            for s in scripts_in(cmd):
                entries.append((name, e.get("id", "?"), s))

    if not read_any:
        broken("no ledger found under %s — nothing was examined" % LEDGER_DIR)
    if not entries:  # ---------------------------------------------------- non-vacuity
        broken(
            "no check_cmd in either ledger names a script to execute — this guard "
            "measured nothing, which is not a pass"
        )

    rc = subprocess.run(
        ["git", "-C", REPO, "fetch", "origin", "main", "--quiet"],
        capture_output=True, text=True, timeout=120,
    )
    if rc.returncode != 0:
        broken(
            "git fetch origin main exited %d in %s (%s) — origin/main may be stale, so "
            "'tracked' cannot be told from 'could not look'"
            % (rc.returncode, REPO, (rc.stderr or "").strip()[:120])
        )

    untracked, checked = [], 0
    seen = set()
    for ledger, did, script in entries:
        rel = rel_to_repo(script)
        key = (did, script)
        if key in seen:
            continue
        seen.add(key)
        checked += 1
        if not rel:
            untracked.append((ledger, did, script, "absolute path outside any clone"))
            continue
        probe = subprocess.run(
            ["git", "-C", REPO, "cat-file", "-e", "origin/main:%s" % rel],
            capture_output=True, text=True, timeout=60,
        )
        if probe.returncode != 0:
            on_disk = os.path.exists(script) or os.path.exists(os.path.join(REPO, rel))
            why = (
                "exists on disk but is NOT on origin/main — no other clone has it and "
                "`git clean` would erase it"
                if on_disk
                else "does not exist on origin/main and is not on disk either"
            )
            untracked.append((ledger, did, rel, why))

    if untracked:
        sys.stderr.write(
            "FAIL: %d of %d ledger check script(s) are not tracked on origin/main\n"
            % (len(untracked), checked)
        )
        for ledger, did, rel, why in untracked:
            sys.stderr.write("  %-38s %s\n      %s (%s)\n" % (did, rel, why, ledger))
        sys.exit(1)

    print(
        "PASS: all %d script(s) named by a ledger check_cmd are tracked on origin/main"
        % checked
    )
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # a crash must never read as a violation (exit 1)
        sys.stderr.write("CHECK_BROKEN: unhandled %s: %s\n" % (type(exc).__name__, exc))
        sys.exit(2)
