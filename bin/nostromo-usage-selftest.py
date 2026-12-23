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
  G  a weekly reset whose reset stamp barely moves but whose weekly % falls is a new week, and
     the account is still measured on both sides of it (panelwf0139:C8)
  H  the real 2026-09-24 10:03-11:36 trend rows: the active account is measured across the
     11:19 reset and the runway raises budget_pressure (panelwf0139:C8)
  X  an inactive account excluded from auto-failover is not in the runway pool or the 5h
     headroom test; the active account counts even when excluded
  P  an account on the operator's no-poll list reads PAUSED (no-poll until HH:MM, reason), not
     STALE, is never budget_pressure by itself, and its kept reading is not 5h headroom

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

# C2 (panel355c:K0): a needs_login reserve is UNUSABLE and is not 5h headroom, even at 5h 0%.
rows = [snap(NOW - 2 * H, [acct("x", 40.0, NOW - 2 * H, 48, active=True)])]
cur = snap(NOW, [acct("x", 60.0, NOW, 48, active=True), acct("z", 0.0, NOW, 100, state="needs_login")])
res = run(rows, cur)
z = next(r for r in res["accounts"] if r["email"] == "z")
check("C2 needs_login reserve is UNUSABLE", z["unusable"] and "z" in res.get("unusable_accounts", []),
      f"unusable={z['unusable']} list={res.get('unusable_accounts')}")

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

# G (panelwf0139:C8): a weekly reset whose reset STAMP barely moves (inside _same_week's 120 s
# tolerance) but whose weekly % falls 64 -> 0. The pre-reset readings must not be used as this
# week's baseline, and the account must still be measured from its readings on each side.
st = NOW + 72 * H


def acct2(email, d7, measured, active=False, reset_ms=MS(st)):
    return {"email": email, "active": active, "h5": 10.0, "h5_reset_ms": MS(NOW + 3 * H),
            "d7": d7, "d7_reset_ms": reset_ms, "state": "fresh", "updated_at_ms": MS(measured)}


M = timedelta(minutes=1)
rows = [snap(NOW - 150 * M, [acct2("x", 60.0, NOW - 150 * M, active=True)]),
        snap(NOW - 100 * M, [acct2("x", 64.0, NOW - 100 * M, active=True)]),
        snap(NOW - 60 * M, [acct2("x", 0.0, NOW - 60 * M, active=True, reset_ms=MS(st) + 500)])]
cur = snap(NOW, [acct2("x", 6.0, NOW, active=True, reset_ms=MS(st) + 300)])
res = run(rows, cur)
wr = res.get("weekly_runway") or {}
check("G weekly reset with an unmoved stamp is detected",
      "x" in (wr.get("accounts_weekly_reset_in_window") or []),
      f"reset_in_window={wr.get('accounts_weekly_reset_in_window')} basis={wr.get('basis')}")
# pre-reset 60->64 over 50 min + post-reset 0->6 over 60 min = 10 pts / 110 min = 5.5 pts/h
check("G the reset account is still MEASURED, on both sides, never across the reset",
      "x" in (wr.get("accounts_measured") or []) and wr.get("burn_pts_per_h") == 5.5,
      f"measured={wr.get('accounts_measured')} burn={wr.get('burn_pts_per_h')}")
wb = getattr(m, "_week_boundary", None)
check("G _week_boundary: a fall of >= 20 pts or from >= 30% to <= 5% is a boundary, a 2-pt dip is not",
      wb is not None
      and wb({"d7": 40.0, "d7_reset_ms": 1}, {"d7": 64.0, "d7_reset_ms": 1})
      and not wb({"d7": 62.0, "d7_reset_ms": 1}, {"d7": 64.0, "d7_reset_ms": 1})
      and wb({"d7": 4.0, "d7_reset_ms": 1}, {"d7": 31.0, "d7_reset_ms": 1}),
      "drop>=20 / 30%->5% rules" if wb else "no _week_boundary in the module")

