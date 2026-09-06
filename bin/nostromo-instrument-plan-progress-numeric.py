#!/usr/bin/env python3
"""I8 / plan-progress-numeric — `plan_progress_pct` MUST be a number, not prose.

WHAT IT DETECTS
    Every `/super-tick` run row is supposed to carry a machine-comparable
    completion percentage:

        {"ts": ..., "label": "w1", "plan_progress_pct": 58.2,
         "plan_progress_delta": 0.0, "plan_stalling": true, ...}

    This instrument reads the NEWEST `super-tick-*.jsonl` in the runtime dir and
    fails when a row's `plan_progress_pct` is not a real number in 0..100.
    A bool counts as NOT numeric (`True` is an `int` in Python, but it is not a
    percentage). NaN / inf are violations too.

THE REAL FAILURE IT COMES FROM (confirmed in live data, not hypothetical)
    The controller wrote the field as ENGLISH instead of a number, e.g.
        "plan_progress_pct": "S6 Stage1 shipped+Chrome-verified; Stage2 in-flight"
        "plan_progress_delta": "positive"
    46 of the 74 keyed rows in super-tick-2026-09-06.jsonl are prose like this.
    Prose cannot be subtracted, so `plan_progress_delta` degenerates to a word
    and the "has this pane stalled?" question becomes UNANSWERABLE — the fleet
    loses its only numeric stall signal while the log still looks well-formed.
    Hence the type is enforced mechanically here rather than trusted to
    model intention.

WHAT IT DELIBERATELY DOES *NOT* DO
    A zero or negative delta is NOT a finding. Whether a flat percentage means a
    stall is I-stall's business. This instrument enforces the TYPE and merely
    REPORTS the latest numeric value and its delta so a stall detector has
    something real to consume.

NON-VACUITY GUARD (the actual deliverable)
    `checked` = the number of rows that CARRY the `plan_progress_pct` key. Rows
    lacking the key entirely are not counted (they are a different defect). If
    no super-tick file exists, the newest one is unreadable, it holds no rows,
    or not one row carries the key, the verdict is VACUOUS (exit 2) — never a
    pass. A green here is only meaningful while rows are still being written.

ENV KNOBS
    NOSTROMO_REPORTS_DIR      runtime dir searched for super-tick-*.jsonl
    NOSTROMO_INSTRUMENTS_DIR  where the verdict JSON is written
    NOSTROMO_I8_FILE          explicit input file, bypassing the newest-file pick
    NOSTROMO_I8_MAX_FINDINGS  cap on findings listed (default 200)

EXIT CODES:  0 = pass, 1 = violations found, 2 = vacuous (stopped measuring).
"""
from __future__ import annotations

import importlib.util
import math
import pathlib
from datetime import datetime, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I8"
SLUG = "plan-progress-numeric"
KEY = "plan_progress_pct"
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def newest_super_tick(reports: pathlib.Path):
    """Newest super-tick-*.jsonl by mtime (filename breaks ties). None if none."""
    import os

    override = os.environ.get("NOSTROMO_I8_FILE")
    if override:
        p = pathlib.Path(override)
        return p if p.is_file() else None
    try:
        cands = [p for p in reports.glob("super-tick-*.jsonl") if p.is_file()]
    except Exception:
        return None
    if not cands:
        return None

    def key(p):
        try:
            mt = p.stat().st_mtime
        except Exception:
            mt = 0.0
        return (mt, p.name)

    return sorted(cands, key=key)[-1]


def short(value, limit=100):
    """A compact, always-printable rendering of an offending value."""
    try:
        s = value if isinstance(value, str) else repr(value)
    except Exception:
        return "<unrepresentable>"
    s = " ".join(s.split())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def numeric_pct(value):
    """(is_numeric, reason) — bool is NOT numeric; NaN/inf/out-of-range fail."""
    if isinstance(value, bool):
        return False, "bool is not a percentage"
    if not isinstance(value, (int, float)):
        return False, "value is prose/non-numeric, so no delta can be computed"
    f = float(value)
    if math.isnan(f):
        return False, "NaN is not a percentage"
    if math.isinf(f):
        return False, "infinite value is not a percentage"
    if f < 0.0 or f > 100.0:
        return False, "outside the 0..100 percentage range"
    return True, ""


def sort_key_ts(raw_ts, index, carried):
    """Aware-datetime sort key; unparseable ts inherits the previous row's time
    (so file order is preserved for them), with `index` as a stable tiebreak."""
    ts = lib.parse_ts(raw_ts)
    if ts is not None and ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    if ts is None:
        ts = carried if carried is not None else EPOCH
    return ts, (ts, index)


def fmt_num(v):
    if v is None:
        return "n/a"
    f = float(v)
    return str(int(f)) if f.is_integer() else f"{f:.2f}".rstrip("0").rstrip(".")


def main():
    reports = lib.reports_dir()
    src = newest_super_tick(reports)
    if src is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"no super-tick-*.jsonl found under {reports}",
            inputs=[reports],
        )

    rows = lib.read_jsonl(src)
    if rows is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"{src.name} is missing or unreadable",
            inputs=[src],
        )
    if not rows:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"{src.name} holds no parseable JSON rows",
            inputs=[src],
        )

    max_findings = lib.env_int("NOSTROMO_I8_MAX_FINDINGS", 200)

    checked = 0
    findings = []
    suppressed = 0
    numeric_seq = []  # (sort_ts, tiebreak, value)
    carried = None

    for i, row in enumerate(rows):
        if not isinstance(row, dict) or KEY not in row:
            continue  # rows without the key are a different instrument's problem
        checked += 1
        value = row.get(KEY)
        raw_ts = row.get("ts")
        label = row.get("label")
        ok, reason = numeric_pct(value)
        if ok:
            ts, tie = sort_key_ts(raw_ts, i, carried)
            carried = ts
            numeric_seq.append((ts, tie, float(value)))
        else:
            if len(findings) < max_findings:
                findings.append(
                    {
                        "ts": raw_ts if isinstance(raw_ts, str) else short(raw_ts, 40),
                        "label": label if isinstance(label, str) else short(label, 40),
                        "value": short(value),
                        "type": type(value).__name__,
                        "reason": reason,
                    }
                )
            else:
                suppressed += 1

    if suppressed:
        findings.append(
            f"... {suppressed} further non-numeric {KEY} rows suppressed "
            f"(raise NOSTROMO_I8_MAX_FINDINGS to list them)"
        )

    numeric_seq.sort(key=lambda t: t[1])
    latest = numeric_seq[-1][2] if numeric_seq else None
    prev = numeric_seq[-2][2] if len(numeric_seq) >= 2 else None
    delta = None if (latest is None or prev is None) else round(latest - prev, 3)

    delta_s = "n/a" if delta is None else f"{'+' if delta >= 0 else ''}{fmt_num(delta)}"
    bad = len(findings) - (1 if suppressed else 0) + suppressed
    detail = (
        f"{checked} rows carry {KEY} in {src.name}; {bad} non-numeric; "
        f"latest_pct={fmt_num(latest)} latest_delta={delta_s}"
    )
    if len(detail) > 140:
        detail = detail[:139] + "…"

    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail,
        inputs=[src],
        vacuous_reason=f"no row in {src.name} carries the {KEY} key",
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous exiting with the contract code
    except BaseException as exc:  # must NEVER raise out of this script
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument crashed: {type(exc).__name__}: {exc}"[:300],
                inputs=[lib.reports_dir()],
            )
        except SystemExit:
            raise
        except BaseException:
            import sys

            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 :: crashed: {exc}")
            sys.exit(2)
