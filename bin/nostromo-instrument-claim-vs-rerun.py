#!/usr/bin/env python3
"""I7 `claim-vs-rerun` — a worker's "tests green" is a CLAIM until a re-run reproduces it.

WHAT IT DETECTS
    Green-claim rows in the orchestrator decision log ("tests green", "clippy
    clean", "12/12 pass", …) that no INDEPENDENT re-run receipt corroborates.
    Every such claim is a finding.

THE REAL FAILURE IT CAME FROM
    A field-level column-seal shipped GREEN through unit tests, an integration
    test, an interactive verifier, /check-your-work and a controller audit
    Workflow — and produced an unreadable file for every restricted reader.
    Every gate measured the wrong property, and the orchestrator relayed the
    worker's own "GREEN/done" onward as fact. CLAUDE.md's standing rules:
    "a controller endorsement is NOT a second observation", "a commit message /
    self-reported fix-status is a claim, not a result — run the guard before
    repeating it", and "trust the box, not the green". This instrument is the
    mechanical form of that rule: the worker's word is not a control.

MECHANICAL DEFINITION (the choice this instrument makes)
    CLAIM   — one row of the NEWEST top-level `orchestrator-*.jsonl` in
              reports_dir() whose combined free text
                  reasoning_summary + str(action_result) + str(payload)
              contains, case-insensitively, any of:
                  "tests green", "all tests pass", "clippy clean",
                  "analyze clean", "suite green", "ci green",
                  or the regex  <N>/<M> pass|green   ("12/12 pass")
              AND whose `ts` is within NOSTROMO_CLAIM_WINDOW_H hours of now.
              A row whose `ts` will not parse is KEPT (dropping data silently
              is the exact failure this programme exists to stop) and its
              ordering test is waived.
    REFS    — the identifiers a receipt may cite to point at that claim: the
              row's `label` (or legacy `pane`), its `pane_id`, every git sha
              (7-40 hex chars, at least one of a-f) and every PR number
              (`#296`, `PR 296`) appearing in the claim text.
    CORROBORATED — some receipt row R exists with
                  R.exit_code == 0                       (the re-run passed)
              AND R.ts >= claim.ts                       (re-ran AFTER the claim)
              AND norm(R.claim_ref) matches one of the claim's REFS
              where norm() lowercases and strips a leading '#'/'pr'; two hex
              tokens match when one is a >=7-char prefix of the other.
    FINDING — {ts, label, claim, corroborated: false} for every claim that is
              not corroborated.
    checked — the number of CLAIMS parsed (never rows scanned, never 1
              "to be safe").

    A MISSING receipt log is NOT vacuous — it is the loudest possible FAIL:
    every green claim in the window is then unverified by construction. Only a
    missing/unreadable CLAIM log, or zero claims parsed, is vacuous.

THE RECEIPT LOG  (INPUT B) — <reports_dir>/instruments/reruns.jsonl
    One JSON object per line, appended by whoever independently re-runs a gate
    (a watchdog, a CI job, the operator). Fields:
      ts         string  RFC3339 when the re-run FINISHED (e.g. "2026-09-06T22:40:00+10:00")
      claim_ref  string  what it re-ran for: a pane label ("w4"), a pane_id
                         (uuid), a git sha ("f1e5777"), or a PR ("#296")
      cmd        string  the exact command re-run ("cargo test --workspace")
      exit_code  int     the command's REAL exit status (0 == reproduced green)
      by         string  who ran it — must NOT be the pane that made the claim
    Example:
      {"ts":"2026-09-06T22:40:00+10:00","claim_ref":"#296","cmd":"cargo test --workspace",
       "exit_code":0,"by":"watchdog"}

ENV KNOBS
    NOSTROMO_CLAIM_WINDOW_H   claim window in hours            (default 24)
    NOSTROMO_RERUN_LOG        override the receipt log path    (default
                              <reports_dir>/instruments/reruns.jsonl)
    NOSTROMO_REPORTS_DIR      runtime dir holding the logs     (lib)
    NOSTROMO_INSTRUMENTS_DIR  where the verdict JSON is written (lib)
    NOSTROMO_REPO_ROOT        repo root                        (lib)

Exit: 0 pass, 1 fail (uncorroborated claims), 2 VACUOUS (no claims measurable).
Read-only. Mutates no git state.
"""
from __future__ import annotations