# H (panelwf0139:C8, REAL rows): reports/orchestrator/usage-trend.jsonl 2026-09-24 10:03-11:36
# (account names anonymised). At the 11:19 reset every account but dev1 fell to 0-3% weekly with
# its reset stamp unchanged to the second. Before the fix the active account (acct-lrob), acct-sov
# and acct-sen were silently dropped from the burn, the runway read ~73 h on dev1 alone and
# budget_pressure was false; measured on both sides of the reset the fleet runs out before it.
REAL = [
    ["2026-09-24T10:03:59+10:00",[["acct-dev1",1,60.0,1790223599982,48.0,1790369999982,"fresh",1790208112148],["acct-lrob",0,96.0,1790213999721,63.0,1790747999721,"fresh",1790208110872],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,90.0,1790571600295,"fresh",1790208110464],["acct-sen",0,0.0,None,97.0,1790402399645,"fresh",1790208111806]]],
    ["2026-09-24T10:19:53+10:00",[["acct-dev1",1,73.0,1790223600043,50.0,1790370000043,"fresh",1790209192221],["acct-lrob",0,100.0,1790213999692,64.0,1790747999692,"fresh",1790209190822],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,90.0,1790571600294,"fresh",1790209190440],["acct-sen",0,0.0,None,97.0,1790402399671,"fresh",1790209191853]]],
    ["2026-09-24T10:29:08+10:00",[["acct-dev1",1,79.0,1790223600150,51.0,1790370000150,"fresh",1790209732334],["acct-lrob",0,100.0,1790213999753,64.0,1790747999753,"fresh",1790209730913],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,90.0,1790571600324,"fresh",1790209730494],["acct-sen",0,0.0,None,97.0,1790402399783,"fresh",1790209731949]]],
    ["2026-09-24T10:35:11+10:00",[["acct-dev1",1,82.0,1790223600032,52.0,1790370000032,"fresh",1790210092174],["acct-lrob",0,100.0,1790213999806,64.0,1790747999806,"fresh",1790210090954],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,90.0,1790571600316,"fresh",1790210090495],["acct-sen",0,0.0,None,97.0,1790402399718,"fresh",1790210091863]]],
    ["2026-09-24T10:49:02+10:00",[["acct-dev1",1,87.0,1790223600071,52.0,1790370000071,"fresh",1790210812217],["acct-lrob",0,100.0,1790213999747,64.0,1790747999747,"fresh",1790210810911],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,90.0,1790571600307,"fresh",1790210810471],["acct-sen",0,0.0,None,97.0,1790402399759,"fresh",1790210811903]]],
    ["2026-09-24T11:19:16+10:00",[["acct-lrob",1,0.0,None,0.0,1790748000000,"fresh",1790212612579],["acct-dev1",0,100.0,1790223599533,54.0,1790369999533,"fresh",1790212614693],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,0.0,1790571600000,"fresh",1790212612094],["acct-sen",0,0.0,None,0.0,1790402400000,"fresh",1790212614029]]],
    ["2026-09-24T11:26:51+10:00",[["acct-lrob",1,8.0,1790230199737,2.0,1790747999737,"fresh",1790213150871],["acct-dev1",0,100.0,1790223600174,54.0,1790370000174,"fresh",1790213152337],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,0.0,1790571600000,"fresh",1790213150537],["acct-sen",0,0.0,None,0.0,1790402400000,"fresh",1790213151910]]],
    ["2026-09-24T11:28:37+10:00",[["acct-lrob",1,8.0,1790230199737,2.0,1790747999737,"fresh",1790213150871],["acct-dev1",0,100.0,1790223600174,54.0,1790370000174,"fresh",1790213152337],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,0.0,None,0.0,1790571600000,"fresh",1790213150537],["acct-sen",0,0.0,None,0.0,1790402400000,"fresh",1790213151910]]],
    ["2026-09-24T11:32:54+10:00",[["acct-lrob",1,12.0,1790230199972,3.0,1790747999972,"fresh",1790213511278],["acct-dev1",0,100.0,1790223599908,54.0,1790369999909,"fresh",1790213513397],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,8.0,1790230799636,2.0,1790571599636,"fresh",1790213510793],["acct-sen",0,5.0,1790230800470,1.0,1790402400470,"fresh",1790213512614]]],
    ["2026-09-24T11:36:25+10:00",[["acct-lrob",1,14.0,1790230199764,3.0,1790747999764,"fresh",1790213690912],["acct-dev1",0,100.0,1790223600328,54.0,1790370000328,"fresh",1790213692472],["acct-mac",0,0.0,None,0.0,None,"needs_login",1790044107834],["acct-sov",0,9.0,1790230800381,2.0,1790571600381,"fresh",1790213690561],["acct-sen",0,10.0,1790230799764,2.0,1790402399764,"fresh",1790213691955]]]
]


