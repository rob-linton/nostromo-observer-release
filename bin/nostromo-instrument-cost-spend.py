#!/usr/bin/env python3
"""nostromo-instrument-cost-spend — a RUNNING account-wide AWS spend gate.

Built 2026-09-08 (adversary panel wi2l9vnxd): the operator's standing directive
"keep an eye on billing, let me know if it goes through the roof" had NO wired
mechanical check — four cost gates existed in bin/ but nothing ran them, and the
operator-facing spend figure was narrated (~$388/mo), never measured, while the
real account run-rate is ~$8000/mo. This instrument closes that: it MEASURES
account-wide spend via Cost Explorer every tick (nostromo-rollup.py runs it) and
goes RED only on a genuine spike, so a runaway paid run is caught within one tick.

Contract (matches the other instruments):
  - Prints `checked=<n>` (non-vacuity: n = days of CE data seen; 0 => VACUOUS).
  - Prints `cost-spend: <verdict>` for the rollup to parse.
  - Exit 0 = OK (run-rate under the spike threshold; a fresh orphan sweep exists),
    1 = RED (spend spike over threshold, OR no fresh account-wide sweep artifact),
    2 = CHECK_BROKEN (Cost Explorer unreachable — LOUD, never a silent green:
        a gate that cannot measure must not attest "fine").

Thresholds (env-overridable): SPIKE_USD_PER_DAY (default 450 — well above the
~$267/day baseline, so it fires on "through the roof", not on noise);
SWEEP_MAX_AGE_H (default 48 — a stale/absent orphan sweep is itself RED, because
absence of a sweep is not proof of no orphans).
"""
import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json, os, subprocess, sys, glob, time, datetime

ROOT = os.environ.get("NOSTROMO_CONTROLLER_REPO") or os.path.join(
    os.path.expanduser("~"), "src", "nostromo-observer")
ORCH = os.path.join(ROOT, "reports", "orchestrator")
SPIKE = float(os.environ.get("SPIKE_USD_PER_DAY", "450"))
SWEEP_MAX_AGE_H = float(os.environ.get("SWEEP_MAX_AGE_H", "48"))


def _ce_last_7d():
    """Return (days_seen, total_usd) from account-wide Cost Explorer, or (0, None) on failure."""
    end = datetime.date.today().isoformat()
    start = (datetime.date.today() - datetime.timedelta(days=7)).isoformat()
    try:
        p = subprocess.run(
            ["aws", "ce", "get-cost-and-usage",
             "--time-period", f"Start={start},End={end}",
             "--granularity", "DAILY", "--metrics", "UnblendedCost"],
            capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return (0, None)
        d = json.loads(p.stdout)
        rows = d.get("ResultsByTime", [])
        total = sum(float(r["Total"]["UnblendedCost"]["Amount"]) for r in rows)
        return (len(rows), total)
    except Exception:
        return (0, None)


def _fresh_sweep():
    """Return (sweep_dict, age_h) for the newest aws-orphan-sweep-*.json, or (None, None)."""
    arts = sorted(glob.glob(os.path.join(ORCH, "aws-orphan-sweep-*.json")))
    if not arts:
        return (None, None)
    newest = arts[-1]
    age_h = (time.time() - os.path.getmtime(newest)) / 3600.0
    try:
        return (json.load(open(newest)), age_h)
    except Exception:
        return (None, age_h)


def main():
    days, total = _ce_last_7d()
    if days == 0 or total is None:
        print("checked=0")
        print("cost-spend: CHECK_BROKEN — Cost Explorer unreachable (aws not auth'd / ce disabled). "
              "Absence of a spend read is NOT proof spend is fine; wire AWS creds or investigate.",
              file=sys.stderr)
        sys.exit(2)
    per_day = total / days
    run_rate_mo = per_day * 30
    sweep, age_h = _fresh_sweep()
    orphans = len((sweep or {}).get("orphans_flagged", []))
    sweep_ok = sweep is not None and age_h is not None and age_h <= SWEEP_MAX_AGE_H

    print(f"checked={days}")
    picture = (f"account-wide 7d=${total:.2f} (~${per_day:.0f}/day, ~${run_rate_mo:.0f}/mo run-rate); "
               f"orphans_flagged={orphans} (operator-gated); "
               f"sweep_age={age_h:.1f}h" if age_h is not None else
               f"account-wide 7d=${total:.2f} (~${per_day:.0f}/day, ~${run_rate_mo:.0f}/mo); NO sweep artifact")

    if per_day > SPIKE:
        print(f"cost-spend: RED — SPIKE ${per_day:.0f}/day > ${SPIKE:.0f}/day threshold. {picture}",
              file=sys.stderr)
        sys.exit(1)
    if not sweep_ok:
        print(f"cost-spend: RED — no fresh account-wide orphan sweep (<= {SWEEP_MAX_AGE_H}h). "
              f"Absence is not proof of no orphans. {picture}", file=sys.stderr)
        sys.exit(1)
    print(f"cost-spend: OK — ${per_day:.0f}/day under ${SPIKE:.0f}/day threshold; fresh sweep ({orphans} "
          f"operator-gated orphans). {picture}")
    sys.exit(0)


if __name__ == "__main__":
    main()