import os as _nostromo_os
if _nostromo_os.environ.get("NOSTROMO_LIVE_OPT_IN") != "1":
    raise SystemExit('This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.')

import importlib.util
import os
import pathlib
import re
import sys
from datetime import datetime, timezone

_p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
_s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
lib = importlib.util.module_from_spec(_s)
_s.loader.exec_module(lib)

IDENT = "I7"
SLUG = "claim-vs-rerun"

CLAIM_PHRASES = (
    "tests green",
    "all tests pass",
    "clippy clean",
    "analyze clean",
    "suite green",
    "ci green",
)
# "12/12 pass", "7 / 7 green", "40/40 passing"
RX_RATIO = re.compile(r"\b\d+\s*/\s*\d+\s+(?:tests?\s+)?(?:pass\w*|green)\b", re.I)
RX_SHA = re.compile(r"\b[0-9a-f]{7,40}\b", re.I)
RX_PR = re.compile(r"(?:#|\bpr\s*#?\s*)(\d{1,6})\b", re.I)
RX_WS = re.compile(r"\s+")


def _text(row) -> str:
    """The free text a claim can hide in. Every field is treated as optional."""
    parts = []
    for key in ("reasoning_summary", "action_result", "payload"):
        try:
            val = row.get(key)
        except Exception:
            val = None
        if val is None:
            continue
        parts.append(val if isinstance(val, str) else str(val))
    return RX_WS.sub(" ", " ".join(parts)).strip()


def _matched_phrase(text_lower: str):
    """Return the green-claim pattern that fired, or None."""
    for phrase in CLAIM_PHRASES:
        if phrase in text_lower:
            return phrase
    m = RX_RATIO.search(text_lower)
    return m.group(0).strip() if m else None


def _norm_ref(value) -> str:
    """Lowercase, drop a leading '#'/'pr' so '#296', 'PR 296' and '296' unify."""
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    s = value.strip().lower().lstrip("#").strip()
    if s.startswith("pr"):
        s = s[2:].lstrip("#-: ").strip()
    return s


def _is_hex(s: str) -> bool:
    return len(s) >= 7 and all(c in "0123456789abcdef" for c in s)


def _refs_for(row, text: str) -> list:
    """Every identifier a receipt could legitimately cite for this claim."""
    refs = []
    for key in ("label", "pane", "pane_id"):
        try:
            val = row.get(key)
        except Exception:
            val = None
        if isinstance(val, str) and val.strip():
            refs.append(_norm_ref(val))
    for tok in RX_SHA.findall(text):
        low = tok.lower()
        if any(c in "abcdef" for c in low):  # a bare 7-digit number is not a sha
            refs.append(low)
    for num in RX_PR.findall(text):
        refs.append(_norm_ref(num))
    out = []
    for r in refs:
        if r and r not in out:
            out.append(r)
    return out


def _ref_match(receipt_ref: str, claim_refs: list) -> bool:
    if not receipt_ref:
        return False
    for cr in claim_refs:
        if receipt_ref == cr:
            return True
        if _is_hex(receipt_ref) and _is_hex(cr):
            if receipt_ref.startswith(cr) or cr.startswith(receipt_ref):
                return True
    return False