def real_snap(ts, accts):
    return {"ts": ts, "source": "usage-trend.jsonl", "autoswap": True,
            "accounts": [{"email": e, "active": bool(act), "h5": h5, "h5_reset_ms": h5r, "d7": d7,
                          "d7_reset_ms": d7r, "state": state, "updated_at_ms": up}
                         for e, act, h5, h5r, d7, d7r, state, up in accts]}


real = [real_snap(ts, a) for ts, a in REAL]
now_real = datetime.fromisoformat(REAL[-1][0])
res = m._analyse(real[-1], real[:-1], now_real)
wr = res.get("weekly_runway") or {}
check("H real rows: the ACTIVE account is measured across the 11:19 reset",
      "acct-lrob" in (wr.get("accounts_measured") or []),
      f"measured={wr.get('accounts_measured')} unmeasured={wr.get('accounts_unmeasured')}")
check("H real rows: the reset is reported for the three accounts that reset",
      {"acct-lrob", "acct-sov", "acct-sen"} <= set(wr.get("accounts_weekly_reset_in_window") or []),
      f"reset_in_window={wr.get('accounts_weekly_reset_in_window')}")
check("H real rows: runway ends before the next weekly reset -> budget_pressure",
      res["budget_pressure"] and runway_reason(res) and (wr.get("runway_h") or 999) < 45,
      f"runway_h={wr.get('runway_h')} burn={wr.get('burn_pts_per_h')} basis={wr.get('basis')}")

# K (panelwf7eb:K6): a reserve that is inactive throughout but whose 5h % climbs is flagged; the
# active account's own climb and a small inactive rise are not.
def acct5(email, h5, active=False):
    return {"email": email, "active": active, "h5": h5, "h5_reset_ms": MS(NOW + 3 * H),
            "d7": 20.0, "d7_reset_ms": MS(NOW + 100 * H), "state": "fresh", "updated_at_ms": MS(NOW)}
rows = [snap(NOW - 40 * timedelta(minutes=1), [acct5("act", 10.0, True), acct5("res", 8.0), acct5("calm", 5.0)]),
        snap(NOW - 10 * timedelta(minutes=1), [acct5("act", 30.0, True), acct5("res", 40.0), acct5("calm", 9.0)])]
res = run(rows, snap(NOW, [acct5("act", 40.0, True), acct5("res", 60.0), acct5("calm", 10.0)]))
drain = res.get("reserve_drain_accounts") or []
check("K RED: an inactive reserve rising 52 pts in 40 min is flagged and raises budget_pressure",
      drain == ["res"] and any("reserve res" in r for r in res["reasons"]), f"drain={drain} reasons={res['reasons']}")
check("K GREEN: the active account's climb and a 5-pt inactive rise are not flagged",
      "act" not in drain and "calm" not in drain, f"drain={drain}")
