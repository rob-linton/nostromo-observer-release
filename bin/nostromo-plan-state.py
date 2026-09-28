#!/usr/bin/env python3
"""nostromo-plan-state.py — this ship's PLAN_STATE, and whether the HARNESS CHANGE FREEZE is on.

Harness v3 (operator ruling 2026-09-28, "hard freeze"): while a product plan is in flight
(`PLAN_STATE: IN_FLIGHT` in MASTER_PLAN.md §2), the orchestrator makes NO harness changes at all —
no edit, commit or PR to the observer repo's tracked files (loop files, bin/, CLAUDE.md, broker/,
term/, …), not even to fix a loop-breaking defect. Defects go to the harness backlog
(bin/nostromo-harness-backlog.py) and to the operator. The operator lifts the freeze for a bounded
window only through /harness-review, which records a GRANT here.

Usage:
  nostromo-plan-state.py                 one line: PLAN_STATE=<state> freeze=ON|OFF (<why>)
  nostromo-plan-state.py --json          the same as a JSON object
  nostromo-plan-state.py --check         exit 3 when the freeze is ON, 0 when OFF (for scripts)
  nostromo-plan-state.py --grant --minutes N --by operator --reason '<why, >= 20 chars>'
                                         (the OPERATOR, from their own terminal: refused in a shell
                                         Claude Code marks with CLAUDECODE, and by the freeze hook)
  nostromo-plan-state.py --revoke --by operator --reason '<why>'   (closing a window: allowed anywhere)

State files (gitignored runtime, under reports/orchestrator/):
  .harness-unfreeze      the active grant {granted_at, until, by, reason}; ignored once expired
  harness-freeze.jsonl   append-only audit of every grant and revoke, and of every PLAN_STATE change
                         any reader observes (so a plan flipped out of IN_FLIGHT to lift the freeze
                         leaves a record, whichever tool made the edit)
  .plan-state-last       the last PLAN_STATE observed (for that audit)

Env: NOSTROMO_MASTER_PLAN (plan path), NOSTROMO_REPORTS_DIR (runtime dir). A missing plan, or a plan
with no PLAN_STATE line (the template), is NOT frozen: there is no product plan in flight.
"""
import argparse
import datetime
import json
import os
import pathlib
import re
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
STATE_RX = re.compile(r"^`?PLAN_STATE:\s*`?([A-Za-z_]+)", re.M)
FROZEN_STATES = {"IN_FLIGHT"}
MAX_GRANT_MIN = 480


def plan_path() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_MASTER_PLAN") or (REPO / "MASTER_PLAN.md"))


def reports_dir() -> pathlib.Path:
    return pathlib.Path(os.environ.get("NOSTROMO_REPORTS_DIR") or (REPO / "reports" / "orchestrator"))


def read_state():
    """-> (state or None, error or None). None state means no PLAN_STATE line / no plan."""
    p = plan_path()
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"MASTER_PLAN unreadable at {p}: {exc}"
    m = STATE_RX.search(text)
    return (m.group(1).upper() if m else None), None


def _now():
    return datetime.datetime.now().astimezone()


def active_grant():
    """The unexpired grant dict, or None."""
    f = reports_dir() / ".harness-unfreeze"
    try:
        g = json.loads(f.read_text(encoding="utf-8"))
        until = datetime.datetime.fromisoformat(str(g["until"]))
        if until.tzinfo is None:
            until = until.astimezone()
    except Exception:  # noqa: BLE001 — absent / corrupt / expired all mean "no grant"
        return None
    return g if until > _now() else None


def _note_transition(state) -> None:
    """Audit a PLAN_STATE change the first time any reader sees it. Best effort: never raises."""
    cur = state or "NONE"
    f = reports_dir() / ".plan-state-last"
    try:
        prev = f.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        prev = None
    except OSError:
        return
    if prev == cur:
        return
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(".plan-state-last.tmp")
        tmp.write_text(cur, encoding="utf-8")
        tmp.replace(f)
        if prev is not None:
            _audit({"ts": _now().replace(microsecond=0).isoformat(), "action": "plan_state_change",
                    "from": prev, "to": cur, "plan_path": str(plan_path()),
                    "lifts_freeze": prev in FROZEN_STATES and cur not in FROZEN_STATES})
    except OSError:
        pass


def status() -> dict:
    state, err = read_state()
    if not err:
        _note_transition(state)
    grant = active_grant()
    frozen_by_plan = state in FROZEN_STATES
    frozen = frozen_by_plan and grant is None
    if not frozen_by_plan:
        why = (f"PLAN_STATE {state}" if state else "no PLAN_STATE line (no product plan in flight)") \
            + " — harness changes allowed"
    elif grant:
        why = f"plan IN_FLIGHT but the operator granted a harness window until {grant.get('until')} ({grant.get('reason')})"
    else:
        why = "plan IN_FLIGHT — HARD FREEZE: no harness edits, commits or PRs; file defects to the backlog"
    return {"plan_state": state, "frozen": frozen, "why": why, "grant": grant, "error": err,
            "plan_path": str(plan_path())}


def _audit(row: dict) -> None:
    d = reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "harness-freeze.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true", help="exit 3 when frozen")
    ap.add_argument("--grant", action="store_true")
    ap.add_argument("--revoke", action="store_true")
    ap.add_argument("--minutes", type=int, default=120)
    ap.add_argument("--by", default="")
    ap.add_argument("--reason", default="")
    a = ap.parse_args()

    if a.grant or a.revoke:
        if a.by.strip().lower() != "operator":
            print("REFUSED: only the operator grants or revokes a harness window (--by operator, via "
                  "/harness-review after the operator said yes). The loops never do.", file=sys.stderr)
            return 2
        if a.grant and os.environ.get("CLAUDECODE"):
            print("REFUSED: a harness window is opened by the operator from their own terminal, not from a "
                  "Claude Code shell (CLAUDECODE is set). Closing one (--revoke) is allowed here.", file=sys.stderr)
            return 2
        if len(a.reason.strip()) < 20:
            print("REFUSED: --reason must say why, in at least 20 characters.", file=sys.stderr)
            return 2
        now = _now().replace(microsecond=0)
        if a.grant:
            if not 1 <= a.minutes <= MAX_GRANT_MIN:
                print(f"REFUSED: --minutes must be 1..{MAX_GRANT_MIN}.", file=sys.stderr)
                return 2
            g = {"granted_at": now.isoformat(), "until": (now + datetime.timedelta(minutes=a.minutes)).isoformat(),
                 "by": "operator", "reason": a.reason.strip()}
            d = reports_dir()
            d.mkdir(parents=True, exist_ok=True)
            tmp = d / ".harness-unfreeze.tmp"
            tmp.write_text(json.dumps(g), encoding="utf-8")
            tmp.replace(d / ".harness-unfreeze")
            _audit({"ts": g["granted_at"], "action": "grant", **g})
            print(f"GRANTED: harness changes allowed until {g['until']} ({g['reason']})")
        else:
            try:
                (reports_dir() / ".harness-unfreeze").unlink()
            except FileNotFoundError:
                pass
            _audit({"ts": now.isoformat(), "action": "revoke", "by": "operator", "reason": a.reason.strip()})
            print("REVOKED: the harness change window is closed")
        return 0

    s = status()
    if a.json:
        print(json.dumps(s, separators=(",", ":")))
    else:
        print(f"PLAN_STATE={s['plan_state'] or 'NONE'} freeze={'ON' if s['frozen'] else 'OFF'} ({s['why']})"
              + (f" [WARN {s['error']}]" if s["error"] else ""))
    if a.check and s["frozen"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