def _aware(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _newest_claim_log(reports: pathlib.Path):
    """Newest top-level orchestrator-*.jsonl (mtime, then name). None if absent."""
    try:
        cands = [p for p in reports.glob("orchestrator-*.jsonl") if p.is_file()]
    except Exception:
        return None
    if not cands:
        return None

    def key(p):
        try:
            return (p.stat().st_mtime, p.name)
        except Exception:
            return (0.0, p.name)

    return sorted(cands, key=key)[-1]


def main() -> None:
    reports = lib.reports_dir()
    window_h = lib.env_int("NOSTROMO_CLAIM_WINDOW_H", 24)
    if window_h <= 0:
        window_h = 24

    rerun_env = os.environ.get("NOSTROMO_RERUN_LOG")
    rerun_path = (
        pathlib.Path(rerun_env) if rerun_env else reports / "instruments" / "reruns.jsonl"
    )

    claim_log = _newest_claim_log(reports)
    if claim_log is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"no orchestrator-*.jsonl decision log in {reports}",
            inputs=[reports, rerun_path],
        )

    rows = lib.read_jsonl(claim_log)
    if rows is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"decision log unreadable: {claim_log}",
            inputs=[claim_log, rerun_path],
        )

    now = datetime.now(timezone.utc)
    cutoff_min = window_h * 60.0

    # ---- INPUT A: parse the claims -------------------------------------
    claims = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = _text(row)
        if not text:
            continue
        phrase = _matched_phrase(text.lower())
        if not phrase:
            continue
        ts_raw = row.get("ts")
        ts = _aware(lib.parse_ts(ts_raw))
        if ts is not None:
            age = (now - ts).total_seconds() / 60.0
            if age > cutoff_min or age < -cutoff_min:
                continue  # outside the window
        label = row.get("label") or row.get("pane") or row.get("pane_id") or "?"
        claims.append(
            {
                "ts": ts_raw if isinstance(ts_raw, str) else "",
                "ts_dt": ts,
                "label": str(label),
                "phrase": phrase,
                "text": text,
                "refs": _refs_for(row, text),
            }
        )

    if not claims:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=(
                f"0 green claims in the last {window_h}h of {claim_log.name} "
                f"({len(rows)} rows scanned) — nothing to corroborate"
            ),
            inputs=[claim_log, rerun_path],
        )

    # ---- INPUT B: the independent re-run receipts -----------------------
    receipts_raw = lib.read_jsonl(rerun_path)
    receipts = []
    for r in receipts_raw or []:
        if not isinstance(r, dict):
            continue
        try:
            code = r.get("exit_code")
            code = int(code) if code is not None and not isinstance(code, bool) else None
        except Exception:
            code = None
        receipts.append(
            {
                "ref": _norm_ref(r.get("claim_ref")),
                "exit_code": code,
                "ts": _aware(lib.parse_ts(r.get("ts"))),
                "by": r.get("by"),
                "cmd": r.get("cmd"),
            }
        )
    green = [r for r in receipts if r["exit_code"] == 0 and r["ref"]]

    # ---- the check ------------------------------------------------------
    findings = []
    for c in claims:
        ok = False
        for r in green:
            if not _ref_match(r["ref"], c["refs"]):
                continue
            if c["ts_dt"] is not None:
                if r["ts"] is None or r["ts"] < c["ts_dt"]:
                    continue  # re-run predates the claim: proves nothing
            ok = True
            break
        if ok:
            continue
        snippet = c["text"][:140]
        refs = ", ".join(c["refs"][:6]) or "none"
        findings.append(
            {
                "ts": c["ts"],
                "label": c["label"],
                "claim": f'"{c["phrase"]}" [refs: {refs}] :: {snippet}',
                "corroborated": False,
            }
        )

    checked = len(claims)
    if receipts_raw is None:
        why = f"no rerun receipt log at {rerun_path.name}"
    elif not green:
        why = f"{len(receipts)} receipts, 0 usable (exit 0 + claim_ref)"
    else:
        why = f"{len(green)} exit-0 receipts"
    detail = (
        f"{checked} green claims in {window_h}h of {claim_log.name}; "
        f"{len(findings)} lack an independent re-run ({why})."
    )
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail[:140],
        inputs=[claim_log, rerun_path],
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise  # lib.emit / lib.vacuous exiting with the contract's code
    except Exception as exc:  # never raise — an unhandled error is not a pass
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument error: {type(exc).__name__}: {exc}",
                inputs=[lib.reports_dir()],
            )
        except SystemExit:
            raise
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: hard error: {exc}")
            sys.exit(2)
