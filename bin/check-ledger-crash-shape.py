#!/usr/bin/env python3
"""Survey: which intent-ledger checks report a CRASH as a VIOLATION?

THE SHAPE
    `bin/check-intent-ledger.sh` reads exit 0 = MET, 1 = VIOLATED, anything else =
    CHECK_BROKEN. That contract is only meaningful if a check reserves exit 1 for
    "I measured, and the directive is not met". Many do not:

      * a `python3 -c "... assert ..."` snippet raises AssertionError on a failed
        assertion AND FileNotFoundError / KeyError / JSONDecodeError on a broken
        input — every one of them exits 1, so "the artifact is missing" is
        reported identically to "the directive is violated";
      * a shell pipeline like `curl -sk https://host/x | grep -q y` exits 1 when
        the CONSOLE IS DOWN, because grep simply saw nothing. This is not a Python
        problem, and the shell instances are the easier ones to miss.

    A CHECK_BROKEN is loud and gets fixed. A false VIOLATED is worse than a false
    green in one specific way: it is believed, acted on, and sends someone to fix
    a directive that was never broken — while the actual fault, an input that
    vanished, stays invisible.

METHOD (empirical, not pattern-matching)
    A first attempt at classifying these by reading the command text got it wrong
    in both directions, so this probes instead. Each check is re-run with its real
    inputs made unreachable — console port redirected to a closed port, clone
    paths pointed at a nonexistent directory, HOME replaced with an empty temp dir
    and cwd moved out of any repo — and the exit code is recorded. Exit 1 under
    those conditions means the check cannot distinguish a crash from a violation.
    Exit codes are read directly from the process, never through a pipe.

SAFETY
    This EXECUTES every check_cmd, so it is an on-demand diagnostic and is
    deliberately NOT wired into /tick or the instrument runner. It refuses to
    probe a command matching MUTATORS below. Every check in both ledgers today is
    read-only (`curl`, `git grep`, `test`, `systemctl is-active`, `python3` reads,
    and `nostromo-credguard.sh status`), but that is a property of today's ledger,
    not a guarantee about tomorrow's — hence the gate.

USAGE
    bin/check-ledger-crash-shape.py            # list the checks, no execution
    bin/check-ledger-crash-shape.py --probe    # run the starve probe and count
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile

ORCH = os.environ.get(
    "NOSTROMO_ORCH_DIR",
    "/home/reviewer/src/nostromo-observer/reports/orchestrator",
)
LEDGERS = ("operator-intent-ledger.json", "directive-ack-ledger.json")
# Refuse to probe anything that could change state under a mutated environment.
MUTATORS = re.compile(
    r"\b(rm|mv|cp|install|tee|truncate|systemctl\s+(?!is-active|is-enabled|show|status)"
    r"|kill|pkill|git\s+(?:push|commit|reset|checkout|clean|stash)"
    r"|credguard\.sh\s+(?:snapshot|restore))\b"
)


def load(name):
    try:
        return json.load(open(os.path.join(ORCH, name), encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("cannot read %s: %s\n" % (name, exc))
        return None


def checks():
    out, seen = [], set()
    for name in LEDGERS:
        d = load(name)
        if not d:
            continue
        for e in d.get("directives", []):
            if str(e.get("status", "")).lower() == "superseded":
                continue
            cmd = e.get("check_cmd")
            if not cmd:
                continue
            key = (e.get("id"), cmd)
            if key in seen:
                continue
            seen.add(key)
            out.append((name.split("-")[0], e.get("id", "?"), cmd.replace("\n", " ")))
    return out


def starve(cmd, gone, home):
    s = cmd.replace("8930", "9")
    for clone in ("cso-w1", "cso-w3", "cso-w4", "cso-w5", "cso-w6",
                  "nostromo-observer"):
        s = s.replace("/home/reviewer/src/" + clone, gone)
    return s


def main():
    rows = checks()
    if not rows:
        sys.stderr.write(
            "CHECK_BROKEN: no check_cmds found in either ledger under %s — the "
            "survey has no subject, which is not 'nothing is affected'\n" % ORCH
        )
        sys.exit(2)

    probe = "--probe" in sys.argv
    if not probe:
        for src, cid, cmd in rows:
            print("%-10s %-38s %s" % (src, cid, cmd[:70]))
        print("\n%d checks. Re-run with --probe to measure the crash shape." % len(rows))
        sys.exit(0)

    gone = "/nonexistent-clone-for-crash-shape-survey"
    affected, skipped, results = [], [], []
    with tempfile.TemporaryDirectory() as home:
        env = dict(os.environ, HOME=home)
        for src, cid, cmd in rows:
            if MUTATORS.search(cmd):
                skipped.append((src, cid))
                continue
            p = subprocess.run(
                ["bash", "-c", starve(cmd, gone, home)],
                cwd=home, env=env, capture_output=True, text=True, timeout=180,
            )
            results.append((src, cid, p.returncode))
            if p.returncode == 1:
                affected.append((src, cid))

    for src, cid, rc in results:
        tag = "AFFECTED crash->1" if rc == 1 else (
            "PASSES-STARVED" if rc == 0 else "ok crash->%d" % rc)
        print("  %-10s %-38s rc=%-4s %s" % (src, cid, rc, tag))
    for src, cid in skipped:
        print("  %-10s %-38s SKIPPED (matches the mutator gate)" % (src, cid))

    print(
        "\n%d of %d probed checks map an internal error to exit 1 "
        "(a crash is indistinguishable from a violation)."
        % (len(affected), len(results))
    )
    for src, cid in affected:
        print("   - %s/%s" % (src, cid))
    # This is a survey, not a gate: it reports a count and always exits 0 unless it
    # could not measure. Making it fail would just add another red to the wall.
    sys.exit(0)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001
        sys.stderr.write("CHECK_BROKEN: unhandled %s: %s\n" % (type(exc).__name__, exc))
        sys.exit(2)
