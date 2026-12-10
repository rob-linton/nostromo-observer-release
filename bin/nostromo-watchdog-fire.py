#!/usr/bin/env python3
"""nostromo-watchdog-fire.py — every hourly /nostromo-watchdog check in one call, compact output.

WHY THIS EXISTS. The hourly fire used to spend a turn per check (healthz, the usage poller, the
memory sample, the daily-gate dates), and each turn re-reads the XO's whole context. This runs the
same checks, with the same commands and thresholds the command file states, and prints one line each:

  broker:   OK (healthz, N panes) | DOWN (healthz failed after retries)
  usage:    OK (...) | FROZEN (...) | SKIPPED (broker down) | UNKNOWN (helper failed)
  memwatch: OK (<n> procs, peak <proc> <mb>M) | WATCH ... | LEAK ...   (non-OK: the WHOLE table follows)
  daily:    due (...) | not due (...)      memory last_batch_date + logscan last_scan_date vs today
  relay:    none pending | pending: sampleproject (memory) / worker repo (logscan)
  plan:     the nostromo-plan-state.py --check line and rc (only when daily is due: the daily run
            needs it)

It never restarts or kills anything: the broker bounce and every other action stay with the XO.

Checks, verbatim from .nostromo-review-agent/commands/nostromo-watchdog.md:
  * healthz: curl -sf --max-time 4 --retry 2 --retry-delay 3 --retry-connrefused $BROKER/healthz
  * usage poller (healthz OK only): python3 bin/nostromo-usage.py --json. FROZEN when EVERY account
    with a login (state not needs_login) is stale with measured_age_min > 30, or the ACTIVE account
    alone is; an account whose backoff_429 is true is a 429 back-off (a bounce cannot fix it), so it
    never counts as frozen. An account whose `nopoll` is true is on the operator's no-poll list:
    reported as "paused (no-poll) until HH:MM", never frozen, and outside the "every account" pool.
  * memwatch: bash bin/nostromo-memwatch.sh (one sample, EVERY fire), unpiped: the full table is
    printed on any non-OK verdict, because LEAK and WATCH rows sort to the top.
  * daily gate: due when memory-promote-state.json last_batch_date or watchdog-logscan-state.json
    last_scan_date differs from `date +%Y-%m-%d` (local); a missing state file is a first run (due).

Usage:
  bin/nostromo-watchdog-fire.py                 the hourly fire
  bin/nostromo-watchdog-fire.py --broker-only   healthz + usage only (the re-check after a bounce;
                                                no second memory sample, no daily gate)
Env: OBSERVER_TERM_BROKER_URL (default http://127.0.0.1:8910), NOSTROMO_REPORTS_DIR (default
<repo>/reports/orchestrator), MEMWATCH_LOG (passed through to memwatch).
Exit: 0 = ran, nothing needs action; 3 = ran, something needs the XO (broker DOWN, usage FROZEN or
UNKNOWN, memwatch LEAK); 1 = usage error.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import subprocess
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
STALE_FROZEN_MIN = 30


def run(cmd, timeout=120):
    try:
        p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except Exception as e:  # noqa: BLE001
        return 99, "", str(e)


def first_line(s):
    s = (s or "").strip()
    return s.splitlines()[0][:160] if s else "no output"


def healthz(broker):
    rc, out, err = run(["curl", "-sf", "--max-time", "4", "--retry", "2", "--retry-delay", "3",
                        "--retry-connrefused", broker.rstrip("/") + "/healthz"], timeout=60)
    if rc != 0:
        return False, f"broker: DOWN (healthz failed after retries, curl rc={rc}, {broker})"
    try:
        panes = json.loads(out).get("panes")
    except Exception:  # noqa: BLE001
        panes = None
    return True, "broker: OK (healthz" + (f", {panes} panes)" if panes is not None else ")")


def usage_verdict(u):
    """(frozen: bool, line) from bin/nostromo-usage.py --json output."""
    accts = u.get("accounts") or []
    # An account on the operator's no-poll list (nostromo-usage.py `nopoll`, 10 Dec 2026) is an
    # operator-chosen pause: its reading ages on purpose, so it is never FROZEN and is not part
    # of the "every account" pool either.
    paused = [a for a in accts if a.get("nopoll") is True and a.get("state") != "needs_login"]
    logged = [a for a in accts if a.get("state") != "needs_login" and a.get("nopoll") is not True]

    def old(a):
        age = a.get("measured_age_min")
        return bool(a.get("stale")) and age is not None and age > STALE_FROZEN_MIN

    def who(a):
        return f"{a.get('email') or '?'} {a.get('measured_age_min')}m"

    def pause_who(a):
        return f"{a.get('email') or '?'} until {a.get('nopoll_until') or 'removed'}"

    frozen = [a for a in logged if old(a) and not a.get("backoff_429")]
    backoff = [a for a in logged if old(a) and a.get("backoff_429")]
    active = [a for a in logged if a.get("active")]
    all_old = bool(logged) and all(old(a) for a in logged)
    active_frozen = [a for a in active if old(a) and not a.get("backoff_429")]
    extra = (f"; 429 back-off, leave: {', '.join(who(a) for a in backoff)}" if backoff else "") \
        + (f"; paused (no-poll): {', '.join(pause_who(a) for a in paused)}" if paused else "")
    if (all_old and frozen) or active_frozen:
        scope = "EVERY logged-in account" if all_old else "the ACTIVE account"
        return True, (f"usage: FROZEN ({scope} stale > {STALE_FROZEN_MIN} min: "
                      + ", ".join(who(a) for a in (frozen if all_old else active_frozen))
                      + extra + ")")
    ages = [a.get("measured_age_min") for a in logged if a.get("measured_age_min") is not None]
    return False, (f"usage: OK ({len(logged)} logged-in account(s), oldest reading "
                   f"{max(ages) if ages else 'n/a'} min{extra})")


def usage_check():
    rc, out, err = run([sys.executable, str(REPO / "bin" / "nostromo-usage.py"), "--json"])
    try:
        u = json.loads(out)
    except Exception:  # noqa: BLE001
        return True, f"usage: UNKNOWN (nostromo-usage.py rc={rc}: {first_line(err or out)})"
    return usage_verdict(u)


def memwatch_summary(rep):
    """One OK line from `nostromo-memwatch.sh --report --json`."""
    f = rep.get("findings") or []
    if not f:
        return "memwatch: OK (no series yet)"
    peak = max(f, key=lambda r: r.get("mb_last") or 0)
    return f"memwatch: OK ({len(f)} procs, peak {peak.get('proc')} {round(peak.get('mb_last') or 0)}M)"


def memwatch_check():
    """Sample + report, unpiped. Returns (verdict, text)."""
    rc, out, err = run(["bash", str(REPO / "bin" / "nostromo-memwatch.sh")])
    lines = out.rstrip("\n").splitlines()
    verdict = lines[-1].split(":", 1)[1].strip() if lines and lines[-1].startswith("VERDICT:") else ""
    if rc not in (0, 3) or verdict not in ("OK", "WATCH", "LEAK"):
        return "ERROR", f"memwatch: ERROR (rc={rc}: {first_line(err or out)})\n{out}"
    if verdict != "OK":
        return verdict, f"memwatch: {verdict} (full table follows; read every row)\n{out.rstrip()}"
    rc2, out2, _ = run(["bash", str(REPO / "bin" / "nostromo-memwatch.sh"), "--report", "--json"])
    try:
        return "OK", memwatch_summary(json.loads(out2))
    except Exception:  # noqa: BLE001
        return "OK", "memwatch: OK (" + (lines[0] if lines else "") + ")"


def load(path):
    try:
        return json.loads(path.read_text()), None
    except FileNotFoundError:
        return {}, "missing (first run)"
    except Exception as e:  # noqa: BLE001
        return {}, f"unreadable: {e.__class__.__name__}"


def daily_gate(today, mem, mem_err, scan, scan_err):
    """(due: bool, daily line, relay line)."""
    m = mem.get("last_batch_date") if not mem_err else None
    s = scan.get("last_scan_date") if not scan_err else None
    parts = [f"memory last_batch_date={m or mem_err or 'unset'}",
             f"logscan last_scan_date={s or scan_err or 'unset'}"]
    due_parts = [n for n, v in (("memory", m), ("logscan", s)) if v != today]
    if due_parts:
        line = f"daily: due for {'+'.join(due_parts)} (today {today}; " + "; ".join(parts) + ")"
    else:
        line = f"daily: not due (both ran {today})"
    pend = []
    if mem.get("sampleproject_relay_pending") is True:
        pend.append("sampleproject (memory, PART 3 step 5 VERIFY)")
    if scan.get("relay_pending") is True:
        pend.append("worker repo (logscan, PART 4 step 7 VERIFY)")
    relay = "relay: pending: " + ", ".join(pend) if pend else "relay: none pending"
    return bool(due_parts), line, relay


def main(argv):
    broker_only = False
    for a in argv:
        if a == "--broker-only":
            broker_only = True
        elif a in ("-h", "--help"):
            print(__doc__)
            return 0
        else:
            print(f"unknown arg: {a} (try --help)", file=sys.stderr)
            return 1
    broker = os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910"
    reports = pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or REPO / "reports" / "orchestrator")
    act = False
    up, line = healthz(broker)
    print(line)
    if up:
        frozen, line = usage_check()
        act |= frozen
        print(line)
    else:
        act = True
        print("usage: SKIPPED (broker down)")
    if broker_only:
        return 3 if act else 0
    verdict, text = memwatch_check()
    act |= verdict in ("LEAK", "ERROR")
    today = time.strftime("%Y-%m-%d")
    mem, mem_err = load(reports / "memory-promote-state.json")
    scan, scan_err = load(reports / "watchdog-logscan-state.json")
    due, dline, rline = daily_gate(today, mem, mem_err, scan, scan_err)
    print(dline)
    print(rline)
    if due:
        rc, out, err = run([sys.executable, str(REPO / "bin" / "nostromo-plan-state.py"), "--check"])
        print(f"plan: {first_line(out or err)} (--check rc={rc}; 3 = FROZEN)")
        # Token advice for every project the fleet runs (watchdog-daily.md PART 5 relays it).
        rc, out, err = run([sys.executable, str(REPO / "bin" / "nostromo-token-kpi.py"), "advise", "--write"], timeout=300)
        print(f"tokens: {first_line(out or err)} (rc={rc})")
    print(text)  # last: a non-OK table can be long
    return 3 if act else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
