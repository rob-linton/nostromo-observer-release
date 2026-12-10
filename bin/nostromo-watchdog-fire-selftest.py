#!/usr/bin/env python3
"""nostromo-watchdog-fire-selftest — prove bin/nostromo-watchdog-fire.py, the hourly watchdog helper.

  A-G  the usage-poller verdict (PART 1's rule) on synthetic `nostromo-usage.py --json` accounts:
       fresh, ACTIVE alone frozen (panelwf63a9:K2), a 429 back-off left alone, EVERY account frozen,
       needs_login ignored, STALE but under 30 min, never measured
  H    the daily gate: both stamps today, one stamp yesterday, a missing and an unreadable state file
  I    relay-pending flags surface (the VERIFY steps run every fire while pending)
  J    the memwatch OK line names the process count and the peak
  K    a LEAK verdict returns the WHOLE table with the LEAK row (never a tail window, 2026-08-02)
  L    end to end against a closed broker port: DOWN, usage skipped, a real memory sample appended,
       daily gate read from the env's reports dir, exit 3; --broker-only takes no memory sample
  M    nostromo-memwatch.sh survives a tracked pid that exits before its lookup (no silent rc 1),
       and a set -e stop names its line on stderr

    python3 bin/nostromo-watchdog-fire-selftest.py [path/to/nostromo-watchdog-fire.py]
Exit 0 = all pass, 1 = a check failed, 2 = the module could not be loaded.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

SUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).with_name("nostromo-watchdog-fire.py"))
try:
    spec = importlib.util.spec_from_file_location("fire_sut", SUT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
except Exception as e:  # noqa: BLE001
    print(f"selftest: cannot load {SUT}: {e}")
    sys.exit(2)

checks = fails = 0


def check(name, cond, detail):
    global checks, fails
    checks += 1
    if cond:
        print(f"PASS  {name}")
    else:
        fails += 1
        print(f"FAIL  {name}: {detail}")


def acct(email, age, active=False, state="fresh", backoff=False):
    return {"email": email, "active": active, "state": state, "measured_age_min": age,
            "stale": age is None or age > 15, "backoff_429": backoff}


def uv(*accts):
    return m.usage_verdict({"accounts": list(accts)})


f, line = uv(acct("a", 2.8, True), acct("b", 2.8))
check("A all fresh -> usage OK", not f and line.startswith("usage: OK"), line)
f, line = uv(acct("a", 47.0, True), acct("b", 2.0), acct("c", 2.0))
check("B the ACTIVE account alone stale 47 min (reserves fresh) -> FROZEN", f and "ACTIVE" in line, line)
f, line = uv(acct("a", 47.0, True, backoff=True), acct("b", 2.0))
check("C an ACTIVE account in 429 back-off is left alone", not f and "back-off" in line, line)
f, line = uv(acct("a", 40.0, True), acct("b", 35.0), acct("c", 31.0))
check("D EVERY logged-in account stale > 30 min -> FROZEN (EVERY)", f and "EVERY" in line, line)
f, line = uv(acct("a", 2.0, True), acct("x", 900.0, state="needs_login"))
check("E a needs_login account is not part of the pool", not f, line)
f, line = uv(acct("a", 20.0, True), acct("b", 20.0))
check("F STALE (> 15 min) but under 30 min is not frozen", not f, line)
f, line = uv(acct("a", None, True), acct("b", 2.0))
check("G a never-measured account has no age > 30, so is not frozen", not f, line)
f, line = uv(acct("a", 2.0, True), acct("b", 50.0), acct("c", 50.0))
check("G2 stale reserves with a fresh ACTIVE account are not frozen", not f, line)


def paused(email, age, active=False, until="14:05"):
    a = acct(email, age, active, state="stale")
    a.update(nopoll=True, nopoll_until=until)
    return a


# G3 (no-poll list, operator 10 Dec 2026): an account the operator paused ages on purpose.
f, line = uv(paused("a", 90.0, True), acct("b", 2.0))
check("G3 a paused (no-poll) ACTIVE account 90 min old is NOT frozen, and is named as paused",
      not f and "paused (no-poll): a until 14:05" in line, line)
f, line = uv(paused("a", 90.0, True), paused("b", 60.0, until="removed"))
check("G3 EVERY account paused is not 'every account frozen'", not f and line.startswith("usage: OK"), line)
f, line = uv(acct("a", 47.0, True), acct("c", 2.0), paused("b", 90.0))
check("G3 RED stays RED: an unpaused ACTIVE account 47 min old is still FROZEN beside a paused one",
      f and "ACTIVE" in line and "a 47.0m" in line and "paused (no-poll): b" in line, line)
f, line = uv(acct("a", 40.0, True), acct("b", 35.0), paused("c", 90.0))
check("G3 every UNPAUSED account stale > 30 min is still FROZEN (EVERY)", f and "EVERY" in line, line)

T = "2026-11-03"
due, dl, rl = m.daily_gate(T, {"last_batch_date": T}, None, {"last_scan_date": T}, None)
check("H both stamps today -> not due", not due and dl.startswith("daily: not due"), dl)
due, dl, rl = m.daily_gate(T, {"last_batch_date": "2026-11-02"}, None, {"last_scan_date": T}, None)
check("H memory stamp yesterday -> due for memory only", due and "due for memory " in dl, dl)
due, dl, rl = m.daily_gate(T, {"last_batch_date": T}, None, {"last_scan_date": "2026-11-02"}, None)
check("H logscan stamp yesterday -> due for logscan only", due and "due for logscan " in dl, dl)
due, dl, rl = m.daily_gate(T, {}, "missing (first run)", {}, "unreadable: JSONDecodeError")
check("H missing + unreadable state files -> due for both, reason shown",
      due and "memory+logscan" in dl and "first run" in dl and "unreadable" in dl, dl)
due, dl, rl = m.daily_gate(T, {"last_batch_date": T}, None, {"last_scan_date": T}, None)
check("I no flags -> relay none pending", rl == "relay: none pending", rl)
due, dl, rl = m.daily_gate(T, {"last_batch_date": T, "sampleproject_relay_pending": True}, None,
                           {"last_scan_date": T, "relay_pending": True}, None)
check("I both relay flags pending -> both named, even on a not-due fire",
      not due and "sampleproject" in rl and "worker repo" in rl, rl)

line = m.memwatch_summary({"verdict": "OK", "findings": [
    {"proc": "nostromo-term", "mb_last": 153.6}, {"proc": "gnome-shell", "mb_last": 666.1},
    {"proc": "nostromo-broker", "mb_last": 91.7}]})
check("J memwatch OK line: count + peak", line == "memwatch: OK (3 procs, peak gnome-shell 666M)", line)

TABLE = ("memwatch (rss) — 3 live process(es)\n"
         "   firefox      42  4100M  900M  4100M  +210  9  600m  LEAK\n"
         + "".join(f"   nostromo-term {i}  140M  120M  150M  +0  9  600m  OK\n" for i in range(20))
         + "VERDICT: LEAK\n")
real_run = m.run
m.run = lambda cmd, timeout=120: (3, TABLE, "")
v, text = m.memwatch_check()
m.run = real_run
check("K a LEAK verdict keeps the whole table, LEAK row included", v == "LEAK" and "firefox" in text
      and text.count("nostromo-term") == 20, text[:200])

# ---- L: end to end against a closed port (no broker) and throwaway state
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
with tempfile.TemporaryDirectory() as td:
    rep = pathlib.Path(td)
    today = time.strftime("%Y-%m-%d")
    (rep / "memory-promote-state.json").write_text(json.dumps({"last_batch_date": today}))
    (rep / "watchdog-logscan-state.json").write_text(json.dumps({"last_scan_date": "2000-01-01"}))
    log = rep / "memwatch.jsonl"
    env = dict(os.environ, OBSERVER_TERM_BROKER_URL=f"http://127.0.0.1:{port}",
               NOSTROMO_REPORTS_DIR=str(rep), MEMWATCH_LOG=str(log),
               NOSTROMO_TRANSCRIPTS_DIR=str(rep / "no-transcripts"), NOSTROMO_KPI_NO_GH="1")
    p = subprocess.run([sys.executable, str(SUT)], env=env, capture_output=True, text=True, timeout=120)
    out = p.stdout
    check("L DOWN broker -> exit 3", p.returncode == 3, f"rc={p.returncode} out={out!r} err={p.stderr!r}")
    check("L DOWN broker -> broker DOWN + usage SKIPPED lines",
          "broker: DOWN" in out and "usage: SKIPPED" in out, out)
    n = len(log.read_text().splitlines()) if log.exists() else 0
    check("L the memory sample really ran (rows appended to MEMWATCH_LOG)", n > 0, f"rows={n}")
    check("L memwatch line printed", "memwatch: " in out, out)
    check("L daily gate read from NOSTROMO_REPORTS_DIR: due for logscan only",
          "daily: due for logscan " in out, out)
    check("L plan line present on a due fire", "plan: " in out and "--check rc=" in out, out)
    check("L a due fire writes the token advice and prints one line",
          "tokens: token advice: 0 item(s)" in out and list(rep.glob("token-advice-*.md")), out)
    p2 = subprocess.run([sys.executable, str(SUT), "--broker-only"], env=env, capture_output=True,
                        text=True, timeout=120)
    n2 = len(log.read_text().splitlines()) if log.exists() else 0
    check("L --broker-only: DOWN, exit 3, no memory sample, no daily gate",
          p2.returncode == 3 and "broker: DOWN" in p2.stdout and n2 == n
          and "memwatch" not in p2.stdout and "daily:" not in p2.stdout,
          f"rc={p2.returncode} rows {n}->{n2} out={p2.stdout!r}")

# ---- M (memwatch-empty-rc1, memwatch-intermittent-rc1-no-output): a tracked process that exits
# between memwatch's `ps -axo` listing and its `ps -o comm= -p <pid>` lookup. A PATH shim `ps`
# lists a gone pid whose command line matches TRACKED_RE and answers rc 1 for its lookup, as procps
# does. Before the fix pipefail + set -e ended memwatch with rc 1 and NO output.
# MEMWATCH_SUT overrides the script under test (to show the red against an old copy).
MW = pathlib.Path(os.environ.get("MEMWATCH_SUT") or pathlib.Path(__file__).with_name("nostromo-memwatch.sh"))
real_ps = __import__("shutil").which("ps")
gone = next(p for p in range(4_190_000, 4_194_000) if not pathlib.Path(f"/proc/{p}").exists())
with tempfile.TemporaryDirectory() as td:
    shim = pathlib.Path(td, "ps")
    shim.write_text(f"""#!/usr/bin/env bash