rows2 = [snap(NOW - 40 * timedelta(minutes=1), [acct5("act", 10.0), acct5("res", 8.0, True)]),
         snap(NOW - 10 * timedelta(minutes=1), [acct5("act", 12.0), acct5("res", 40.0, True)])]
res2 = run(rows2, snap(NOW, [acct5("act", 13.0, True), acct5("res", 60.0)]))
check("K GREEN: a reserve that was ACTIVE here earlier (autoswap moved off it) is not flagged",
      "res" not in (res2.get("reserve_drain_accounts") or []), f"drain={res2.get('reserve_drain_accounts')}")

# L (panel89b9:C2): a borrowed login the broker never measured (updated_at_ms 0, d7 0.0) adds
# nothing to the weekly pool, is reported stale, and is not counted as 5h headroom.
nm = acct("borrowed", 0.0, NOW, 30); nm["updated_at_ms"] = 0; nm["h5"] = 0.0
resL = run([], snap(NOW, [acct("x", 60.0, NOW, 48, active=True), nm]))
recL = next(r for r in resL["accounts"] if r["email"] == "borrowed")
wr = resL.get("weekly_runway") or {}
check("L RED: a never-measured account is stale and not counted in the weekly pool",
      recL["stale"] is True and recL.get("never_measured") is True and wr.get("pool_left_pts") == 40.0,
      f"stale={recL['stale']} pool={wr.get('pool_left_pts')}")

# M (panel715a:C2/C4): the 18:17 case, re-based on the 95% threshold (operator, 23 Dec 2026). Active at
# 74% 40 min ago, 92% now, window resets in 13 min: the 100% cap falls after the reset (no cap
# projection), but the broker swaps at 95% in ~7 min.
def acctM(email, h5, active=False, reset_min=13):
    return {"email": email, "active": active, "h5": h5, "h5_reset_ms": MS(NOW + reset_min * timedelta(minutes=1)),
            "d7": 36.0, "d7_reset_ms": MS(NOW + 100 * H), "state": "fresh", "updated_at_ms": MS(NOW)}
rowsM = [snap(NOW - 40 * timedelta(minutes=1), [acctM("act", 74.0, True), acctM("res", 0.0, False, 260)])]
resM = run(rowsM, snap(NOW, [acctM("act", 92.0, True), acctM("res", 0.0, False, 260)]))
recM = next(r for r in resM["accounts"] if r["email"] == "act")
check("M RED: the 95% swap is projected before the reset and raises budget_pressure, though no 100% cap is",
      recM.get("projected_5h_cap_in_min") is None and recM.get("projected_swap_in_min") is not None
      and recM["projected_swap_in_min"] < 30 and resM["budget_pressure"]
      and any("auto-swap threshold" in r for r in resM["reasons"]),
      f"swap={recM.get('projected_swap_in_min')} cap={recM.get('projected_5h_cap_in_min')} reasons={resM['reasons']}")
resM2 = run(rowsM, snap(NOW, [acctM("act", 76.0, True), acctM("res", 0.0, False, 260)]))
recM2 = next(r for r in resM2["accounts"] if r["email"] == "act")
check("M GREEN: a slow climb that reaches 95% only after the reset projects no swap",
      recM2.get("projected_swap_in_min") is None, f"swap={recM2.get('projected_swap_in_min')}")

# N (usage-429-prelude-display, outside-guard-bounces-broker-on-429*): since #982 GET /usage carries
# rate_limited_until_ms / retry_after_secs while the broker waits out a 429. They must reach the
# --json output and the human line, so no reader takes a live back-off for a frozen poller.
def acctN(email, until_ms, retry, active=True, measured=NOW - 31 * timedelta(minutes=1)):
    a = acct(email, 40.0, measured, 48, active=active, state="stale")
    a["rate_limited_until_ms"], a["retry_after_secs"] = until_ms, retry
    return a
snN = m._snapshot({"accounts": [{"email": "x", "is_active": True, "state": "stale", "updated_at_ms": MS(NOW),
                                 "rate_limited_until_ms": MS(NOW + H), "retry_after_secs": 3600}]}, NOW)
