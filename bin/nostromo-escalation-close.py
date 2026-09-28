#!/usr/bin/env python3
"""Close an escalation — deliberately, with a reason, on the record.

Escalations are recorded when something needs attention. Until now there was no path by
which one got CLOSED, so rows accumulated, I10 went red, and the red became background
noise. An alarm nobody can silence honestly is an alarm nobody hears — the same failure as
one that cannot fire.

This is that path. It APPENDS a closure row; it never edits or deletes an existing one, so
the history of what was escalated stays intact and a closure is itself auditable.

THE REASON IS THE POINT. A stand-down with no reason is deletion with extra steps, so an
empty `--reason` is refused here, and the instrument independently refuses to honour a
closure that carries one. Two gates, because this is the field most likely to be skipped.

TERMINAL STATES — derived from the conventions already in the log, not invented:
  resolved    the thing was actually fixed. Say what fixed it (a PR, a SHA, a commit).
  superseded  a later escalation replaces this one. Say which.
  stood_down  a deliberate decision NOT to act. Say why — this is the one that most needs
              a reason, because it is the one that looks like tidying away. Refused for a
              critical escalation and for an operator question (`opq:` id), as escalation-aging
              refuses them (#846, panel266a:C0/C8).
              A critical cannot be closed operator_gated either (panel5dfb:C5/C9).
  operator_gated  the escalation waits on an operator decision recorded as an OD-<n> in
              MASTER_PLAN.md. The reason must cite that OD; this is the only decision close an
              operator question accepts (escalation tick-1905:close-cli-no-operator-gated).

Writes the legacy `{label:"resolution", reason:"resolved:<target>"}` shape as well as the
explicit fields, so older readers keep working.

WHAT `--match` MATCHES, and why it is two fields and not one. Escalation rows come in two
shapes: the legacy one keyed by `reason`, and a newer one keyed by `id` (with the prose in
`finding`). This CLI only ever read `reason`, so EVERY newer-shape row was unclosable by the
one tool that exists to close them — it exited 1 and listed `''` among the "open reasons",
because an id-shaped row's reason IS the empty string. I10 compounded it: the `close_with`
hint it prints in each finding is built from `reason`, so for exactly those rows the alarm
handed the reader `--match ''`, a command guaranteed to fail. Measured 2026-09-07 against
`this-ship-never-docked-to-console` (a critical, 3 h open): exit 1, nothing written.

That is the fix-recorded-in-a-vocabulary-the-reader-does-not-accept class, one layer up from
the `stand_down`/`resolves` miss it was written to prevent — and the same lesson: accept the
identifiers writers actually use, and pin it with a test that FAILS when one is rejected
(PROOF 9 in bin/nostromo-escalation-lifecycle-proof.sh).

DECISION CLOSES (C5, adversary panel wf_8b4b380d-fc0). escalation-aging does not honour a
`stood_down` or `superseded` close whose reason is under 40 characters, a `superseded` close
that does not name ANOTHER escalation in this log, or either one stamped within 5 minutes of the
escalation being filed. This CLI refuses to write such a close, so the writer finds out now, not
when the escalation it believes closed turns up aged. A `resolved` close is written with a NOTE:
since C0/C1 (adversary panel wf_0139ed28-138) the gate honours it, whatever the gap, only if
close-without-fix finds it backed by an artifact inside the escalation's window that NAMES the
escalation (the PR title/body or commit message carries its id).

EXIT  0 wrote a closure · 1 nothing matched · 2 refused (bad usage, empty reason, a decision
close the gate would not honour)

Read-only on everything except the escalations log it appends to.
"""

import argparse
import datetime
import json
import os
import pathlib
import re
import sys

# The aging gate treats these as critical too (panel2f18:U1); refuse the same closes for all of them.
_CRITICAL_WORDS = {"critical", "crit", "blocker", "p0", "sev0", "sev1", "s0", "s1"}


def _is_critical(row) -> bool:
    word = re.sub(r"[^a-z0-9]", "", str(row.get("severity") or row.get("sev") or "").strip().lower().split(" ")[0]) \
        if str(row.get("severity") or row.get("sev") or "").strip() else ""
    return word in _CRITICAL_WORDS

DEFAULT_LOG = os.path.expanduser(
    "~/src/nostromo-observer/reports/orchestrator/escalations.jsonl"
)
STATES = ("resolved", "superseded", "stood_down", "operator_gated")
DECISION_STATES = ("superseded", "stood_down", "operator_gated")   # mirror escalation-aging (C5)
MIN_DECISION_REASON_CHARS = 40
SAME_WRITE_MIN = 5.0


