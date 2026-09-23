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
              a reason, because it is the one that looks like tidying away.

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

EXIT  0 wrote a closure · 1 nothing matched · 2 refused (bad usage, empty reason)

Read-only on everything except the escalations log it appends to.
"""

import argparse
import datetime
import json
import os
import pathlib
import sys

DEFAULT_LOG = os.path.expanduser(
    "~/src/nostromo-observer/reports/orchestrator/escalations.jsonl"
)
STATES = ("resolved", "superseded", "stood_down")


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
