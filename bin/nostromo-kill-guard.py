#!/usr/bin/env python3
"""nostromo-kill-guard: a Claude Code PreToolUse hook (matcher "Bash") that refuses a kill which
could take down the fleet.

Why (escalations panel0df6:C0 / panel0df6:K0, operator ruling 2026-09-28 16:57 via /blockers): the
27 Sep 01:04 outage was a crew lane running `P=$(ps -o ppid= -p <pid>); kill ... <pid> $P`. The
computed $P was PID 4381, the user's systemd manager, and killing it stopped the desktop session,
the term, the broker and all six crew 354 ms later. A written rule (bus 23: never kill a computed
PID) was the only guard. This hook makes the rule mechanical for every session on this login.

It refuses (exit 2, reason on stderr, which Claude Code shows the model) a Bash command when:
  * a `kill` names a target built at run time: `$VAR`, `$(...)`, backticks, or `xargs kill`;
  * a `kill` names PID 0, 1, -1 or any negative PID (a process group);
  * a `kill` names a literal PID that is an ancestor of this hook (the calling claude, its term,
    the user systemd manager, ...) or whose command is a protected one (systemd, gnome-*, gdm,
    Xwayland, dbus-*, sshd, login, nostromo-*, claude);
  * `pkill` / `killall` would signal a protected or ancestor process (pkill is checked by running
    pgrep with the same selection options) or selects by user (-u / --user).
`kill -0` / `kill -s 0` (a liveness test) and job specs (`%1`) are allowed. A command with no kill
passes untouched. Any internal error ALLOWS the command (a crashed guard must never block all Bash);
that is logged to ~/.observer-term-review/kill-guard.log.

It also looks inside wrappers (panelee35:C2): `bash|sh|zsh -c '...'`, `eval "..."`, inline
python/perl/ruby/node code that calls kill, `find -exec kill`, and the text of a script FILE run as
`bash|sh <file>` (file text is checked only for the outage-class patterns, since a script's cleanup
trap legitimately kills its own children by variable). It refuses `systemctl --user
exit|halt|poweroff|isolate|...`, `systemctl --user stop|kill|restart` of a fleet or desktop unit, and
`loginctl terminate-user|kill-user|terminate-session|...`, none of which contain the word kill.
It is still a heuristic over the command text, not a sandbox: a sufficiently indirect kill (a binary
that signals, a script generated and run in two separate commands) can pass.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import re
import shlex
import subprocess
import sys

PROTECTED = re.compile(
    r"^(systemd|gnome-shell|gnome-session.*|gdm.*|Xwayland|Xorg|dbus-daemon|dbus-broker|sshd|login|"
    r"nostromo-.*|claude)$")
WRAPPERS = {"sudo", "env", "nice", "timeout", "command", "builtin", "exec", "setsid", "nohup", "time"}
LOG = os.path.expanduser("~/.observer-term-review/kill-guard.log")


def comm(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/comm") as f:
            return f.read().strip()
    except OSError:
        return ""


def ancestors() -> set:
    out, pid = set(), os.getpid()
    for _ in range(64):
        try:
            with open(f"/proc/{pid}/stat") as f:
                ppid = int(f.read().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            break
        if ppid <= 1:
            break
        out.add(ppid)
        pid = ppid
    return out


def strip_wrappers(toks: list) -> list:
    i = 0
    while i < len(toks):
        t = toks[i]
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", t):
            i += 1
        elif t in WRAPPERS:
            i += 1
            if t == "nice" and i < len(toks) and toks[i] == "-n":
                i += 2
            elif t == "timeout":
                while i < len(toks) and toks[i].startswith("-"):
                    i += 1
                i += 1  # the duration
            elif t == "env":
                while i < len(toks) and (toks[i].startswith("-") or "=" in toks[i]):
                    i += 1
        else:
            break
    return toks[i:]


def pid_problem(pid: int, anc: set) -> str:
    if pid <= 1:
        return f"PID {pid} (0, 1, -1 and negative PIDs signal init or a whole process group)"
    if pid in anc:
        return f"PID {pid} ({comm(pid) or '?'}) is an ancestor of this session (killing it kills the caller)"
    c = comm(pid)
    if c and PROTECTED.match(c):
        return f"PID {pid} is '{c}', a protected fleet or desktop process"
    return ""


def check_kill(args: list, anc: set) -> str:
    targets, i = [], 0
    while i < len(args):
        a = args[i]
        if a in ("-l", "-L", "--list"):
            return ""
        if a in ("-s", "-n", "--signal"):
            if i + 1 < len(args) and args[i + 1] == "0":
                return ""
            i += 2
            continue
        if a == "-0":
            return ""
        # A redirection (`2>/dev/null`, `2>&1`, `>> log`) is not a target; a bare operator also takes its file.
        rd = re.match(r"^(\d*|&)(>>?|<)(&?\d+|&-)?(.*)$", a)
        if rd:
            i += 1 if (rd.group(3) or rd.group(4)) else 2
            continue
        if a == "--":
            targets.extend(args[i + 1:])
            break
        if re.match(r"^-[A-Za-z0-9]+$", a) and not re.match(r"^-\d+$", a):
            i += 1
            continue
        if re.match(r"^-\d+$", a) and not targets and i == 0 and len(args) > 1:
            i += 1  # `kill -9 <pid>`: a numeric signal, not a process group
            continue
        targets.append(a)
        i += 1
    for t in targets:
        if t.startswith("%"):
            continue
        if not re.match(r"^-?\d+$", t):
            return f"target '{t}' is not a literal PID"
        p = pid_problem(int(t), anc)
        if p:
            return p
    return ""


def check_pkill(name: str, args: list, anc: set) -> str:
    sel = []
    i = 0
    while i < len(args):
        a = args[i]
        if a in ("-u", "-U", "--euid", "--uid") or a.startswith("--euid=") or a.startswith("--uid="):
            return f"{name} selects by user, which reaches every process of this login"
        if a == "--signal":
            i += 2
            continue
        if name == "pkill" and re.match(r"^-([0-9]+|[A-Z]+|SIG[A-Z]+)$", a):
            i += 1
            continue
        sel.append(a)
        i += 1
    if name == "killall":
        for a in sel:
            if not a.startswith("-") and PROTECTED.match(a):
                return f"killall of protected process name '{a}'"
        return ""
    try:
        r = subprocess.run(["pgrep"] + sel, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    me = os.getpid()
    for line in r.stdout.split():
        if line.isdigit() and int(line) != me:
            p = pid_problem(int(line), anc)
            if p:
                return f"pkill would match {p}"
    return ""


def strip_heredocs(cmd: str) -> str:
    """Drop heredoc bodies: their lines are data (a commit message, a script written to a file),
    not commands this shell runs, so a body that mentions a kill must not trip the guard."""
    out, delim = [], None
    for ln in cmd.split("\n"):
        if delim is not None:
            if ln.strip() == delim:
                delim = None
            continue
        out.append(ln)
        m = re.search(r"(?<!<)<<(?!<)-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", ln)
        if m:
            delim = m.group(2)
    return "\n".join(out)


# Shell keywords that can precede a simple command inside if/while/until/for/case blocks, and a
# case-arm pattern such as `x)` or `*)`. `!` negates a pipeline.
_LEAD = re.compile(r"^(?:(?:then|do|else|elif|if|while|until|time|!)(?=\s|$)\s*|case\s+\S+\s+in(?=\s|$)\s*|[^\s()]+\)\s+)")


def segments(cmd: str) -> list:
    """Split a command line into simple commands at ; & | and newlines, but never inside quotes or a
    $(...) substitution, so quoted prose (a commit -m message) stays one argument of its command."""
    out, cur, q, depth, i = [], [], None, 0, 0
    while i < len(cmd):
        c = cmd[i]
        if q:
            cur.append(c)
            if c == "\\" and q == '"' and i + 1 < len(cmd):
                cur.append(cmd[i + 1])
                i += 2
                continue
            if c == q:
                q = None
        elif c in ("'", '"'):
            q = c
            cur.append(c)
        elif c == "\\" and i + 1 < len(cmd):
            cur.append(c)
            cur.append(cmd[i + 1])
            i += 2
            continue
        elif c == "$" and i + 1 < len(cmd) and cmd[i + 1] == "(":
            depth += 1
            cur.append("$(")
            i += 2
            continue
        elif c == ")" and depth:
            depth -= 1
            cur.append(c)
        elif depth == 0 and c in ";&|\n":
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
INTERPRETERS = {"python", "python3", "perl", "ruby", "node", "php"}
# `systemctl --user` verbs that end the user manager (and every process under it) outright.
SYSTEMCTL_USER_FATAL = {"exit", "halt", "poweroff", "reboot", "kexec", "isolate", "emergency", "rescue",
                        "default", "soft-reboot"}
# `systemctl --user stop|kill|restart` of a unit whose name matches these takes the fleet or desktop down.
PROTECTED_UNIT = re.compile(r"(nostromo|gnome|gdm|dbus|session|graphical|xdg-desktop|org\.gnome)", re.I)
LOGINCTL_FATAL = {"terminate-user", "kill-user", "terminate-session", "kill-session", "terminate-seat"}
# The gate: a command mentioning none of these cannot reach a check below.
GATE = re.compile(r"\b(kill|pkill|killall|killpg|systemctl|loginctl|bash|sh|zsh|dash|ksh|eval)\b")


def problem_in(cmd: str, depth: int = 0, strict: bool = True) -> str:
    """Return why `cmd` could take the fleet down, or "".

    `strict` is False for the text of a script FILE a command runs (panelee35:C2: `sh /tmp/k.sh`
    was never inspected). A script legitimately kills its own children by variable in a cleanup trap,
    so file text is checked only for the outage-class patterns: a literal ancestor, protected or
    init/group PID, a protected pkill/killall, `systemctl --user exit`, `loginctl terminate-user`."""
    if depth > 3 or not GATE.search(cmd):
        return ""
    anc = None
    for seg in segments(strip_heredocs(cmd)):
        seg = seg.strip().lstrip("({").strip()
        # A kill inside a compound command starts its segment with a shell keyword (`then kill $P`,
        # `do kill $p`, `if kill $p`) or a case pattern (`x) kill $p`). Strip those so the command
        # itself is judged (panel4ef5:K0: `for p in $(pgrep -x systemd); do kill $p; done` passed).
        while True:
            m = _LEAD.match(seg)
            if not m:
                break
            seg = seg[m.end():].lstrip("({").strip()
        if not seg:
            continue
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
        toks = strip_wrappers(toks)
        if not toks:
            continue
        head = os.path.basename(toks[0])
        # panelee35:C2: a kill wrapped in `bash -c '...'`, `eval "..."`, inline python/perl, `find
        # -exec kill`, a script file, or a user-manager/session stop with no `kill` word at all passed.
        if head in SHELLS:
            rest = toks[1:]
            if "-c" in rest:
                j = rest.index("-c")
                p = problem_in(rest[j + 1] if j + 1 < len(rest) else "", depth + 1, strict)
                if p:
                    return f"inside `{head} -c`: {p}"
                continue
            path = next((t for t in rest if not t.startswith("-")), None)
            if path and os.path.isfile(path):
                try:
                    with open(path, errors="replace") as f:
                        text = f.read(400_000)
                except OSError:
                    text = ""
                p = problem_in(text, depth + 1, False)
                if p:
                    return f"script {path}: {p}"
            continue
        if head == "eval":
            p = problem_in(" ".join(toks[1:]), depth + 1, strict)
            if p:
                return f"inside `eval`: {p}"
            continue
        if head == "systemctl" and "--user" in toks:
            verbs = [t for t in toks[1:] if not t.startswith("-")]
            if verbs and verbs[0] in SYSTEMCTL_USER_FATAL:
                return f"`systemctl --user {verbs[0]}` ends the user manager and every process under it"
            if verbs and verbs[0] in ("stop", "kill", "restart", "try-restart", "reload-or-restart") and \
                    any(PROTECTED_UNIT.search(u) for u in verbs[1:]):
                return f"`systemctl --user {verbs[0]}` of a fleet or desktop unit ({' '.join(verbs[1:])})"
            continue
        if head == "loginctl":
            hit = next((t for t in toks[1:] if t in LOGINCTL_FATAL), None)
            if hit:
                return f"`loginctl {hit}` ends a login session and every process in it"
            continue
        if not strict:
            if head not in ("kill", "pkill", "killall"):
                continue
        else:
            if head == "find" and "-exec" in toks and any(
                    os.path.basename(t) in ("kill", "pkill", "killall") for t in toks):
                return "`find -exec kill` signals PIDs computed at run time"
            if head in INTERPRETERS or re.match(r"^python3?(\.\d+)?$", head):
                code = " ".join(toks[1:])
                if re.search(r"\b(os\.)?kill(pg)?\s*\(|\bkill\b", code) and \
                        any(t in ("-c", "-e", "-E") for t in toks[1:]):
                    return (f"a kill inside inline {head} code; use the shell `kill` with a literal "
                            "PID you checked instead")
                continue
        if head == "xargs":
            if strict and any(os.path.basename(t) in ("kill", "pkill", "killall") for t in toks[1:]):
                return "`xargs kill` signals PIDs computed at run time"
            continue
        if head not in ("kill", "pkill", "killall"):
            continue
        if anc is None:
            anc = ancestors()
        if head == "kill":
            m = re.search(r"\bkill\b(.*)$", seg, re.S)
            if m and re.search(r"[$`]", m.group(1)):
                if not strict:
                    continue  # a script's own cleanup trap kills its children by variable
                if re.search(r"(^|\s)(-0|-s\s+0)(\s|$)", m.group(1)):
                    continue
                return "a kill target is computed at run time ($VAR, $(...) or backticks)"
            p = check_kill(toks[1:], anc)
            if p:
                return p
        else:
            p = check_pkill(head, toks[1:], anc)
            if p:
                return p
    return ""


def main() -> int:
    try:
        data = json.load(sys.stdin)
        if data.get("tool_name") not in (None, "Bash"):
            return 0
        cmd = str((data.get("tool_input") or {}).get("command") or "")
        why = problem_in(cmd)
    except Exception as e:  # fail open, but leave a trace
        try:
            with open(LOG, "a") as f:
                f.write(f"guard error (allowed): {e!r}\n")
        except OSError:
            pass
        return 0
    if not why:
        return 0
    sys.stderr.write(
        "NOSTROMO kill guard refused this command (operator ruling 2026-09-28, escalation panel0df6:K0): "
        f"{why}. On 27 Sep a kill of a computed parent PID stopped the user systemd manager and the whole "
        "fleet. Read the process first (ps -o pid,ppid,args -p <pid>) and kill only the exact numeric PID "
        "you checked, one at a time. If the process is a protected one, report it to the XO instead.\n")
    return 2


if __name__ == "__main__":
    sys.exit(main())