def _od_verified(text, names=None, require=None):
    """The gate's own OD check (bin/nostromo-instrument-lib.py od_verified), so this CLI and
    escalation-aging cannot disagree about what a cited operator decision is."""
    import importlib.util
    lp = pathlib.Path(__file__).resolve().parent / "nostromo-instrument-lib.py"
    spec = importlib.util.spec_from_file_location("nostromo_instrument_lib_close", lp)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if require == "CRITICAL_DOWNGRADE":
        require = mod.CRITICAL_DOWNGRADE_RE
    elif require == "CRITICAL_RULED":
        require = mod.CRITICAL_RULED_RE
    return mod.od_verified(text, names, require=require)


def parse_ts(value):
    try:
        t = datetime.datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except Exception:
        return None
    return t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)


def refuse(msg):
    """Usage refusal. A statement, then the exit — never `write(...) or exit(2)`, which
    short-circuits on the truthy write and never exits."""
    print(f"REFUSED: {msg}")
    sys.exit(2)


def load(path):
    rows = []
    if not path.exists():
        return rows
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict):
            rows.append((i, d))
    return rows


_CLOSE_STATES = {"resolved", "superseded", "stood down", "cleared", "closed", "operator gated"}


def _close_state_key(row):
    """A row is a close only when its `state` is a close-class value; a finding
    filed with `state: "open"` stays an escalation a superseded close can name
    (escalation panelfbc0:U1)."""
    v = " ".join(str(row.get("state") or "").lower().replace("_", " ").replace("-", " ").split())
    return v in _CLOSE_STATES


def is_closure(row):
    reason = str(row.get("reason") or "")
    return reason.startswith("resolved:") or str(row.get("label") or "").lower() == "resolution"


