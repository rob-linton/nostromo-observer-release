#!/usr/bin/env python3
"""nostromo-plan-state.py — this ship's PLAN_STATE, and whether the HARNESS CHANGE FREEZE is on.

Harness v3 (operator ruling 2026-09-28, "hard freeze"): while a product plan is in flight
(`PLAN_STATE: IN_FLIGHT` in MASTER_PLAN.md §2), the orchestrator makes NO harness changes at all —
no edit, commit or PR to the observer repo's tracked files (loop files, bin/, CLAUDE.md, broker/,
term/, …), not even to fix a loop-breaking defect. Defects go to the harness backlog
(bin/nostromo-harness-backlog.py) and to the operator. The operator lifts the freeze for a bounded
window only through /harness-review, which records a GRANT here.

STOOD DOWN (operator, 2026-11-22 /harness-review): while the loops are stood down the freeze is OFF. "Stood down"
means the newest standdown/standup row in reports/orchestrator/loop-events.jsonl (written by /nostromo-standdown
and /nostromo-standup) is a standdown; /nostromo-standup puts the freeze straight back on. Each switch is audited
to harness-freeze.jsonl (`loops_change`) the first time any reader sees it. A grant still works as before.

PROCESS (operator ruling 2026-11-06, samplecluster pilot): a plan line `PROCESS: pilot` (next to PLAN_STATE)
turns on the pilot rules (one review pass, only HIGH blocks, a passing test suffices; fleet-coordination
skill). A missing line or any other value reads `standard`: today's process, unchanged.

Usage:
  nostromo-plan-state.py                 one line: PLAN_STATE=<state> process=pilot|standard freeze=ON|OFF (<why>)
  nostromo-plan-state.py --json          the same as a JSON object
  nostromo-plan-state.py --process       print only `pilot` or `standard` (read-only, no audit)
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
  .loops-state-last      the last stood-down state observed (`down <ts>` or `up`), for the loops_change audit
  loop-events.jsonl      read only: /nostromo-standdown and /nostromo-standup append to it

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
# `PROCESS: pilot`, optionally in backticks, at the start of a line; the value is matched case-insensitively.
PROCESS_RX = re.compile(r"^[ \t]*`?PROCESS:[ \t]*`?[ \t]*([^`\n]*?)[ \t]*`?[ \t]*$", re.M)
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


def process_of(text) -> str:
    """'pilot' when the plan's first PROCESS line says pilot (any case, any spacing), else 'standard'."""
    m = PROCESS_RX.search(text or "")
    return "pilot" if m and m.group(1).strip().lower() == "pilot" else "standard"


def read_process() -> str:
    """This ship's PROCESS: 'pilot' or 'standard'. A missing or unreadable plan is 'standard'."""
    try:
        return process_of(plan_path().read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return "standard"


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


def stood_down():
    """The newest loop-events row if it is a standdown (the loops are stood down), else None. Unreadable = None
    (frozen: the freeze fails closed)."""
    rows = []
    try:
        lines = (reports_dir() / "loop-events.jsonl").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        try:
            r = json.loads(line)
            t = datetime.datetime.fromisoformat(str(r["ts"]).replace("Z", "+00:00"))
        except Exception:  # noqa: BLE001 — a malformed row is skipped
            continue
        if isinstance(r, dict) and r.get("action") in ("standdown", "standup"):
            rows.append((t if t.tzinfo else t.astimezone(), r))
    if not rows:
        return None
    last = max(rows, key=lambda x: x[0])[1]
    return last if last.get("action") == "standdown" else None


def _note_loops(sd) -> None:
    """Audit a stood-down switch the first time any reader sees it. Best effort: never raises."""
    cur = f"down {sd.get('ts')}" if sd else "up"
    f = reports_dir() / ".loops-state-last"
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
        tmp = f.with_name(".loops-state-last.tmp")
        tmp.write_text(cur, encoding="utf-8")
        tmp.replace(f)
        if prev is not None or sd:
            _audit({"ts": _now().replace(microsecond=0).isoformat(), "action": "loops_change", "from": prev,
                    "to": cur, "by": (sd or {}).get("by"), "lifts_freeze_while_in_flight": bool(sd)})
    except OSError:
        pass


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
    sd = stood_down()
    _note_loops(sd)
    frozen_by_plan = state in FROZEN_STATES
    frozen = frozen_by_plan and grant is None and sd is None
    if not frozen_by_plan:
        why = (f"PLAN_STATE {state}" if state else "no PLAN_STATE line (no product plan in flight)") \
            + " — harness changes allowed"
    elif grant:
        why = f"plan IN_FLIGHT but the operator granted a harness window until {grant.get('until')} ({grant.get('reason')})"
    elif sd:
        why = (f"plan IN_FLIGHT but the loops are stood down since {sd.get('ts')} (/nostromo-standdown) — harness "
               "changes allowed until /nostromo-standup")
    else:
        why = "plan IN_FLIGHT — HARD FREEZE: no harness edits, commits or PRs; file defects to the backlog"
    return {"plan_state": state, "process": read_process(), "frozen": frozen, "why": why, "grant": grant,
            "stood_down": sd,
            "error": err, "plan_path": str(plan_path())}


def _audit(row: dict) -> None:
    d = reports_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "harness-freeze.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, separators=(",", ":")) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--check", action="store_true", help="exit 3 when frozen")
    ap.add_argument("--process", action="store_true", help="print only pilot|standard")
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

    if a.process:
        print(read_process())
        return 0
    s = status()
    if a.json:
        print(json.dumps(s, separators=(",", ":")))
    else:
        print(f"PLAN_STATE={s['plan_state'] or 'NONE'} process={s['process']} "
              f"freeze={'ON' if s['frozen'] else 'OFF'} ({s['why']})"
              + (f" [WARN {s['error']}]" if s["error"] else ""))
    if a.check and s["frozen"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
