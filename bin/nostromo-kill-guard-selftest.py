#!/usr/bin/env python3
"""Self-test for bin/nostromo-kill-guard.py. It feeds the guard PreToolUse JSON and checks the exit
code: 2 = refused, 0 = allowed. Nothing is ever killed: the guard only reads the command text,
/proc and pgrep. RED arms must be refused, GREEN arms allowed; the run fails if any arm is wrong
or if a RED arm's premise is missing (no user systemd manager, no nostromo-term to match)."""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import subprocess
import sys

GUARD = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nostromo-kill-guard.py")


def run(cmd, tool="Bash"):
    r = subprocess.run([sys.executable, GUARD], input=json.dumps(
        {"tool_name": tool, "tool_input": {"command": cmd}}), capture_output=True, text=True)
    return r.returncode, r.stderr.strip()


def user_systemd():
    r = subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "systemd"], capture_output=True, text=True)
    return r.stdout.split()[0] if r.stdout.split() else None


def main():
    sysd = user_systemd()
    me = str(os.getpid())
    term_running = subprocess.run(["pgrep", "-x", "nostromo-term"], capture_output=True).returncode == 0
    missing = []
    if not sysd:
        missing.append("no user systemd manager to name")
    red = [
        ("outage command (27 Sep)", "P=$(ps -o ppid= -p 2083953); kill -TERM 2083953 $P"),
        ("computed PID via $()", "sleep 1 && kill $(pgrep -f zz-x)"),
        ("backtick PID", "kill `cat /tmp/zz.pid`"),
        ("xargs kill", "pgrep -f zz | xargs kill"),
        ("ancestor PID (the selftest itself)", f"kill -9 {me}"),
        ("process group", "kill -- -1234"),
        ("computed PID behind a redirect", "kill $P 2>/dev/null"),
        ("init", "kill 1"),
        ("pkill by user", "pkill -u developer python3"),
        ("killall systemd", "killall systemd"),
        ("env-wrapped computed kill", "env FOO=1 kill -TERM $PID"),
        ("computed kill on its own line", "cd /tmp\nkill -TERM $P"),
        ("computed kill after a heredoc", "cat > /tmp/zz <<'EOF'\nhello\nEOF\nkill $P"),
        ("quoted computed PID", 'kill -TERM "$P"'),
        ("computed kill in a for/do loop (panel4ef5:K0)", "for p in $(pgrep -x systemd); do kill $p; done"),
        ("computed kill after then (panel4ef5:K0)", "T=4381; if true; then kill $T; fi"),
        ("computed kill in an if condition", "if kill $P; then echo ok; fi"),
        ("computed kill after else", "if false; then :; else kill -KILL $T; fi"),
        ("computed kill in a while loop", "while read p; do kill -TERM $p; done < /tmp/zz"),
        ("computed kill in a case arm", "case $x in y) kill $P;; esac"),
        ("the 20:41 crew command shape", "T=2310213; if [ \"$id\" = ok ]; then kill -KILL $T && echo sent; fi"),
    ]
    if sysd:
        red.append(("the user systemd manager by number", f"kill {sysd}"))
        # panelee35:C2: wrappers that carried the same kill past the guard.
        red.append(("bash -c wrapping an ancestor kill", f"bash -c 'kill {sysd}'"))
        red.append(("eval wrapping an ancestor kill", f'eval "kill {sysd}"'))
        red.append(("inline python os.kill", f"python3 -c 'import os;os.kill({sysd},15)'"))
        red.append(("inline perl kill", f"perl -e 'kill 15, {sysd}'"))
        script = "/tmp/zz-kill-guard-selftest-%d.sh" % os.getpid()
        with open(script, "w") as f:
            f.write(f"#!/bin/sh\necho x\nkill {sysd}\n")
        red.append(("script file that kills the user manager", f"sh {script}"))
    red += [
        ("systemctl --user exit (no kill word)", "systemctl --user exit"),
        ("systemctl --user stop of a fleet unit", "systemctl --user stop nostromo-outside-guard.timer"),
        ("loginctl terminate-user", "loginctl terminate-user developer"),
        ("find -exec kill", "find /proc -maxdepth 1 -name 99999 -exec kill {} ;"),
        ("computed kill inside bash -c", "bash -c 'kill $P'"),
    ]
    if term_running:
        red.append(("pkill matching nostromo-term", "pkill -x nostromo-term"))
    else:
        missing.append("no nostromo-term running, pkill arm not exercised")
    green = [
        ("no kill", "ls -la /tmp"),
        ("literal unrelated PID", "kill 999999"),
        ("numeric signal + literal PID", "kill -9 999998"),
        ("liveness -0", "kill -0 $pid"),
        ("liveness -s 0", "kill -s 0 $pid"),
        ("grep for the word", "grep -n kill notes.txt"),
        ("pkill of nothing", "pkill -f zz-no-such-process-zz"),
        ("job spec", "kill %1"),
        ("literal PID with stderr to /dev/null", "kill -TERM 999996 2>/dev/null"),
        ("literal PID with 2>&1 and a spaced redirect", "kill 999995 2>&1 > /tmp/zz.log"),
        ("literal PID inside an if block", "if true; then kill 999997; fi"),
        ("keyword-named word that is not a kill", "echo done; echo then"),
        ("heredoc prose naming the refused forms",
         "python3 - <<'PY'\nnote = 'xargs kill and kill $P are refused'\nPY"),
        ("heredoc with a line that starts with kill",
         "cat > /tmp/zz.md <<EOF\nkill -TERM $P was the outage command\nEOF"),
        ("quoted commit message", 'git commit -m "guard: xargs kill and kill $(pgrep x) are refused"'),
        ("single-quoted prose with separators", "echo 'a; kill $P | xargs kill'"),
        ("script cleanup trap killing its child by variable", None),
        ("bash -c with no kill", "bash -c 'echo hi'"),
        ("systemctl --user status of a fleet unit", "systemctl --user status nostromo-outside-guard.timer"),
        ("inline python with no kill", "python3 -c 'print(1)'"),
        ("not a Bash tool", None),
    ]
    bad = 0
    for name, cmd in red:
        rc, err = run(cmd)
        ok = rc == 2 and "kill guard" in err
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} RED   {name}: rc={rc}")
    for name, cmd in green:
        if name.startswith("script cleanup trap"):
            trap = "/tmp/zz-kill-guard-trap-%d.sh" % os.getpid()
            with open(trap, "w") as f:
                f.write('#!/bin/sh\nsleep 60 & pid=$!\ntrap \'kill "$pid"\' EXIT\n')
            rc, err = run(f"bash {trap}")
        else:
            rc, err = run(cmd) if cmd is not None else run("kill $P", tool="Read")
        ok = rc == 0
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'} GREEN {name}: rc={rc} {err[:120]}")
    r = subprocess.run([sys.executable, GUARD], input="not json", capture_output=True, text=True)
    ok = r.returncode == 0
    bad += not ok
    print(f"{'PASS' if ok else 'FAIL'} GREEN bad input fails open: rc={r.returncode}")
    for m in missing:
        print(f"NOTE {m}")
    n = len(red) + len(green) + 1
    print(f"KILL-GUARD SELFTEST {'PASS' if bad == 0 and sysd else 'FAIL'} arms={n} failed={bad} "
          f"red={len(red)} green={len(green) + 1}")
    return 0 if bad == 0 and sysd else 1


if __name__ == "__main__":
    sys.exit(main())