def identifiers(row):
    """Every string by which a closure may name this escalation, in preference order.

    `reason` is the legacy key; `id` is the newer one. Both are returned because both are
    in the live log right now, and a closer that reads only one of them cannot close half
    the rows it is pointed at. Empties are dropped so a shape that lacks one field never
    contributes a matchable `''`.
    """
    out = []
    for field in ("reason", "id"):
        val = str(row.get(field) or "").strip()
        if val and val not in out:
            out.append(val)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--match", required=True,
                    help="the `reason` OR the `id` of the escalation to close "
                         "(exact, case-insensitive) — both row shapes are in the live log")
    ap.add_argument("--state", required=True, choices=STATES)
    ap.add_argument("--reason", required=True,
                    help="WHY it is being closed. Refused if empty — a stand-down with no "
                         "reason is deletion with extra steps.")
    ap.add_argument("--by", default=os.environ.get("USER", "unknown"))
    ap.add_argument("--file", default=os.environ.get("NOSTROMO_ESCALATIONS", DEFAULT_LOG))
    ap.add_argument("--dry-run", action="store_true", help="show what would be written; write nothing")
    args = ap.parse_args()

    if not args.reason.strip():
        refuse("--reason is empty. Say why this is being closed; that is the whole record.")
    if len(args.reason.strip()) < 10:
        refuse(f"--reason is {len(args.reason.strip())} characters. Say something a reader "
               f"could act on, not a placeholder.")

    path = pathlib.Path(args.file)
    rows = load(path)
    if not rows:
        print(f"no escalation rows in {path} — nothing to close (is the path right?)")
        sys.exit(1)

    target = args.match.strip().lower()
    # Only OPEN, non-closure rows are candidates. Closing a closure is meaningless.
    matches = [(i, r) for i, r in rows
               if target in [x.lower() for x in identifiers(r)] and not is_closure(r)]
    if not matches:
        known = sorted({x for _, r in rows if not is_closure(r) for x in identifiers(r)})
        print(f"no OPEN escalation with reason or id {args.match!r} in {path}")
        print("open escalations present (match one of these):")
        for k in known[:25]:
            print(f"  - {k}")
        sys.exit(1)

    # A reason is a shared enum value ("outage", "xo_fault"): matching it would close every
    # id-bearing row of that reason at once (adversary panel wf_bea2ab96-315 C7). Rows that carry
    # an id must be closed one at a time by that id.
    by_reason_with_id = [(i, r) for i, r in matches
                         if str(r.get("id") or "").strip()
                         and str(r.get("id")).strip().lower() != target]
    if by_reason_with_id:
        ids = sorted({str(r.get("id")).strip() for _, r in by_reason_with_id})
        refuse(f"--match {args.match!r} is a shared reason that {len(by_reason_with_id)} "
               f"id-bearing row(s) carry. Close each by its id instead: "
               + ", ".join(ids[:20]))

    # C5: refuse a decision close escalation-aging would not honour, rather than write it.
    reason = args.reason.strip()
    if args.state in DECISION_STATES and len(reason) < MIN_DECISION_REASON_CHARS:
        refuse(f"--state {args.state} is a decision close: say why in >= {MIN_DECISION_REASON_CHARS} "
               f"characters (this is {len(reason)}). escalation-aging will not honour a shorter one.")
    if args.state == "stood_down":
        # #846 (panel266a:C0/C8): escalation-aging does not honour a stand-down of a critical
        # escalation or of an operator question, so refuse to write one.
        # The one exception (OD-17, 2026-09-28): the reason cites an OD-<n> whose definition line
        # in MASTER_PLAN.md names this escalation and records the operator downgrading it.
        crit = [r for _, r in matches if _is_critical(r) and not (
            str(r.get("id") or "").strip() and _od_verified(
                reason, [str(r.get("id")).strip()], require="CRITICAL_DOWNGRADE")[0])]
        opq = [r for _, r in matches if str(r.get("id") or "").strip().lower().startswith("opq:")]
        if crit:
            refuse("a critical escalation cannot be stood down (escalation-aging will not honour it): "
                   "resolve it with a backing artifact, supersede it with a named escalation, or "
                   "--state operator_gated on the OD that records it.")
        if opq:
            refuse("an operator question (opq: id) cannot be stood down: only the operator can answer "
                   "it. Use --state operator_gated with the OD-<n> in MASTER_PLAN.md that records it.")
    if args.state == "operator_gated" and any(
            _is_critical(r) and not (str(r.get("id") or "").strip() and _od_verified(
                reason, [str(r.get("id")).strip()], require="CRITICAL_RULED")[0])
            for _, r in matches):
        refuse("a critical escalation cannot be closed operator_gated unless the reason cites an OD-<n> whose "
               "line in MASTER_PLAN.md names this escalation and records the operator's RULING (OD-25; "
               "panel5dfb:C5/C9): otherwise it keeps blocking until it is resolved with a backing artifact or "
               "superseded by a named escalation.")
    if args.state == "operator_gated":
        ids = [str(r.get("id") or "").strip() for _, r in matches if str(r.get("id") or "").strip()]
        ok, why = _od_verified(reason, ids or None)
        if not ok:
            refuse(f"--state operator_gated must cite an OD-<n> that MASTER_PLAN.md carries: the reason {why}.")
    if args.state == "superseded":
        # The same names, and the same delimiter-anchored match, escalation-aging uses — a bare
        # substring test would accept "c4" inside "c4b" and write a close the gate then refuses.
        own = {x.lower() for _, r in matches for x in identifiers(r)}
        others = {str(r.get("id") or r.get("reason") or "").strip().lower() for _, r in rows
                  if not is_closure(r) and not _close_state_key(r) and "closes" not in r
                  and str(r.get("kind") or "").lower() != "resolution"} - {""}
        named = next((o for o in sorted(others) if o not in own and len(o) >= 3 and re.search(
            r"(?<![a-z0-9_\-:.])" + re.escape(o) + r"(?![a-z0-9_\-])", reason.lower())), "")
        if not named:
            refuse("--state superseded must name, in --reason, ANOTHER escalation id that exists in "
                   f"{path} (the one that replaces this). escalation-aging will not honour it otherwise.")
    now_dt = datetime.datetime.now(datetime.timezone.utc)
    filed = [t for t in (parse_ts(r.get("ts")) for _, r in matches) if t is not None]
    gap_min = (now_dt - max(filed)).total_seconds() / 60.0 if filed else None
    if gap_min is not None and gap_min < SAME_WRITE_MIN:
        if args.state in DECISION_STATES:
            refuse(f"the escalation was filed {gap_min:.1f} min ago. A {args.state} close within "
                   f"{SAME_WRITE_MIN:g} minutes of filing is not honoured (the escalation must be seen "
                   f"open): close it on a later tick.")
    if args.state == "resolved":
        # C0/C1 (adversary panel wf_0139ed28-138): every resolved close, whatever the gap, is
        # honoured only when close-without-fix finds it backed by an artifact that is inside the
        # escalation's window AND names the escalation.
        print(f"NOTE: a resolved close is honoured only if close-without-fix finds it backed by a "
              f"tracked file, a merged PR or a commit made inside the escalation's window whose "
              f"commit message / PR title or body names the escalation ({args.match.strip()!r}). "
              f"Cite one in --reason. A close that fixed nothing is --state stood_down.")

    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    closure = {
        "ts": now,
        "label": "resolution",              # legacy shape, so older readers still pair it
        "reason": f"resolved:{args.match.strip()}",
        "closes": args.match.strip(),       # explicit: which escalation this closes
        "state": args.state,                # explicit: which terminal state
        "close_reason": args.reason.strip(),
        "by": args.by,
        "closed_at": now,
        "closes_n": len(matches),
    }

    print(f"closing {len(matches)} row(s) with reason {args.match!r}:")
    for i, r in matches:
        print(f"  line {i + 1}: [{r.get('label')}] {str(r.get('ts'))}")
    print("\nclosure row to append:")
    print("  " + json.dumps(closure))

    if args.dry_run:
        print("\n--dry-run: nothing written")
        sys.exit(0)

    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(closure) + "\n")
    print(f"\nappended to {path}")
    sys.exit(0)


if __name__ == "__main__":
    main()