check("N RED: _snapshot carries rate_limited_until_ms and retry_after_secs from GET /usage",
      snN["accounts"][0].get("rate_limited_until_ms") == MS(NOW + H) and snN["accounts"][0].get("retry_after_secs") == 3600,
      f"snapshot account={snN['accounts'][0]}")
# 12 Oct 00:57 shape: Retry-After 3600, active measured 31 min ago, back-off 32 min ahead.
resN = run([], snap(NOW, [acctN("x", MS(NOW + 32 * timedelta(minutes=1)), 3600)]))
recN = resN["accounts"][0]
check("N RED: an account in a live 429 back-off reports it in --json (until, Retry-After, backoff_429)",
      recN.get("rate_limited_until_ms") == MS(NOW + 32 * timedelta(minutes=1)) and recN.get("retry_after_secs") == 3600
      and recN.get("backoff_429") is True and resN.get("backoff_accounts") == ["x"],
      f"rec={ {k: recN.get(k) for k in ('rate_limited_until_ms', 'retry_after_secs', 'backoff_429')} } "
      f"backoff_accounts={resN.get('backoff_accounts')}")
hN = m._human(resN, None)
check("N RED: the human line says '429 back-off until HH:MM, no restart'",
      f"429 back-off until {m._local(MS(NOW + 32 * timedelta(minutes=1)))}" in hN and "no restart" in hN, hN.splitlines()[0])
check("N GREEN: a back-off is not budget_pressure (only the documented thresholds set it)",
      not any("429" in r for r in resN["reasons"]), f"reasons={resN['reasons']}")
# 13 Oct 05:59 shape: Retry-After 0 (1228 of 1229 429s in broker.log), so the stamp is only 1-5 s past
# the 429 and is already 91 s in the past while the poller re-asks every 180 s. Still a back-off.
resN2 = run([], snap(NOW, [acctN("x", MS(NOW - 91 * timedelta(seconds=1)), 0)]))
check("N RED: a Retry-After 0 stamp 91 s past (re-polled every 3 min) is still a 429 back-off",
      resN2["accounts"][0].get("backoff_429") is True, f"backoff_429={resN2['accounts'][0].get('backoff_429')}")
resN3 = run([], snap(NOW, [acctN("x", MS(NOW - 20 * timedelta(minutes=1)), 0)]))
check("N GREEN: a stamp 20 min past (the poller stopped after a 429) is NOT a back-off",
      resN3["accounts"][0].get("backoff_429") is False and not resN3.get("backoff_accounts"),
      f"backoff_429={resN3['accounts'][0].get('backoff_429')}")
resN4 = run([], snap(NOW, [acctN("x", 0, 0)]))
check("N GREEN: rate_limited_until_ms 0 is no back-off", resN4["accounts"][0].get("backoff_429") is False,
      f"backoff_429={resN4['accounts'][0].get('backoff_429')}")
nmN = acctN("x", MS(NOW + 10 * timedelta(minutes=1)), 600); nmN["updated_at_ms"] = 0
resN5 = run([], snap(NOW, [nmN]))
check("N RED: a never-measured account in back-off reads 'unmeasured: 429 back-off until', not 'never measured'",
      "unmeasured: 429 back-off until" in resN5["accounts"][0]["trend"], f"trend={resN5['accounts'][0]['trend']}")
check("N RED: the back-off's time remaining is in --json (32 min = 1920 s) and the human line ('32m 0s left')",
      recN.get("rate_limited_remaining_s") == 1920 and "32m 0s left" in hN, f"remaining={recN.get('rate_limited_remaining_s')}")
check("N GREEN: a passed stamp has 0 s left and says the next poll re-asks",
      resN2["accounts"][0].get("rate_limited_remaining_s") == 0 and "next poll re-asks" in m._human(resN2, None),
      f"remaining={resN2['accounts'][0].get('rate_limited_remaining_s')}")

