#!/usr/bin/env python3
"""I19 `controller-self-defects` — scan the controller's OWN shell tooling for the
mechanical self-defect patterns that have bitten this fleet, so a regression is
caught by a gate instead of in production.

WHAT IT DETECTS (the two patterns the operator's "Fix now" order + the I19
fix-hint name; both have a clean zero baseline, so a finding is a real regression)
    (a) A **bare `pkill -f`** invoked as a command. On 2026-09-07 a `pkill -f`
        matched the shell running it and killed all six workers; on Linux the
        fleet kills use `pkill -x`. Comments and echo/printf strings that merely
        MENTION the rule are excluded — only an actual invocation is a finding.
    (b) An **exit status read through a pipe** — `$?` (assigned or tested) whose
        immediately-preceding command ends in a pipe into a filter
        (head/tail/grep/awk/sed/cut/tr/sort/uniq/wc/jq/tee/less/cat). `$?` there
        is the FILTER's status, not the command's — the `cargo fmt --check | head;
        FMT_EXIT=$?` bug (a dirty tree read as green). A DIRECT `$?` read (prior
        line is not such a pipe) is correct and never flagged.

ADVISORY CONTEXT (not a finding — reported in `detail`)
    The count of operator messages that look like directives but are absent from
    operator-intent-ledger.json, via bin/check-directives-captured.py — the
    CRITIC-A root cause (a spoken directive never captured). Surfaced as a pointer,
    not a hard fail, so the mechanical verdict stays a clean, meaningful pass/fail.

WHY IT CANNOT GO GREEN BY DRYING UP
    `checked` counts the shell scripts actually scanned. If bin/ has no *.sh, the
    instrument is VACUOUS, never a silent pass.

READ-ONLY: reads files under bin/ and runs check-directives-captured.py read-only.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib
import re
import subprocess

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I19"
SLUG = "controller-self-defects"

# `pkill -f` (any flag cluster containing f, but NOT the safe `-x`) invoked as a
# command: at line start or after a command separator, never inside an echo.
_PKILL_F = re.compile(r'(?:^|[;&|]|\bthen\b|\bdo\b|\bexec\b|\(\s*)\s*pkill\s+-[a-eg-wyz]*f\b')
_PIPE_TAIL = re.compile(r'\|\s*(?:head|tail|grep|egrep|fgrep|awk|sed|cut|tr|sort|uniq|wc|jq|tee|less|cat|column|xargs)\b[^|]*$')
_READS_STATUS = re.compile(r'(?:^|[;\s])(?:[A-Za-z_][A-Za-z0-9_]*=\$\?|\[\[?\s+.*\$\?|test\s+.*\$\?|return\s+\$\?|exit\s+\$\?)')


def _strip_comment(line: str) -> str:
    """Drop a trailing `# ...` comment, respecting simple single/double quotes so a
    `#` inside a string is not treated as a comment start. Good enough for shell
    tooling; never raises."""
    out, q = [], None
    for ch in line:
        if q:
            out.append(ch)
            if ch == q:
                q = None
        elif ch in "'\"":
            q = ch
            out.append(ch)
        elif ch == '#':
            break
        else:
            out.append(ch)
    return ''.join(out)


def _in_echo(code: str, idx: int) -> bool:
    """True if the pkill match at char `idx` sits after an echo/printf on the line
    (i.e. it is being printed, not executed)."""
    prefix = code[:idx]
    return bool(re.search(r'\b(?:echo|printf)\b', prefix))


def _scan_shell(path: pathlib.Path) -> list:
    findings = []
    try:
        raw = path.read_text(errors='ignore').splitlines()
    except Exception:
        return findings
    prev_code = ""
    for n, line in enumerate(raw, 1):
        code = _strip_comment(line)
        # (a) bare pkill -f as a command, not inside an echo/printf
        m = _PKILL_F.search(code)
        if m and not _in_echo(code, m.start()):
            findings.append({"file": str(path), "line": n, "issue": "bare_pkill_f",
                             "snippet": line.strip()[:120]})
        # (b) $? read whose previous code line ends in a pipe-to-filter
        if _READS_STATUS.search(code) and _PIPE_TAIL.search(prev_code):
            findings.append({"file": str(path), "line": n, "issue": "exit_status_through_pipe",
                             "snippet": (prev_code.strip()[:70] + " ⟶ " + line.strip()[:50])})
        if code.strip():
            prev_code = code
    return findings


def _uncaptured_directives() -> str:
    """Advisory: how many operator messages look like directives but aren't in the
    ledger. Never fails the instrument; returns a short detail fragment."""
    tool = pathlib.Path(__file__).resolve().with_name("check-directives-captured.py")
    if not tool.exists():
        return "directive-capture check absent"
    try:
        r = subprocess.run(["python3", str(tool)], capture_output=True, text=True, timeout=60)
        for ln in (r.stdout or "").splitlines():
            if "NOT represented" in ln:
                num = re.search(r'(\d+)', ln)
                return "uncaptured operator directives: %s" % (num.group(1) if num else "?")
        return "directive-capture ran (no count line)"
    except Exception as exc:
        return "directive-capture check errored: %s" % type(exc).__name__


def main() -> None:
    bindir = pathlib.Path(__file__).resolve().parent
    scripts = sorted(bindir.glob("*.sh"))
    if not scripts:
        lib.vacuous(ident=IDENT, slug=SLUG,
                    reason="no *.sh scripts found under %s to scan" % bindir,
                    inputs=[str(bindir)])

    findings = []
    for s in scripts:
        findings.extend(_scan_shell(s))

    advisory = _uncaptured_directives()
    inputs = ["%d shell scripts under %s" % (len(scripts), bindir), "check-directives-captured.py"]

    if findings:
        by = {}
        for f in findings:
            by[f["issue"]] = by.get(f["issue"], 0) + 1
        kinds = ", ".join("%s×%d" % (k, v) for k, v in sorted(by.items()))
        detail = "%d controller self-defect(s) in %d scripts: %s. (%s)" % (
            len(findings), len(scripts), kinds, advisory)
    else:
        detail = "%d shell scripts clean of bare pkill -f + $?-through-a-pipe. (%s)" % (
            len(scripts), advisory)

    lib.emit(ident=IDENT, slug=SLUG, checked=len(scripts),
             findings=findings, detail=detail[:140], inputs=inputs)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 — an instrument must never raise
        try:
            lib.vacuous(ident=IDENT, slug=SLUG,
                        reason="instrument crashed: %s: %s" % (type(exc).__name__, str(exc)[:160]),
                        inputs=[])
        except SystemExit:
            raise
        except BaseException:
            import sys as _sys
            print("[I19 controller-self-defects] VACUOUS checked=0 findings=0 :: crashed")
            _sys.exit(2)
