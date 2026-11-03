#!/usr/bin/env python3
"""I10 `escalation-aging` — an escalation row left OPEN past N hours (OP-16, MASTER_PLAN §1b.16).

WHAT IT DETECTS
  Rows in `<reports>/escalations.jsonl` that are older than a threshold and have
  no mechanical evidence of ever being resolved. One FINDING per such row.

THE REAL FAILURE IT CAME FROM
  Escalations are append-only and nothing ever re-checked whether they closed —
  "the controller will remember" was the only control, and it is not a control.
  Concretely, in the live log: the 2026-09-06T11:16 `intent-ledger/ledger_verdict`
  row (`VIOLATED 1 (flag-bridge-plan-execution)`) was still VIOLATED at 22:19,
  eleven hours later, with no clean verdict in between and nothing flagging it.
  Same shape as the credential-rotation ask and the console-401 pairing block:
  raised loudly, then aged silently. This instrument makes aging consequential.

MECHANICAL DEFINITION OF "RESOLVED"  (the log has NO explicit resolution field,
so resolution is DERIVED; this is the whole definition, nothing else counts)
  A row R is RESOLVED if any of:
   (1) EXPLICIT — R carries a truthy `resolved` / `resolved_at` / `resolution`
       field. Truthy excludes: None, False, 0, empty list/dict, and the strings
       "", "false", "no", "0", "none", "null", "unresolved", "open", "pending"
       (case-insensitive). Future-proofing: today no row carries these fields.
   (2) PEER CLOSE — a LATER row with the SAME (label, reason) key that STRUCTURALLY
       asserts closure: a truthy resolution field, or a close-class `state` /
       `disposition` (see _structured_close). Free text NEVER closes: until
       2026-09-23 a later row's text containing "resolved"/"cleared"/"closed" did,
       so a RE-FILE saying "port 443 still closed" closed the older rows of its own
       open streak and restarted the clock (panel wf_aba10f2a-2e0 L2F3).
   (3) CLEAN VERDICT — a LATER row with the same (label, reason) whose text
       reports a clean result: "violated 0", "0 violated", or "ledger clean"
       (the `intent-ledger/ledger_verdict` case, where a subsequent
       `VIOLATED 0` run is the only way that escalation ever closes).
  "LATER" = appears after R in the append-only file AND, when both timestamps
  parse, is not stamped earlier than R (so an out-of-order append cannot
  retroactively "resolve" a newer row).
  The (label, reason) key is compared case-insensitively and whitespace-stripped.
  A resolution is per (label, reason) — a later row of a DIFFERENT kind never
  resolves this one. Deliberately conservative: an unresolvable row stays open.

WHEN A CLOSE IS HONOURED (C5, adversary panel wf_8b4b380d-fc0 — the escalation path could be
satisfied by one sentence). Every closure above must also pass these, per escalation it closes:
   * it says why: a reason of >= 10 characters (MIN_CLOSE_REASON_CHARS; history before
     LEGACY_CLOSE_CUTOFF is kept);
   * a DECISION close — stood_down, superseded, operator_gated — says why in >= 40 characters
     (MIN_DECISION_REASON_CHARS): it is the one that closes without a code delta;
   * an OPERATOR_GATED close cites an OD-<n> that MASTER_PLAN.md carries (lib.od_verified, the
     check close-without-fix applies to an "operator ruled" exemption);
   * a SUPERSEDED close names, in its reason or `closes`, ANOTHER escalation id that exists in
     this log (the one that replaces it);
   * it is not a SAME WRITE: a decision close stamped < 5 minutes after the escalation it closes
     was filed is not honoured (filing and closing at once meant this gate never saw it open),
     and a resolved close that quick is honoured only if close-without-fix (I8) finds it backed
     by an artifact made inside the escalation's window (close_backed());
   * (C0, adversary panel wf_0139ed28-138) from BACKING_REQUIRED_SINCE, EVERY resolved (i.e.
     non-decision) close is honoured only if close_backed() finds it backed, whatever the gap:
     an artifact inside the escalation's window that also NAMES the escalation (I8's C1 link
     rule). Before this, a resolved close 5+ minutes after filing needed only a 10-character
     reason. A close that fixed nothing belongs in a decision close.
  A close that fails one of these closes NOTHING: the escalation stays open, and the finding
  lists each un-honoured close with the rule it failed (`unhonoured_closes`), so the operator can
  see why an escalation they believe closed is still open. The detail line counts them.

NON-VACUITY GUARDS (the deliverable — a green here must mean "measured and clean")
  * file missing / unreadable            -> VACUOUS (exit 2), per spec.
  * file readable but zero rows          -> checked=0, lib.emit forces VACUOUS.
  * rows present but NONE carries a parseable `ts` -> VACUOUS. Without a usable
    timestamp nothing can be aged, so a silent "0 findings" there would be a
    false green — exactly the defect class OP-16 exists to kill.
  `checked` is the real number of rows read from the file. Never padded.

ENV KNOBS
  NOSTROMO_ESCALATION_AGE_H  age threshold in HOURS (default 4)
  NOSTROMO_REPORTS_DIR       runtime dir holding escalations.jsonl (via lib)
  NOSTROMO_INSTRUMENTS_DIR   where the verdict JSON is written (via lib)
  NOSTROMO_I10_BACKING_SINCE test hook: the ISO instant the C0 backing rule starts at (default
                             BACKING_REQUIRED_SINCE; the /tick FLOOR runs with no env)
  NOSTROMO_I10_PR_CACHE_TTL_H hours an OPEN / CLOSED / ABSENT PR state is cached (default 1)
  NOSTROMO_I8_PR_JSON        test hook (close-without-fix's): PR views instead of gh

RESOLVED BY MERGE (harness-review 2026-10-27; see _PR_CITE_RX): an aged escalation whose own rows
  cite a PR (#N, owner/repo#N, PR #N, a github pull URL) that MERGED after its newest filing is
  listed in the verdict's `resolved_by_merge` (id, pr, merged_at) and does not count toward FAIL.
  Nothing is closed: bin/nostromo-escalation-close.py writes the close (the printed `close_with`).
  An unknown or unreachable PR state leaves the escalation aged (fail closed). Every finding
  carries id, severity, age_h and owner (owner / lane / label, else "unowned").

EXIT  0 = pass, 1 = unresolved rows past threshold, 2 = VACUOUS (a FAILURE).
Read-only on the log and git: it writes only its verdict and its PR-state cache
(instruments/escalation-aging-pr-cache.json), and asks gh for the state of cited PRs.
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
import time
from datetime import datetime, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I10"
SLUG = "escalation-aging"

RESOLUTION_FIELDS = ("resolved", "resolved_at", "resolution")
# Matched against a NORMALISED field name, so `resolves`, `resolution`, `resolved`,
# `resolved_at` and `resolvedAt` are all one stem. Deliberately NOT `clos*`: `closes`
# is the explicit-shape pointer and is gated by `closure_reason_ok`, so treating it
# as a bare resolution field here would route around the "say WHY" rule.
# STEM, chosen by measurement rather than by eye: `resolution` does NOT start with
# `resolv` — it is resolu-tion. A first cut used "resolv" and silently DROPPED
# `resolution`, a field the literal tuple had always covered, so four stand-down
# rows lost their resolution and were aged as open escalations. Exactly the defect
# being fixed, re-introduced by the fix, and visible only because the finding count
# went 1 -> 4. The common prefix of resolved / resolves / resolution is "resol".
RESOLUTION_FIELD_STEMS = ("resol", "standdown", "stooddown")
# Fields whose VALUE names the escalation being closed.
POINTER_FIELDS = ("closes",) + RESOLUTION_FIELD_STEMS
FALSEY_STRINGS = {"", "false", "no", "0", "none", "null", "unresolved", "open", "pending"}
RESOLVED_MARKERS = ("resolved", "cleared", "closed", "stand down", "stood down")
CLEAN_VERDICT_MARKERS = ("violated 0", "0 violated", "ledger clean")

# Severity-scaled age thresholds — harness v2 (2026-09-09). The old flat
# NOSTROMO_ESCALATION_AGE_H gave a CRITICAL the same grace as a routine note; a
# critical must block far sooner than a low. The base (env, default 4h) is the
# "med" tier and the fallback for a row with no severity; the multiplier scales it:
# critical=1h, high/major=2h, med=4h, minor/low=8h (at the default base). This is
# the mechanical half of the close-or-block forcing function — the rewritten tick
# treats a non-zero exit here as a HARD BLOCK on the operator surface.
SEVERITY_BLOCK_MULT = {
    "critical": 0.25, "crit": 0.25, "blocker": 0.25,  # panel wf_38331e09-051 C2/F6
    "high": 0.5, "major": 0.5,
    "med": 1.0, "medium": 1.0, "moderate": 1.0,
    "minor": 2.0, "low": 2.0, "info": 2.0,
}


# Priority / SEV vocabularies the fleet also writes, mapped onto the tiers above.
_SEVERITY_ALIASES = {
    "p0": "critical", "sev0": "critical", "sev1": "critical", "s0": "critical", "s1": "critical",
    "p1": "high", "sev2": "high", "s2": "high",
    "p2": "med", "sev3": "med", "s3": "med",
    "p3": "minor", "p4": "minor", "sev4": "minor", "s4": "minor",
    # Every tier alias collapses to ONE canonical word (panel2f18:U1): 'crit' and 'blocker' got the
    # critical threshold but missed the exact-string critical protections below, and 'major' ranked
    # as med in the supersede check, so a critical written as 'crit' could be stood down.
    "crit": "critical", "blocker": "critical", "major": "high",
    "medium": "med", "moderate": "med", "low": "minor", "info": "minor",
}
_PROSE_SEVERITY_RX = re.compile(r"\bseverity\s*[=:]\s*['\"]?([A-Za-z0-9]+)", re.I)


def _canon_severity(value) -> str:
    """'CRITICAL!' -> 'critical', 'P0' -> 'critical', ' Major ' -> 'major'; '' if unrecognised."""
    word = re.sub(r"[^a-z0-9]", "", _norm(value).split()[0]) if _norm(value) else ""
    word = _SEVERITY_ALIASES.get(word, word)
    return word if word in SEVERITY_BLOCK_MULT else ""


def _severity(row) -> str:
    """Normalised severity of an escalation row, or '' when none can be read.

    Adversary panel wf_8b4b380d-fc0 C6: only the exact canonical words worked, so a
    missing field, 'P0' or 'CRITICAL!' fell to the 4 h med tier, and the panel's own
    filings (which state 'severity=critical' in prose) got four times a critical's grace.
    Now the field is normalised (punctuation stripped, P0-P3 / SEV mapped), and a row
    with no usable field is read for a 'severity=<word>' in its prose."""
    got = _canon_severity(_s_get(row, "severity") or _s_get(row, "sev"))
    if got:
        return got
    for key in ("reason", "finding", "claim", "screen_excerpt", "detail"):
        m = _PROSE_SEVERITY_RX.search(str(_s_get(row, key) or ""))
        if m:
            got = _canon_severity(m.group(1))
            if got:
                return got
    return ""


def _sev_threshold(row, base_h) -> float:
    """Age (hours) past which THIS row counts as unattended, scaled by severity.

    A row whose severity cannot be read at all is aged as HIGH (2 h at the default
    base), not med: an unreadable severity must err toward escalating, never toward
    a longer silence (panel wf_8b4b380d-fc0 C6)."""
    sev = _severity(row)
    return base_h * SEVERITY_BLOCK_MULT.get(sev, SEVERITY_BLOCK_MULT["high"])


def _norm(text) -> str:
    """Lowercase; `_` and `-` become spaces; runs of whitespace collapse.

    Normalising BEFORE the match is why the marker tuple stays short: `stand_down`,
    `stand-down` and `Stand Down` all reduce to `stand down`, so the next author who
    reaches for a different separator is covered without another edit here.
    Lengthening the literal tuple instead would have fixed exactly the one spelling
    that had already cost a day, and left the next one silent.

    2026-09-07: w3 stood down a gate escalation with full cited evidence, writing
    `reason: "stand_down"` and pointing at the original from a field named
    `resolves`. Neither matched, so a good-faith close was invisible over one
    underscore and two letters, and I10 aged it to 9 hours.
    """
    return re.sub(r"\s+", " ", re.sub(r"[_\-]+", " ", str(text).lower())).strip()


# A marker preceded, within its own sub-clause, by a negator (lib.negator_before) is NEGATED
# ("still open, not resolved yet", "not yet cleared", "no longer considered closed") and does not
# count. `\b` alone guarded only `unresolved`; "not resolved" matched `resolved` (adversary panel
# wf_c9afd330-240 C3). Three tokens: over-reading negation here only keeps an escalation OPEN.
_NEG_WINDOW = 3


def _negated(n: str, start: int) -> bool:
    """Is the marker at n[start:] negated within its own sub-clause? (n is _norm-ed text.)"""
    return bool(lib.negator_before(n[:start], _NEG_WINDOW))


def _has_marker(text, markers) -> bool:
    """Word-boundary, negation-aware match against the normalised text.

    Boundaries matter as much as normalisation: a bare substring test reads
    `unresolved` as `resolved` and would close an escalation that says the exact
    opposite. `FALSEY_STRINGS` guards that for explicit FIELDS; nothing guarded it
    for free text until now. An occurrence negated in its sub-clause (see _negated)
    does not count; a later un-negated occurrence still does.
    """
    n = _norm(text)
    for m in markers:
        for hit in re.finditer(r"\b" + re.escape(_norm(m)) + r"\b", n):
            if not _negated(n, hit.start()):
                return True
    return False


# A resol*-stem field can still name a PENDING CONDITION rather than assert resolution:
# `resolves_when` / `resolves_if` / `resolves_at` say "this resolves WHEN/AT <x>", i.e. the
# row is STILL OPEN. Treating them as resolution assertions silently auto-closed open
# escalations — the ONE close-or-block gate's own bypass (adversary panel wjhmz9cl7,
# RED-proven: an open severity:critical row +resolves_when returned 0 findings; -resolves_when
# returned 1). Exclude any resol*-stem field carrying a condition/schedule marker; the
# underscore strip catches resolves_at without touching resolved_at (past-tense, legit).
_CONDITION_MARKERS = ("when", "if", "unless", "cond", "crit", "pending", "await", "blocked",
                      "resolvesat", "resolvesby", "resolveby")
def _is_resolution_field(name) -> bool:
    n = _norm(name).replace(" ", "")
    if not any(n.startswith(stem) for stem in RESOLUTION_FIELD_STEMS):
        return False
    if any(m in n.replace("_", "") for m in _CONDITION_MARKERS):
        return False  # pending-condition shape (resolves_when/_if/_at), NOT a resolution assertion
    return True


def _pointer_target(row) -> str:
    """The escalation a row claims to close, from whichever pointer field it used.

    Writers name this field `closes`, `resolves` or `resolution`. Only `closes` and
    the `resolved:<x>` reason-prefix were read, so a pointer written any other way
    pointed at nothing. The trailing parenthetical writers add for context —
    `"gate_measures_wrong_artifact (raised 2026-09-06T23:52:46+10:00)"` — is
    stripped, or the target would never match the key it names.
    """
    if not isinstance(row, dict):
        return ""
    for key, val in row.items():
        k = _norm(key).replace(" ", "")
        if not (k == "closes" or _is_resolution_field(key)):
            continue
        if not isinstance(val, str):
            continue
        target = val.split(" (")[0].strip()
        if target and _norm(target) not in FALSEY_STRINGS:
            return target
    return ""


# The panel/disposition shape `{kind:"resolution", ref:"<reason>", disposition:"<verdict>",
# evidence:"..."}` (written by the adversary-panel / super-tick disposition step). It names its
# target in `ref` and its verdict in `disposition` — NEITHER of which the closes/resol*/text-marker
# detection above reads — so a legitimate close written this way is invisible to I10 and its target
# ages as an open escalation. Measured live 2026-09-09: I10 reported 47 aged, but 50 of the 52 open
# idents already carried a `kind:resolution` row it could not see. This is the exact "close vocabulary
# the reader does not accept" defect this file keeps rediscovering; accepting the shape on the READ
# side is the fix, because rejecting an unambiguous, evidenced disposition buys only a perpetual false
# alarm. `operator_gated` is honoured alongside the close verdicts: an on-record operator deferral IS
# the "or the operator explicitly defers it" branch of the close-or-block rule, so ageing it forever
# is the write-only loop the forcing function exists to prevent.
RESOLUTION_DISPOSITIONS = {
    _norm(d) for d in ("resolved", "superseded", "stood_down", "cleared", "closed", "operator_gated")
}


def _close_state_key(row) -> bool:
    """Does the row carry a CLOSE-CLASS `state` value?

    Only such a value makes a row a close. A finding filed with `state: "open"` (the adversary
    panel's own shape) is an escalation, not a close: treating any `state` key as a closure let a
    finding written `{state: open, resolution: ...}` self-close as born-resolved and skip the
    critical rules (adversary panel wf_fbc01bf3-767 U1, escalation panelfbc0:U1)."""
    if not isinstance(row, dict):
        return False
    return _norm(_s_get(row, "state")) in RESOLUTION_DISPOSITIONS


def _resolution_ref_target(row) -> str:
    """The escalation closed by a `kind:"resolution"` disposition row, or '' when the row is not
    that shape or not a genuine close. Requires a close-class `disposition` (or `state`) AND a
    non-empty `evidence` (or `close_reason`) — a disposition with no reason is deletion with extra
    steps, the same "say WHY" rule the explicit `state`/`closes` shape carries."""
    if not isinstance(row, dict):
        return ""
    if _norm(_s_get(row, "kind")) != "resolution":
        return ""
    if _norm(_s_get(row, "disposition") or _s_get(row, "state")) not in RESOLUTION_DISPOSITIONS:
        return ""
    if not (_s_get(row, "evidence").strip() or _s_get(row, "close_reason").strip()):
        return ""
    target = _s_get(row, "ref").split(" (")[0].strip()
    return target if target and _norm(target) not in FALSEY_STRINGS else ""


def _structured_close(row) -> bool:
    """Does this row STRUCTURALLY assert that its kind is closed? (Never free text.)

    True for a truthy resolution field (`resolved` / `resolved_at` / `resolution` / … — the
    pending-condition shapes `resolves_when`/`_if`/`_at` are excluded by _is_resolution_field)
    or a close-class `state` / `disposition` (what bin/nostromo-escalation-close.py writes:
    resolved | superseded | stood_down, plus cleared/closed/operator_gated)."""
    if not isinstance(row, dict):
        return False
    for field in row:
        if _is_resolution_field(field) and _truthy(row.get(field)):
            return True
    for field in ("state", "disposition"):
        v = _s_get(row, field)
        if v and _norm(v) in RESOLUTION_DISPOSITIONS:
            return True
    return False


def _close_shaped(row) -> bool:
    """A row written as a close (any shape), as opposed to an escalation: never a name a
    superseded close can point at."""
    if not isinstance(row, dict):
        return False
    return (_s_get(row, "label").lower() == "resolution"
            or _s_get(row, "reason").lower().startswith("resolved:")
            or "closes" in row or _close_state_key(row)
            or _norm(_s_get(row, "kind")) == "resolution")


def _close_state(row) -> str:
    """The terminal state a close asserts, _norm()-ed: its `state` / `disposition`, else a
    resolution-field VALUE that names a state (`resolution: "stood_down"`), else a stand-down /
    supersede marker in its reason or excerpt (the legacy `{reason: "stand_down", resolves: …}`
    shape), else "resolved". Over-reading a decision state only raises the bar a close must clear
    (C5), so the text fallback is safe in the direction that matters."""
    for field in ("state", "disposition"):
        v = _norm(_s_get(row, field))
        if v in RESOLUTION_DISPOSITIONS:
            return v
    for field in row:
        if _is_resolution_field(field):
            v = _norm(_s_get(row, field))
            if v in RESOLUTION_DISPOSITIONS:
                return v
    text = _row_text(row)
    if _has_marker(text, ("superseded",)):
        return "superseded"
    if _has_marker(text, ("stand down", "stood down")):
        return "stood down"
    return "resolved"


def _why_text(row, field_asserted: bool = False) -> str:
    """The reason a close gives, as closure_reason_ok reads it: `close_reason` for the explicit
    (`state`/`closes`) shape, else the longest of close_reason / evidence / note / why — plus, for
    a close asserted by a resolution FIELD, that field's own value."""
    if not field_asserted and (_close_state_key(row) or "closes" in row):
        return _s_get(row, "close_reason").strip()
    parts = [_s_get(row, k).strip() for k in ("close_reason", "evidence", "note", "why")]
    if field_asserted:
        # The field's value is the reason ("resolution": "fixed by #748 (abc1234)") — but never an
        # author (`resolved_by`, which the resol* stem also matches) or a time (`resolved_at`):
        # neither says why, and either could otherwise pad a reason past the length bar.
        parts += [_s_get(row, k).strip() for k in row if _is_resolution_field(k)
                  and not _norm(k).replace(" ", "").endswith(("by", "at"))]
    return max(parts, key=len)


_I8 = None
_I8_ERR = ""


def _i8():
    """close-without-fix (I8), imported for close_backed(): whether a close is backed by an
    artifact made inside its escalation's window is decided by ONE implementation for both gates."""
    global _I8, _I8_ERR
    if _I8 is None and not _I8_ERR:
        try:
            p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-close-without-fix.py")
            spec = importlib.util.spec_from_file_location("nostromo_i8_for_i10", p)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _I8 = mod
        except Exception as exc:  # noqa: BLE001
            _I8_ERR = f"{type(exc).__name__}: {exc}"
    return _I8


def _truthy(value) -> bool:
    """Is an explicit resolution field actually asserting resolution?"""
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return value.strip().lower() not in FALSEY_STRINGS
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, (list, tuple, dict, set)):
        return len(value) > 0
    return bool(value)


