#!/usr/bin/env python3
"""Harness v2 — per-tick adversarial-pass COST METER (instrumentation, not a gate).

The operator chose to run the adversarial pass (narrow self-check + deep panel)
EVERY 15-min tick and to "evaluate the cost rather than guessing" (directive
2026-09-09). This records the token/time cost of each pass so that decision can be
judged on real numbers. It NEVER blocks a tick and NEVER fails one — it appends a
sample or prints a rolling summary.

USAGE
  nostromo-adversarial-cost.py record --tokens N [--duration-ms M]
      [--phase narrow|deep|both] [--note "..."]
  nostromo-adversarial-cost.py report            # rolling stats over the log
  nostromo-adversarial-cost.py report --json     # same, machine-readable

The rewritten /tick calls `record` each fire with the pass's reported
`subagent_tokens` (the number the Workflow task-notification carries). `report`
gives mean/median/max tokens per pass + a projected hourly/daily burn at the tick
cadence, so "is per-tick-deep too expensive?" is answered from data.

LOG: <reports>/adversarial-cost.jsonl — one {ts,tokens,duration_ms,phase,note} row
per pass. Self-contained: resolves the reports dir from NOSTROMO_REPORTS_DIR or
this script's own repo (<repo>/reports/orchestrator), never a hardcoded clone.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import statistics
import sys

TICKS_PER_HOUR = 4  # 15-min tick cadence (harness v2)


def reports_dir() -> pathlib.Path:
    env = os.environ.get("NOSTROMO_REPORTS_DIR")
    if env:
        return pathlib.Path(env)
    # <repo>/reports/orchestrator — this file lives in <repo>/bin/
    return pathlib.Path(__file__).resolve().parent.parent / "reports" / "orchestrator"


def log_path() -> pathlib.Path:
    d = reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d / "adversarial-cost.jsonl"


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()


def cmd_record(args) -> int:
    row = {
        "ts": _now_iso(),
        "tokens": int(args.tokens),
        "duration_ms": int(args.duration_ms) if args.duration_ms is not None else None,
        "phase": args.phase,
        "note": args.note or "",
    }
    with open(log_path(), "a") as f:
        f.write(json.dumps(row) + "\n")
    print(f"recorded: {row['tokens']} tokens, phase={row['phase']} -> {log_path()}")
    return 0


def _read_rows() -> list:
    p = log_path()
    if not p.exists():
        return []
    rows = []
    for line in open(p, errors="ignore"):
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if isinstance(r, dict) and isinstance(r.get("tokens"), (int, float)):
            rows.append(r)
    return rows


def cmd_report(args) -> int:
    rows = _read_rows()
    n = len(rows)
    if n == 0:
        out = {"samples": 0, "note": "no adversarial-cost samples recorded yet"}
        print(json.dumps(out, indent=2) if args.json else
              "adversarial-cost: no samples recorded yet (the rewritten tick records one per pass)")
        return 0
    toks = [int(r["tokens"]) for r in rows]
    durs = [int(r["duration_ms"]) for r in rows if isinstance(r.get("duration_ms"), (int, float))]
    mean_tok = int(statistics.mean(toks))
    out = {
        "samples": n,
        "tokens": {"mean": mean_tok, "median": int(statistics.median(toks)),
                   "max": max(toks), "min": min(toks), "total": sum(toks)},
        "duration_ms": {"mean": int(statistics.mean(durs))} if durs else None,
        "projected_at_15min_cadence": {
            "tokens_per_hour": mean_tok * TICKS_PER_HOUR,
            "tokens_per_day": mean_tok * TICKS_PER_HOUR * 24,
        },
        "first": rows[0].get("ts"), "last": rows[-1].get("ts"),
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        print(f"adversarial-cost: {n} samples · mean {mean_tok:,} tok/pass "
              f"(median {out['tokens']['median']:,}, max {out['tokens']['max']:,}) · "
              f"projected {out['projected_at_15min_cadence']['tokens_per_hour']:,} tok/h, "
              f"{out['projected_at_15min_cadence']['tokens_per_day']:,} tok/day at 15-min cadence")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="harness-v2 adversarial-pass cost meter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--tokens", required=True, type=int)
    r.add_argument("--duration-ms", type=int, default=None)
    r.add_argument("--phase", default="both", choices=["narrow", "deep", "both"])
    r.add_argument("--note", default="")
    rep = sub.add_parser("report")
    rep.add_argument("--json", action="store_true")
    args = ap.parse_args()
    if args.cmd == "record":
        return cmd_record(args)
    return cmd_report(args)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # never fail a tick from the cost meter
        print(f"adversarial-cost: non-fatal error {type(exc).__name__}: {exc}")
        sys.exit(0)
