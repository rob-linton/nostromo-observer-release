#!/usr/bin/env python3
"""I6 `fleet-inbox-live` — is the Fleet Inbox actually VISIBLE, and is anything pending?

WHAT IT DETECTS
  1. a docked ship with a PENDING QUESTION nobody has surfaced;
  2. a ship reading `health=online` on top of STALE (>5 min) or NEVER-IDENTIFIED
     data, and GHOST records (an endpoint with no instance_id);
  3. the case that matters most — the inbox CANNOT BE READ AT ALL. A "0" that
     means "cannot see" must NEVER render as a green "none pending".

THE REAL FAILURE IT COMES FROM (2026-09-06)
  The controller never polled the ship inbox; the operator had to say so. When
  the poller was finally written it "instantly exposed 0 = cannot see" — the
  console had been answering with an empty list while the credential/login path
  was the thing that was broken. Model intention ("I'll check the inbox") is not
  a control; this instrument is.

HOW IT WORKS — it FOLDS IN the shipped poller, it does not re-implement it.
  `reports/orchestrator/fleet-inbox-poll.sh` (OP-15 B8) already owns the console
  login + `/api/questions` + `/api/fleet` reads and the trustworthiness rules.
  Its contract:
      exit 2 + a line containing "UNKNOWN"   -> cannot read credential / login
                                                failed / response unparseable
      otherwise stdout:
          "INBOX: open_badge=<b> questions=<n>"
          "   PENDING q=<id> ship=<id> :: <text>"
          "   ⚠ GHOST RECORD endpoint=<ep> health=<h>"
          "   ⚠ <id> health=<h> BUT identified=<i> summary_age=<m> — NOT trustworthy"
          "   ok <id> health=<h> age=<n>ms open_questions=<n>"
  This instrument runs it, maps UNKNOWN -> VACUOUS (exit 2), and turns each
  PENDING / ghost / untrustworthy line into a finding (exit 1).

THE NON-VACUITY GUARD (the deliverable)
  Every "cannot see" path exits 2, never 0:
    * poller missing or not executable                  -> VACUOUS
    * poller exit 2, or "UNKNOWN" anywhere in its output -> VACUOUS
    * poller exits any other non-zero code               -> VACUOUS
    * poller exits 0 but prints no recognisable "INBOX:" header -> VACUOUS
    * poller exits 0 but 0 ships AND 0 questions parsed  -> VACUOUS
  `checked` is the REAL count: ships parsed + questions listed. Parsing is done
  on ASCII markers ("GHOST RECORD" / "NOT trustworthy" / "PENDING q=" / "ok "),
  not on the ⚠ glyph, so a locale hiccup cannot silently drop ships.
  Cross-checks that catch a lying zero even when the poller exits 0:
    * open_badge > 0 while 0 questions are listed;
    * header declares more questions than lines listed (the poller prints qs[:10]);
    * open_badge unreadable/absent (badge state is UNKNOWN, not 0);
    * an "ok" ship reporting open_questions>0 while the inbox lists none.

ENV KNOBS
  NOSTROMO_INBOX_POLLER    explicit path to the poller. If set but missing/not
                           executable -> VACUOUS (never silently substituted).
  NOSTROMO_REPORTS_DIR     runtime dir (lib). When set, the poller is looked up
                           ONLY at <reports>/fleet-inbox-poll.sh — the hardcoded
                           fallback is skipped, so pointing the instrument at an
                           empty runtime dir reads as VACUOUS instead of quietly
                           measuring some other fleet.
  NOSTROMO_INBOX_TIMEOUT   seconds to allow the poller (default 45).
  NOSTROMO_INSTRUMENTS_DIR where the verdict JSON is written (lib).
  NOSTROMO_REPO_ROOT       repo root (lib).
  FLAGBRIDGE_GATE_URL / FLAGBRIDGE_PASS are consumed by the poller itself and
  are inherited, never read or printed here.

Exit: 0 pass · 1 findings · 2 VACUOUS (cannot see — treat as a FAILURE).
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

IDENT = "I6"
SLUG = "fleet-inbox-live"
FALLBACK_POLLER = (
    "/home/reviewer/src/nostromo-observer/reports/orchestrator/"
    "fleet-inbox-poll.sh"
)

# ---- load the shared contract library by path (filenames are hyphenated) ----
try:
    _p = pathlib.Path(__file__).resolve().with_name("nostromo-instrument-lib.py")
    _s = importlib.util.spec_from_file_location("nostromo_instrument_lib", _p)
    lib = importlib.util.module_from_spec(_s)
    _s.loader.exec_module(lib)
except Exception as _e:  # pragma: no cover - library itself is the last resort
    print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: cannot load "
          f"nostromo-instrument-lib.py ({_e}) — instrument is not measuring.")
    sys.exit(2)


def locate_poller():
    """Return (path_or_None, [candidates_considered]).

    Order: NOSTROMO_INBOX_POLLER -> <reports_dir>/fleet-inbox-poll.sh -> the
    absolute shipped path. The absolute fallback is used ONLY when the operator
    has not scoped us with NOSTROMO_REPORTS_DIR (see docstring).
    """
    cands = []
    env = os.environ.get("NOSTROMO_INBOX_POLLER")
    if env:
        cands.append(pathlib.Path(env))
    else:
        try:
            cands.append(lib.reports_dir() / "fleet-inbox-poll.sh")
        except Exception:
            pass
        if not os.environ.get("NOSTROMO_REPORTS_DIR"):
            cands.append(pathlib.Path(FALLBACK_POLLER))
    for c in cands:
        try:
            if c.is_file() and os.access(str(c), os.X_OK):
                return c, cands
        except Exception:
            continue
    return None, cands


def parse_poller_stdout(out: str) -> dict:
    """Parse the poller's line contract. Pure string work — never raises."""
    r = {
        "header": False,
        "badge_raw": None,
        "declared_questions": None,
        "pending": [],
        "ghosts": [],
        "untrusted": [],
        "ok_ships": [],
    }
    for raw in (out or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("ACTION:"):
            continue
        if line.startswith("INBOX:"):
            r["header"] = True
            m = re.search(r"open_badge=(\S+)", line)
            r["badge_raw"] = m.group(1) if m else None
            m = re.search(r"questions=(\d+)", line)
            if m:
                try:
                    r["declared_questions"] = int(m.group(1))
                except Exception:
                    r["declared_questions"] = None
            continue
        if "PENDING q=" in line:
            q = re.search(r"q=(\S+)", line)
            ship = re.search(r"ship=(\S+)", line)
            text = line.split("::", 1)[1].strip() if "::" in line else ""
            r["pending"].append({
                "q": q.group(1) if q else "?",
                "ship": ship.group(1) if ship else "?",
                "text": text[:110],
            })
            continue
        if "GHOST RECORD" in line:
            ep = re.search(r"endpoint=(\S+)", line)
            h = re.search(r"health=(\S+)", line)
            r["ghosts"].append({
                "endpoint": ep.group(1) if ep else "?",
                "health": h.group(1) if h else "?",
            })
            continue
        if "NOT trustworthy" in line:
            m = re.search(
                r"([^\s]+)\s+health=(\S+)\s+BUT\s+identified=(\S+)\s+summary_age=(\S+)",
                line,
            )
            r["untrusted"].append({
                "ship": m.group(1) if m else "?",
                "health": m.group(2) if m else "?",
                "identified": m.group(3) if m else "?",
                "summary_age": m.group(4) if m else "?",
            })
            continue
        if line.startswith("ok "):
            m = re.search(r"^ok\s+(\S+)", line)
            h = re.search(r"health=(\S+)", line)
            oq = re.search(r"open_questions=(\S+)", line)
            open_q = None
            if oq:
                try:
                    open_q = int(oq.group(1))
                except Exception:
                    open_q = None
            r["ok_ships"].append({
                "ship": m.group(1) if m else "?",
                "health": h.group(1) if h else "?",
                "open_questions": open_q,
                "open_questions_raw": oq.group(1) if oq else None,
            })
    return r


def main() -> None:
    poller, cands = locate_poller()
    inputs = [str(c) for c in cands] or ["<no poller candidate>"]

    if poller is None:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason="inbox poller unavailable — UNKNOWN, not zero "
                   f"(no executable poller at: {', '.join(inputs)})",
            inputs=inputs,
        )
        return

    timeout = lib.env_int("NOSTROMO_INBOX_TIMEOUT", 45)
    rc, out, err = lib.run([str(poller)], timeout=timeout)
    blob = f"{out}\n{err}"

    # ---- every "cannot see" path is VACUOUS, never a green zero -------------
    if rc == 2 or "UNKNOWN" in blob:
        first = ""
        for line in blob.splitlines():
            if "UNKNOWN" in line:
                first = line.strip()[:120]
                break
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason="inbox reports UNKNOWN (cannot see) — a 0 here would mean "
                   f"CANNOT SEE, not 'none pending' [rc={rc}] {first}",
            inputs=[str(poller)],
        )
        return

    if rc != 0:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason=f"inbox poller exited rc={rc} — cannot see the fleet inbox; "
                   f"UNKNOWN, not zero ({(err or out).strip()[:100]})",
            inputs=[str(poller)],
        )
        return

    p = parse_poller_stdout(out)

    if not p["header"]:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason="poller exited 0 but printed no 'INBOX:' header — output "
                   "unrecognised, so the inbox state is UNKNOWN, not zero",
            inputs=[str(poller)],
        )
        return

    ships = len(p["ghosts"]) + len(p["untrusted"]) + len(p["ok_ships"])
    questions = len(p["pending"])

    if ships == 0 and questions == 0:
        lib.vacuous(
            ident=IDENT,
            slug=SLUG,
            reason="poller exited 0 but listed 0 ships AND 0 questions — that is "
                   "not-seeing, not an empty inbox; UNKNOWN, not zero",
            inputs=[str(poller)],
        )
        return

    # ---- findings ----------------------------------------------------------
    findings: list = []
    for q in p["pending"]:
        findings.append({
            "kind": "pending_question",
            "q": q["q"],
            "ship": q["ship"],
            "text": q["text"],
            "why": "a docked ship is waiting on an answer — surface it THIS TICK",
        })
    for g in p["ghosts"]:
        findings.append({
            "kind": "ghost_record",
            "endpoint": g["endpoint"],
            "health": g["health"],
            "why": "fleet record has no instance_id — the ship is not identified",
        })
    for u in p["untrusted"]:
        findings.append({
            "kind": "untrustworthy_ship",
            "ship": u["ship"],
            "health": u["health"],
            "identified": u["identified"],
            "summary_age": u["summary_age"],
            "why": "reads online over stale/unidentified data — not trustworthy",
        })

    badge = p["badge_raw"]
    badge_n = None
    if badge is not None:
        try:
            badge_n = int(badge)
        except Exception:
            badge_n = None
    if badge is None or badge_n is None:
        findings.append({
            "kind": "badge_unreadable",
            "open_badge": badge,
            "why": "open_badge is absent/non-numeric — badge state is UNKNOWN, "
                   "so 'no questions' cannot be trusted",
        })
    elif badge_n > 0 and questions == 0:
        findings.append({
            "kind": "badge_without_questions",
            "open_badge": badge_n,
            "why": "badge says questions are open but the list is empty — the "
                   "zero means CANNOT SEE, not 'none pending'",
        })

    declared = p["declared_questions"]
    if isinstance(declared, int) and declared > questions:
        findings.append({
            "kind": "questions_truncated",
            "declared": declared,
            "listed": questions,
            "why": "more questions exist than the poller listed — unseen pending "
                   "questions",
        })

    for s in p["ok_ships"]:
        if isinstance(s["open_questions"], int) and s["open_questions"] > 0 and questions == 0:
            findings.append({
                "kind": "ship_open_questions_unlisted",
                "ship": s["ship"],
                "open_questions": s["open_questions"],
                "why": "ship reports open questions the inbox does not list — "
                       "the inbox zero is not trustworthy",
            })

    checked = ships + questions
    detail = (
        f"Fleet inbox live: {ships} ship(s) "
        f"({len(p['ok_ships'])} ok/{len(p['untrusted'])} stale/{len(p['ghosts'])} ghost), "
        f"{questions} question(s) listed, badge={badge}; {len(findings)} finding(s)."
    )
    lib.emit(
        ident=IDENT,
        slug=SLUG,
        checked=checked,
        findings=findings,
        detail=detail[:140],
        inputs=[str(poller)],
    )


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # absolutely never raise out of an instrument
        try:
            lib.vacuous(
                ident=IDENT,
                slug=SLUG,
                reason=f"instrument crashed before it could measure: {type(e).__name__}: {e}",
                inputs=["<crash>"],
            )
        except Exception:
            print(f"[{IDENT} {SLUG}] VACUOUS checked=0 findings=0 :: crashed ({e})")
            sys.exit(2)
