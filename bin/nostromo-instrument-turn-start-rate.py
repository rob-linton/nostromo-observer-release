#!/usr/bin/env python3
"""I9 turn-start-rate — too many panes started in ONE tick (OP-16 instrument).

WHAT IT DETECTS
    A single orchestrator tick that starts a turn on MORE distinct panes than
    the safe cap. A turn-start is any decision row whose `action` CONTAINS
    "send_input" (so `send_input`, `spawn+send_input`, `send_control+send_input`
    all count); `none` / `hold` / `verify` do not.

THE REAL FAILURE IT CAME FROM
    Reactivating all four workers in one tick reliably soft-rate-limits the
    account and KILLS those turns before any of them commits — the binding
    constraint is simultaneous turn-STARTS, not payload size. Hence the standing
    "reactivate <= 2 panes per tick (2 now, 2 next)" rule. Until now that cap was
    hand-counted off the decision log; this instrument counts it mechanically.

MECHANICAL DEFINITION (the grouping choice, documented per spec)
    `tick` is present on only some rows and is heterogeneous in the wild
    (ints like 191, strings like "t300", "t277-consolidated", "adhoc-ux-review",
    "super-tick-1915"). Every row is assigned an EFFECTIVE tick key by walking
    the log in file order (it is written chronologically):
      own     - the row carries a `tick`; key = str(tick).strip()
      carried - the row has no `tick`; it inherits the nearest PRECEDING
                tick-bearing row's key, but ONLY if it is within
                NOSTROMO_TURNRATE_CARRY_M minutes of that row.
      minute  - last resort: bucket by ts-minute, key "ts-minute:<YYYY-MM-DDTHH:MM>".
    The carry-forward BOUND is load-bearing, not decoration: measured on the live
    2026-09-06 log, the last tick-bearing row was `192` at 00:43 and the next 27
    turn-starts (spread over the following 15 HOURS) carried no tick. Unbounded
    carry-forward would have filed all of them under tick "192" and reported a
    spectacular false "6 panes started in one tick". The bound defaults to 15 min
    because /tick runs on a 10-minute cadence, so one tick's rows land together.
    Known conservative bias: the ts-minute fallback splits a tick that straddles
    a minute boundary, so it can UNDER-count a burst — it never invents one.

    Panes are de-duplicated by `pane_id` (present on every observed row), falling
    back to `label`; a pane nudged twice in one tick counts ONCE. Findings display
    the human label (UUIDs only when no label exists). Rows with neither id nor
    label collapse into a single "<unknown>" pane — again, under-counts, never over.

    checked = the number of distinct ticks that CONTAINED at least one turn-start
    inside the window — i.e. ticks where the cap was actually exercisable, each of
    which had its distinct-pane count computed. Zero such ticks => VACUOUS, never
    a pass: with no turn-starts in the log this instrument cannot tell "the fleet
    behaved" from "the decision log stopped recording actions".

ENV KNOBS
    NOSTROMO_TURNRATE_WINDOW_H   lookback window, hours          (default 24)
    NOSTROMO_TURNSTART_CAP       max distinct panes per tick     (default 2)
    NOSTROMO_TURNRATE_CARRY_M    carry-forward bound, minutes    (default 15)
    NOSTROMO_REPORTS_DIR         runtime dir holding orchestrator-*.jsonl
    NOSTROMO_INSTRUMENTS_DIR     where the verdict JSON is written

EXIT: 0 pass, 1 fail (a tick exceeded the cap), 2 VACUOUS (measured nothing).
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import pathlib
import sys
from datetime import datetime, timedelta, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I9"
SLUG = "turn-start-rate"


def newest_log(d: pathlib.Path):
    """Newest orchestrator-*.jsonl by embedded date (names are ISO-sortable).

    Deliberately does NOT fall back to an older file: if today's log is empty or
    unreadable, that IS the failure and must read VACUOUS, not silently green off
    yesterday's data.
    """
    try:
        cands = [p for p in d.glob("orchestrator-*.jsonl") if p.is_file()]
    except Exception:
        return None
    if not cands:
        return None
    return sorted(cands, key=lambda p: (p.name, p.stat().st_mtime))[-1]


def tick_of(row) -> str | None:
    """The row's own tick key, or None. Tolerates ints, strings, junk."""
    if not isinstance(row, dict):
        return None
    t = row.get("tick")
    if t is None or isinstance(t, (dict, list)):
        return None
    s = str(t).strip()
    return s or None


