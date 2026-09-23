#!/usr/bin/env python3
"""nostromo-usage-selftest — prove the weekly-runway projection in bin/nostromo-usage.py.

Drives `_analyse()` directly with synthetic snapshots (no broker, no trend file):
  A  a measured burn whose runway ends before the next weekly reset  -> runway + budget_pressure
  B  a baseline from a FROZEN poller (snapshot recent, measurement 4 h old) is not used, so no
     rate is claimed (dating by snapshot time would fake a steep burn)
  C  an account that needs a login is not part of the pool
  D  a baseline from a different weekly window (the account reset in between) is not used
  E  a slow burn whose runway outlasts the next reset -> runway reported, no pressure
  F  non-vacuity: under 30 min of history -> runway not claimed, no pressure

    python3 bin/nostromo-usage-selftest.py [path/to/nostromo-usage.py]
Exit 0 = all pass, 1 = a check failed, 2 = the module could not be loaded.
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import pathlib
import sys
from datetime import datetime, timedelta, timezone

SUT = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else pathlib.Path(__file__).with_name("nostromo-usage.py"))
try:
    spec = importlib.util.spec_from_file_location("usage_sut", SUT)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
except Exception as e:  # noqa: BLE001
    print(f"selftest: cannot load {SUT}: {e}")
    sys.exit(2)

NOW = datetime(2026, 9, 24, 8, 0, tzinfo=timezone.utc)
MS = lambda dt: dt.timestamp() * 1000.0  # noqa: E731
H = timedelta(hours=1)


def acct(email, d7, measured, reset_in_h, active=False, state="fresh"):
    return {"email": email, "active": active, "h5": 10.0, "h5_reset_ms": MS(NOW + 3 * H),
            "d7": d7, "d7_reset_ms": MS(NOW + reset_in_h * H), "state": state,
            "updated_at_ms": MS(measured)}


def snap(ts, accts):
    return {"ts": ts.isoformat(), "source": "test", "autoswap": True, "accounts": accts}


fails = 0
checks = 0


def check(name, cond, detail):
    global fails, checks
    checks += 1
    print(("PASS " if cond else "FAIL ") + name + " :: " + detail)
    if not cond:
        fails += 1


def run(rows, cur):
    return m._analyse(cur, rows, NOW)


def runway_reason(res):
    return any("weekly runway" in r for r in res.get("reasons", []))


# A: X burns 20 pts in 2 h (10 pts/h); pool = (100-60) + (100-90) = 50 -> 5 h < 30 h to Y's reset.
rows = [snap(NOW - 2 * H, [acct("x", 40.0, NOW - 2 * H, 48, active=True), acct("y", 90.0, NOW - 2 * H, 30)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True), acct("y", 90.0, NOW, 30)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("A runway measured", wr.get("runway_h") == 5.0 and wr.get("burn_pts_per_h") == 10.0,
      f"runway_h={wr.get('runway_h')} burn={wr.get('burn_pts_per_h')} pool={wr.get('pool_left_pts')}")
check("A budget_pressure from runway", res["budget_pressure"] and runway_reason(res), "; ".join(res["reasons"]))

# B: the only baseline is a snapshot taken 50 min ago that REPEATS a reading measured 4 h ago.
rows = [snap(NOW - timedelta(minutes=50), [acct("x", 40.0, NOW - 4 * H, 48, active=True)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("B frozen baseline not used", wr.get("runway_h") is None and not runway_reason(res),
      f"runway_h={wr.get('runway_h')} basis={wr.get('basis')}")

# C: a needs_login account at weekly 0% adds nothing to the pool.
rows = [snap(NOW - 2 * H, [acct("x", 40.0, NOW - 2 * H, 48, active=True)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True), acct("z", 0.0, NOW, 100, state="needs_login")])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("C needs_login excluded from pool", wr.get("pool_left_pts") == 40.0, f"pool={wr.get('pool_left_pts')}")

# D: the baseline belongs to a different weekly window (reset stamp moved) -> not used.
rows = [snap(NOW - 2 * H, [acct("x", 90.0, NOW - 2 * H, 1, active=True)])]
cur = snap(NOW, [acct("x", 5.0, NOW, 167, active=True)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("D other weekly window not used", wr.get("runway_h") is None and wr.get("burn_pts_per_h") is None,
      f"runway_h={wr.get('runway_h')} basis={wr.get('basis')}")

# E: 2 pts in 2 h (1 pt/h), pool 50 -> 50 h > 30 h to the next reset: reported, no pressure.
rows = [snap(NOW - 2 * H, [acct("x", 58.0, NOW - 2 * H, 48, active=True), acct("y", 90.0, NOW - 2 * H, 30)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True), acct("y", 90.0, NOW, 30)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("E slow burn: reported, no pressure", wr.get("runway_h") == 50.0 and not runway_reason(res),
      f"runway_h={wr.get('runway_h')} reasons={res['reasons']}")

# F: only 20 min of history -> no rate claimed.
rows = [snap(NOW - timedelta(minutes=20), [acct("x", 58.0, NOW - timedelta(minutes=20), 48, active=True)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("F under 30 min: not claimed", wr.get("runway_h") is None and not runway_reason(res),
      f"basis={wr.get('basis')}")

print(f"selftest: {'PASS' if not fails else 'FAIL'} ({checks - fails}/{checks})")
sys.exit(1 if fails else 0)