# X (usage-runway-counts-excluded-accounts, 31 Oct tick 11:14): the active account has ~1 h of
# weekly use left, and the only reserve with points is EXCLUDED from auto-failover. Its points
# made the runway read 14.6 h with pressure=False. Active x: 90 -> 98% in 2 h (4 pts/h), 2 pts
# left = 0.5 h runway, before its reset in 48 h. Excluded e: 30%, 70 pts, never a failover target.
def acctX(email, d7, measured, active=False, auto=True):
    a = acct(email, d7, measured, 48, active=active)
    a["auto_enabled"] = auto
    return a
rowsX = [snap(NOW - 2 * H, [acctX("x", 90.0, NOW - 2 * H, active=True), acctX("e", 30.0, NOW - 2 * H, auto=False)])]
resX = run(rowsX, snap(NOW, [acctX("x", 98.0, NOW, active=True), acctX("e", 30.0, NOW, auto=False)]))
wr = resX.get("weekly_runway") or {}
check("X RED: an inactive account excluded from auto-failover adds nothing to the weekly pool",
      wr.get("pool_left_pts") == 2.0 and wr.get("runway_h") == 0.5
      and wr.get("accounts_excluded_from_failover") == ["e"],
      f"pool={wr.get('pool_left_pts')} runway_h={wr.get('runway_h')} excluded={wr.get('accounts_excluded_from_failover')}")
check("X RED: with no failover target the runway and the headroom test raise budget_pressure",
      resX["budget_pressure"] and runway_reason(resX) and any("5h headroom" in r for r in resX["reasons"]),
      f"reasons={resX['reasons']}")
check("X RED: _snapshot carries auto_enabled from GET /usage (false stays false, missing reads true)",
      [r.get("auto_enabled") for r in m._snapshot({"accounts": [{"email": "a", "auto_enabled": False}, {"email": "b"}]},
                                              NOW)["accounts"]] == [False, True], "auto_enabled")
resX2 = run(rowsX, snap(NOW, [acctX("x", 98.0, NOW, active=True), acctX("e", 30.0, NOW, auto=True)]))
wr2 = resX2.get("weekly_runway") or {}
check("X GREEN: the same reserve with auto-failover ON is in the pool (72 pts, 18 h) and is 5h headroom",
      wr2.get("pool_left_pts") == 72.0 and wr2.get("runway_h") == 18.0
      and not any("5h headroom" in r for r in resX2["reasons"]),
      f"pool={wr2.get('pool_left_pts')} runway_h={wr2.get('runway_h')} reasons={resX2['reasons']}")
resX3 = run(rowsX, snap(NOW, [acctX("x", 98.0, NOW, active=True, auto=False), acctX("e", 30.0, NOW, auto=True)]))
check("X GREEN: an excluded account that is ACTIVE still counts (manual ACTIVATE)",
      (resX3.get("weekly_runway") or {}).get("pool_left_pts") == 72.0,
      f"pool={(resX3.get('weekly_runway') or {}).get('pool_left_pts')}")

# P (no-poll list, operator 10 Dec 2026): GET /usage marks an account the operator paused with nopoll /
# nopoll_until_ms / nopoll_reason. It reads PAUSED, never STALE, is not budget_pressure by itself, and its
# kept reading is not 5h headroom.
snP = m._snapshot({"accounts": [{"email": "p", "is_active": True, "state": "stale", "updated_at_ms": MS(NOW - 2 * H),
                                 "nopoll": True, "nopoll_until_ms": MS(NOW + H), "nopoll_reason": "429 storm"},
                                {"email": "q"}]}, NOW)
check("P RED: _snapshot carries nopoll, nopoll_until_ms and nopoll_reason (absent reads not paused)",
      snP["accounts"][0]["nopoll"] is True and snP["accounts"][0]["nopoll_until_ms"] == MS(NOW + H)
      and snP["accounts"][0]["nopoll_reason"] == "429 storm" and snP["accounts"][1]["nopoll"] is False,
      f"snapshot={snP['accounts']}")


