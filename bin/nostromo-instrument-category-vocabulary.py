#!/usr/bin/env python3
"""I14 category-vocabulary — a decision row stamped with a category nobody defined.

WHAT IT DETECTS
    Every decision row in `reports/orchestrator/orchestrator-YYYY-MM-DD.jsonl`
    carries a `category`. The tick skill defines a CLOSED vocabulary of eight
    (`.nostromo-review-agent/commands/tick.md` Step 5). This instrument fails when a row carries
    anything outside it.

THE REAL FAILURE IT COMES FROM
    2026-09-07: the orchestrator stamped panes `cap_killed_turn`, a category it
    invented. I1 `idle-vs-open-work` keys on the vocabulary, so those panes were
    dropped from its analysis — while still counting toward its "N/N evaluable"
    denominator, so the verdict claimed full coverage over panes it had discarded.
    Two panes then sat dead for 228 minutes with 39 open plan items under a green
    check. Sweeping the whole decision log afterwards found the habit was not
    isolated: EIGHT distinct off-vocabulary values across 27 rows
    (`controller_action` 12, `cap_killed_turn` 5, `chrome_verify` 4, `skipped` 3,
    and one each of `note`, `plan_update`, `redirected`, `busy_stuck→redirected`).
    That last one is a real category with an arrow glued to it — it would defeat
    an equality test while looking correct to a reader.

    The deeper point is that a private vocabulary is not a labelling preference.
    Every downstream check keyed on `category` silently stops seeing those rows,
    and silence from a check reads exactly like a pass.

MECHANICAL DEFINITIONS
    vocabulary   = parsed from tick.md Step 5 via `lib.tick_categories()`, never
                   retyped here. A retyped copy only grades itself.
    row in scope = newest orchestrator-*.jsonl, `ts` within the window, and the
                   row actually carries a non-empty `category`.
    checked      = rows in scope. A row with no `category` key is not a violation
                   (some rows are notes); it is counted separately and reported.

NON-VACUITY GUARDS
    V1  no orchestrator-*.jsonl in the reports dir          → VACUOUS
    V2  newest log unreadable or has no rows                → VACUOUS
    V3  the tick vocabulary is unreadable/short-parsed      → VACUOUS. Without it
        every category is trivially "unknown" (or nothing is), from a parse
        failure alone.
    V4  zero rows in the window CARRY a category → VACUOUS, never a pass: with no
        categorised rows this instrument cannot tell "the orchestrator used the
        vocabulary correctly" from "the decision log stopped recording it".

ENV KNOBS
    NOSTROMO_CATVOCAB_WINDOW_H  lookback window in hours          (default 24)
    NOSTROMO_TICK_SKILL         tick.md path (vocabulary source)  (lib)
    NOSTROMO_REPORTS_DIR        runtime dir holding the jsonl     (lib)
    NOSTROMO_INSTRUMENTS_DIR    where the verdict JSON is written (lib)

EXIT CODES: 0 pass · 1 fail (findings) · 2 VACUOUS (stopped measuring = failure).
Read-only: it never mutates git state and never writes outside the verdict file.
"""
from __future__ import annotations

import collections
import importlib.util
import pathlib
import sys
from datetime import datetime, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I14"
SLUG = "category-vocabulary"


def newest_log(d: pathlib.Path):
    """Newest orchestrator-*.jsonl by embedded date (names are ISO-sortable).

    Deliberately does NOT fall back to an older file: if today's log is empty or
    unreadable, that IS the failure and must read VACUOUS, not silently green off
    yesterday's data.
    """
    try:
        cands = [p for p in d.glob("orchestrator-*.jsonl") if p.is_file()]
    except Exception:  # noqa: BLE001
        return None
    if not cands:
        return None
    return sorted(cands, key=lambda p: (p.name, p.stat().st_mtime))[-1]