def is_turn_start(row) -> bool:
    return isinstance(row, dict) and "send_input" in str(row.get("action") or "")


def main() -> None:
    reports = lib.reports_dir()
    log = newest_log(reports)
    inputs = [log if log else reports]

    if log is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"no orchestrator-*.jsonl in {reports}",
            inputs=inputs,
        )

    rows = lib.read_jsonl(log)
    if rows is None:
        lib.vacuous(
            ident=IDENT, slug=SLUG, reason=f"{log.name} is unreadable", inputs=inputs
        )
    if not rows:
        lib.vacuous(
            ident=IDENT, slug=SLUG, reason=f"{log.name} has no rows", inputs=inputs
        )

    window_h = max(1, lib.env_int("NOSTROMO_TURNRATE_WINDOW_H", 24))
    cap = max(1, lib.env_int("NOSTROMO_TURNSTART_CAP", 2))
    carry_m = max(0, lib.env_int("NOSTROMO_TURNRATE_CARRY_M", 15))

    now = datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=window_h)

    # Walk the WHOLE file in order so a windowed row can still inherit the tick
    # of a tick-bearing predecessor that sits just outside the window.
    groups: dict[str, dict] = {}
    last_key = None
    last_when = None
    turn_starts = 0
    undated = 0

    for row in rows:
        if not isinstance(row, dict):
            continue
        when = lib.parse_ts(row.get("ts"))
        if when is not None and when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)

        own = tick_of(row)
        if own:
            last_key, last_when = own, when
            key, how = own, "own"
        elif (
            last_key
            and when is not None
            and last_when is not None
            and timedelta() <= (when - last_when) <= timedelta(minutes=carry_m)
        ):
            key, how = last_key, "carried"
        elif when is not None:
            key, how = "ts-minute:" + when.strftime("%Y-%m-%dT%H:%M"), "minute"
        else:
            key, how = None, "undated"

        if not is_turn_start(row):
            continue
        turn_starts += 1
        if when is None or key is None:
            undated += 1  # cannot be placed in the window; excluded, counted here
            continue
        if when < cutoff:
            continue

        pane_id = str(row.get("pane_id") or "").strip()
        label = str(row.get("label") or "").strip()
        pane_key = pane_id or label or "<unknown>"
        shown = label or (pane_id[:8] if pane_id else "<unknown>")

        g = groups.setdefault(
            key, {"how": how, "panes": {}, "first": when, "last": when}
        )
        g["panes"][pane_key] = shown
        g["first"] = min(g["first"], when)
        g["last"] = max(g["last"], when)

    checked = len(groups)
    if checked == 0:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"{log.name}: {len(rows)} rows, {turn_starts} turn-starts total, "
                f"but 0 fall inside the {window_h}h window - nothing to rate-check"
            ),
            inputs=inputs,
        )

    findings = []
    worst_tick, worst_count = None, 0
    for key, g in groups.items():
        n = len(g["panes"])
        if n > worst_count:
            worst_tick, worst_count = key, n
        if n > cap:
            findings.append(
                {
                    "tick": key,
                    "count": n,
                    "panes": sorted(g["panes"].values()),
                    "cap": cap,
                    "grouped_by": g["how"],
                    "first_ts": g["first"].isoformat(timespec="seconds"),
                    "last_ts": g["last"].isoformat(timespec="seconds"),
                }
            )

    findings.sort(key=lambda f: (-f["count"], str(f["tick"])))

    if findings:
        detail = (
            f"{len(findings)} of {checked} ticks in the last {window_h}h start turns on "
            f"more than {cap} panes at once; worst is {worst_tick} at {worst_count}."
        )
    else:
        detail = (
            f"No tick in the last {window_h}h starts turns on more than {cap} panes; "
            f"{checked} ticks examined, busiest {worst_tick} at {worst_count}."
        )
    if undated:
        detail += f" ({undated} turn-starts unplaceable.)"

    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail[:140],
        inputs=inputs,
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # the instrument must NEVER raise
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument error: {type(exc).__name__}: {exc}"[:300],
                inputs=[],
            )
        except SystemExit:
            raise
        except BaseException:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 :: instrument error: {exc}")
            sys.exit(2)