def acctP(email, active=False, until=MS(NOW + H), reason="429 storm", measured=NOW - 2 * H, h5=10.0):
    a = acct(email, 40.0, measured, 48, active=active, state="stale")
    a.update(nopoll=True, nopoll_until_ms=until, nopoll_reason=reason, h5=h5)
    return a


resP = run([], snap(NOW, [acctP("p", active=True), acct("q", 40.0, NOW, 48)]))
recP = next(r for r in resP["accounts"] if r["email"] == "p")
hP = m._human(resP, None)
check("P RED: --json has nopoll / nopoll_until (HH:MM) / nopoll_reason, and nopoll_accounts",
      recP["nopoll"] is True and recP["nopoll_until"] == m._local(MS(NOW + H)) and recP["nopoll_reason"] == "429 storm"
      and resP.get("nopoll_accounts") == ["p"], f"rec={ {k: recP.get(k) for k in ('nopoll', 'nopoll_until', 'nopoll_reason')} }")
check("P RED: the human line says 'PAUSED (no-poll until HH:MM, 429 storm' and not STALE",
      f"PAUSED (no-poll until {m._local(MS(NOW + H))}, 429 storm" in hP.splitlines()[0]
      and "STALE" not in hP.splitlines()[0], hP.splitlines()[0])
check("P GREEN: a paused account is not in stale_accounts and raises no budget_pressure by itself",
      "p" not in resP["stale_accounts"] and not resP["budget_pressure"], f"stale={resP['stale_accounts']} reasons={resP['reasons']}")
resP2 = run([], snap(NOW, [acctP("p", active=True, until=None, reason=None)]))
check("P GREEN: until_ms null reads 'until removed' with no reason",
      "PAUSED (no-poll until removed;" in m._human(resP2, None) and resP2["accounts"][0]["nopoll_until"] == "removed",
      m._human(resP2, None).splitlines()[0])
hot = acct("x", 40.0, NOW, 48, active=True); hot["h5"] = 95.0
resP3 = run([], snap(NOW, [hot, acctP("p", h5=5.0)]))
check("P RED: a paused reserve's kept 5% reading is not 5h headroom (the broker's failover cannot pick it)",
      any("5h headroom" in r for r in resP3["reasons"]), f"reasons={resP3['reasons']}")
unp = acct("p", 40.0, NOW, 48); unp["h5"] = 5.0
resP4 = run([], snap(NOW, [hot, unp]))
check("P GREEN: the same reserve unpaused and fresh is 5h headroom",
      not any("5h headroom" in r for r in resP4["reasons"]), f"reasons={resP4['reasons']}")

# L (long-lived tokens, operator 23 Dec 2026): GET /usage `usage_unmeasurable` true. With no reading
# from its turns the account reads "usage unknown", never STALE or never-measured; with
# usage_source "stream" its weekly numbers are real and not STALE either; the token's days left
# are shown; a cap mark is UNUSABLE; and the weekly warning fires at 95% / allowed_warning.
LL_EXP = MS(NOW + 300 * 24 * H)


def broker_row(email, active=False, unmeasurable=True, source=None, status=None, d7=0.0, updated=0,
               exp=LL_EXP, capped=0, h5open=False):
    return {"email": email, "is_active": active, "state": "fresh" if source == "stream" else "stale",
            "five_hour": {"utilization": 0.0, "resets_at_ms": None, "open": h5open},
            "seven_day": {"utilization": d7, "resets_at_ms": MS(NOW + 48 * H), "open": source == "stream"},
            "updated_at_ms": updated, "usage_unmeasurable": unmeasurable, "usage_source": source,
            "usage_status": status, "token_expires_at_ms": exp, "capped_until_ms": capped}