def _clip(text, n=120):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def main() -> None:
    reports = lib.reports_dir()
    log = newest_log(reports)
    inputs = [log if log else reports, lib.tick_skill_path()]

    if log is None:  # ------------------------------------------------------ V1
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"no orchestrator-*.jsonl in {reports}",
            inputs=inputs,
        )

    rows = lib.read_jsonl(log)  # ------------------------------------------- V2
    if rows is None:
        lib.vacuous(
            ident=IDENT, slug=SLUG, reason=f"{log.name} is unreadable", inputs=inputs
        )
    if not rows:
        lib.vacuous(
            ident=IDENT, slug=SLUG, reason=f"{log.name} has no rows", inputs=inputs
        )

    known, vocab_err = lib.tick_categories()  # ----------------------------- V3
    if vocab_err:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"cannot read the pane-category vocabulary ({vocab_err}) — with no "
                "vocabulary every category is trivially valid or trivially invalid, "
                "and either verdict would be manufactured"
            ),
            inputs=inputs,
        )

    window_h = max(1, lib.env_int("NOSTROMO_CATVOCAB_WINDOW_H", 24))
    now = datetime.now(timezone.utc)

    checked = 0
    no_category = 0
    out_of_window = 0
    seen = collections.Counter()
    bad = collections.defaultdict(
        lambda: {"count": 0, "panes": set(), "first_ts": "", "last_ts": "", "eg": ""}
    )

    for row in rows:
        if not isinstance(row, dict):
            continue
        age = lib.age_minutes(row.get("ts"), ref=now)
        if age is not None and age > window_h * 60:
            out_of_window += 1
            continue
        raw = row.get("category")
        cat = str(raw).strip() if raw is not None else ""
        if not cat:
            no_category += 1
            continue
        checked += 1
        seen[cat] += 1
        if cat in known:
            continue
        rec = bad[cat]
        rec["count"] += 1
        who = row.get("label") or row.get("pane_id")
        if isinstance(who, str) and who.strip():
            rec["panes"].add(who.strip())
        ts = str(row.get("ts") or "")
        if ts:
            rec["first_ts"] = min(rec["first_ts"], ts) if rec["first_ts"] else ts
            rec["last_ts"] = max(rec["last_ts"], ts)
        if not rec["eg"]:
            rec["eg"] = _clip(row.get("reasoning_summary") or "", 100)

    if checked == 0:  # ----------------------------------------------------- V4
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"{len(rows)} rows in {log.name} but 0 carry a `category` within "
                f"{window_h}h ({no_category} without one, {out_of_window} older) — "
                "vocabulary compliance is unmeasurable, which is not a pass"
            ),
            inputs=inputs,
        )

    findings = []
    for cat, rec in sorted(bad.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        findings.append(
            {
                "kind": "off_vocabulary_category",
                "category": cat,
                "row_count": rec["count"],
                "panes": sorted(rec["panes"]),
                "first_ts": rec["first_ts"],
                "last_ts": rec["last_ts"],
                "example_reasoning": rec["eg"],
                "valid_categories": sorted(known),
                "source": str(lib.tick_skill_path()),
                "why": (
                    f"{cat!r} is not one of the {len(known)} categories tick.md "
                    "Step 5 defines; every check keyed on category is blind to "
                    "these rows, and that blindness reads as a pass"
                ),
            }
        )

    if findings:
        worst = ", ".join(f"{f['category']}×{f['row_count']}" for f in findings[:4])
        detail = _clip(
            f"{len(findings)} off-vocabulary categor"
            f"{'y' if len(findings) == 1 else 'ies'} in {checked} rows "
            f"({window_h}h): {worst}",
            180,
        )
    else:
        detail = _clip(
            f"all {checked} categorised rows in {window_h}h use the tick "
            f"vocabulary ({len(seen)} distinct: {', '.join(sorted(seen))})",
            180,
        )

    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail,
        inputs=inputs,
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException as exc:  # never raise — a crashed instrument is not a pass
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument raised {type(exc).__name__}: {exc}",
                inputs=[],
            )
        except SystemExit:
            raise
        except BaseException:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 :: unrecoverable: {exc}")
            sys.exit(2)