case " $* " in
  *" -p {gone} "*) exit 1 ;;
  *" -axo pid=,etime=,command= "*) {real_ps} "$@"; echo "{gone}       00:01 /fake/nostromo-broker --gone" ;;
  *) exec {real_ps} "$@" ;;
esac
""")
    shim.chmod(0o755)
    log = pathlib.Path(td, "mw.jsonl")
    env = dict(os.environ, PATH=f"{td}:{os.environ.get('PATH', '')}", MEMWATCH_LOG=str(log))
    p = subprocess.run(["bash", str(MW)], env=env, capture_output=True, text=True, timeout=120)
    rows = log.read_text().splitlines() if log.exists() else []
    check("M a tracked pid gone before its lookup: memwatch still exits 0 with a VERDICT line",
          p.returncode == 0 and p.stdout.rstrip().splitlines()[-1:] == ["VERDICT: OK"],
          f"rc={p.returncode} out={p.stdout[-200:]!r} err={p.stderr[-200:]!r}")
    check("M the gone pid records no row, the live sample does",
          rows and not any(f'"pid":{gone},' in r for r in rows), f"rows={len(rows)}")
    bad = dict(env, MEMWATCH_LOG="/proc/nostromo-memwatch-selftest/x.jsonl")
    p = subprocess.run(["bash", str(MW)], env=bad, capture_output=True, text=True, timeout=60)
    check("M a set -e stop is never silent: rc 1 names the failing line on stderr",
          p.returncode == 1 and "nostromo-memwatch: ERROR line" in p.stderr, f"rc={p.returncode} err={p.stderr!r}")

print(f"selftest: {'PASS' if not fails else 'FAIL'} ({checks - fails}/{checks})")
sys.exit(1 if fails else 0)
