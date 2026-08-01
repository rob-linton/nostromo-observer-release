#!/usr/bin/env python3
"""append-jsonl.py — the ONLY sanctioned way to append a row to an orchestrator JSONL.

WHY THIS EXISTS (2026-07-31). Seven escalation rows written between 03:14 and 04:23 were each
exactly one closing brace short, because they were hand-built inside a Bash heredoc. `jq` aborts at
the first malformed line, so every JSON reader reported the log as ending at 03:02 — and an
adversary audit duly filed "escalations stopped for 6h51m" as a *behaviour* finding when it was a
*read artifact*. The destroyed rows included the audit trail for two decisions sitting open with the
operator: the GAP B architectural decision, and the counter-evidence to the 4-of-26 config claim.

The same defect class was found and QUARANTINED on 2026-07-30 14:30
(`escalations-malformed-quarantine.txt`) — and the writer was left unfixed, so it recurred the next
morning and ate seven more rows. A quarantine is not a fix; it moves the corpse.

Hand-writing JSON inside a shell heredoc cannot be made safe by care: the failure is silent, it is
invisible until a reader chokes, and it destroys exactly the rows that matter most (the ones with
long free-text excerpts). So: serialise with json.dumps, validate by re-parsing, and only then
append.

Usage:
    bin/append-jsonl.py <file> '<json-object>'          # validates, then appends
    echo '<json>' | bin/append-jsonl.py <file> -        # same, from stdin
    bin/append-jsonl.py --verify <file>                 # parse every row, report malformed ones
"""
import json
import os
import sys


def verify(path):
    ok = bad = 0
    problems = []
    with open(path) as fh:
        for i, line in enumerate(fh, 1):
            if not line.strip():
                continue
            try:
                json.loads(line)
                ok += 1
            except Exception as exc:
                bad += 1
                problems.append((i, str(exc)[:80], line[:100]))
    print(f"{path}: {ok} rows parse, {bad} malformed")
    for i, err, snippet in problems:
        print(f"  line {i}: {err}\n      {snippet}")
    # NON-VACUITY: a file with zero rows has not been verified, it has been skipped.
    if ok == 0 and bad == 0:
        print("  VACUOUS: file is empty — this verified nothing", file=sys.stderr)
        return 2
    return 1 if bad else 0


def main():
    if len(sys.argv) >= 3 and sys.argv[1] == "--verify":
        sys.exit(verify(sys.argv[2]))
    if len(sys.argv) != 3:
        print(__doc__, file=sys.stderr)
        sys.exit(2)

    path, payload = sys.argv[1], sys.argv[2]
    if payload == "-":
        payload = sys.stdin.read()

    # 1. It must parse.
    try:
        obj = json.loads(payload)
    except Exception as exc:
        print(f"REFUSED: payload is not valid JSON — {exc}", file=sys.stderr)
        sys.exit(1)
    # 2. It must be an object. A bare array or scalar is never a valid row here.
    if not isinstance(obj, dict):
        print(f"REFUSED: row must be a JSON object, got {type(obj).__name__}", file=sys.stderr)
        sys.exit(1)
    # 3. Re-serialise ourselves. Whatever quoting the caller used is now irrelevant — embedded
    #    newlines, quotes and braces in free-text fields get escaped properly by json.dumps.
    line = json.dumps(obj, ensure_ascii=False)
    # 4. Round-trip check before it touches the file.
    if json.loads(line) != obj:
        print("REFUSED: round-trip mismatch", file=sys.stderr)
        sys.exit(1)

    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a") as fh:
        fh.write(line + "\n")

    # 5. Confirm the file still parses end-to-end. A writer that corrupts the file it appends to
    #    is the whole reason this exists, so prove it did not.
    with open(path) as fh:
        for i, l in enumerate(fh, 1):
            if l.strip():
                try:
                    json.loads(l)
                except Exception as exc:
                    print(f"WROTE OK but file is corrupt at line {i}: {exc}", file=sys.stderr)
                    sys.exit(1)
    print("appended")


if __name__ == "__main__":
    main()