def _s_get(row, key) -> str:
    """A row field as a stripped string; '' for absent/None/non-scalar."""
    try:
        v = row.get(key)
    except Exception:
        return ""
    if v is None or isinstance(v, (dict, list, tuple, set)):
        return ""
    return str(v).strip()


def _row_text(row) -> str:
    """The text resolution markers are matched against: reason + screen_excerpt."""
    return (_s_get(row, "reason") + " " + _s_get(row, "screen_excerpt")).lower()


def _aware(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _ident(row) -> str:
    """The string that NAMES this row for a human and for `--match`.

    `reason` when there is one; otherwise `id`, which is what the finding shape carries.
    Without the fallback the emitted remedy was literally `--match ''` — a command that
    matches nothing — on exactly the rows the instrument had just started being able to
    see. An alarm that fires with an unusable remedy is only marginally better than one
    that cannot fire.
    """
    # An id-bearing row is named by its id: the reason is a shared enum value ("outage"), and a
    # remedy of `--match 'outage'` would close every row of that reason (panel wf_bea2ab96-315 C7).
    return (_s_get(row, "id") or _s_get(row, "reason") or "").strip()


def _owner(row) -> str:
    """Who an escalation waits on: its `owner`, else its `lane`, else its `label`, else 'unowned'."""
    for k in ("owner", "lane", "label"):
        v = _s_get(row, k)
        if v:
            return v
    return "unowned"


def _key(row):
    """The identity a row is grouped and closed under.

    Falls back to `id` when a row carries NEITHER `label` NOR `reason`, which is the
    adversary-panel/finding shape (`{id, finding, evidence, owner, severity, status}`).

    Without this every such row keys as `("", "")` — one bucket for all of them — and two
    things follow, both measured on the live log 2026-09-07:

      * they silence each other. `resolution_of` scans later rows in the SAME group, so
        ANY newer finding-shaped row aged out every older one. Measured: one 9 h-old
        finding reports 1; add an unrelated finding 6 minutes old and it reports 0. The
        instrument got quieter the busier the log became, which is precisely backwards.
      * they can never be closed by name. `resolution_of` looks up
        `closures_by_reason[key[1]]`, and `key[1]` was `""` while every closure indexes
        under the id it names — so a correct closure could never match the row it closed.

    Twelve distinct open findings shared that one bucket and I10 reported ZERO, including
    three CRITICAL rows open 6.3 hours. A guard that reports success exactly when it has
    stopped working is the worst case, so this is the identity bug, not a tidy-up.
    """
    label = _s_get(row, "label").lower()
    reason = _s_get(row, "reason").lower()
    if not label and not reason:
        ident = _s_get(row, "id").lower().strip()
        if ident:
            # Second slot, so it lands where `closures_by_reason[key[1]]` already looks.
            return ("", ident)
    return (label, reason)


# A legacy `resolved:<x>` closure (no `state`/`closes` fields, written by hand before the
# close CLI existed) used to close its escalation with NO reason at all (adversary panel
# wf_38331e09-051 C2/F4). History is kept: a reason-less legacy closure written BEFORE this
# cutoff still counts. One written after it must say why (close_reason/evidence/note/why),
# and an undateable one fails closed - it cannot be proven to be history.
LEGACY_CLOSE_CUTOFF = datetime(2026, 9, 23, 11, 19, 37, tzinfo=timezone.utc)  # 21:19:37 AEST, when C2 was filed
# A close written at/after this instant closes an id-bearing escalation ONLY by naming its id
# (adversary panel wf_bea2ab96-315 C7). Before it, a close naming the shared REASON ("outage",
# "xo_fault") retired every id-bearing row of that reason filed before it, whatever its label,
# so one close of one outage silently closed every other outage. History is kept: reason-named
# closes written before the cutoff still count, so nothing already closed re-opens.
ID_CLOSE_CUTOFF = datetime(2026, 9, 23, 16, 0, 0, tzinfo=timezone.utc)  # 02:00 AEST 2026-09-24
# After the cutoff, "says why" means at least this many characters — the bar
# bin/nostromo-escalation-close.py enforces on --reason — for every closure shape, so a one-word
# or one-letter reason no longer satisfies it (adversary panel wf_c9afd330-240 C0).
MIN_CLOSE_REASON_CHARS = 10
# C5 (adversary panel wf_8b4b380d-fc0): a DECISION close — no code delta, just a judgement — must
# carry a reason a reader can check, not a sentence fragment; ten characters let "stood down, ok"
# retire a critical. The close CLI enforces the same bar for these states.
DECISION_STATES = {"stood down", "superseded", "operator gated"}   # _norm()-ed
MIN_DECISION_REASON_CHARS = 40
# A decision close stamped this soon after its escalation is a same-write: the row was filed and
# closed in one go, so no reader (and no gate) ever saw it open.
SAME_WRITE_MIN = 5.0
# C0 (adversary panel wf_0139ed28-138, critical): a `resolved` close stamped 5 minutes or more
# after filing needed only a 10-character reason, so every aged-escalation block could be cleared
# by waiting 5 minutes and writing one sentence ("Re-homed to a lane and tracked in the plan;
# restarted." passed). From this instant a RESOLVED (non-decision) close is honoured only when
# close-without-fix finds it backed by an artifact that is inside the escalation's window AND
# names the escalation (close_backed), whatever the gap. A close that fixed nothing is a decision
# close: stood_down / superseded / operator_gated, with their own rules. History before it is kept.
# NOSTROMO_I10_BACKING_SINCE overrides the instant (tests only: the /tick FLOOR runs with no env).
BACKING_REQUIRED_SINCE = datetime(2026, 9, 24, 2, 0, 0, tzinfo=timezone.utc)  # 12:00 AEST


# panel266a:C0/C8 (adversary panel wf_266afc1c-94f, critical): a stood_down close retired ANY
# escalation, critical included, with 40 characters of prose and no evidence, and it retired open
# OPERATOR QUESTIONS (id `opq:...`) that only the operator can answer. From this instant a
# stood_down close is NOT honoured for (a) a critical escalation, which must be resolved with a
# backing artifact, superseded by a named escalation, or operator_gated on an OD; nor (b) an
# operator question (`opq:` id), which is closed only by operator_gated on the OD that records it
# or by a resolved close backed by the answer. History before the instant is kept.
STAND_DOWN_RULES_SINCE = datetime(2026, 9, 24, 7, 50, 0, tzinfo=timezone.utc)  # 17:50 AEST
# A critical escalation cannot be closed operator_gated either (panel5dfb:C5/C9): the operator's
# 2026-09-23 ruling was that CLOSE-OR-BLOCK must force an ANSWER, and an operator_gated close of an
# unanswered critical question turned the surface CLEAR while the question (OD-22, a leaked
# admin-scoped token) stayed unanswered. A critical closes only by a backed resolve or a named
# supersede. Operator questions re-filed under a new -rN id also age from their FIRST filing
# (panel5dfb:C4/C6): a re-file reset the clock, so an unanswered question never reached its threshold.
CRITICAL_GATED_RULES_SINCE = datetime(2026, 9, 24, 9, 0, 0, tzinfo=timezone.utc)  # 19:00 AEST
# panel8547:C1 (adversary panel wf_8547e8e7-29c, critical): the superseded branch never compared
# severities, so a critical could leave this gate in two legal writes: supersede it into ANY open
# lower-severity escalation, then stand that one down (legal for a non-critical). Reproduced PASS on
# fixtures, and 30 of 44 live superseded closes pointed at one med umbrella chain. From this instant a
# superseded close is honoured only when at least one escalation it names that was open at the close
# is of the SAME OR HIGHER severity, so a condition is never carried into a looser tier. An unreadable
# severity counts as med, the tier the gate ages it at. History before the instant is kept.
SUPERSEDE_SEVERITY_RULES_SINCE = datetime(2026, 9, 24, 19, 15, 0, tzinfo=timezone.utc)  # 05:15 AEST 09-25
_SEVERITY_RANK = {"critical": 4, "high": 3, "med": 2, "minor": 1}


def _severity_rank(sev) -> int:
    return _SEVERITY_RANK.get(sev or "med", 2)


def backing_required_since():
    raw = os.environ.get("NOSTROMO_I10_BACKING_SINCE", "").strip()
    t = _aware(lib.parse_ts(raw)) if raw else None
    return t or BACKING_REQUIRED_SINCE


# --- the honour predicate, shared with close-without-fix (its retraction path) ------------------
def closure_reason_ok_row(row, ts) -> bool:
    """A closure only counts if it says WHY.

    Before LEGACY_CLOSE_CUTOFF: the EXPLICIT shape (`state`/`closes`, written by
    nostromo-escalation-close.py) needs a non-empty close_reason, and legacy `resolved:<x>`
    rows are honoured as before, so history does not re-open. At or after it (or undateable):
    every shape needs a reason of at least MIN_CLOSE_REASON_CHARS. A closure that fails this
    closes NOTHING — the escalation stays open and keeps being reported, which is the point.
    """
    row = row or {}
    historical = ts is not None and ts < LEGACY_CLOSE_CUTOFF
    if "state" not in row and "closes" not in row:
        # Legacy closure: honoured if it predates LEGACY_CLOSE_CUTOFF; after it, only if it
        # says why to the close CLI's bar (close_reason/evidence/note/why).
        if historical:
            return True
        why = max((_s_get(row, k).strip() for k in ("close_reason", "evidence", "note", "why")),
                  key=len)
        return len(why) >= MIN_CLOSE_REASON_CHARS
    reason = _s_get(row, "close_reason").strip()
    return bool(reason) if historical else len(reason) >= MIN_CLOSE_REASON_CHARS


def _is_correction(row) -> bool:
    """A `row_type: correction` row: an amendment of an earlier row, never an escalation."""
    return _s_get(row, "row_type").strip().lower() == "correction"


def escalation_names(rows) -> set:
    """The names a superseded close may point at: every escalation's `id`, or the `reason` of an
    id-less (legacy) escalation row. Closure rows never count — a close cannot be superseded by
    another close."""
    names = set()
    for r in rows or ():
        if not isinstance(r, dict) or _close_shaped(r) or _is_correction(r):
            continue
        name = (_s_get(r, "id") or _s_get(r, "reason")).strip().lower()
        if len(name) >= 3:
            names.add(name)
    return names


def _close_text(row) -> str:
    """Every field a close may state its reason or its pointers in, for the name / OD searches."""
    return " ".join(_s_get(row, k) for k in (
        "close_reason", "evidence", "note", "why", "reason", "closes", "ref", "screen_excerpt"
    ))


def names_other_escalations(close_row, esc_row, esc_names) -> list:
    """Every OTHER existing escalation the close names (delimiter-anchored), sorted."""
    own = {x.strip().lower() for x in (_s_get(esc_row, "id"), _s_get(esc_row, "reason")) if x}
    text = _close_text(close_row).lower()
    return [name for name in sorted(set(esc_names) - own)
            if re.search(r"(?<![a-z0-9_\-:.])" + re.escape(name) + r"(?![a-z0-9_\-])", text)]


def names_other_escalation(close_row, esc_row, esc_names) -> str:
    """The first OTHER existing escalation the close names (delimiter-anchored), or ''."""
    names = names_other_escalations(close_row, esc_row, esc_names)
    return names[0] if names else ""


def close_problem_rows(close_row, close_ts, esc_row, esc_ts, esc_names,
                       field_asserted=False, backed_fn=None, open_fn=None, severity_fn=None):
    """None when `close_row` (stamped close_ts) is an HONOURED close of the escalation `esc_row`
    (filed esc_ts), else (rule, why). THE honour predicate: this gate uses it for every close, and
    close-without-fix uses it to decide whether a later decision close RETRACTS an unbacked fix
    claim — so the two gates cannot disagree about what "honoured" means.

    The say-why rule applies to every close (history before LEGACY_CLOSE_CUTOFF kept, as before);
    the C5 rules apply to closes at/after that cutoff (or undateable), the same boundary:
      decision close (stood_down / superseded / operator_gated) says why in >= 40 chars;
      operator_gated cites an OD-<n> that MASTER_PLAN.md carries (lib.od_verified, the same check
        close-without-fix applies to an "operator ruled" exemption);
      superseded names ANOTHER escalation that exists in the log, and, when the caller passes
        open_fn (escalation-aging does), one that was still OPEN when the close was written
        (panel5b3c:C0 / panelfad1:C8: a supersede into an umbrella that was itself already
        closed carried the condition into nothing, so it stopped blocking without being fixed;
        an umbrella closed only AFTER the supersede keeps the supersede honoured);
      not a same-write: a decision close < 5 min after filing is refused, a resolved one stands
        only if backed_fn (default: close-without-fix's close_backed) finds it backed."""
    close_row, esc_row = close_row or {}, esc_row or {}
    state = _close_state(close_row)
    why = _why_text(close_row, field_asserted)
    historical = close_ts is not None and close_ts < LEGACY_CLOSE_CUTOFF
    gap = (None if close_ts is None or esc_ts is None
           else (close_ts - esc_ts).total_seconds() / 60.0)
    when = ("its filing-to-close gap cannot be measured (a ts is missing)" if gap is None
            else f"stamped {gap:.1f} min after the escalation was filed")
    if not field_asserted and not closure_reason_ok_row(close_row, close_ts):
        return ("reason-missing-or-short",
                f"its reason is {len(why)} chars; a close must say why in >= {MIN_CLOSE_REASON_CHARS}")
    if historical:
        return None
    if state in DECISION_STATES and len(why) < MIN_DECISION_REASON_CHARS:
        return ("decision-reason-under-40",
                f"a {state} close says why in {len(why)} chars; a decision close needs "
                f">= {MIN_DECISION_REASON_CHARS}")
    if state == "stood down" and (close_ts is None or close_ts >= STAND_DOWN_RULES_SINCE):
        _cid = _s_get(esc_row, "id").strip()
        if _severity(esc_row) == "critical" and not (
                _cid and lib.od_verified(_close_text(close_row), [_cid],
                                         require=lib.CRITICAL_DOWNGRADE_RE)[0]):
            # The one exception: an operator ruling on record (an OD-<n> definition line in
            # MASTER_PLAN.md that names this id and says it downgrades it), OD-17 2026-09-28.
            return ("critical-stand-down",
                    "a critical escalation cannot be stood down: resolve it with a backing "
                    "artifact or supersede it with a named escalation")
        if _s_get(esc_row, "id").strip().lower().startswith("opq:"):
            return ("operator-question-stand-down",
                    "an open operator question cannot be stood down: only the operator can "
                    "answer it, so close it operator_gated on the OD that records it")
    if (state == "operator gated" and _severity(esc_row) == "critical"
            and (close_ts is None or close_ts >= CRITICAL_GATED_RULES_SINCE)
            and not lib.od_verified(_close_text(close_row),
                                    [_s_get(esc_row, "id").strip()] if _s_get(esc_row, "id").strip() else None,
                                    require=lib.CRITICAL_RULED_RE)[0]):
        # OD-25 (2026-09-28): honoured only when the cited OD's definition line records the
        # operator's RULING; a critical waiting on an unanswered question still blocks.
        return ("critical-operator-gated",
                "a critical escalation cannot be closed operator_gated unless the cited OD's line "
                "records the operator's RULING (OD-25): it keeps blocking until it is resolved with a "
                "backing artifact, superseded by a named escalation, or gated on a ruled OD")
    if state == "operator gated":
        _eid = _s_get(esc_row, "id").strip()
        od_ok, od_why = lib.od_verified(_close_text(close_row), [_eid] if _eid else None)
        if not od_ok:
            return ("operator-gated-no-od",
                    f"an operator_gated close must cite an OD-<n> on record: it {od_why}")
    if state == "superseded" and not names_other_escalation(close_row, esc_row, esc_names):
        return ("superseded-names-no-escalation",
                "a superseded close must name, in its reason or `closes`, ANOTHER escalation "
                "id that exists in this log")
    if state == "superseded" and open_fn is not None:
        named = names_other_escalations(close_row, esc_row, esc_names)
        if not any(open_fn(n, close_ts) for n in named):
            return ("superseded-into-closed-escalation",
                    f"a superseded close must name an escalation that was still OPEN when the close "
                    f"was written; every one it names ({', '.join(named)}) was already closed, so "
                    f"the condition was carried into nothing")
    if (state == "superseded" and severity_fn is not None
            and (close_ts is None or close_ts >= SUPERSEDE_SEVERITY_RULES_SINCE)):
        mine = _severity(esc_row)
        named = names_other_escalations(close_row, esc_row, esc_names)
        live = [n for n in named if open_fn is None or open_fn(n, close_ts)]
        if not any(_severity_rank(severity_fn(n)) >= _severity_rank(mine) for n in live):
            got = ", ".join(f"{n} ({severity_fn(n) or 'unknown'})" for n in live) or "none open"
            return ("superseded-into-lower-severity",
                    f"a {mine or 'med'} escalation can only be superseded into an open escalation of the "
                    f"same or higher severity (it names: {got}); a lower tier may be stood down, which "
                    f"would carry the condition out of the gate without a fix")
    if (gap is None or gap < SAME_WRITE_MIN) and state in DECISION_STATES:
        return ("same-write-decision-close",
                f"a {state} close {when}; a decision close must come >= {SAME_WRITE_MIN:g} min "
                f"after filing, or the escalation was never seen open")
    same_write = gap is None or gap < SAME_WRITE_MIN
    # C0: from BACKING_REQUIRED_SINCE every resolved close needs backing, not only a same-write one.
    backing_rule = close_ts is None or close_ts >= backing_required_since()
    if state not in DECISION_STATES and (same_write or backing_rule):
        rule = "same-write-unbacked-resolved" if same_write else "resolved-unbacked"
        if backed_fn is None:
            i8 = _i8()
            if i8 is None:
                return ("same-write-unverifiable" if same_write else "resolved-unverifiable",
                        f"a resolved close {when}, and close-without-fix could not be loaded to "
                        f"check its backing ({_I8_ERR})")
            backed_fn = i8.close_backed
        try:
            backed, a = backed_fn(close_row, esc_ts, close_ts, esc_row=esc_row)
        except Exception as exc:  # noqa: BLE001 — an unverifiable close is not honoured
            backed, a = False, {"rejections": [("error", f"{type(exc).__name__}: {exc}")]}
        if not backed:
            rej = "; ".join(w for _k, w in (a.get("rejections") or [])[:2])
            return (rule,
                    f"a resolved close {when} stands only if close-without-fix finds it backed "
                    f"by an artifact made inside the escalation's window that names the "
                    f"escalation (a close that fixed nothing is a stood_down / superseded / "
                    f"operator_gated decision close): {rej or 'it cites no checkable artifact'}")
    return None


def _malformed_lines(path: pathlib.Path) -> list:
    """(line_no, snippet) for every non-empty line that is not a JSON object.

    `lib.read_jsonl` skips such lines silently, so an escalation whose row was truncated or
    corrupted vanished from the gate, which then read PASS - or VACUOUS when it was the only
    row (adversary panel wf_38331e09-051 C2/F2). They are counted here, locally, so the shared
    reader's behaviour for other gates is unchanged."""
    bad = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for n, line in enumerate(fh, 1):
                text = line.strip()
                if not text:
                    continue
                try:
                    obj = json.loads(text)
                except Exception:
                    bad.append((n, text[:120]))
                    continue
                if not isinstance(obj, dict):
                    bad.append((n, text[:120]))
    except Exception:
        return []
    return bad


def _malformed_finding(path: pathlib.Path, n: int, snippet: str) -> dict:
    """A malformed line is an escalation whose severity, age and closure cannot be read, so it
    is reported fail-closed (undateable, sorted first) instead of being dropped."""
    return {
        "ts": f"(malformed line {n} - undateable, reported fail-closed)",
        "instances": 1,
        "id": f"(malformed line {n})",
        "owner": "unowned",
        "severity": "(unreadable)",
        "threshold_h": 0.0,
        "label": f"(malformed line {n})",
        "reason": "unparseable escalations.jsonl row - its severity, age and closure cannot be read",
        "age_h": None,
        "excerpt": snippet,
        "close_with": (f"repair line {n} of {path} into one valid JSON object (a gitignored runtime "
                       "log), then close the escalation it holds with bin/nostromo-escalation-close.py"),
    }


# --- RESOLVED BY MERGE (harness-review 2026-10-27) ----------------------------------------------
# Escalations stayed open after the fix they cite had merged, so this gate FAILed on every tick and
# the overdue list was mostly stale (one parse: 129 open, critical 11 / high 92; panelwf0d0352:C1
# cited PR #9798 and stayed open after it merged). An aged escalation whose OWN rows cite a PR that
# MERGED after its newest filing is reported in `resolved_by_merge` and not aged. This gate closes
# nothing: bin/nostromo-escalation-close.py writes the close. Fail closed: a PR merged before the
# filing, an open or absent PR, or a lookup that could not be answered leaves the escalation aged.
# PR state comes from close-without-fix's sources (its NOSTROMO_I8_PR_JSON fixture, its repo list,
# its merged-PR cache), then ONE batched `gh api graphql` call per 100 PRs, cached in
# instruments/escalation-aging-pr-cache.json (MERGED forever; OPEN / CLOSED / ABSENT for
# NOSTROMO_I10_PR_CACHE_TTL_H hours, default 1; failed lookups never).
_PR_CITE_RX = re.compile(
    r"github\.com/(?P<us>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/pull/(?P<un>\d{1,6})(?!\d)"
    r"|(?<![A-Za-z0-9_./-])(?P<rs>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(?P<rn>\d{1,6})\b"
    r"|(?<![A-Za-z0-9_/&#])#(?P<bn>\d{1,6})\b")
_SLUG_OK = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GQL_CHUNK = 100
_FAILED = "FAILED"


def _pr_cites(row) -> set:
    """{(slug lowercased or '' for a bare #N, 'N')} cited in any string field of the row but `ts`."""
    out = set()
    if not isinstance(row, dict):
        return out
    for k, v in row.items():
        if k == "ts" or not isinstance(v, str):
            continue
        for m in _PR_CITE_RX.finditer(v):
            slug = (m.group("us") or m.group("rs") or "").lower()
            n = m.group("un") or m.group("rn") or m.group("bn")
            if n and int(n) > 0:
                out.add((slug, str(int(n))))
    return out


def _pr_cache_path():
    return lib.instruments_dir() / "escalation-aging-pr-cache.json"


def _pr_cache_ttl_s() -> float:
    try:
        return float(os.environ.get("NOSTROMO_I10_PR_CACHE_TTL_H", "1")) * 3600
    except ValueError:
        return 3600.0


def _gql_lookup(pairs) -> dict:
    """{(slug, n): view | None (absent) | _FAILED} for every pair, in batched `gh api graphql` calls."""
    out = {}
    pairs = sorted(set(pairs))
    for i in range(0, len(pairs), _GQL_CHUNK):
        chunk = pairs[i:i + _GQL_CHUNK]
        by_slug: dict = {}
        for slug, n in chunk:
            by_slug.setdefault(slug, []).append(n)
        aliases, parts = {}, []
        for ri, (slug, nums) in enumerate(sorted(by_slug.items())):
            owner, name = slug.split("/", 1)
            fields = " ".join(f"p{n}: pullRequest(number: {n}) {{ number state mergedAt }}" for n in nums)
            parts.append(f'r{ri}: repository(owner: "{owner}", name: "{name}") {{ {fields} }}')
            for n in nums:
                aliases[(slug, n)] = (f"r{ri}", f"p{n}")
        rc, o, e = lib.run(["gh", "api", "graphql", "-f", "query=query { " + " ".join(parts) + " }"],
                           timeout=30)
        try:
            body = json.loads(o) if o.strip() else {}
        except Exception:
            body = {}
        data = body.get("data") if isinstance(body, dict) else None
        data = data if isinstance(data, dict) else {}
        missing = {tuple(x.get("path") or ()) for x in (body.get("errors") or [])
                   if isinstance(x, dict) and x.get("type") == "NOT_FOUND"} if isinstance(body, dict) else set()
        for pair, (ra, pa) in aliases.items():
            repo = data.get(ra)
            if repo is None:
                out[pair] = None if (ra,) in missing else _FAILED
            elif not isinstance(repo, dict) or pa not in repo:
                out[pair] = _FAILED
            elif repo[pa] is None:
                out[pair] = None if (ra, pa) in missing else _FAILED
            elif isinstance(repo[pa], dict):
                out[pair] = {"state": repo[pa].get("state"), "mergedAt": repo[pa].get("mergedAt")}
            else:
                out[pair] = _FAILED
    return out


def _merge_views(cites) -> tuple:
    """-> ({(cite slug, n): [(repo slug, view | None | _FAILED), ...]}, blind_reason or '').

    A bare #N is looked up in every repo close-without-fix knows (observer, execution, also-audit);
    an owner/repo#N or pull-URL cite only in the repo it names."""
    i8 = _i8()
    if i8 is None:
        return {}, f"close-without-fix could not be loaded ({_I8_ERR})"
    try:
        repos = [r[0].lower() for r in i8._pr_repos()]
    except Exception as exc:  # noqa: BLE001
        return {}, f"repo list unreadable: {type(exc).__name__}: {exc}"
    want = {c: ([c[0]] if c[0] else repos) for c in cites}
    if os.environ.get("NOSTROMO_I8_PR_JSON"):
        res = {}
        for c, slugs in want.items():
            got = {}
            for slug, role, _rx, v in i8._pr_views(c[1]):
                slug = slug.lower()
                if slug in slugs and (c[0] or role != "unconfigured"):
                    got[slug] = _FAILED if v.get("_lookup_failed") else v
            res[c] = [(s, got.get(s)) for s in slugs]
        return res, ""
    if not i8._gh_available():
        return {}, "gh has no stored credential"
    try:
        cache = json.loads(_pr_cache_path().read_text())
        cache = cache if isinstance(cache, dict) else {}
    except Exception:
        cache = {}
    now, ttl = time.time(), _pr_cache_ttl_s()
    known, ask = {}, set()
    for slugs_n in {(s, c[1]) for c, slugs in want.items() for s in slugs}:
        slug, n = slugs_n
        if not _SLUG_OK.match(slug):
            known[slugs_n] = _FAILED
            continue
        ent = cache.get(f"{slug}#{n}")
        if isinstance(ent, dict) and (ent.get("state") == "MERGED"
                                      or 0 <= now - float(ent.get("at") or 0) <= ttl):
            known[slugs_n] = None if ent.get("state") == "ABSENT" else ent
            continue
        hit = i8._merged_cache_get(slug, n)
        if isinstance(hit, dict) and str(hit.get("state", "")).upper() == "MERGED":
            known[slugs_n] = hit
            continue
        ask.add(slugs_n)
    if ask:
        got = _gql_lookup(ask)
        for pair, v in got.items():
            known[pair] = v
            if v is _FAILED:
                continue
            cache[f"{pair[0]}#{pair[1]}"] = {"at": now, "state": "ABSENT" if v is None else
                                             str(v.get("state") or "").upper(),
                                             "mergedAt": None if v is None else v.get("mergedAt")}
        try:
            p = _pr_cache_path()
            tmp = p.with_name(p.name + ".tmp")
            tmp.write_text(json.dumps(cache))
            os.replace(tmp, p)
        except OSError:
            pass  # the cache only saves calls; failing to write it never changes a verdict
    return {c: [(s, known.get((s, c[1]), _FAILED)) for s in slugs] for c, slugs in want.items()}, ""


def _cite_verdict(views, newest) -> tuple:
    """-> ('merged', merged_at, slug) when PR merged after `newest` in every repo it exists in,
    else ('unknown', why) or ('not', why). Any failed lookup is unknown: fail closed."""
    if any(v is _FAILED for _s, v in views):
        return ("unknown", "lookup failed in " + ", ".join(s for s, v in views if v is _FAILED))
    found = [(s, v) for s, v in views if isinstance(v, dict)]
    if not found:
        return ("not", "no such PR")
    merged = []
    for s, v in found:
        if str(v.get("state", "")).upper() != "MERGED":
            return ("not", f"{s} is {v.get('state') or 'not merged'}")
        at = _aware(lib.parse_ts(v.get("mergedAt")))
        if at is None:
            return ("unknown", f"{s} has no parseable mergedAt")
        if newest is None or at <= newest:
            return ("not", f"{s} merged {v.get('mergedAt')}, before the newest filing")
        merged.append((at, s, v.get("mergedAt")))
    at, s, raw = max(merged)
    return ("merged", raw, s)


def analyze(path: pathlib.Path):
    """Return a result dict. Raises nothing the caller does not expect."""
    rows = lib.read_jsonl(path)
    if rows is None:
        return {"vacuous": f"{path} is missing or unreadable"}
    malformed = _malformed_lines(path)
    malformed_findings = [_malformed_finding(path, n, snip) for n, snip in malformed]

    # Real lines examined — never padded. A malformed line WAS examined (and is a finding), so it
    # counts: otherwise a file holding only a corrupted critical reads checked=0 and lib.emit
    # forces it to VACUOUS, which never blocks.
    checked = len(rows) + len(malformed)
    if checked == 0:
        return {"vacuous": f"{path} is readable but holds 0 escalation rows"}

    # Per-row facts, computed once.
    facts = []
    for idx, row in enumerate(rows):
        # A `row_type: correction` row amends an earlier row's text (append-only log); it is not an
        # escalation and never ages (escalation-aging-reads-correction-rows: two such rows read as
        # 'AGED severity=(none)' on 1 Nov).
        if not isinstance(row, dict) or _is_correction(row):
            facts.append({"idx": idx, "ok": False, "ts_raw": "", "ts": None,
                          "key": ("", ""), "text": "", "age_h": None,
                          "correction": isinstance(row, dict)})
            continue
        ts_raw = _s_get(row, "ts")
        facts.append({
            "idx": idx,
            "ok": True,
            "row": row,
            "ts_raw": ts_raw,
            "ts": _aware(lib.parse_ts(ts_raw)),
            "key": _key(row),
            "text": _row_text(row),
            "age_h": (lambda m: None if m is None else m / 60.0)(lib.age_minutes(ts_raw)),
        })

    dated = [f for f in facts if f["age_h"] is not None]
    if not dated and not malformed:
        return {"vacuous": (f"{checked} rows read from {path.name} but none carries a "
                            "parseable 'ts' — nothing can be aged")}

    # Index by (label, reason) so the later-row scan stays cheap on a long log.
    groups: dict = {}
    for f in facts:
        if f["ok"]:
            groups.setdefault(f["key"], []).append(f)

    # (4) RESOLUTION-ROW — the controller's ACTUAL convention, observed live on
    # 2026-09-06: a row with label "resolution" and reason "resolved:<original
    # reason>". That lands under a DIFFERENT (label, reason) key than the row it
    # closes, so the same-key scan below could never see it — the instrument
    # would keep reporting rows the controller had already stood down, cry wolf,
    # and get ignored wholesale. Index closures by the reason they NAME.
    closures_by_reason: dict = {}
    for f in facts:
        if not f["ok"]:
            continue
        label, reason = f["key"]
        target = ""
        if reason.startswith("resolved:"):
            target = reason[len("resolved:"):].strip()
        elif label == "resolution" and reason:
            target = reason.strip()
        else:
            # The kind:"resolution"/ref/disposition shape FIRST (most specific), then a
            # generic pointer FIELD (`resolves` / `resolution` / `closes`). Order matters:
            # `_pointer_target` matches any field whose name starts "resol", which includes
            # the AUTHORSHIP field `resolved_by` a resolution row carries — so calling it
            # first returned the author ("orchestrator") as the target and shadowed the real
            # `ref`, indexing all 52 dispositions under garbage. The specific shape wins.
            _row = f.get("row") or {}
            # `.lower()` because the lookup side is `closures_by_reason.get(f["key"][1])`
            # and `_key` lowercases reason/id — an uppercase `ref` (disk_..._RETRACTED,
            # ..._FINAL) would index under a key the lookup can never form, so a genuine
            # disposition of an upper-cased ref stayed invisible. The `resolved:`/`resolution`
            # paths above already come pre-lowercased from `_key`; this makes the pointer/ref
            # path consistent with them.
            target = (_resolution_ref_target(_row) or _pointer_target(_row)).lower()
        if target:
            closures_by_reason.setdefault(target, []).append(f)

    def is_closure_row(f):
        """A closure marker, by the SAME predicate used to index closures above.

        The exclusion below used to test only `label == "resolution"`, while the indexing
        (line ~170) accepts any row whose reason starts with `resolved:`. The controller
        writes closures under the WORKER's label too — e.g.
        {label:"w3", reason:"resolved:lost_bridge_functionality"} — so such a row was
        indexed as a closure AND then aged as if it were an open escalation. Measured
        2026-09-07: that was 1 of the 5 rows I10 was reporting, i.e. the instrument was
        crying wolf about its own closure marker.
        """
        row = f.get("row") or {}
        label = _s_get(row, "label").lower()
        reason = _s_get(row, "reason").lower().strip()
        if label == "resolution" or reason.startswith("resolved:"):
            return True
        # The kind:"resolution"/ref/disposition shape is a closure too — and must never
        # be aged as though it were an open escalation.
        if _resolution_ref_target(row):
            return True
        # A same-kind row that STRUCTURALLY closes an EARLIER open row of its kind (see
        # resolution_of's peer rule) is the closure itself, not a new open instance. Without
        # this it closed the earlier rows and then aged as an open escalation of its own —
        # the self-perpetuating close row. A structured close with NO earlier row of its kind
        # is still a born-resolved finding and ages (panel wyuo24d2m guard kept). It is a
        # closure only if it is HONOURED for at least one earlier row (C5).
        if _structured_close(row) and any(
            _same_escalation(f, g) and g["idx"] < f["idx"]
            and not (f["ts"] is not None and g["ts"] is not None and f["ts"] < g["ts"])
            and peer_close_problem(f, g) is None
            for g in groups.get(f["key"], ())
        ):
            return True
        # A row that names what it closes IS a closure, whatever it called the
        # field — and must never be aged as though it were an open escalation.
        return bool(_pointer_target(row)) and _has_marker(
            _row_text(row), RESOLVED_MARKERS
        )

    def closure_reason_ok(f):
        """A closure only counts if it says WHY — see closure_reason_ok_row()."""
        return closure_reason_ok_row(f.get("row") or {}, f.get("ts"))

    def _same_escalation(a, b):
        """Two rows of one (label, reason) kind are the SAME escalation unless both carry ids
        and the ids differ (panel wf_bea2ab96-315 C7). Distinct ids are distinct incidents:
        one must not supersede, peer-close or absorb the other."""
        ia = _s_get(a.get("row") or {}, "id").strip().lower()
        ib = _s_get(b.get("row") or {}, "id").strip().lower()
        return not (ia and ib and ia != ib)

    # --- C5: is THIS close honoured for THIS escalation? ---------------------------------------
    # One predicate, close_problem_rows(), module-level so close-without-fix calls the same one
    # for its retraction path. These wrappers only cache it and feed it this log's facts.
    esc_names = escalation_names([g["row"] for g in facts if g["ok"]])
    # panel5b3c:C0: the escalation rows each name stands for, so a superseded close can be
    # honoured only when what it names is still open.
    facts_by_name: dict = {}
    for g in facts:
        if g["ok"] and not _close_shaped(g.get("row") or {}):
            nm = (_s_get(g["row"], "id") or _s_get(g["row"], "reason")).strip().lower()
            if len(nm) >= 3:
                facts_by_name.setdefault(nm, []).append(g)
    _open_in_progress: set = set()

    def escalation_open(name, as_of=None):
        """True when some escalation row that `name` stands for was open at `as_of` (the
        superseded close's own time; None = now). A supersede into an umbrella that was open
        when it was written carried the condition there, and it stays honoured when the umbrella
        is later closed: judging openness "now" instead reopened every child the moment its
        umbrella was resolved (the correct supersede-then-fix sequence). A row whose openness is
        being worked out further up this call chain (a supersede cycle) counts as closed, so a
        cycle of supersedes closes nothing."""
        for g in facts_by_name.get(name, ()):
            if g["idx"] in _open_in_progress or g["idx"] in _resolving:
                continue        # its own closure is still being decided: counts as closed
            if is_closure_row(g):
                continue
            _open_in_progress.add(g["idx"])
            try:
                if resolution_of(g) is None:
                    return True
                closed_at = _resolved_at.get(g["idx"])
                if as_of is not None and closed_at is not None and closed_at > as_of:
                    return True     # closed only after the supersede that named it
            finally:
                _open_in_progress.discard(g["idx"])
        return False

    def escalation_severity(name):
        """The highest severity among the escalation rows `name` stands for ('' if none readable)."""
        sevs = [_severity(g.get("row") or {}) for g in facts_by_name.get(name, ())]
        sevs = [x for x in sevs if x]
        return max(sevs, key=_severity_rank) if sevs else ""

    _problems: dict = {}
    unhonoured: dict = {}    # escalation idx -> {(close idx, rule): record}

    def close_problem(later, f, field_asserted=False):
        """None when `later` is an HONOURED close of escalation `f`, else (rule, why)."""
        key = (later["idx"], f["idx"], field_asserted)
        if key not in _problems:
            _problems[key] = close_problem_rows(later.get("row") or {}, later["ts"],
                                                f.get("row") or {}, f["ts"], esc_names,
                                                field_asserted=field_asserted,
                                                open_fn=escalation_open,
                                                severity_fn=escalation_severity)
        return _problems[key]

    def note_unhonoured(f, later, p):
        if p is None:
            return
        rec = unhonoured.setdefault(f["idx"], {})
        rec.setdefault((later["idx"], p[0]), {
            "close_ts": later["ts_raw"] or "(no ts)",
            "state": _close_state(later.get("row") or {}).replace(" ", "_"),
            "rule": p[0],
            "why": p[1][:300],
        })

    def peer_close_problem(g, f):
        """A same-kind row closes its kind only by a STRUCTURED assertion (see _structured_close)
        — and when that assertion is only a close-class `state`/`disposition`, it must also say
        WHY (closure_reason_ok). Otherwise a re-file carrying `state: resolved` and nothing else
        closed the kind, while the same close written with `closes` was refused (the say-WHY
        rule held on one path only; panel wf_c9afd330-240 C0). A truthy resolution field's own
        value is the assertion, as before — but every close, however asserted, must pass the C5
        rules for the escalation it closes. -> None when honoured, else (rule, why)."""
        row = g.get("row") or {}
        if not _structured_close(row):
            return ("not-a-close", "")
        field_asserted = any(_is_resolution_field(k) and _truthy(row.get(k)) for k in row)
        return close_problem(g, f, field_asserted)

    _resolution_cache: dict = {}
    _resolved_at: dict = {}  # escalation idx -> ts of the close that closed it (None = unknown)

    _resolving: set = set()  # escalation idxs whose resolution_of is on the call stack

    def resolution_of(f):
        """None if open, else a short string naming which rule closed it. Memoised: it records
        every un-honoured close it meets, so it must run once per escalation row."""
        if f["idx"] not in _resolution_cache:
            _resolving.add(f["idx"])
            try:
                _resolution_cache[f["idx"]] = _resolution_of(f)
            finally:
                _resolving.discard(f["idx"])
        return _resolution_cache[f["idx"]]

    def _resolution_of(f):
        row = f.get("row")
        if isinstance(row, dict):
            # Rule 1 (inline explicit-field self-close) applies ONLY to a genuine
            # CLOSURE record — a row carrying a closure pointer/state, or labelled/
            # reasoned as a resolution. A plain FINDING row that merely carries an
            # inline resolved/resolution field must NOT self-close (born-resolved
            # defect: panel wyuo24d2m 2026-09-16 — a finding written already-resolved
            # was absorbed and never aged, defeating CLOSE-OR-BLOCK). Such a finding
            # must be closed by a SEPARATE later closure record (rule 2 below).
            _is_closure_record = (
                "closes" in row or _close_state_key(row)
                or _norm(_s_get(row, "label")) == "resolution"
                or _norm(_s_get(row, "reason")).startswith("resolved")
            )
            if _is_closure_record:
                for field in row:
                    if _is_resolution_field(field) and _truthy(row.get(field)):
                        _resolved_at[f["idx"]] = f["ts"]
                        return "explicit:" + field
        own_id = _s_get(row, "id").strip().lower() if isinstance(row, dict) else ""
        # A row whose id IS its reason is named by its id when a close names that string: it
        # was labelled "reason" here, so after ID_CLOSE_CUTOFF no close could ever reach it —
        # not even the `--match <id>` command the finding itself prints.
        by_key = "id" if own_id and own_id == f["key"][1] else "reason"
        candidates = [(c, by_key) for c in closures_by_reason.get(f["key"][1], ())]
        if own_id and own_id != f["key"][1]:
            candidates += [(c, "id") for c in closures_by_reason.get(own_id, ())]
        for later, via in candidates:
            if later["idx"] <= f["idx"]:
                continue
            if f["ts"] is not None and later["ts"] is not None and later["ts"] < f["ts"]:
                continue        # an out-of-order append is not "later"
            if (own_id and via == "reason" and later["ts"] is not None
                    and later["ts"] >= ID_CLOSE_CUTOFF):
                note_unhonoured(f, later, (
                    "id-row-closed-by-shared-reason",
                    f"it names the shared reason {f['key'][1]!r}; after ID_CLOSE_CUTOFF an "
                    f"id-bearing escalation closes only by its id ({own_id!r})"))
                continue        # after the cutoff an id-bearing row closes only by its id
            p = close_problem(later, f)
            if p is not None:
                note_unhonoured(f, later, p)
                continue        # a close that fails a rule closes nothing
            _resolved_at[f["idx"]] = later["ts"]
            return "resolution-row"
        for later in groups.get(f["key"], ()):
            if later["idx"] <= f["idx"]:
                continue
            if f["ts"] is not None and later["ts"] is not None and later["ts"] < f["ts"]:
                continue  # an out-of-order append is not "later"
            # STRUCTURED peer closure only (adversary panel wf_aba10f2a-2e0 L2F3, 2026-09-23).
            # This used to be `_has_marker(text, RESOLVED_MARKERS)`: ANY later same-kind row whose
            # free text contained "resolved/cleared/closed" closed this one — including a RE-FILE
            # saying "port 443 still closed" or "still NOT resolved; lock not cleared". Once #739
            # made the gate age the OLDEST row of an open streak, that closure removed the old
            # rows from the streak and restarted the clock at the re-file (measured: a critical
            # first filed 3 h ago, re-filed 9 min ago with "port 443 still closed" -> PASS rc=0).
            # A word in prose cannot tell a closure from a description of the problem, so a
            # same-kind peer now closes only by a STRUCTURED assertion: a truthy resolution
            # field, or a close-class `state`/`disposition` (the close CLI's shape).
            later_id = _s_get(later.get("row") or {}, "id").strip().lower()
            if own_id and later_id and later_id != own_id:
                continue        # a different escalation that happens to share label+reason
            p = peer_close_problem(later, f)
            if p is None:
                _resolved_at[f["idx"]] = later["ts"]
                return "peer-structured"
            if p[0] != "not-a-close":
                note_unhonoured(f, later, p)
            if _has_marker(later["text"], CLEAN_VERDICT_MARKERS):
                _resolved_at[f["idx"]] = later["ts"]
                return "clean-verdict"
        return None

    hours = lib.env_int("NOSTROMO_ESCALATION_AGE_H", 4)

    # A STAND-DOWN row is a resolution, not an escalation. The controller writes
    # {label:"resolution", reason:"resolved:<original reason>"}; because that pair
    # differs from the original's (label, reason) key it matched nothing, so the
    # original stayed "unresolved" AND the resolution itself was aged as if it were
    # an open escalation. An instrument that counts resolutions as unresolved is
    # measuring the inverse of its name. Pair them explicitly, and never age a
    # resolution row. (Measured 2026-09-07: 7 resolution rows, 7 paired to a real
    # original, 0 orphans — an instrument bug, not a data problem.)
    resolved_reasons = {}
    orphan_resolutions = []
    n_unreasoned_closures = 0
    for f in facts:
        if not f["ok"] or _s_get(f["row"], "label").lower() != "resolution":
            continue
        if not closure_reason_ok(f):
            # THE GUARD MUST HOLD ON EVERY PATH. There are two ways a closure can reach an
            # escalation — this `resolved_reasons` index and `resolution_of`'s
            # `closures_by_reason` — and applying the "say why" rule to only one of them
            # left an unreasoned closure still closing things through the other. Caught by
            # PROOF 3 of the lifecycle proof, which is exactly what it is for.
            n_unreasoned_closures += 1
            continue
        reason = _s_get(f["row"], "reason").lower().strip()
        target = reason.split("resolved:", 1)[-1].strip() if "resolved:" in reason else reason
        if not target:
            continue
        paired = any(
            g["ok"]
            and _s_get(g["row"], "label").lower() != "resolution"
            and _s_get(g["row"], "reason").lower().strip() == target
            and (g["ts"] is None or f["ts"] is None or g["ts"] <= f["ts"])
            for g in facts
        )
        if paired:
            # Keep EVERY resolution, not just "this reason was once resolved". The old form
            # (`resolved_reasons[target] = ts_raw`, then a bare `reason in resolved_reasons`)
            # ignored ordering, so one old stand-down silently closed every LATER re-file of the
            # same reason forever — a recurrence could never age (panel wf_2095d21d-bd5 C3).
            # The whole fact is kept (not just its ts) so the C5 rules can judge it per row.
            resolved_reasons.setdefault(target, []).append(f)
        else:
            orphan_resolutions.append(target)

    def resolved_by_standdown(g) -> bool:
        """True iff a paired stand-down row for g's reason is NOT older than g itself, and is
        honoured for g (close_problem — the C5 rules are pair-wise: same-write is measured
        against THIS row's filing)."""
        closers = resolved_reasons.get(_s_get(g["row"], "reason").lower().strip())
        if not closers:
            return False
        # An id-bearing escalation is not closed by a stand-down that names only the shared
        # reason once ID_CLOSE_CUTOFF has passed (panel wf_bea2ab96-315 C7) — unless its id IS
        # that reason, in which case the stand-down names the id.
        gid = _s_get(g["row"], "id").strip().lower()
        has_id = bool(gid) and gid != _s_get(g["row"], "reason").strip().lower()
        ok = False
        for c in closers:
            r_ts = c["ts"]
            if not (r_ts is None or g["ts"] is None or r_ts >= g["ts"]):
                continue
            if has_id and r_ts is not None and r_ts >= ID_CLOSE_CUTOFF:
                continue
            p = close_problem(c, g)
            if p is None:
                ok = True
            else:
                note_unhonoured(g, c, p)
        return ok

    findings, n_resolved, n_open_young, n_resolution_rows = [], 0, 0, 0
    pending = []   # (finding, PR cites of its streak, newest filing ts): aged unless resolved by merge
    n_superseded = 0
    open_idx = set()   # escalation rows that stay OPEN — the ones an un-honoured close matters to
    for f in facts:
        if not f["ok"]:
            continue
        if is_closure_row(f):
            n_resolution_rows += 1
            continue  # never age a closure marker, whatever label it carries
        if resolved_by_standdown(f):
            n_resolved += 1
            continue
        if resolution_of(f) is not None:
            n_resolved += 1
            continue
        open_idx.add(f["idx"])
        # SUPERSEDED BY A LATER INSTANCE. A recurring machine escalation — the
        # intent-ledger writes one every tick its verdict is non-zero — describes a
        # CONDITION, not an incident. Ageing every past instance turns one live condition
        # into N aged rows and makes the alarm unreadable, which is how it became
        # background noise. Only the LATEST open instance of a kind is unattended; the
        # earlier ones have been re-measured. Counted and reported, never hidden.
        # A later CLOSE of the kind is not a later instance: a structured close that failed a
        # C5 rule for this row must leave this row open, not absorb it (is_closure_row is True
        # only for a close honoured for some earlier row).
        later_same = [
            g for g in groups.get(f["key"], ())
            if g["idx"] > f["idx"]
            and not (f["ts"] is not None and g["ts"] is not None and g["ts"] < f["ts"])
            and _same_escalation(f, g)
            and not is_closure_row(g)
            # A later instance that is itself CLOSED is not a later OPEN instance
            # (panel3a3d:C0): a re-file of a critical at a lower severity, closed by a
            # stand-down that is legal only for the lower tier, used to absorb the critical
            # row here, so the critical left the gate with no honoured close of its own.
            and not resolved_by_standdown(g)
            and resolution_of(g) is None
        ]
        if later_same:
            n_superseded += 1
            continue

        # AGE THE OPEN STREAK, NOT THE LATEST RE-FILE. f is the newest open instance of its
        # kind; every earlier instance that is still unresolved belongs to the SAME open
        # condition. Ageing f from its own ts meant a condition re-filed each tick never
        # aged at all — the forcing function reset itself (panel wf_2095d21d-bd5 C3). An
        # instance closed in between is excluded, so a genuine re-occurrence after a close
        # still starts a fresh clock.
        streak = [
            g for g in groups.get(f["key"], ())
            if g["idx"] <= f["idx"]
            and _same_escalation(f, g)  # distinct ids are distinct incidents (panelabae:C8)
            and not is_closure_row(g)
            and not resolved_by_standdown(g)
            and resolution_of(g) is None
        ] or [f]
        streak_ages = [g["age_h"] for g in streak if g["age_h"] is not None]
        age_h = max(streak_ages) if streak_ages else None
        opened = min((g for g in streak if g["ts"] is not None), key=lambda g: g["ts"], default=f)
        # An operator question re-filed as <id>-r2, -r3 ... is the same unanswered question:
        # age it from the first filing of its base id (panel5dfb:C4/C6).
        _fid = _s_get(f["row"], "id").strip().lower()
        if _fid.startswith("opq:"):
            _base = re.sub(r"-r[0-9]+$", "", _fid)
            _kin = [g for g in facts if g["age_h"] is not None
                    and re.sub(r"-r[0-9]+$", "", _s_get(g["row"], "id").strip().lower()) == _base]
            if _kin:
                _first = max(_kin, key=lambda g: g["age_h"])
                if age_h is None or _first["age_h"] > age_h:
                    age_h, opened = _first["age_h"], _first
        # The STRICTEST severity in the open streak sets the threshold (panel3a3d:C0): reading
        # it from the newest row let a critical re-filed as 'minor' age at 8 h instead of 1 h.
        thr_h = min(_sev_threshold(g["row"], hours) for g in streak)
        if age_h is not None and age_h <= thr_h:
            n_open_young += 1
            continue
        # age_h None = an OPEN escalation with no parseable ts anywhere in its streak. It
        # cannot be proven young, so it is reported (fail closed) instead of being skipped
        # as it was — an undateable row used to vanish under a PASS whenever other rows
        # were dated (panel wf_2095d21d-bd5 C3).
        # Every close that was written for this escalation but NOT honoured, with the rule it
        # failed (C5): an operator who believes it is closed can see exactly why it is not.
        why_open = []
        for g in streak:
            why_open += list(unhonoured.get(g["idx"], {}).values())
        finding = {
            "ts": opened["ts_raw"] or f["ts_raw"] or "(no ts — undateable, reported fail-closed)",
            "instances": len(streak),
            # id, severity, age_h and owner are what /tick's overdue line prints (tick.md).
            "id": _ident(f["row"]) or "(unnamed)",
            "owner": _owner(f["row"]),
            "severity": _severity(f["row"]) or "(none)",
            "threshold_h": round(thr_h, 2),
            # `id` for the finding shape, so the operator sees WHICH finding is aging
            # rather than four identical "(no label)/(no reason)" lines. `label` is the
            # "which row is this" column, and it is also the field the lifecycle proof
            # probes to decide whether the reader can key an id-shaped row at all.
            "label": _s_get(f["row"], "label") or _s_get(f["row"], "id") or "(no label)",
            "reason": _s_get(f["row"], "reason") or "(no reason)",
            "age_h": None if age_h is None else round(age_h, 1),
            "excerpt": _s_get(f["row"], "screen_excerpt")[:120],
            # The exact command, in the finding itself. A protocol that depends on
            # every author remembering a field name has the defect built in: the
            # canonical closer existed at 07:43 on 2026-09-07 and w3 hand-rolled a
            # stand-down at 08:27 anyway. Nothing put the command in front of the
            # writer at the moment the alarm fired, so this does.
            "close_with": (
                "bin/nostromo-escalation-close.py --match %r "
                "--state resolved|superseded|stood_down --reason '<why, with evidence>'"
                % (_ident(f["row"]),)
            ),
        }
        if why_open:
            finding["unhonoured_closes"] = why_open[:5]
        cites = set()
        for g in streak:
            cites |= _pr_cites(g.get("row"))
        newest = max((g["ts"] for g in streak if g["ts"] is not None), default=None)
        if f["ts"] is None:
            newest = None   # the newest filing is undateable: no merge can be shown to follow it
        pending.append((finding, cites, newest))

    # RESOLVED BY MERGE: one batched lookup for every PR the aged escalations cite (see _merge_views).
    resolved_by_merge, merge_blind = [], ""
    all_cites = {c for _f, cs, nw in pending if nw is not None for c in cs}
    views, merge_blind = _merge_views(all_cites) if all_cites else ({}, "")
    for finding, cites, newest in pending:
        hit, notes = None, []
        for c in sorted(cites):
            pr = (f"{c[0]}#{c[1]}" if c[0] else f"#{c[1]}")
            if newest is None:
                notes.append(f"{pr}: newest filing undateable")
                continue
            if c not in views:
                notes.append(f"{pr}: unknown ({merge_blind or 'not looked up'})")
                continue
            verdict = _cite_verdict(views[c], newest)
            if verdict[0] == "merged":
                hit = {"id": finding["id"], "pr": f"{verdict[2]}#{c[1]}", "merged_at": verdict[1],
                       "severity": finding["severity"], "owner": finding["owner"],
                       "filed": finding["ts"],
                       # `--state` first: an aged finding's close_with is `--match <id> --state ...`,
                       # and a reader that picks aged ids out of stdout by that shape must not
                       # count this one.
                       "close_with": ("bin/nostromo-escalation-close.py --state resolved --match %r "
                                      "--reason 'fixed by %s#%s, merged %s'"
                                      % (finding["id"], verdict[2], c[1], verdict[1]))}
                break
            notes.append(f"{pr}: {verdict[0]} ({verdict[1]})")
        if hit:
            resolved_by_merge.append(hit)
            continue
        if notes:
            finding["merge_check"] = "; ".join(notes)[:300]
        findings.append(finding)

    findings.extend(malformed_findings)
    # Undateable findings first (unknown age is treated as the worst case), then oldest first.
    findings.sort(key=lambda d: (d.get("age_h") is None, d.get("age_h") or 0.0), reverse=True)
    undated = sum(1 for f in facts if f["age_h"] is None and not f.get("correction"))
    # Un-honoured closes of escalations that are still OPEN (aged or not yet). A close that failed
    # a rule for a row some OTHER close went on to close does not keep anything open, so it is not
    # counted.
    open_unhonoured = []
    for i in sorted(open_idx):
        for rec in unhonoured.get(i, {}).values():
            open_unhonoured.append(dict(rec, escalation=_ident(rows[i]) or "(unnamed)"))
    return {
        "checked": checked,
        "findings": findings,
        "hours": hours,
        "n_resolved": n_resolved,
        "n_open_young": n_open_young,
        "n_superseded": n_superseded,
        "n_unreasoned_closures": n_unreasoned_closures,
        "undated": undated,
        "malformed": len(malformed),
        "unhonoured": open_unhonoured,
        "resolved_by_merge": resolved_by_merge,
        "merge_blind": merge_blind,
    }


def main() -> None:
    try:
        path = lib.reports_dir() / "escalations.jsonl"
    except Exception as exc:
        path = pathlib.Path("escalations.jsonl")
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[path],
                    reason=f"cannot resolve reports dir: {type(exc).__name__}: {exc}"[:200])
        return

    try:
        result = analyze(path)
    except Exception as exc:
        lib.vacuous(ident=IDENT, slug=SLUG, inputs=[path],
                    reason=f"instrument raised {type(exc).__name__}: {exc}"[:200])
        return

    if result.get("vacuous"):
        lib.vacuous(ident=IDENT, slug=SLUG, reason=str(result["vacuous"])[:200], inputs=[path])
        return

    checked = result["checked"]
    findings = result["findings"]
    hours = result["hours"]
    tail = f"; {result['undated']} undateable" if result["undated"] else ""
    if result.get("malformed"):
        tail += f"; {result['malformed']} MALFORMED line(s) reported fail-closed"
    unh = result.get("unhonoured") or []
    if unh:
        # Printed BEFORE the verdict (the floor publishes the verdict line, not these), and
        # counted ON the verdict line, so an un-honoured close is never silent (C5).
        by_rule: dict = {}
        for u in unh:
            by_rule[u["rule"]] = by_rule.get(u["rule"], 0) + 1
            if sum(by_rule.values()) <= 10:
                print(f"    NOT HONOURED [{u['rule']}] {u['state']} close {u['close_ts']} of "
                      f"{u['escalation'][:60]!r}: {u['why'][:160]}")
        tail += "; %d close(s) NOT honoured (%s)" % (
            len(unh), ", ".join(f"{k}x{v}" for k, v in sorted(by_rule.items())))
    rbm = result.get("resolved_by_merge") or []
    if rbm:
        # Not aged, and not closed either: this gate is read-only, the close CLI writes the close.
        for r in rbm[:10]:
            print(f"    RESOLVED-BY-MERGE {r['id']} ({r['severity']}, owner {r['owner']}): {r['pr']} "
                  f"merged {r['merged_at']} after it was filed; close it with {r['close_with']}")
        if len(rbm) > 10:
            print(f"    RESOLVED-BY-MERGE +{len(rbm) - 10} more (verdict JSON `resolved_by_merge`)")
        tail += (f"; {len(rbm)} not aged: resolved by a PR merged after filing (close each with "
                 f"bin/nostromo-escalation-close.py)")
    if result.get("merge_blind"):
        tail += f"; merge state unreadable ({result['merge_blind'][:60]}), PR cites count as aged"
    # One line per aged item with what /tick's overdue line prints: id, severity, age, owner.
    for f in findings[:25]:
        age = "undateable" if f.get("age_h") is None else f"{f['age_h']}h"
        print(f"    AGED {f.get('id')} severity={f.get('severity')} age={age} owner={f.get('owner')}")
    if len(findings) > 25:
        print(f"    AGED +{len(findings) - 25} more (verdict JSON `findings`: id, severity, age_h, owner)")
    if findings:
        oldest = findings[0].get("age_h")
        oldest = "undateable" if oldest is None else oldest
        uniq: list = []
        for f in findings:
            name = f"{f['label']}/{f['reason']}"
            if name not in uniq:
                uniq.append(name)
        names = ", ".join(uniq[:3]) + (f" +{len(uniq) - 3} more" if len(uniq) > 3 else "")
        # The counts (`tail`) come BEFORE the names: the detail is capped, and a cap that cuts
        # the "N close(s) NOT honoured" count off the verdict line would make it silent again.
        detail = (f"{len(findings)} of {checked} escalations past their severity age threshold "
                  f"(base {hours}h; crit~{hours*0.25:g}h/high~{hours*0.5:g}h; oldest {oldest}h"
                  f"{tail}): {names}")
    else:
        detail = (f"All {checked} escalation rows are resolved or younger than their severity "
                  f"threshold (crit~{hours*0.25:g}h/high~{hours*0.5:g}h/med~{hours:g}h/minor~{hours*2:g}h) "
                  f"({result['n_resolved']} resolved, {result['n_open_young']} open but recent{tail})")

    lib.emit(ident=IDENT, slug=SLUG, checked=checked, findings=findings,
             detail=detail[:280], inputs=[path],
             extra={"resolved_by_merge": rbm, "merge_blind": result.get("merge_blind") or ""},
             # 300, not 220: `id` and `owner` sort before `label`, and the lifecycle proof reads
             # each finding's label from this listing.
             finding_chars=300)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous own the exit code
    except Exception as exc:  # last resort: never raise out of this script
        print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: "
              f"instrument failed to report: {type(exc).__name__}: {exc}")
        sys.exit(2)
