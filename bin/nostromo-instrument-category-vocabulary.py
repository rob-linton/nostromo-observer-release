#!/usr/bin/env python3
"""I14 category-vocabulary — a decision row that violates the tick ROW CONTRACT.

    NAME: the slug stays `category-vocabulary` because it is the stable id in the
    registry, the verdict filename and the intent ledger, and renaming would
    orphan those. It now validates the whole row contract, not just `category`;
    every finding names the FIELD that broke so the verdict never depends on the
    slug being read as the scope.

WHAT IT DETECTS
    Every decision row in `reports/orchestrator/orchestrator-YYYY-MM-DD.jsonl`
    carries a `category`. The tick skill defines a CLOSED vocabulary of eight
    (`.nostromo-review-agent/commands/tick.md` Step 5). This instrument fails when a row carries
    anything outside it.

THE REAL FAILURE IT COMES FROM
    2026-09-07: ONE bad tick (t347, during the account-cap outage) wrote THREE
    distinct schema violations and only ONE had a check. 5 rows carried an
    invented `category`; 4 carried `action: "hold"`, outside the closed action
    vocabulary, which NOTHING validated; and all 6 carried no `master_plan_sha`
    at all — the field that mechanically proves the plan was read that tick.

    Widening this instrument one field at a time would have re-created the gap,
    so the vocabularies are read GENERICALLY from the contract block and every
    closed vocabulary it declares is validated. A fourth violation nobody had
    reported turned up the same way: 24 rows carrying `screen_hash: ""` while
    categorising panes from their screens.

    The original finding: the orchestrator stamped panes `cap_killed_turn`, a
    category it invented. I1 `idle-vs-open-work` keys on the vocabulary, so those panes were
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
import re
import sys
from datetime import datetime, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

UUID_EXACT = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I
)
UUID_IN = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I
)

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
    # The window is 24 h, not "since local midnight" (panel wf_8b4b380d-fc0 C3): the previous
    # log's rows inside the window still count, so a violation does not vanish at midnight.
    # The newest log alone still decides VACUOUS above.
    _win_h = max(1, lib.env_int("NOSTROMO_CATVOCAB_WINDOW_H", 24))
    _cut = datetime.now(timezone.utc).timestamp() - _win_h * 3600.0
    for _older in sorted(p for p in reports.glob("orchestrator-*.jsonl")
                         if p.is_file() and p != log and p.stat().st_mtime >= _cut):
        rows = (lib.read_jsonl(_older) or []) + rows

    known, vocab_err = lib.tick_categories()  # ----------------------------- V3
    contract_vocabs, contract_fields, contract_err = lib.tick_row_contract()
    if not vocab_err and contract_err:
        vocab_err = contract_err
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
        lambda: {"count": 0, "panes": set(), "first_ts": "", "last_ts": "", "eg": "",
                 "field": "category", "value": "", "allowed": None}
    )
    prov = collections.Counter()
    prov_panes = collections.defaultdict(set)
    glued = collections.Counter()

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

        # EVERY OTHER closed vocabulary the contract declares — `action` and
        # `tick_bias_applied` today. Kept as separate finding kinds so a reader
        # can tell WHICH field broke: on 2026-09-07 one tick violated three
        # different fields at once and a single merged kind would have read as
        # one problem.
        for fld, allowed in sorted(contract_vocabs.items()):
            raw_v = row.get(fld)
            val = str(raw_v).strip() if raw_v is not None else ""
            if not val or val in allowed:
                continue
            rec = bad[f"{fld}={val}"]
            rec["count"] += 1
            rec["field"] = fld
            rec["value"] = val
            rec["allowed"] = sorted(allowed)
            who_v = row.get("label") or row.get("pane_id")
            if isinstance(who_v, str) and who_v.strip():
                rec["panes"].add(who_v.strip())
            ts_v = str(row.get("ts") or "")
            if ts_v:
                rec["first_ts"] = min(rec["first_ts"], ts_v) if rec["first_ts"] else ts_v
                rec["last_ts"] = max(rec["last_ts"], ts_v)

        # PROVENANCE. `master_plan_sha` is MANDATORY on every row (tick.md: "every
        # row carries master_plan_sha ... the mechanical proof the plan was
        # referenced"). `screen_hash` is conditional — "present whenever a screen
        # was read" — so its ABSENCE is legitimate and its EMPTINESS is not.
        #
        # Absent and empty are tracked as different defects because empty is the
        # dangerous one: `"master_plan_sha": ""` satisfies any `in row` test and
        # any truthiness-free presence check, and it is what a `$(b3sum ...)`
        # yields when the binary is gone — no error, no output, a load-bearing
        # field silently blank.
        for fld, mandatory in (("master_plan_sha", True), ("screen_hash", False)):
            if fld not in row:
                if mandatory:
                    prov[(fld, "absent")] += 1
                    prov_panes[(fld, "absent")].add(str(row.get("label") or "?"))
                continue
            v = row.get(fld)
            if isinstance(v, str) and not v.strip():
                prov[(fld, "empty")] += 1
                prov_panes[(fld, "empty")].add(str(row.get("label") or "?"))

        # GLUED FIELDS (the 2026-08-09 defect). A `set -- $row` loop in zsh glued
        # `pane_id`+`label` into one field across 135 rows, and the "schema
        # verified clean" check of the day looked only at the two fields just
        # added. The tell is a field that CONTAINS a uuid without BEING one.
        # Deliberately not "pane_id must be a uuid": 18 legitimate rows carry
        # pane_id='controller', and a rule that fires on those would be switched
        # off. Measured 0 across all 1858 rows, and fires on both shapes of the
        # original glue.
        for fld in ("pane_id", "label"):
            v = row.get(fld)
            if not isinstance(v, str) or not v.strip():
                continue
            if UUID_IN.search(v) and not UUID_EXACT.match(v.strip()):
                glued[(fld, v.strip()[:60])] += 1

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
    for key, rec in sorted(bad.items(), key=lambda kv: (-kv[1]["count"], kv[0])):
        fld = rec["field"]
        val = rec["value"] or key
        allowed = rec["allowed"] if rec["allowed"] is not None else sorted(known)
        findings.append(
            {
                "kind": f"off_vocabulary_{fld}",
                "field": fld,
                "value": val,
                "row_count": rec["count"],
                "panes": sorted(rec["panes"]),
                "first_ts": rec["first_ts"],
                "last_ts": rec["last_ts"],
                "example_reasoning": rec["eg"],
                "valid_values": allowed,
                "source": str(lib.tick_skill_path()),
                "why": (
                    f"{val!r} is not one of the {len(allowed)} values tick.md "
                    f"defines for `{fld}`; every check keyed on {fld} is blind to "
                    "these rows, and that blindness reads as a pass"
                ),
            }
        )

    for (fld, defect), n in sorted(prov.items(), key=lambda kv: (-kv[1], kv[0])):
        findings.append(
            {
                "kind": f"provenance_{defect}",
                "field": fld,
                "defect": defect,
                "row_count": n,
                "panes": sorted(prov_panes[(fld, defect)]),
                "source": str(lib.tick_skill_path()),
                "why": (
                    f"`{fld}` is {defect} on {n} row(s). "
                    + (
                        "It is the mechanical proof the plan was read that tick, so a "
                        "row without it proves nothing."
                        if fld == "master_plan_sha"
                        else "A row that categorised a pane FROM ITS SCREEN while carrying "
                        "no screen hash claims an observation it has no evidence for."
                    )
                    + (
                        " EMPTY is the dangerous form: it satisfies any `field in row` "
                        "test and is exactly what a command substitution yields when its "
                        "binary is absent — no error, no output, a load-bearing field "
                        "silently blank."
                        if defect == "empty"
                        else ""
                    )
                ),
            }
        )

    for (fld, val), n in sorted(glued.items(), key=lambda kv: (-kv[1], kv[0])):
        findings.append(
            {
                "kind": "glued_field",
                "field": fld,
                "value": val,
                "row_count": n,
                "why": (
                    f"`{fld}` contains a uuid without being one — the 2026-08-09 "
                    "shape where a zsh `set -- $row` loop glued pane_id+label into "
                    "one field across 135 rows while the schema check of the day "
                    "looked only at the two fields just added"
                ),
            }
        )

    vocab_hits = [f for f in findings if f["kind"].startswith("off_vocabulary_")]
    prov_hits = [f for f in findings if f["kind"].startswith("provenance_")]
    if findings:
        bits = []
        if vocab_hits:
            bits.append(
                ", ".join(f"{f['field']}={f['value']}×{f['row_count']}" for f in vocab_hits[:3])
            )
        if prov_hits:
            bits.append(
                ", ".join(f"{f['field']} {f['defect']}×{f['row_count']}" for f in prov_hits[:3])
            )
        detail = _clip(
            f"{len(findings)} row-contract violation(s) in {checked} rows "
            f"({window_h}h): " + "; ".join(bits),
            190,
        )
    else:
        detail = _clip(
            f"all {checked} rows in {window_h}h satisfy the tick row contract: "
            f"category + {len(contract_vocabs)} closed vocabular(y/ies) "
            f"({', '.join(sorted(contract_vocabs))}) and provenance "
            f"(master_plan_sha, screen_hash) all valid",
            190,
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
