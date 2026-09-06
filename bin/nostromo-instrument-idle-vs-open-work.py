#!/usr/bin/env python3
"""I1 `idle-vs-open-work` — a pane parked idle while its own lane still has open work.

WHAT IT DETECTS
    For every pane in `reports/orchestrator/pane-state.json`: if the pane's MOST
    RECENT category is idle-ish ({"done", "idle_prompt"}) and its screen has not
    moved for more than NOSTROMO_IDLE_MIN minutes, AND the MASTER_PLAN ledger
    still carries at least one unchecked `- [ ]` line naming that pane, the pane
    is FALSELY DONE — it is sitting still on top of work that is demonstrably
    not finished. One finding per such pane.

THE REAL FAILURE IT COMES FROM
    2026-09-06: three panes were categorised `done` and left parked for 36
    minutes (~1.8 pane-hours of lost capacity) while their MASTER_PLAN items were
    still unchecked. Nothing failed — the controller simply had to *remember* to
    cross-check "done" against the ledger, and did not. Per OP-16 (§1b.16),
    model intention is not a control: this is the machine that makes it one.

MECHANICAL DEFINITIONS (chosen here, so the verdict is reproducible)
    vocabulary    = the closed category set PARSED FROM `.nostromo-review-agent/commands/tick.md`
                    Step 5, never retyped here (a retyped copy only grades itself
                    and drifts the moment Step 5 changes).
    idle          = last element of `last_categories` is in the vocabulary and is
                    NOT one of {"busy_progressing", "busy_stuck"} — those two are
                    the only categories asserting a turn is in flight. Everything
                    else (`idle_prompt`, `done`, `error`, `drifting`,
                    `permission_prompt`, `unclear`) describes a parked pane that
                    will not resume on its own. (Most recent is LAST in the list.)
    unknown       = a category OUTSIDE that vocabulary. Counted, NAMED and FAILED
                    — never skipped. See V6.
    idle_minutes  = now − `last_screen_at` (RFC3339, any offset), in minutes.
    open item     = a MASTER_PLAN line matching `^\\s*[-*]\\s*\\[ \\]` (a `- [x]`
                    line is CLOSED and never counts).
    owned by pane = the line mentions the pane's label as a standalone token,
                    case-insensitively, where "standalone" excludes neighbouring
                    [0-9A-Za-z_] AND dashes/slashes. Dashes are treated as word
                    characters on purpose: it stops the gap range "W1–W6" from
                    being read as a mention of pane `w1`, while still matching
                    "— w4 ⚠ IN FLIGHT", "(w4)", "w3's", "→ w6;". The alias
                    "cso-<label>" is always tried too (and, for a label that is
                    already prefixed, the bare suffix: `cso-w5` ⇄ `w5`).

NON-VACUITY GUARDS (the deliverable — this check must never go green blind)
    V1  pane-state.json missing / unreadable / not an object  → VACUOUS
    V2  zero panes enumerated                                 → VACUOUS
    V3  MASTER_PLAN missing / unreadable / empty              → VACUOUS
    V4  MASTER_PLAN contains ZERO checkbox lines at all (no `- [ ]` AND no
        `- [x]`) → VACUOUS. Format drift would otherwise make "no open items"
        trivially true and paint every parked pane green. A plan with `- [x]`
        lines but zero `- [ ]` lines is a GENUINE pass (DIRECTIVE #0: the work
        really is finished and idle is correct).
    V5  zero panes are EVALUABLE (a pane is evaluable only with a non-empty
        label AND a parseable `last_screen_at` AND a readable most-recent
        category) → VACUOUS. Without this, a schema rename silently converts
        the instrument into a machine that always passes.
    V6  a pane carries a category OUTSIDE the tick vocabulary → FINDING, naming
        the category and the panes. Until 2026-09-07 this was a bare `continue`
        that discarded the pane *after* counting it as evaluable, so the verdict
        claimed full coverage over input it had thrown away — a check reporting
        on panes it never examined. The vocabulary itself being unreadable is
        VACUOUS, because then "unrecognised" cannot be told from "working".

ENV KNOBS
    NOSTROMO_IDLE_MIN         idle threshold in minutes            (default 20)
    NOSTROMO_IDLE_ITEMS_SHOWN open-item texts quoted per finding   (default 3)
    NOSTROMO_REPORTS_DIR      runtime dir holding pane-state.json  (lib)
    NOSTROMO_MASTER_PLAN      MASTER_PLAN.md path                  (lib)
    NOSTROMO_INSTRUMENTS_DIR  where the verdict JSON is written    (lib)

EXIT CODES: 0 pass · 1 fail (findings) · 2 VACUOUS (stopped measuring = failure).
Read-only: it never mutates git state and never writes outside the verdict file.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import json
import os
import pathlib
import re
import sys
import urllib.request

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I1"
SLUG = "idle-vs-open-work"

# The ONLY two categories that assert a turn is IN FLIGHT. Everything else in the
# tick vocabulary describes a pane that is parked and will not resume on its own,
# so "idle-ish" is derived as (vocabulary − working) rather than listed by hand.
# Listing idle categories by hand is what broke this instrument: the list read
# {"done", "idle_prompt"}, so a pane stamped `error` — the mapping tick.md gives
# for `headless_state == "error"`, i.e. a headless worker whose last turn died and
# which nothing will restart — was dropped on the floor. Measured 2026-09-07:
# w3 and cso-w5 sat at headless_state=error for 228 minutes with 39 open plan
# items while this instrument reported "no pane is idle".
WORKING_CATEGORIES = frozenset({"busy_progressing", "busy_stuck"})
CHECKBOX_RE = re.compile(r"^\s*[-*]\s*\[(?P<mark>[ xX])\]\s*(?P<text>.*)$")
# Dashes/slashes count as word characters so "W1–W6" is not a mention of "w1".
BOUNDARY = r"[0-9A-Za-z_\-‐‑‒–—/]"



def _broker_idle():
    """{key: idle_seconds} from the broker's `GET /panes` — the INDEPENDENT subject.

    Why not pane-state.json's `last_screen_at`: the controller rewrites that field
    for every pane on every fire, so its age is bounded by the tick cadence and can
    never cross a 20-minute threshold. The guard written for "panes parked 36
    minutes" could not detect that condition by construction. Measured 2026-09-07:
    last_screen_at ages were 0.5-6.5 min across six panes while the broker reported
    w1 at 407 s — the two disagree, and only the broker's is the pane's real
    idleness.

    Returns (mapping, error). A broker we cannot read is an ERROR, never an empty
    mapping: "could not measure" must never be reported as "nothing is idle".
    """
    base = (os.environ.get("OBSERVER_TERM_BROKER_URL") or "http://127.0.0.1:8910").rstrip("/")
    tdir = os.environ.get("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") or str(pathlib.Path.home() / ".observer-term-review")
    try:
        token = pathlib.Path(tdir, "token").read_text(encoding="utf-8").strip()
    except Exception as e:  # noqa: BLE001
        return {}, f"broker token unreadable at {tdir}/token: {e}"
    req = urllib.request.Request(
        f"{base}/panes", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            rows = json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        return {}, f"broker {base}/panes unreachable: {e}"
    if not isinstance(rows, list):
        # /panes is a BARE ARRAY; a wrapper would mean the contract moved.
        return {}, f"broker /panes returned {type(rows).__name__}, expected a list"
    out = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        secs = row.get("idle_for_secs")
        if not isinstance(secs, (int, float)):
            continue
        for k in (row.get("label"), row.get("pane_id")):
            if isinstance(k, str) and k.strip():
                out[k.strip().lower()] = float(secs)
    return out, None


def _panes(raw):
    """Yield (pane_key, pane_dict) from whatever shape pane-state.json has."""
    out = []
    if isinstance(raw, dict):
        for key, val in raw.items():
            out.append((str(key), val if isinstance(val, dict) else {}))
    elif isinstance(raw, list):
        for i, val in enumerate(raw):
            if isinstance(val, dict):
                out.append((str(val.get("pane_id") or val.get("id") or i), val))
            else:
                out.append((str(i), {}))
    return out


def _label(pane):
    for key in ("label", "name", "pane_label"):
        v = pane.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _latest_category(pane):
    """Most recent category (the list is oldest-first, newest LAST)."""
    cats = pane.get("last_categories")
    if isinstance(cats, list):
        for item in reversed(cats):
            if isinstance(item, str) and item.strip():
                return item.strip()
    elif isinstance(cats, str) and cats.strip():
        return cats.strip()
    for key in ("last_category", "category"):
        v = pane.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def _mention_patterns(label):
    variants = {label}
    low = label.lower()
    if low.startswith("cso-"):
        if len(label) > 4:
            variants.add(label[4:])
    else:
        variants.add("cso-" + label)
    pats = []
    for v in sorted(variants):
        v = v.strip()
        if not v:
            continue
        pats.append(
            re.compile(
                r"(?<!" + BOUNDARY + r")" + re.escape(v) + r"(?!" + BOUNDARY + r")",
                re.IGNORECASE,
            )
        )
    return pats


def _clip(text, n=150):
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def main():
    ps_path = lib.reports_dir() / "pane-state.json"
    plan_path = lib.master_plan_path()
    inputs = [ps_path, plan_path]

    threshold = lib.env_int("NOSTROMO_IDLE_MIN", 20)
    shown = max(1, lib.env_int("NOSTROMO_IDLE_ITEMS_SHOWN", 3))

    # ---- INPUT A: pane state -------------------------------------------- V1/V2
    raw = lib.read_json(ps_path)
    if raw is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"pane-state.json missing or unreadable at {ps_path}",
            inputs=inputs,
        )
    panes = _panes(raw)
    if not panes:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"pane-state.json holds 0 panes ({ps_path})",
            inputs=inputs,
        )

    # ---- INPUT B: MASTER_PLAN ledger ------------------------------------ V3/V4
    try:
        plan_text = plan_path.read_text(encoding="utf-8", errors="replace")
    except Exception:
        plan_text = None
    if not plan_text or not plan_text.strip():
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"MASTER_PLAN missing, unreadable or empty at {plan_path}",
            inputs=inputs,
        )

    open_items, closed_count = [], 0
    for lineno, line in enumerate(plan_text.splitlines(), start=1):
        m = CHECKBOX_RE.match(line)
        if not m:
            continue
        if m.group("mark") == " ":
            open_items.append((lineno, m.group("text").strip()))
        else:
            closed_count += 1
    if not open_items and closed_count == 0:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                "MASTER_PLAN contains no `- [ ]`/`- [x]` ledger lines at all "
                f"(format drift?) at {plan_path}"
            ),
            inputs=inputs,
        )

    # ---- the idleness subject: the BROKER, not our own file ---------------
    broker_idle, broker_err = _broker_idle()
    if broker_err:
        # Not vacuous — LOUD. Being unable to measure idleness is a failure of the
        # instrument's premise, and must never be reported as "no pane is idle".
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                "cannot read pane idleness from the broker "
                f"({broker_err}) — idleness is unmeasurable, which is a FAILURE, "
                "never 'no pane is idle'"
            ),
            inputs=inputs + [broker_err],
        )

    # ---- the category vocabulary: read from the tick skill, never retyped -- V6
    known_categories, vocab_err = lib.tick_categories()
    if vocab_err:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"cannot read the pane-category vocabulary ({vocab_err}) — without "
                "it an unrecognised category is indistinguishable from a working "
                "pane, which is the exact silent-skip this instrument must not do"
            ),
            inputs=inputs + [str(lib.tick_skill_path())],
        )
    idle_categories = known_categories - WORKING_CATEGORIES

    # ---- evaluate every pane ---------------------------------------------- V5
    checked = len(panes)
    evaluable = 0
    matched_to_broker = 0
    idle_panes = 0
    working_panes = 0
    unknown_seen = {}
    findings = []

    for key, pane in panes:
        label = _label(pane)
        category = _latest_category(pane)
        # The BROKER's idleness, never the controller's own last_screen_at (which
        # it rewrites every fire, capping the age at the tick cadence).
        secs = None
        for k in (label, pane.get("pane_id"), key):
            if isinstance(k, str) and k.strip().lower() in broker_idle:
                secs = broker_idle[k.strip().lower()]
                break
        idle_min = None if secs is None else secs / 60.0
        if idle_min is not None:
            matched_to_broker += 1
        if not label or not category or idle_min is None:
            continue
        evaluable += 1
        if category not in known_categories:
            # LOUD, never a silent `continue`. The old code discarded the pane here
            # while still counting it in `evaluable`, so the denominator claimed
            # full coverage over input the instrument had thrown away. An invented
            # category must be named and must fail — and it is NOT a reason to stop
            # measuring this pane, because the broker's clock is independent of
            # whatever the controller chose to stamp.
            unknown_seen.setdefault(category, []).append(label)
        elif category in WORKING_CATEGORIES:
            working_panes += 1
            continue
        idle_panes += 1
        if idle_min <= threshold:
            continue

        pats = _mention_patterns(label)
        mine = [
            (ln, txt)
            for ln, txt in open_items
            if any(p.search(txt) for p in pats)
        ]
        if not mine:
            continue

        findings.append(
            {
                "kind": "idle_with_open_work",
                "pane": key,
                "label": label,
                "idle_min": round(idle_min, 1),
                "last_category": category,
                "threshold_min": threshold,
                "open_item_count": len(mine),
                "gated_on": _clip(pane.get("gated_on") or "", 80),
                "open_items": [f"L{ln}: {_clip(txt)}" for ln, txt in mine[:shown]],
            }
        )

    if evaluable == 0:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"{checked} panes present but 0 evaluable — none carry a label + "
                "parseable last_screen_at + a category (schema drift?)"
            ),
            inputs=inputs,
        )

    # An off-vocabulary category is its own finding: the controller invented a
    # category, and every check keyed on the vocabulary is blind to those panes.
    idle_findings = list(findings)
    for cat, labels in sorted(unknown_seen.items()):
        findings.append(
            {
                "kind": "unknown_category",
                "category": cat,
                "panes": sorted(set(labels)),
                "valid_categories": sorted(known_categories),
                "source": str(lib.tick_skill_path()),
                "why": (
                    f"category {cat!r} is not in the tick vocabulary; panes stamped "
                    "with it are invisible to every category-keyed check"
                ),
            }
        )

    bad_vocab = ", ".join(
        f"{c} ({'/'.join(sorted(set(v)))})" for c, v in sorted(unknown_seen.items())
    )
    # The denominator must describe what was actually MEASURED, partitioned. The
    # old line said "N/N panes evaluable, 0 idle", which reads as full coverage
    # even when panes were discarded unexamined.
    census = (
        f"{evaluable}/{checked} evaluable ({idle_panes} idle-ish, "
        f"{working_panes} working, {len(unknown_seen)} off-vocabulary)"
    )
    if idle_findings and unknown_seen:
        who = ", ".join(f["label"] for f in idle_findings[:3])
        detail = _clip(
            f"{len(idle_findings)} pane(s) idle >{threshold}m with unchecked plan "
            f"items ({who}); off-vocabulary category: {bad_vocab}; {census}",
            180,
        )
    elif idle_findings:
        who = ", ".join(f["label"] for f in idle_findings[:4])
        detail = _clip(
            f"{len(idle_findings)} pane(s) idle >{threshold}m with unchecked plan "
            f"items ({who}); {len(open_items)} open items in the ledger; {census}",
            180,
        )
    elif unknown_seen:
        detail = _clip(
            f"off-vocabulary category stamped by the controller: {bad_vocab} — "
            f"panes so stamped are invisible to category-keyed checks; {census}",
            180,
        )
    else:
        detail = _clip(
            f"No pane is idle >{threshold}m with open lane work: {census}, "
            f"{len(open_items)} open plan items",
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
