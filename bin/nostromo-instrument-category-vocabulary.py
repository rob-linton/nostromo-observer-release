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

CORRECTION ROWS (adversary panel wf_41fb94dc-5f6 critic #10)
    The decision log is APPEND-ONLY: a bad row is never rewritten. Without a way to discharge
    one, two known-bad rows (2026-09-23T13:57:53, screen_hash "") held this check red for a
    whole 24 h window, so a NEW violation could not change its exit status — an always-red
    check hides new failures exactly as an always-green one does. A LATER row
        {"row_type":"correction","corrects":{"ts":"<the bad row's ts>","pane_id":"<its pane_id>"},
         "reason":"<why, >= 20 chars>"}
    discharges every violation on the row it names. It must come after that row in the log,
    name it exactly (`ts` equal, or equal to the second; `pane_id` equal to its pane_id or
    label), and give a reason of >= 20 characters. The shape the controller already appends —
    `corrects_row_ts` + the correction row's own `pane_id`, the why in `reasoning_summary` — is
    accepted too (see corrections()). A correction that fails any of these
    discharges nothing and is counted on the verdict line. Discharged rows are counted there
    too, in PASS and FAIL alike, so a correction is never silent. Uncorrected and new
    violations still FAIL.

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
    NOSTROMO_PLAN_SHA_CHECK_FROM  rows at/after this RFC 3339 time must carry a
                                master_plan_sha that is a real plan digest
                                (default PLAN_SHA_CHECK_FROM; see its comment)
    NOSTROMO_MASTER_PLAN        current plan path                 (lib)
    NOSTROMO_TICK_SKILL         tick.md path (vocabulary source)  (lib)
    NOSTROMO_REPORTS_DIR        runtime dir holding the jsonl     (lib)
    NOSTROMO_INSTRUMENTS_DIR    where the verdict JSON is written (lib)

EXIT CODES: 0 pass · 1 fail (findings) · 2 VACUOUS (stopped measuring = failure).
Read-only: it never mutates git state and never writes outside the verdict file.
"""
from __future__ import annotations

import collections
import importlib.util
import json
import os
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


MIN_CORRECTION_REASON_CHARS = 20

# PLAN-SHA VALUE CHECK (adversary panel wf_0139ed28-138 C6, panelwf0139:C6). Presence alone
# let 18 rows carry a hand-typed `6bdd648390a8` — a digest of no plan version that ever
# existed — while this gate stayed green. A row's `master_plan_sha` must now be 12-64 hex
# chars AND the leading hex of the sha256 (or blake3) digest of the current MASTER_PLAN.md or
# of a MASTER_PLAN snapshot the loop keeps (reports/orchestrator/**/MASTER_PLAN*.md), or one recorded
# in reports/orchestrator/master-plan-digests.jsonl (the tick snapshot's append-only digest history).
#
# Rows written BEFORE this cutoff are exempt from the VALUE check (presence/emptiness still
# applies): until 2026-09-24 the writers switched between b3sum and sha256 without recording
# which (see the 2026-09-07 b3sum-left-PATH incident), and the plan versions those rows
# digested were not kept as snapshots, so a mismatch there proves nothing about a hand-typed
# value. Today's rows record `master_plan_sha_tool` or are sha256, and the park/pre-edit
# snapshots exist from here on. Override with NOSTROMO_PLAN_SHA_CHECK_FROM (RFC 3339).
PLAN_SHA_CHECK_FROM = "2026-09-24T00:00:00+10:00"
PLAN_SHA_RE = re.compile(r"^[0-9a-f]{12,64}$")
MAX_PLAN_SNAPSHOTS = 500
PLAN_DIGEST_HISTORY = "master-plan-digests.jsonl"   # written by bin/nostromo-tick-snapshot.py


def _blake3_hex(path: pathlib.Path) -> str:
    """blake3 hex of a file via the `blake3` module or the `b3sum` binary; "" when neither."""
    try:
        import blake3  # type: ignore
        return blake3.blake3(path.read_bytes()).hexdigest()
    except Exception:  # noqa: BLE001
        pass
    rc, out, _ = lib.run(["b3sum", "--no-names", str(path)], timeout=20)
    out = (out or "").strip()
    return out if rc == 0 and PLAN_SHA_RE.match(out[:64] or "-") else ""


def plan_digests() -> tuple:
    """-> ({digest_hex: source_name}, [files hashed]) over the current plan and every kept snapshot."""
    cands = [lib.master_plan_path()]
    for base in (lib.reports_dir(), lib.repo_root()):
        try:
            pat = "**/MASTER_PLAN*.md" if base == lib.reports_dir() else "MASTER_PLAN*.md"
            cands += sorted(base.glob(pat))
        except Exception:  # noqa: BLE001
            pass
    digests, seen, used = {}, set(), []
    for p in cands[:MAX_PLAN_SNAPSHOTS]:
        try:
            key = p.resolve()
            if key in seen or not p.is_file():
                continue
            seen.add(key)
            import hashlib
            digests.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), p.name)
            b3 = _blake3_hex(p)
            if b3:
                digests.setdefault(b3, p.name)
            used.append(p)
        except Exception:  # noqa: BLE001
            continue
    # i14-plan-sha-unknown-after-plan-edit: a live-status edit to the gitignored plan keeps no copy, so rows
    # stamped before it read unknown (~300 rows, 14 Oct). bin/nostromo-tick-snapshot.py appends every digest
    # it stamps to this append-only history; a recorded digest is a real plan version.
    hist = lib.reports_dir() / PLAN_DIGEST_HISTORY
    try:
        lines = hist.read_text(errors="replace").splitlines() if hist.is_file() else []
    except OSError:
        lines = []
    recorded = 0
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        for fld in ("sha256", "blake3"):
            v = str(r.get(fld) or "").strip().lower()
            if PLAN_SHA_RE.match(v):
                digests.setdefault(v, f"{PLAN_DIGEST_HISTORY}@{r.get('ts')}")
                recorded += 1
    if recorded:
        used.append(hist)
    return digests, used


def plan_sha_defect(value, digests: dict) -> str:
    """"" when `value` is a real plan digest, else the defect name."""
    v = str(value).strip().lower()
    if not PLAN_SHA_RE.match(v):
        return "malformed"
    if not digests:
        return "unverifiable_no_plan_snapshots"
    return "" if any(d.startswith(v) for d in digests) else "unknown_plan_sha"


def _ts_same(named: str, row_ts: str) -> bool:
    """Does a correction's `corrects.ts` name this row's ts? Equal strings, equal to the second
    (a correction written without the offset or fraction), or the same instant."""
    named, row_ts = named.strip(), row_ts.strip()
    if not named or not row_ts:
        return False
    if named == row_ts or (len(named) == 19 and row_ts[:19] == named):
        return True
    a, b = lib.parse_ts(named), lib.parse_ts(row_ts)
    if a is None or b is None or (a.tzinfo is None) != (b.tzinfo is None):
        return False
    return a == b


def corrections(rows: list) -> tuple:
    """-> (valid, rejected): valid is [(position, ts, pane)] of well-formed correction rows;
    rejected counts correction rows that can discharge nothing (no ts / pane_id, or a reason
    under MIN_CORRECTION_REASON_CHARS).

    Two shapes, because both are written: {"corrects":{"ts","pane_id"},"reason"} (tick.md's), and
    the one the controller already appends in the live log — a full decision row carrying
    `row_type:"correction"`, `corrects_row_ts`, its OWN `pane_id` (the pane whose row it corrects)
    and the why in `reasoning_summary`. Rejecting a shape writers already use would make their
    corrections silent, which is the defect this rule exists to remove."""
    valid, rejected = [], 0
    for pos, row in enumerate(rows):
        if not isinstance(row, dict) or str(row.get("row_type") or "").strip() != "correction":
            continue
        c = row.get("corrects") if isinstance(row.get("corrects"), dict) else {}
        ts = str(c.get("ts") or row.get("corrects_row_ts") or "").strip()
        pane = str(c.get("pane_id") or row.get("pane_id") or row.get("label") or "").strip()
        reason = str(row.get("reason") or row.get("reasoning_summary") or "").strip()
        if not ts or not pane or len(reason) < MIN_CORRECTION_REASON_CHARS:
            rejected += 1
            continue
        valid.append((pos, ts, pane))
    return valid, rejected


def corrected_by(pos: int, row: dict, valid: list):
    """The position of a LATER valid correction naming this row, else None."""
    row_ts = str(row.get("ts") or "")
    names = {str(row.get(k)).strip() for k in ("pane_id", "label") if row.get(k)}
    for cpos, ts, pane in valid:
        if cpos > pos and pane in names and _ts_same(ts, row_ts):
            return cpos
    return None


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
    prov_vals = collections.defaultdict(collections.Counter)
    plan_digs, plan_files = plan_digests()
    sha_from = lib.parse_ts(os.environ.get("NOSTROMO_PLAN_SHA_CHECK_FROM") or PLAN_SHA_CHECK_FROM)
    inputs.append(f"plan digests: {len(plan_files)} MASTER_PLAN file(s) hashed "
                  f"(value check from {os.environ.get('NOSTROMO_PLAN_SHA_CHECK_FROM') or PLAN_SHA_CHECK_FROM})")
    glued = collections.Counter()
    valid_corrections, n_bad_corrections = corrections(rows)
    n_corrected_rows = n_corrected_violations = 0

    for pos, row in enumerate(rows):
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

        # Every violation on this row is collected FIRST, then either discharged as a whole by a
        # later correction row (see CORRECTION ROWS) or recorded — one set of predicates for both.
        hits = []

        # EVERY OTHER closed vocabulary the contract declares — `action` and
        # `tick_bias_applied` today. Kept as separate finding kinds so a reader
        # can tell WHICH field broke: on 2026-09-07 one tick violated three
        # different fields at once and a single merged kind would have read as
        # one problem.
        for fld, allowed in sorted(contract_vocabs.items()):
            raw_v = row.get(fld)
            val = str(raw_v).strip() if raw_v is not None else ""
            if val and val not in allowed:
                hits.append(("vocab", fld, val, allowed))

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
                    hits.append(("prov", fld, "absent", None))
                continue
            v = row.get(fld)
            if isinstance(v, str) and not v.strip():
                hits.append(("prov", fld, "empty", None))
            elif fld == "master_plan_sha" and v is not None:
                # panelwf0139:C6 — the VALUE must be a real plan digest, not merely present.
                rts = lib.parse_ts(row.get("ts"))
                if rts is None or sha_from is None or rts.tzinfo is None or rts >= sha_from:
                    defect = plan_sha_defect(v, plan_digs)
                    if defect:
                        hits.append(("prov", fld, defect, str(v).strip()[:64]))

        # SCREEN-DELTA WITHOUT A SCREEN (adversary panel wf_82abaae7-689 V7, 2026-09-24).
        # `screen_delta_from_last: true` claims the tick compared this pane's screen with the
        # previous one, which needs a screen that was read and hashed. The panel measured the
        # claim on 21/21 of a day's rows while `screen_hash` was absent from 37/37 (headless
        # panes have no screen), so two fields on one row contradicted each other and this
        # validator, which skips an absent `screen_hash`, could not see it. A headless row
        # records `screen_read: false` and makes no screen-delta claim.
        if row.get("screen_delta_from_last") is True:
            sh = row.get("screen_hash")
            if not (isinstance(sh, str) and sh.strip()):
                hits.append(("prov", "screen_delta_from_last", "without_screen_hash", None))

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
                hits.append(("glued", fld, v.strip()[:60], None))

        if cat not in known:
            hits.append(("category", "category", cat, None))

        if not hits:
            continue
        if corrected_by(pos, row, valid_corrections) is not None:
            n_corrected_rows += 1
            n_corrected_violations += len(hits)
            continue

        who = row.get("label") or row.get("pane_id")
        ts = str(row.get("ts") or "")
        for kind, fld, val, allowed in hits:
            if kind == "prov":
                prov[(fld, val)] += 1
                prov_panes[(fld, val)].add(str(row.get("label") or "?"))
                if allowed:
                    prov_vals[(fld, val)][allowed] += 1
                continue
            if kind == "glued":
                glued[(fld, val)] += 1
                continue
            rec = bad[f"{fld}={val}"] if kind == "vocab" else bad[val]
            rec["count"] += 1
            if kind == "vocab":
                rec["field"] = fld
                rec["value"] = val
                rec["allowed"] = sorted(allowed)
            if isinstance(who, str) and who.strip():
                rec["panes"].add(who.strip())
            if ts:
                rec["first_ts"] = min(rec["first_ts"], ts) if rec["first_ts"] else ts
                rec["last_ts"] = max(rec["last_ts"], ts)
            if kind == "category" and not rec["eg"]:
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
        if fld == "master_plan_sha" and defect in ("malformed", "unknown_plan_sha",
                                                   "unverifiable_no_plan_snapshots"):
            findings.append(
                {
                    "kind": f"provenance_{defect}",
                    "field": fld,
                    "defect": defect,
                    "row_count": n,
                    "panes": sorted(prov_panes[(fld, defect)]),
                    "values": dict(prov_vals[(fld, defect)].most_common(10)),
                    "plan_files_hashed": len(plan_files),
                    "why": (
                        f"`master_plan_sha` on {n} row(s) is not the sha256/blake3 digest of the "
                        f"current MASTER_PLAN.md, of any of the {len(plan_files)} kept MASTER_PLAN "
                        f"snapshot(s), or of a version recorded in {PLAN_DIGEST_HISTORY}. A value that matches no plan version shows the field was "
                        "written, not that the plan was read (panelwf0139:C6: 6bdd648390a8 was "
                        "hand-typed on 18 rows). Discharge a known row with a correction row."
                    ),
                }
            )
            continue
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
    # Corrections are counted on the verdict line in PASS and FAIL alike, and placed BEFORE any
    # clipped list, so a discharged row (or a correction that discharged nothing) is never silent.
    corr = []
    if n_corrected_rows:
        corr.append(f"{n_corrected_rows} row(s) / {n_corrected_violations} violation(s) "
                    f"discharged by correction rows")
    if n_bad_corrections:
        corr.append(f"{n_bad_corrections} correction row(s) not honoured "
                    f"(no ts/pane_id or reason < {MIN_CORRECTION_REASON_CHARS} chars)")
    corr_note = f" [{'; '.join(corr)}]" if corr else ""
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
            f"({window_h}h){corr_note}: " + "; ".join(bits),
            260,
        )
    else:
        detail = _clip(
            f"all {checked} rows in {window_h}h{corr_note} satisfy the tick row contract: "
            f"category + {len(contract_vocabs)} closed vocabular(y/ies) "
            f"({', '.join(sorted(contract_vocabs))}) and provenance "
            f"(master_plan_sha matches a kept plan, screen_hash) all valid",
            260,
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
