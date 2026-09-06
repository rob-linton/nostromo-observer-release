#!/usr/bin/env python3
"""Freshness guard for a ledger check that reads an artifact.

THE DEFECT THIS EXISTS FOR. `console-recheck-vs-mockup-no-overrun` read a frozen
`chrome-verify-2026-09-06/P1-overrun-verdict.json` — written 19:39 the previous day against
build af0ae5c — and reported MET. It will report MET forever, because nothing in it can tell
that the file stopped moving. In the same pass, the same directive's other check ran the LIVE
parity check and reported VIOLATED with 4 open divergences. A check that reads a frozen file
and cannot tell is not measuring the world; it is quoting a memory of it.

Measured 2026-09-07: 25 runnable checks, 5 read an artifact, 1 carried any freshness guard.

USE IT AS A PREFIX inside a check_cmd, so the check REFUSES rather than passes when its
evidence has gone stale:

    python3 bin/ledger-artifact-fresh.py --max-age-min 120 <artifact> && python3 -c "<read it>"

Exit: 0 fresh · 1 STALE (older than --max-age-min) · 2 MISSING/unreadable.
Both non-zero paths are deliberately NOT "pass": absence and staleness are the two ways an
artifact-reading check goes quietly wrong, and neither is evidence of compliance.
"""
import argparse
import datetime
import pathlib
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("artifact")
    ap.add_argument("--max-age-min", type=float, required=True,
                    help="how old the evidence may be before it stops counting as live")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    p = pathlib.Path(args.artifact)
    if not p.exists():
        if not args.quiet:
            print(f"CHECK_BROKEN: evidence artifact missing: {p}. Absence is not compliance.",
                  file=sys.stderr)
        return 2
    try:
        age_min = (datetime.datetime.now().timestamp() - p.stat().st_mtime) / 60.0
    except OSError as exc:
        if not args.quiet:
            print(f"CHECK_BROKEN: cannot stat {p}: {exc}", file=sys.stderr)
        return 2
    if age_min > args.max_age_min:
        if not args.quiet:
            print(f"STALE EVIDENCE: {p.name} is {age_min:.0f} min old "
                  f"(limit {args.max_age_min:.0f}) — it cannot prove LIVE compliance. Re-run "
                  f"the producer, do not read the frozen copy.", file=sys.stderr)
        return 1
    if not args.quiet:
        print(f"fresh: {p.name} is {age_min:.0f} min old (limit {args.max_age_min:.0f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
