#!/usr/bin/env python3
"""Check the `instrument-everything` directive: are the fleet's instruments actually running,
complete, and passing?

This replaces a five-line inline `check_cmd` in operator-intent-ledger.json that had four
defects, three of which made it unable to measure the thing it was named after:

  1. `len(instruments)==10` — an EQUALITY against a count that grows. The directive says
     "instrument as much as you can"; its check broke the moment anyone did. Worse, it was
     already stale (10 vs 13, now 14), so it had been failing on the count alone.
  2. Because that assert fired first, `not failing` and `not vacuous` — the two conditions
     that actually measure the directive — HAD NEVER RUN since I11 landed. The verdict was
     right by accident (instruments really were failing) but red for the wrong reason, and
     a red is the one verdict we act on without re-deriving.
  3. The failure path was an uncaught AssertionError, so the ledger recorded
     "Traceback (most recent call last):" where a reason belongs.
  4. A crash (ImportError, malformed JSON, a missing key) exited 1 — indistinguishable from
     a violation. The ledger's contract is 0 MET / 1 VIOLATED / anything else CHECK_BROKEN,
     so exiting 1 on a crash claims knowledge the check does not have.

EXIT CODES — the ledger's contract, and the whole point of defect 4:
  0  MET          the rollup is fresh, complete, and nothing is failing or vacuous
  1  VIOLATED     the rollup was READ and something it measures is wrong
  2  CHECK_BROKEN the check could NOT evaluate — say so instead of guessing

EVERY condition is evaluated and the full set reported. Dying on the first one is what hid
defect 2 for as long as it existed.
"""

import argparse
import json
import os
import re
import sys
import time

DEFAULT_ROLLUP = os.path.expanduser(
    "~/src/nostromo-observer/reports/orchestrator/instruments/rollup.json"
)
DEFAULT_REGISTRY = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nostromo-instruments.sh")
MAX_AGE_SECS = 1800


def broken(reason):
    """The check cannot evaluate the directive. NOT a violation — a different thing."""
    print(f"CHECK_BROKEN: {reason}")
    print("  (this is exit 2 on purpose: 'I could not tell' must not read as 'VIOLATED')")
    sys.exit(2)


def registry_count(path):
    """How many instruments the RUNNER declares, parsed from its own REGISTRY block.

    An independent oracle. Reading the count out of the rollup alone would be circular: a
    run that silently dropped three instruments would declare expected_total=11 and sail
    through. Returns None if the runner cannot be read — a degraded floor, reported as such,
    rather than a reason to refuse to evaluate the rest.
    """
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    block = re.search(r"^REGISTRY=\((.*?)^\)", text, re.S | re.M)
    if not block:
        return None
    ids = re.findall(r'"\s*(I\d+)\s*\|', block.group(1))
    return len(set(ids)) or None


def as_id_list(value, instruments, want_status):
    """`failing`/`vacuous` are COUNTS in the rollup, so name the instruments behind them.

    Falls back to the bare count when the per-instrument detail is not there — a number is
    a poor finding, but silently reporting nothing would be worse.
    """
    named = [i.get("id", "?") for i in instruments if i.get("status") == want_status]
    if named:
        return named
    if isinstance(value, list):
        return value
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--rollup", default=os.environ.get("NOSTROMO_ROLLUP", DEFAULT_ROLLUP))
    ap.add_argument("--registry", default=os.environ.get("NOSTROMO_INSTRUMENTS_SH", DEFAULT_REGISTRY))
    ap.add_argument("--max-age", type=int, default=MAX_AGE_SECS)
    args = ap.parse_args()

    # ---- can we evaluate at all? (exit 2 territory) ----------------------------------
    if not os.path.exists(args.rollup):
        broken(f"no instrument roll-up at {args.rollup} — the runner has never written one")
    try:
        age = time.time() - os.path.getmtime(args.rollup)
    except OSError as exc:
        broken(f"cannot stat {args.rollup}: {exc}")
    try:
        with open(args.rollup, "r", encoding="utf-8") as fh:
            roll = json.load(fh)
    except (OSError, ValueError) as exc:
        broken(f"{args.rollup} is unreadable or not valid JSON: {exc}")
    if not isinstance(roll, dict):
        broken(f"{args.rollup} is a {type(roll).__name__}, not a JSON object")
    instruments = roll.get("instruments")
    if not isinstance(instruments, list):
        broken(f"{args.rollup} has no 'instruments' list — shape changed under the check")

    # ---- evaluate EVERY condition, collect, then report ------------------------------
    findings = []
    notes = []

    if age > args.max_age:
        findings.append(
            f"the roll-up is {int(age)}s old (limit {args.max_age}s) — the instruments are not running"
        )

    declared = registry_count(args.registry)
    if declared is None:
        notes.append(
            f"could not read the REGISTRY from {args.registry}; falling back to the roll-up's "
            f"own expected_total as the floor (a weaker, self-declared check)"
        )
        floor = roll.get("expected_total")
        floor_src = "roll-up expected_total"
    else:
        floor = declared
        floor_src = f"{args.registry} REGISTRY"

    # A FLOOR, not an equality: instrumenting MORE must never break the check that asks for
    # more instrumenting. This was defect 1.
    if isinstance(floor, int) and floor > 0:
        if len(instruments) < floor:
            missing_n = floor - len(instruments)
            findings.append(
                f"the roll-up reports {len(instruments)} instruments but {floor_src} declares "
                f"{floor} — {missing_n} produced no verdict"
            )
    else:
        notes.append("no usable instrument floor could be determined; count not checked")

    expected = roll.get("expected_total")
    if isinstance(expected, int) and expected != len(instruments):
        findings.append(
            f"the run is internally inconsistent: expected_total={expected} but "
            f"{len(instruments)} instruments are present"
        )

    # THE TWO THAT ACTUALLY MEASURE THE DIRECTIVE, and which had never run.
    failing = as_id_list(roll.get("failing"), instruments, "fail")
    if failing:
        findings.append(f"{len(failing)} instrument(s) FAILING: {', '.join(map(str, failing))}")

    vacuous = as_id_list(roll.get("vacuous"), instruments, "vacuous")
    if vacuous:
        findings.append(
            f"{len(vacuous)} instrument(s) VACUOUS (measuring nothing): {', '.join(map(str, vacuous))}"
        )

    missing = roll.get("missing")
    if isinstance(missing, int) and missing > 0:
        findings.append(f"{missing} instrument(s) MISSING — declared but produced no verdict")
    elif isinstance(missing, list) and missing:
        findings.append(f"{len(missing)} instrument(s) MISSING: {', '.join(map(str, missing))}")

    # ---- report --------------------------------------------------------------------
    for note in notes:
        print(f"note: {note}")

    if not findings:
        print(
            f"MET: {len(instruments)} instruments (floor {floor} from {floor_src}), "
            f"roll-up {int(age)}s old, none failing, none vacuous"
        )
        sys.exit(0)

    print(f"VIOLATED: {len(findings)} condition(s) not met —")
    for f in findings:
        print(f"  - {f}")
    print(f"roll-up: {args.rollup} ({int(age)}s old)")
    sys.exit(1)


if __name__ == "__main__":
    main()
