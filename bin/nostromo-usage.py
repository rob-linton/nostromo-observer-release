#!/usr/bin/env python3
"""nostromo-usage — measure every Claude account's usage NOW, record it, and show the trend.

A MEASUREMENT HELPER for the XO, not a floor gate (it is deliberately NOT wired into
bin/nostromo-floor.py). It exists because of two adversary-panel findings (wf_aba10f2a-2e0,
2026-09-23):

  L1F3  The harness-summary's `attention.usage` was CARRIED between ticks instead of measured.
        Five pushes (19:23-20:26) all said five_hour_pct=1 while nobody re-read /usage; the
        first re-measure, one minute after the last push, read 41%.
  L1F5  The failover RESERVE was presented as headroom while it was itself burning (operator1
        5h went 4 -> 8 -> 16 -> 21 -> 30% in an hour, all while inactive), a third account at
        weekly 100% was never called unusable, and the active account's weekly rise 59 -> 71%
        never reached budget_pressure.

So every run: GET the broker's /usage, print one line per account (active AND inactive
reserves), append a snapshot to usage-trend.jsonl, and compare with earlier snapshots to give
each account's delta and, where its 5h % is rising, a projected 5h-cap time.

USAGE
    bin/nostromo-usage.py              human lines (one per account) + trend
    bin/nostromo-usage.py --json       JSON for harness-summary `attention.usage`:
                                       {ts, accounts:[...], active, budget_pressure, reasons, ...}
    bin/nostromo-usage.py --no-record  measure and print, but do not append a snapshot

INPUTS
    broker   $OBSERVER_TERM_BROKER_URL, else http://127.0.0.1:8910   (GET /usage)
    token    $NOSTROMO_REVIEW_OBSERVER_TERM_DIR/token, else ~/.observer-term-review/token  (bearer)
    trend    $NOSTROMO_REPORTS_DIR/usage-trend.jsonl, else <repo>/reports/orchestrator/usage-trend.jsonl

THRESHOLDS (the whole definition of budget_pressure; nothing else sets it)
    CAP_SOON_MIN      = 30   budget_pressure if the ACTIVE account's projected 5h cap is under
                             30 minutes away (and before its 5h window resets).
    WEEKLY_HIGH_PCT   = 85   budget_pressure if EVERY account with 5h headroom has weekly >= 85%
                             (or no account has 5h headroom at all): failover has nowhere to go.
    SWAP_THRESHOLD_PCT = 95  the broker's auto-failover threshold (broker/src/usage.rs
                             swap_threshold_pct; 95 since the operator's 23 Dec 2026 order). `projected_swap_in_min` is the time until the
                             ACTIVE account reaches it, which is when the broker swaps the active
                             login, possibly onto a borrowed one (panel715a:C2/C4: the gates timed
                             the 100% cap and missed the 90% swap). budget_pressure if the swap is
                             projected within CAP_SOON_MIN, or the active account is already at it.
    HEADROOM_5H_MAX   = 90   an account "has 5h headroom" when its 5h % is below 90 and its
                             weekly % is below 100.
    UNUSABLE          5h >= 100 or weekly >= 100, or state needs_login (its token can neither be
                             used nor refreshed, e.g. an expired borrowed account) -> the account is
                             marked UNUSABLE and never counts as 5h headroom; an UNUSABLE ACTIVE
                             account is budget_pressure on its own (panel355c:K0).
    MIN_BASELINE_MIN  = 5    the projection's rate uses the newest earlier snapshot at least 5
                             minutes old in the SAME 5h window (so two runs a second apart do not
                             produce a rate from noise); the printed delta is always against the
                             immediately previous snapshot.
    STALE_MIN         = 15   an account whose broker measurement (`updated_at_ms`) is older than
                             15 minutes is flagged STALE: the broker's number is not current.
    BACKOFF_GRACE_MIN = 5    429 BACK-OFF (#982; usage-429-prelude-display). GET /usage gives each
                             account `rate_limited_until_ms` / `retry_after_secs`; non-zero means its
                             last poll answered 429 and the broker waits out Retry-After itself. The
                             account is `backoff_429` while that stamp is ahead OR passed under 5 min
                             ago: 1228 of 1229 429s in broker.log carried Retry-After 0, so the stamp
                             sits 1-5 s past the 429 and is already history for most of the 180 s poll
                             interval (13 Oct 05:59: 91 s past). Older than that, the poller stopped
                             after a 429. A back-off is reported (unmeasured, no restart: a restart
                             cannot fix a 429), never budget_pressure.
    NO-POLL           (operator, 10 Dec 2026) GET /usage `nopoll` true: the account is on the operator's
                             no-poll list (bin/nostromo-usage-nopoll.py; usage-nopoll.json). The broker
                             is not polling it on purpose, so it reads "PAUSED (no-poll until HH:MM,
                             reason)", is left out of stale_accounts (listed in nopoll_accounts), is
                             never FROZEN for the watchdog or the tick prelude, and is never
                             budget_pressure by itself. Its last reading is not 5h headroom.
    WEEKLY RUNWAY     (adversary panel wf_8b4b380d-fc0 C8: the HOLD-AT-6 ruling rested on a one-off
                             "~18-23 fleet-hours" figure that nothing ever re-measured; the real burn
                             was 2.5-3x higher.) Every run computes `weekly_runway`: the weekly points
                             left across every logged-in account (100 - weekly %), divided by the
                             fleet's measured weekly burn, i.e. each account's weekly rise over the
                             last RUNWAY_WINDOW_H = 3 h of snapshots (at least RUNWAY_MIN_SPAN_MIN =
                             30 min of span, same weekly window). budget_pressure when that runway
                             ends before the next weekly reset of any logged-in account: the fleet
                             would run out of weekly quota with none coming back.
                             A weekly reset inside the window (the reset stamp moving, OR the weekly %
                             falling by >= WEEKLY_RESET_DROP_PTS = 20 points, or from >= 30% to <= 5%)
                             starts a new week: the rise is summed over consecutive readings on each
                             side of it, never across it (panel wf_0139ed28-138 C8 — at the
                             2026-09-24 11:19 reset the stamp moved < 1 s, the active account was
                             dropped from the burn, and the runway read 72.9 h instead of ~40 h).
    EXCLUDED ACCOUNTS (usage-runway-counts-excluded-accounts, 31 Oct): an INACTIVE account the
                             operator excluded from auto-failover (GET /usage `auto_enabled` false,
                             the ACCOUNTS panel's `excluded_from_auto`) is not a failover target, so
                             its weekly points, its weekly reset and its 5h headroom are left out of
                             the runway pool and the budget_pressure headroom test (listed under
                             `weekly_runway.accounts_excluded_from_failover`). Its measured burn
                             still counts (a conservative floor). The ACTIVE account always counts.

    LONG-LIVED        (operator, 23 Dec 2026) GET /usage `usage_unmeasurable` true: the account runs on
                             its long-lived (inference-only) token, which cannot read the usage
                             endpoint. With `usage_source` "stream" its WEEKLY numbers come from its own
                             turns (a rate_limit_event, kept until its weekly reset): shown "weekly from
                             its turns", never STALE. Without a reading it reads "usage unknown", never
                             STALE or never-measured, is not counted as headroom, and its presence as an
                             unexpired, unmarked reserve keeps "no account has headroom" from firing
                             (the broker's cap-driven fallback can still move onto it).
                             `token_expires_at_ms` -> "token N days left" (TOKEN EXPIRED when past);
                             `capped_until_ms` ahead -> CAPPED until HH:MM and UNUSABLE.
    WEEKLY WARNING    budget_pressure when the ACTIVE account's weekly % is at or over
                             SWAP_THRESHOLD_PCT, or its turns report status allowed_warning: "usage
                             maxing out shortly" (the broker swaps at the threshold).

EXIT  0 measured; 1 could not measure (one clear line, never a traceback). Never raises.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import json
import os
import pathlib
import sys
import urllib.request
from datetime import datetime, timezone

CAP_SOON_MIN = 30
SWAP_THRESHOLD_PCT = 95.0
WEEKLY_HIGH_PCT = 85.0
HEADROOM_5H_MAX = 90.0
MIN_BASELINE_MIN = 5.0
STALE_MIN = 15.0
BACKOFF_GRACE_MIN = 5.0
RESERVE_DRAIN_PTS = 10.0       # an INACTIVE account whose 5h % rose this much ...
RESERVE_DRAIN_MIN = 15.0       # ... over at least this many minutes, in one 5h window, is being
                               # spent by another consumer (panelwf7eb:K6)
RUNWAY_WINDOW_H = 3.0
RUNWAY_MIN_SPAN_MIN = 30.0
WEEKLY_RESET_DROP_PTS = 20.0   # a weekly % fall this large between readings is a reset
WEEKLY_RESET_FROM_PCT = 30.0   # ... as is a fall from at least this ...
WEEKLY_RESET_TO_PCT = 5.0      # ... to at most this


def _reports_dir() -> pathlib.Path:
    env = os.environ.get("NOSTROMO_REPORTS_DIR")
    if env:
        return pathlib.Path(env)
    return pathlib.Path(__file__).resolve().parent.parent / "reports" / "orchestrator"


def _token() -> str:
    base = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or os.path.expanduser("~/.observer-term-review")
    return pathlib.Path(base, "token").read_text().strip()


def _fetch() -> dict:
    url = (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/") + "/usage"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + _token()})
    with urllib.request.urlopen(req, timeout=8) as r:  # noqa: S310 — loopback broker
        return json.loads(r.read().decode("utf-8"))


def _num(v):
    try:
        return None if v is None or isinstance(v, bool) else float(v)
    except Exception:
        return None


def _local(ms) -> str:
    if not ms:
        return "?"
    try:
        return datetime.fromtimestamp(float(ms) / 1000.0).astimezone().strftime("%H:%M")
    except Exception:
        return "?"


def _snapshot(usage: dict, now: datetime) -> dict:
    accts = []
    for a in usage.get("accounts") or []:
        if not isinstance(a, dict):
            continue
        fh = a.get("five_hour") or {}
        sd = a.get("seven_day") or {}
        accts.append({
            "email": a.get("email") or a.get("label") or a.get("account_key") or "?",
            "active": bool(a.get("is_active")),
            "h5": _num(fh.get("utilization")),
            "h5_reset_ms": fh.get("resets_at_ms"),
            # False when the endpoint answered null: no 5h window is open (broker #2026-11-08).
            "h5_open": fh.get("open", True) is not False,
            "d7": _num(sd.get("utilization")),
            "d7_reset_ms": sd.get("resets_at_ms"),
            "state": a.get("state"),
            "updated_at_ms": a.get("updated_at_ms"),
            "rate_limited_until_ms": a.get("rate_limited_until_ms") or 0,
            "retry_after_secs": a.get("retry_after_secs") or 0,
            # False when the operator excluded it from auto-failover (excluded_from_auto).
            "auto_enabled": a.get("auto_enabled", True) is not False,
            # The operator's no-poll list (usage-nopoll.json, 10 Dec 2026): the broker is not
            # polling this account on purpose; until_ms None = until removed.
            "nopoll": a.get("nopoll") is True,
            "nopoll_until_ms": a.get("nopoll_until_ms"),
            "nopoll_reason": a.get("nopoll_reason"),
            # Long-lived tokens (operator, 23 Dec 2026).
            "usage_unmeasurable": a.get("usage_unmeasurable") is True,
            "usage_source": a.get("usage_source"),
            "usage_status": a.get("usage_status"),
            "token_expires_at_ms": a.get("token_expires_at_ms"),
            "capped_until_ms": a.get("capped_until_ms") or 0,
        })
    return {"ts": now.isoformat(timespec="seconds"), "source": "broker /usage",
            "autoswap": usage.get("autoswap"), "accounts": accts}


def _read_trend(path: pathlib.Path) -> list:
    rows = []
    try:
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if isinstance(r, dict) and isinstance(r.get("accounts"), list):
                rows.append(r)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    return rows


def _parse_ts(s):
    try:
        dt = datetime.fromisoformat(str(s))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _prior(rows: list, email: str):
    """[(ts, account-dict)] for this account, newest first."""
    out = []
    for r in reversed(rows):
        ts = _parse_ts(r.get("ts"))
        if ts is None:
            continue
        for a in r.get("accounts") or []:
            if isinstance(a, dict) and a.get("email") == email:
                out.append((ts, a))
                break
    return out


def _same_window(a, b) -> bool:
    """Same 5h window when the reset stamps agree within 2 minutes (the broker's reset stamp
    jitters by a few hundred ms between polls)."""
    ra, rb = a.get("h5_reset_ms"), b.get("h5_reset_ms")
    if not ra and not rb:
        return True           # no 5h window open at either reading (an idle account)
    try:
        return abs(float(ra) - float(rb)) < 120_000
    except Exception:
        return False


def _same_week(a, b) -> bool:
    ra, rb = _num(a.get("d7_reset_ms")), _num(b.get("d7_reset_ms"))
    if ra is None or rb is None:
        return ra is None and rb is None
    return abs(ra - rb) < 120_000


def _week_boundary(newer, older) -> bool:
    """Does a weekly reset lie between two consecutive readings of one account?

    The reset stamp moving (`not _same_week`) is one sign. It is not enough (adversary panel
    wf_0139ed28-138 C8, panelwf0139:C8): at the 2026-09-24 11:19 reset every account's weekly %
    fell to 0 while its `d7_reset_ms` moved by under a second, well inside _same_week's 120 s
    tolerance, so pre- and post-reset readings were taken as one week. The rise across them was
    negative, the account was dropped from the burn (even the ACTIVE one) while its full 100
    points joined the pool, and the runway jumped from 11.4 h to 72.9 h. So a sharp fall in the
    weekly % is a boundary too: a drop of WEEKLY_RESET_DROP_PTS or more, or from at least
    WEEKLY_RESET_FROM_PCT down to WEEKLY_RESET_TO_PCT or below. Usage only rises within a week."""
    if not _same_week(newer, older):
        return True
    n, o = _num(newer.get("d7")), _num(older.get("d7"))
    if n is None or o is None:
        return False
    return (o - n) >= WEEKLY_RESET_DROP_PTS or (o >= WEEKLY_RESET_FROM_PCT and n <= WEEKLY_RESET_TO_PCT)


def _failover_target(a: dict) -> bool:
    """Can the fleet's quota come from this account? The active one, or a reserve auto-failover
    may swap to. An inactive account excluded from auto-failover is neither (31 Oct: an excluded
    reserve's weekly points read as 14.6 h runway while the active account had ~1 h left)."""
    return bool(a.get("active")) or a.get("auto_enabled", True) is not False


def _weekly_runway(snap: dict, rows: list, now: datetime) -> dict:
    """Weekly points left across logged-in accounts, the fleet's measured weekly burn, and how
    long the pool lasts at that burn. Accounts that need a login are not part of the pool.

    An account's burn is the sum of its weekly rises between CONSECUTIVE readings in the last
    RUNWAY_WINDOW_H, over the summed time between them, skipping every pair that straddles a
    weekly reset (_week_boundary). So a reset inside the window ends the pre-reset week there
    and starts a new one, instead of either faking a negative rise that drops the account (the
    panelwf0139:C8 defect) or discarding the account's measured burn on either side of it."""
    now_ms = now.timestamp() * 1000.0
    pool, burn, spans, resets, measured = 0.0, 0.0, [], [], []
    reset_in_window, unmeasured, excluded = [], [], []
    for a in snap["accounts"]:
        if a.get("state") == "needs_login" or a.get("d7") is None:
            continue
        target = _failover_target(a)
        if not target:
            excluded.append(a["email"])
        if not _num(a.get("updated_at_ms")):
            # Never measured by this broker (a borrowed login reports updated_at_ms 0 and d7 0.0):
            # its "0%" is not a reading, so it adds nothing to the pool (panel89b9:C2).
            unmeasured.append(a["email"])
            continue
        d7 = float(a["d7"])
        reset = _num(a.get("d7_reset_ms"))
        if target:
            pool += max(0.0, 100.0 - d7)
            if reset is not None and reset > now_ms:
                resets.append((reset, a["email"]))
        # Time is the broker's MEASUREMENT time (updated_at_ms), not the snapshot time: a
        # snapshot taken while the poller was frozen repeats an old reading, and dating it by
        # the snapshot would fake a steep burn (2026-09-24: /usage froze 04:29-07:07).
        cur_ms = _num(a.get("updated_at_ms")) or now_ms
        readings = {cur_ms: a}
        for ts, p in _prior(rows, a["email"]):
            p_ms = _num(p.get("updated_at_ms")) or ts.timestamp() * 1000.0
            age_min = (cur_ms - p_ms) / 60000.0
            if age_min <= 0 or age_min > RUNWAY_WINDOW_H * 60.0 or p.get("d7") is None:
                continue
            readings.setdefault(p_ms, p)             # one reading per measurement time
        seq = [readings[k] for k in sorted(readings)]
        stamps = sorted(readings)
        rise, span, crossed = 0.0, 0.0, False
        for i in range(1, len(seq)):
            older, newer = seq[i - 1], seq[i]
            if _week_boundary(newer, older):
                crossed = True
                continue
            rise += float(newer["d7"]) - float(older["d7"])
            span += (stamps[i] - stamps[i - 1]) / 60000.0
        if crossed:
            reset_in_window.append(a["email"])
        if span < RUNWAY_MIN_SPAN_MIN:
            unmeasured.append(a["email"])
            continue
        if rise < 0:
            unmeasured.append(a["email"])
            continue
        burn += rise / (span / 60.0)
        spans.append(span)
        measured.append(a["email"])
    out = {"pool_left_pts": round(pool, 1), "burn_pts_per_h": None, "runway_h": None,
           "runway_ends_local": None, "next_weekly_reset_local": None,
           "next_weekly_reset_account": None, "hours_to_next_weekly_reset": None,
           "accounts_measured": measured, "accounts_unmeasured": unmeasured,
           "accounts_weekly_reset_in_window": reset_in_window,
           "accounts_excluded_from_failover": excluded,
           "window_min": round(min(spans)) if spans else None}
    if resets:
        r_ms, r_acct = min(resets)
        out["next_weekly_reset_local"] = datetime.fromtimestamp(r_ms / 1000.0).astimezone().strftime("%a %d %H:%M")
        out["next_weekly_reset_account"] = r_acct
        out["hours_to_next_weekly_reset"] = round((r_ms - now_ms) / 3_600_000.0, 1)
    if not spans:
        out["basis"] = (f"no account has {RUNWAY_MIN_SPAN_MIN:g}+ min of same-week history in the "
                        f"last {RUNWAY_WINDOW_H:g} h; runway not claimed")
        return out
    out["burn_pts_per_h"] = round(burn, 1)
    if burn <= 0:
        out["basis"] = "no weekly rise measured in the window; runway not bounded by this data"
        return out
    runway_h = pool / burn
    out["runway_h"] = round(runway_h, 1)
    out["runway_ends_local"] = datetime.fromtimestamp((now_ms + runway_h * 3_600_000.0) / 1000.0).astimezone().strftime("%a %d %H:%M")
    out["basis"] = (f"{pool:g} weekly pts left / {burn:.1f} pts/h measured over "
                    f"{round(min(spans))}-{round(max(spans))} min on {len(spans)} account(s)")
    if reset_in_window:
        out["basis"] += (f"; weekly reset inside the window for {len(reset_in_window)} account(s), "
                         "readings across it excluded")
    if unmeasured:
        out["basis"] += f"; {len(unmeasured)} account(s) unmeasured (burn is a floor)"
    if excluded:
        out["basis"] += f"; {len(excluded)} account(s) excluded from auto-failover left out of the pool"
    return out


def _analyse(snap: dict, rows: list, now: datetime) -> dict:
    now_ms = now.timestamp() * 1000.0
    out_accts, reasons = [], []
    for a in snap["accounts"]:
        h5, d7 = a["h5"], a["d7"]
        prior = _prior(rows, a["email"])
        rec = {
            "email": a["email"], "active": a["active"], "state": a["state"],
            "five_hour_pct": h5, "five_hour_resets_local": _local(a["h5_reset_ms"]),
            "five_hour_open": a.get("h5_open", True),
            "seven_day_pct": d7, "seven_day_resets_local": _local(a["d7_reset_ms"]),
            "auto_enabled": a.get("auto_enabled", True) is not False,
            "unusable": bool((h5 is not None and h5 >= 100) or (d7 is not None and d7 >= 100)
                             or a.get("state") == "needs_login"),
            "measured_age_min": None, "stale": False,
            "delta_5h_pct": None, "delta_7d_pct": None, "delta_min": None,
            "rate_5h_pct_per_h": None, "projected_5h_cap_local": None,
            "projected_5h_cap_in_min": None, "projected_swap_in_min": None,
            "projected_swap_local": None, "trend": "no earlier snapshot",
        }
        until = _num(a.get("rate_limited_until_ms")) or 0.0
        rec["rate_limited_until_ms"] = a.get("rate_limited_until_ms") or 0
        rec["retry_after_secs"] = a.get("retry_after_secs") or 0
        rec["rate_limited_until_local"] = _local(until) if until else None
        rec["backoff_429"] = bool(until and until > now_ms - BACKOFF_GRACE_MIN * 60000.0)
        # seconds the broker still waits before it re-polls; 0 once the stamp has passed (the next poll re-asks)
        rec["rate_limited_remaining_s"] = max(0, round((until - now_ms) / 1000.0)) if until else 0
        if not _num(a.get("updated_at_ms")):
            # Never measured (panel89b9:C2): report it as stale, and never as headroom below.
            rec["stale"] = True
            rec["never_measured"] = True
            rec["trend"] = "never measured by this broker"
        if a.get("updated_at_ms"):
            try:
                age = (now_ms - float(a["updated_at_ms"])) / 60000.0
                rec["measured_age_min"] = round(age, 1)
                rec["stale"] = age > STALE_MIN
            except Exception:
                pass
        if prior:
            pts, pa = prior[0]
            dmin = (now - pts).total_seconds() / 60.0
            rec["delta_min"] = round(dmin, 1)
            if h5 is not None and pa.get("h5") is not None:
                rec["delta_5h_pct"] = round(h5 - float(pa["h5"]), 1)
            if d7 is not None and pa.get("d7") is not None:
                rec["delta_7d_pct"] = round(d7 - float(pa["d7"]), 1)
            rec["trend"] = ("5h window reset since last snapshot"
                            if not _same_window(a, pa) else "measured")
            # Rate: the newest earlier snapshot >= MIN_BASELINE_MIN old in the same window.
            base = next(((t, p) for t, p in prior
                         if (now - t).total_seconds() / 60.0 >= MIN_BASELINE_MIN
                         and _same_window(a, p) and p.get("h5") is not None), None)
            if base is None and _same_window(a, pa) and pa.get("h5") is not None and dmin > 0:
                base = (pts, pa)
            if base is not None and h5 is not None:
                bmin = (now - base[0]).total_seconds() / 60.0
                rise = h5 - float(base[1]["h5"])

                if bmin > 0:
                    rate_min = rise / bmin
                    rec["rate_5h_pct_per_h"] = round(rate_min * 60.0, 1)
                    reset_ms0 = _num(a["h5_reset_ms"])
                    if rate_min > 0 and h5 < SWAP_THRESHOLD_PCT:
                        to_swap = (SWAP_THRESHOLD_PCT - h5) / rate_min
                        swap_ms = now_ms + to_swap * 60000.0
                        if reset_ms0 is None or swap_ms < reset_ms0:
                            rec["projected_swap_in_min"] = round(to_swap)
                            rec["projected_swap_local"] = _local(swap_ms)
                    elif h5 >= SWAP_THRESHOLD_PCT and h5 < 100:
                        rec["projected_swap_in_min"] = 0
                    if rate_min > 0 and h5 < 100:
                        to_cap = (100.0 - h5) / rate_min
                        cap_ms = now_ms + to_cap * 60000.0
                        reset_ms = _num(a["h5_reset_ms"])
                        if reset_ms is not None and cap_ms >= reset_ms:
                            rec["trend"] = "rising, but the 5h window resets before the cap"
                        else:
                            rec["projected_5h_cap_in_min"] = round(to_cap)
                            rec["projected_5h_cap_local"] = _local(cap_ms)
        # Reserve drain (panelwf7eb:K6): inactive now and in EVERY earlier reading of this 5h
        # window, yet its 5h % rose: another ship or login is spending it. Measured from the
        # oldest reading of the window, not the rate baseline.
        if prior and not a["active"] and h5 is not None:
            span = []
            for t, p in prior:  # newest first
                if not _same_window(a, p) or p.get("h5") is None:
                    break
                span.append((t, p))
            if span and not any(p.get("active") for _, p in span):
                t0, p0 = span[-1]
                over = (now - t0).total_seconds() / 60.0
                rise0 = h5 - float(p0["h5"])
                if over >= RESERVE_DRAIN_MIN and rise0 >= RESERVE_DRAIN_PTS:
                    rec["reserve_drain"] = {"rise_pts": round(rise0, 1), "over_min": round(over)}
        if rec["backoff_429"]:
            # usage-429-prelude-display: a live 429 back-off, not a frozen poller or an unmeasured login.
            rec["trend"] = (f"unmeasured: 429 back-off until {rec['rate_limited_until_local']} "
                            f"(Retry-After {rec['retry_after_secs']}s; the broker re-polls itself, no restart)")
        # The operator's no-poll list: an operator-chosen pause, never stale/FROZEN and never
        # budget_pressure by itself. Its numbers are the last reading, so it is not 5h headroom
        # (the broker's failover never picks its Stale row either).
        rec["nopoll"] = a.get("nopoll") is True
        rec["nopoll_until_ms"] = a.get("nopoll_until_ms") if rec["nopoll"] else None
        rec["nopoll_until"] = (_local(rec["nopoll_until_ms"]) if rec["nopoll_until_ms"] else
                               ("removed" if rec["nopoll"] else None))
        rec["nopoll_reason"] = a.get("nopoll_reason") if rec["nopoll"] else None
        if rec["nopoll"]:
            rec["trend"] = "paused (no-poll) " + _nopoll_words(rec)
        # Long-lived tokens (operator, 23 Dec 2026).
        rec["usage_unmeasurable"] = a.get("usage_unmeasurable") is True
        rec["usage_source"] = a.get("usage_source")
        rec["usage_status"] = a.get("usage_status")
        rec["usage_unknown"] = rec["usage_unmeasurable"] and rec["usage_source"] != "stream"
        if rec["usage_unmeasurable"]:
            # Not a frozen poller and not a stale reading: the poller cannot ask for it.
            rec["stale"] = False
            rec.pop("never_measured", None)
            if rec["usage_unknown"]:
                rec["seven_day_pct"] = None
                rec["five_hour_pct"] = None
                rec["trend"] = "usage unknown (long-lived token: no usage scope; no reading from its turns yet)"
            else:
                rec["trend"] = (f"weekly from its own turns (read {_local(a.get('updated_at_ms'))}"
                                + (f", {rec['usage_status']}" if rec["usage_status"] else "") + ")")
        exp = _num(a.get("token_expires_at_ms"))
        rec["token_expires_at_ms"] = a.get("token_expires_at_ms")
        rec["token_days_left"] = None if exp is None else round((exp - now_ms) / 86_400_000.0, 1)
        rec["token_expired"] = exp is not None and exp <= now_ms
        cap = _num(a.get("capped_until_ms")) or 0.0
        rec["capped_until_ms"] = a.get("capped_until_ms") or 0
        rec["capped_until_local"] = _local(cap) if cap > now_ms else None
        if cap > now_ms:
            rec["unusable"] = True
        out_accts.append(rec)

    active = next((r for r in out_accts if r["active"]), None)
    if active is None:
        reasons.append("no account is marked active in /usage")
    elif active["unusable"]:
        reasons.append(f"active {active['email']} is AT its cap (5h {_fmt(active['five_hour_pct'])}, "
                       f"7d {_fmt(active['seven_day_pct'])}"
                       + (f", capped until {active['capped_until_local']}" if active.get("capped_until_local") else "")
                       + ")")
    elif ((active["seven_day_pct"] is not None and active["seven_day_pct"] >= SWAP_THRESHOLD_PCT)
          or active.get("usage_status") == "allowed_warning"):
        reasons.append(f"active {active['email']} weekly at {_fmt(active['seven_day_pct'])}"
                       + (f" ({active['usage_status']}, from its own turns)" if active.get("usage_source") == "stream" else "")
                       + f": usage maxing out shortly; the broker swaps at {SWAP_THRESHOLD_PCT:g}%")
    elif active.get("projected_swap_in_min") is not None and active["projected_swap_in_min"] < CAP_SOON_MIN:
        reasons.append(f"active {active['email']} at {_fmt(active['five_hour_pct'])} (5h) projected to reach the "
                       f"broker's {SWAP_THRESHOLD_PCT:g}% auto-swap threshold in ~{active['projected_swap_in_min']} min"
                       f"{' (at ' + active['projected_swap_local'] + ')' if active.get('projected_swap_local') else ''}"
                       ", when failover may pick a borrowed login")
    elif active["projected_5h_cap_in_min"] is not None and active["projected_5h_cap_in_min"] < CAP_SOON_MIN:
        reasons.append(f"active {active['email']} projected to hit its 5h cap in "
                       f"~{active['projected_5h_cap_in_min']} min (at {active['projected_5h_cap_local']}), "
                       f"under the {CAP_SOON_MIN}-min threshold")
    headroom = [r for r in out_accts
                if _failover_target(r) and not r.get("never_measured") and not r.get("nopoll")
                and not r["unusable"] and r["five_hour_pct"] is not None and r["five_hour_pct"] < HEADROOM_5H_MAX
                and not (r["seven_day_pct"] is not None and r["seven_day_pct"] >= 100)]
    # An unexpired, unmarked long-lived reserve with no reading yet is where the broker's cap-driven
    # fallback goes, so "nowhere to go" is not true while one exists.
    unknown_reserves = [r for r in out_accts if r.get("usage_unknown") and not r["active"] and not r["unusable"]
                        and _failover_target(r) and not r.get("token_expired")]
    if not headroom and not unknown_reserves:
        reasons.append(f"no account has 5h headroom (every failover-eligible account 5h >= {HEADROOM_5H_MAX:g}% "
                       "or weekly 100%; accounts excluded from auto-failover do not count)")
    elif headroom and all(r["seven_day_pct"] is not None and r["seven_day_pct"] >= WEEKLY_HIGH_PCT for r in headroom):
        reasons.append("every account with 5h headroom has weekly >= %g%% (%s)" % (
            WEEKLY_HIGH_PCT, ", ".join(f"{r['email']} {r['seven_day_pct']:g}%" for r in headroom)))
    for r in out_accts:
        d = r.get("reserve_drain")
        if d:
            reasons.append(f"reserve {r['email']} is being spent while inactive on this ship "
                           f"(5h +{d['rise_pts']:g} pts in {d['over_min']} min, now {_fmt(r['five_hour_pct'])}): "
                           "another ship or login uses it, so failover headroom is smaller than it reads")
    runway = _weekly_runway(snap, rows, now)
    if (runway["runway_h"] is not None and runway["hours_to_next_weekly_reset"] is not None
            and runway["runway_h"] < runway["hours_to_next_weekly_reset"]):
        reasons.append(f"weekly runway ~{runway['runway_h']:g} h ({runway['pool_left_pts']:g} pts at "
                       f"{runway['burn_pts_per_h']:g} pts/h, ends {runway['runway_ends_local']}) runs out "
                       f"before the next weekly reset in {runway['hours_to_next_weekly_reset']:g} h "
                       f"({runway['next_weekly_reset_account']}, {runway['next_weekly_reset_local']})")
    return {
        "ts": snap["ts"],
        "weekly_runway": runway,
        "accounts": out_accts,
        "active": active["email"] if active else None,
        "budget_pressure": bool(reasons),
        "reasons": reasons,
        "autoswap": snap.get("autoswap"),
        "stale_accounts": [r["email"] for r in out_accts if r["stale"] and not r["nopoll"]],
        "backoff_accounts": [r["email"] for r in out_accts if r["backoff_429"]],
        "nopoll_accounts": [r["email"] for r in out_accts if r["nopoll"]],
        "unusable_accounts": [r["email"] for r in out_accts if r["unusable"]],
        "usage_unknown_accounts": [r["email"] for r in out_accts if r.get("usage_unknown")],
        "token_expired_accounts": [r["email"] for r in out_accts if r.get("token_expired")],
        "reserve_drain_accounts": [r["email"] for r in out_accts if r.get("reserve_drain")],
        "source": "bin/nostromo-usage.py (measured this run)",
    }


def _nopoll_words(r) -> str:
    """'until 14:05, <reason>' / 'until removed' for a no-poll account."""
    s = f"until {r.get('nopoll_until') or 'removed'}"
    return s + (f", {r['nopoll_reason']}" if r.get("nopoll_reason") else "")


def backoff_left(r) -> str:
    """The 429 back-off's time remaining, in words."""
    left = r.get("rate_limited_remaining_s") or 0
    return (f"{left // 60}m {left % 60}s left" if left >= 60 else f"{left}s left") if left > 0 \
        else "stamp passed; the broker's next poll re-asks"


def _fmt(v, suffix="%"):
    return "?" if v is None else f"{v:g}{suffix}"


def _human(res: dict, recorded) -> str:
    lines = []
    for r in res["accounts"]:
        mark = "ACTIVE " if r["active"] else "reserve"
        flags = []
        if r["unusable"]:
            flags.append("UNUSABLE")
        if not _failover_target(r):
            flags.append("EXCLUDED from auto-failover (not in runway or headroom)")
        if r.get("reserve_drain"):
            flags.append(f"RESERVE DRAIN +{r['reserve_drain']['rise_pts']:g}/{r['reserve_drain']['over_min']}m while inactive")
        if r.get("nopoll"):
            flags.append(f"PAUSED (no-poll {_nopoll_words(r)}; last reading "
                         + ("never taken" if r["measured_age_min"] is None else f"{r['measured_age_min']:g}m old")
                         + ")")
        elif r.get("backoff_429"):
            flags.append(f"429 back-off until {r['rate_limited_until_local']} ({backoff_left(r)}; "
                         f"Retry-After {r['retry_after_secs']}s), no restart")
        if r["stale"] and not r.get("nopoll"):
            flags.append("STALE broker reading " + ("never taken" if r["measured_age_min"] is None
                                                    else f"{r['measured_age_min']:g}m old"))
        if r.get("usage_unknown"):
            flags.append("usage unknown (long-lived token)")
        elif r.get("usage_unmeasurable"):
            flags.append(r["trend"])
        if r.get("capped_until_local"):
            flags.append(f"CAPPED until {r['capped_until_local']}")
        if r.get("token_days_left") is not None:
            flags.append("TOKEN EXPIRED" if r.get("token_expired")
                         else f"long-lived token {r['token_days_left']:g} days left")
        h5_txt = (f"{_fmt(r['five_hour_pct'])} (resets {r['five_hour_resets_local']})"
                  if r.get("five_hour_open", True) else "none (no 5h window open)")
        line = (f"{mark} {r['email']}: 5h {h5_txt} "
                f"| 7d {_fmt(r['seven_day_pct'])}")
        if r["delta_min"] is not None:
            d5 = r["delta_5h_pct"]
            d7 = r["delta_7d_pct"]
            line += (f" | since {r['delta_min']:g}m ago: 5h "
                     f"{'?' if d5 is None else f'{d5:+g}'} 7d {'?' if d7 is None else f'{d7:+g}'}")
        else:
            line += " | no earlier snapshot"
        if r["rate_5h_pct_per_h"] is not None:
            line += f" | 5h rate {r['rate_5h_pct_per_h']:+g}%/h"
        if r.get("projected_swap_in_min") is not None and r["active"]:
            line += f" | {SWAP_THRESHOLD_PCT:g}% SWAP in ~{r['projected_swap_in_min']}m"
        if r["projected_5h_cap_local"]:
            line += f" | 5h CAP projected {r['projected_5h_cap_local']} (~{r['projected_5h_cap_in_min']}m)"
        elif (r["trend"] not in ("measured", "no earlier snapshot") and not r.get("backoff_429")
              and not r.get("nopoll") and not r.get("usage_unmeasurable")):
            line += f" | {r['trend']}"
        if flags:
            line += " | " + ", ".join(flags)
        lines.append(line)
    wr = res.get("weekly_runway") or {}
    if wr.get("runway_h") is not None:
        lines.append(f"weekly runway: ~{wr['runway_h']:g} h (ends {wr['runway_ends_local']}; {wr['basis']}); "
                     f"next weekly reset {wr.get('next_weekly_reset_local')} ({wr.get('next_weekly_reset_account')})")
    else:
        lines.append(f"weekly runway: not measured ({wr.get('basis', 'no data')}); pool {wr.get('pool_left_pts')} pts")
    bp = "YES — " + "; ".join(res["reasons"]) if res["budget_pressure"] else "no"
    lines.append(f"budget_pressure: {bp}")
    lines.append(f"snapshot: {recorded}" if recorded else "snapshot: not recorded (--no-record)")
    return "\n".join(lines)


def main(argv) -> int:
    as_json = "--json" in argv
    record = "--no-record" not in argv
    now = datetime.now(timezone.utc).astimezone()
    try:
        usage = _fetch()
    except Exception as e:  # noqa: BLE001 — degrade to one clear line, never a traceback
        msg = f"could not read broker /usage: {type(e).__name__}: {e}"
        if as_json:
            print(json.dumps({"ts": now.isoformat(timespec="seconds"), "error": msg, "accounts": [],
                              "active": None, "budget_pressure": None,
                              "reasons": ["usage UNMEASURED this tick: " + msg]}))
        else:
            print("nostromo-usage: ERROR " + msg)
        return 1
    try:
        snap = _snapshot(usage, now)
        trend = _reports_dir() / "usage-trend.jsonl"
        rows = _read_trend(trend)
        res = _analyse(snap, rows, now)
        recorded = None
        if record:
            try:
                trend.parent.mkdir(parents=True, exist_ok=True)
                with trend.open("a") as fh:
                    fh.write(json.dumps(snap) + "\n")
                recorded = str(trend)
            except Exception as e:  # noqa: BLE001
                recorded = None
                res["record_error"] = f"{type(e).__name__}: {e}"
        res["snapshot_file"] = recorded
        if as_json:
            print(json.dumps(res))
        else:
            print(_human(res, recorded))
            if res.get("record_error"):
                print("nostromo-usage: WARNING snapshot not recorded: " + res["record_error"])
        return 0
    except Exception as e:  # noqa: BLE001
        msg = f"usage analysis failed: {type(e).__name__}: {e}"
        print(json.dumps({"error": msg}) if as_json else "nostromo-usage: ERROR " + msg)
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except BaseException as e:  # noqa: BLE001 — the contract is: never raise
        print(f"nostromo-usage: ERROR {type(e).__name__}: {e}")
        sys.exit(1)