snL = m._snapshot({"accounts": [broker_row("u", active=True), broker_row("r")]}, NOW)
resL = run([], snL)
recU = next(r for r in resL["accounts"] if r["email"] == "u")
hL = m._human(resL, None)
check("L RED: an unmeasurable account with no reading reads 'usage unknown', not STALE",
      recU["usage_unknown"] and not recU["stale"] and "usage unknown" in hL.splitlines()[0]
      and "STALE" not in hL.splitlines()[0], hL.splitlines()[0])
check("L RED: it is not in stale_accounts and is listed in usage_unknown_accounts",
      "u" not in resL["stale_accounts"] and resL["usage_unknown_accounts"] == ["u", "r"],
      f"stale={resL['stale_accounts']} unknown={resL.get('usage_unknown_accounts')}")
check("L RED: the long-lived token's days left are shown",
      recU["token_days_left"] == 300.0 and "long-lived token 300 days left" in hL.splitlines()[0], hL.splitlines()[0])
check("L GREEN: an unknown long-lived reserve keeps 'no account has headroom' from firing",
      not any("headroom" in r for r in resL["reasons"]), f"reasons={resL['reasons']}")
resL2 = run([], m._snapshot({"accounts": [broker_row("u", active=True), broker_row("r", exp=MS(NOW - H))]}, NOW))
check("L GREEN: an EXPIRED reserve reads TOKEN EXPIRED and is not that fallback",
      "TOKEN EXPIRED" in m._human(resL2, None) and any("headroom" in r for r in resL2["reasons"]),
      f"reasons={resL2['reasons']}")
snS = m._snapshot({"accounts": [broker_row("s", active=True, source="stream", status="allowed", d7=40.0,
                                           updated=MS(NOW - 3 * H))]}, NOW)
resS = run([], snS)
recS = resS["accounts"][0]
check("L RED: a 3 h-old stream reading is a real weekly number, not STALE",
      recS["seven_day_pct"] == 40.0 and not recS["stale"] and not recS["usage_unknown"]
      and "weekly from its own turns" in m._human(resS, None).splitlines()[0], m._human(resS, None).splitlines()[0])
check("L GREEN: 40% weekly raises no warning", not resS["budget_pressure"], f"reasons={resS['reasons']}")
resW = run([], m._snapshot({"accounts": [broker_row("s", active=True, source="stream", status="allowed",
                                                    d7=95.0, updated=MS(NOW))]}, NOW))
check("L RED: at 95% weekly the warning says usage is maxing out shortly",
      any("maxing out shortly" in r for r in resW["reasons"]), f"reasons={resW['reasons']}")
resW2 = run([], m._snapshot({"accounts": [broker_row("s", active=True, source="stream", status="allowed_warning",
                                                     d7=80.0, updated=MS(NOW))]}, NOW))
check("L RED: allowed_warning raises the warning below 95% too",
      any("maxing out shortly" in r and "allowed_warning" in r for r in resW2["reasons"]), f"reasons={resW2['reasons']}")
resC = run([], m._snapshot({"accounts": [broker_row("c", active=True, capped=MS(NOW + 2 * H))]}, NOW))
check("L RED: a cap-marked active account is UNUSABLE and says until when",
      resC["accounts"][0]["unusable"] and "CAPPED until" in m._human(resC, None)
      and any("capped until" in r for r in resC["reasons"]), f"reasons={resC['reasons']}")
resB = run([], m._snapshot({"accounts": [broker_row("b", active=True, unmeasurable=False, exp=None,
                                                    d7=30.0, updated=MS(NOW))]}, NOW))
check("L GREEN: a browser-measured row is unchanged (no token line, no unknown flag)",
      "days left" not in m._human(resB, None) and not resB["accounts"][0]["usage_unknown"],
      m._human(resB, None).splitlines()[0])

print(f"selftest: {'PASS' if not fails else 'FAIL'} ({checks - fails}/{checks})")
sys.exit(1 if fails else 0)
