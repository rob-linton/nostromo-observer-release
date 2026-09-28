#!/usr/bin/env python3
"""Harness v2 — per-tick adversarial-pass COST METER (instrumentation, not a gate).

The operator chose to run the adversarial pass (narrow self-check + deep panel)
EVERY 15-min tick and to "evaluate the cost rather than guessing" (directive
2026-09-09). This records the token/time cost of each pass so that decision can be
judged on the recorded token figures. It NEVER blocks a tick and NEVER fails one — it
appends a sample or prints a rolling summary.

🚨 PROVENANCE (panel-wqdmp38zv-costmeter-honesty): the `--tokens` value is the Workflow
task-notification's `subagent_tokens` — a REAL harness measurement, but TRANSCRIBED by
the controller into the `record` command at fire time, NOT independently re-captured by
this script. So a mis-transcription is possible and nothing here would catch it. Treat
the figures as "controller-recorded (model-transcribed) harness measurements", never as
this script's own independent capture. `report` echoes this in a `provenance` field.

XO FAN-OUTS ARE METERED TOO (adversary panel wf_16fc904b-e18 K2, 2026-09-24). The XO's own
multi-agent Workflows (the super-tick Step-5 plan-fidelity audit, research fan-outs) came right
before both overnight whole-fleet cap kills, and none of them was recorded here: only the panel
was, so "what is the XO spending on fan-outs?" had no number. Record every such Workflow with
`--phase fanout`. `report` keeps the per-pass PANEL statistics panel-only (the >=2h gate reads
them) and reports fan-outs on their own line, with the XO's total multi-agent spend over the
last 24 h.

UNIT (panele159:C8, measured 2026-09-27): every figure here is a CONTEXT-SUM, the sum of each
agent's FINAL input context, which is what the Workflow notification's `subagent_tokens` carries. It
is NOT the tokens the agents processed: two panels that reported ~1.26M and ~1.27M processed ~59.9M
and ~51.6M (mostly cache reads), 40-47x more; panel90bc:C1 measured deep panels at 46-55x and
fan-outs at only 8-12x, so the factor depends on the phase. The ESTIMATE rows are the same unit. A context-sum
cannot be converted into 5h/weekly usage points; weigh a fire against the usage helper's measured
% moves, never against this number.

USAGE
  nostromo-adversarial-cost.py record --tokens N [--duration-ms M]
      [--phase narrow|deep|both|fanout] [--note "..."]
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


def _fanout_block(all_rows: list, fan: list) -> dict:
    """XO fan-out spend (K2): count and tokens, plus the XO's total multi-agent tokens (panel +
    fan-outs) over the last 24 h — the figure that answers "did the XO just spend the window?"."""
    now = datetime.datetime.now().astimezone()
    def _recent(r):
        try:
            t = datetime.datetime.fromisoformat(str(r.get("ts")))
            if t.tzinfo is None:
                t = t.astimezone()
            return (now - t).total_seconds() <= 24 * 3600
        except Exception:
            return False
    return {"samples": len(fan),
            "tokens_total": sum(int(r["tokens"]) for r in fan),
            "tokens_last_24h": sum(int(r["tokens"]) for r in fan if _recent(r)),
            "all_xo_multi_agent_tokens_last_24h": sum(int(r["tokens"]) for r in all_rows if _recent(r))}


def cmd_report(args) -> int:
    all_rows = _read_rows()
    fan = [r for r in all_rows if r.get("phase") == "fanout"]
    rows = [r for r in all_rows if r.get("phase") != "fanout"]   # panel statistics stay panel-only
    fan_block = _fanout_block(all_rows, fan)
    fan_line = (f" · XO fan-outs: {fan_block['samples']} ({fan_block['tokens_total']:,} tok) · "
                f"all XO multi-agent last 24h {fan_block['all_xo_multi_agent_tokens_last_24h']:,} tok")
    n = len(rows)
    if n == 0:
        out = {"samples": 0, "note": "no adversarial-cost samples recorded yet", "xo_fanouts": fan_block}
        print(json.dumps(out, indent=2) if args.json else
              "adversarial-cost: no panel samples recorded yet" + fan_line)
        return 0
    toks = [int(r["tokens"]) for r in rows]
    # panel3da2:C2: a duration of 0 means "not measured" (dead panels, back-filled rows); averaging
    # it in understated the panel duration the cap gate compares with. Rows whose basis says
    # ESTIMATE are counted and averaged separately, never presented as measurements.
    durs = [int(r["duration_ms"]) for r in rows
            if isinstance(r.get("duration_ms"), (int, float)) and r["duration_ms"] > 0]
    # panel90bc:C2: a row whose note says it was MEASURED from agent transcripts (input+output+
    # cache_creation) is a different unit from subagent_tokens, so it is not a notification figure
    # either; count it with the estimates rather than as a measurement.
    est = [r for r in rows if any(k in str(r.get("ts_basis") or "") + str(r.get("note") or "")
                                  for k in ("ESTIMATE", "MEASURED from"))]
    meas_toks = [int(r["tokens"]) for r in rows if r not in est]
    mean_tok = int(statistics.mean(toks))
    # phase distribution — the panel is 2h-gated so in practice only phase=deep is sampled;
    # surface the breakdown so a reader knows the narrow per-tick pass is NOT in these numbers.
    phases = {}
    for r in rows:
        phases[r.get("phase") or "?"] = phases.get(r.get("phase") or "?", 0) + 1
    # ACTUAL cadence from the timestamps — the deep panel is 2h-gated, NOT every-tick, so the
    # old "at 15-min cadence" headline overstated the real burn ~9x (panel-w1yy3hjaw-confirmed
    # 2026-09-15). Compute the real rate from first->last span; the 15-min figure is kept only as
    # an explicit CEILING (what it WOULD cost if the panel fired every tick, which it does not).
    actual = None
    try:
        t0 = datetime.datetime.fromisoformat(rows[0].get("ts"))
        t1 = datetime.datetime.fromisoformat(rows[-1].get("ts"))
        span_h = (t1 - t0).total_seconds() / 3600.0
        if n >= 2 and span_h > 0:
            pph = (n - 1) / span_h                      # passes per hour, measured
            actual = {"passes_per_hour": round(pph, 3),
                      "tokens_per_hour": int(mean_tok * pph),
                      "tokens_per_day": int(mean_tok * pph * 24),
                      "span_hours": round(span_h, 2)}
    except Exception:
        actual = None
    # per-ACTIVE-day burn (panel-wm51bh6nh-3): the span-based tokens_per_day above averages
    # across idle gaps (e.g. a 6-day zero-fire span) and UNDERSTATES real active-day cost ~4x,
    # which is exactly the wrong direction for the operator's cap-burn question. Group fires by
    # calendar day and report the worst + mean ACTIVE day — the number that answers "how much on
    # a day it actually fires".
    active_day = None
    try:
        from collections import defaultdict as _dd
        _byday = _dd(int)
        for _r in rows:
            _byday[str(_r.get("ts",""))[:10]] += int(_r["tokens"])
        if _byday:
            _vals = sorted(_byday.values(), reverse=True)
            active_day = {"active_days": len(_byday),
                          "worst_day_tokens": _vals[0],
                          "mean_active_day_tokens": int(statistics.mean(_vals))}
    except Exception:
        active_day = None
    out = {
        "samples": n, "phase_counts": phases,
        "tokens": {"mean": mean_tok, "median": int(statistics.median(toks)),
                   "max": max(toks), "min": min(toks), "total": sum(toks)},
        "duration_ms": ({"mean": int(statistics.mean(durs)), "measured_rows": len(durs),
                         "unmeasured_rows": n - len(durs)} if durs else None),
        "estimated_rows": len(est),
        "tokens_measured_only": ({"mean": int(statistics.mean(meas_toks)), "samples": len(meas_toks)}
                                 if meas_toks else None),
        # panel-wqdmp38zv-costmeter-honesty: was mislabeled "actual_measured" — it is
        # the span-based long-run average (smeared across idle gaps), NOT an independent
        # measurement. Renamed so the key stops overclaiming; see `provenance` below.
        "long_run_avg_smeared": actual,
        "unit": ("context-sum tokens: the sum of each agent's final input context. NOT tokens "
                 "processed (measured ~46-55x larger for deep panels and ~8-12x for fan-outs, mostly cache reads) and NOT convertible to "
                 "usage %; ESTIMATE rows are the same unit (panele159:C8)"),
        "provenance": (f"{n - len(est)} of {n} rows are the Workflow task-notification's "
                       "subagent_tokens, transcribed by the controller at record time (model-entered, "
                       "NOT independently re-captured here); "
                       f"{len(est)} are ESTIMATES from agents' final-context usage (dead or "
                       "unnotified runs), included in tokens.mean but not in tokens_measured_only"),
        "active_day_burn": active_day,
        "ceiling_at_15min_cadence": {
            "tokens_per_hour": mean_tok * TICKS_PER_HOUR,
            "tokens_per_day": mean_tok * TICKS_PER_HOUR * 24,
        },
        "first": rows[0].get("ts"), "last": rows[-1].get("ts"),
        "xo_fanouts": fan_block,
    }
    if args.json:
        print(json.dumps(out, indent=2))
    else:
        head = (f"adversarial-cost [unit: context-sum tokens, not tokens processed (panels ~46-55x more, fan-outs ~8-12x) "
                f"and not usage %]: {n} samples ({','.join(f'{k}={v}' for k,v in phases.items())}) · "
                f"mean {mean_tok:,} tok/pass (median {out['tokens']['median']:,}, max {out['tokens']['max']:,})"
                + (f" · {len(est)} ESTIMATED row(s); measured-only mean {out['tokens_measured_only']['mean']:,} tok"
                   if est and out.get("tokens_measured_only") else "")
                + (f" · mean duration {out['duration_ms']['mean'] // 60000} min over {len(durs)} measured row(s)"
                   if durs else " · duration unmeasured"))
        if active_day:
            head += (f" · ACTIVE-DAY worst {active_day['worst_day_tokens']:,} tok, "
                     f"mean {active_day['mean_active_day_tokens']:,} tok over {active_day['active_days']} fire-day(s)")
        if actual:
            head += (f" · long-run avg ~{actual['tokens_per_day']:,} tok/day (smeared over {actual['span_hours']}h incl idle gaps — NOT active-day burn)")
        head += (f" · ceiling {out['ceiling_at_15min_cadence']['tokens_per_hour']:,} tok/h "
                 f"IF fired every tick (it is 2h-gated, so this is NOT the real rate)")
        head += fan_line
        print(head)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="harness-v2 adversarial-pass cost meter")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("--tokens", required=True, type=int)
    r.add_argument("--duration-ms", type=int, default=None)
    r.add_argument("--phase", default="both", choices=["narrow", "deep", "both", "fanout"])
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
