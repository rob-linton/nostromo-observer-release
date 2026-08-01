#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# adh-best-artifact.sh — print the path of the BEST ADH evidence artifact, not the newest.
#
# WHY THIS EXISTS (2026-07-31, adversary panel run 3, confirmed findings 2 and 9).
# Every ledger check that read a run artifact selected it with `ls -1dt … | head -1` filtered on
# `run_end` — i.e. the most RECENT run that stamped a closing record. That is the wrong artifact
# almost every time: an 8-minute run SIGINTed at 480s still stamps run_end, so an 11-row stub with
# zero step markers and zero box-touching records outranked a 72-row run that marked all eleven
# steps and made 21 remote calls.
#
# The measured consequence: `adh-over-mcp-not-ssh` and `adh-audit-dual-party` both reported
# "premise empty, nothing to measure" and scored UNKNOWN, when against the real artifact they had
# 21 transport records to classify and would have scored VIOLATED. Recency selection LAUNDERS a
# violation — every new aborted run pushes the violating evidence further from selection, and the
# fleet produced four artifacts in one day.
#
# Selection is therefore by EVIDENCE CONTENT, never by mtime:
#   1. distinct step-N markers  (does it cover the run sheet)
#   2. box-touching records     (did it actually reach a box)
#   3. total records            (tie-break)
# `run_end` is NOT required — an unfinished run that drove nine real steps is better evidence than
# a stub that stamped a clean ending over nothing.
#
# Usage:  bin/adh-best-artifact.sh [--all] [--quiet]
#   (no args) print the winning audit.ndjson path; exit 3 if no artifact exists at all
#   --all     print the ranked table to stderr as well
set -uo pipefail

ALL=0; QUIET=0
for a in "$@"; do
  case "$a" in
    --all)   ALL=1 ;;
    --quiet) QUIET=1 ;;
    *) echo "unknown flag: $a" >&2; exit 2 ;;
  esac
done

python3 - "$ALL" "$QUIET" <<'PYEOF'
import glob, json, os, re, sys

show_all, quiet = sys.argv[1] == "1", sys.argv[2] == "1"
rows = []

for path in glob.glob("/Users/reviewer/src/sampleproject*/dist/adh-evidence-*/audit.ndjson"):
    steps, box, total, bad = set(), 0, 0, 0
    try:
        with open(path, errors="replace") as fh:
            for line in fh:
                if not line.strip():
                    continue
                total += 1
                try:
                    r = json.loads(line)
                except Exception:
                    bad += 1          # a malformed row is a READER hazard — surface it, never hide it
                    continue
                ph = str(r.get("phase") or "")
                m = re.fullmatch(r"step-(\d+)", ph)
                if m:
                    steps.add(int(m.group(1)))
                if r.get("transport") or r.get("verb") or r.get("instance_id"):
                    box += 1
    except OSError:
        continue
    rows.append({"path": path, "steps": len(steps), "box": box, "total": total, "malformed": bad})

if not rows:
    print("NO ADH evidence artifact exists anywhere — the deliverable has never been produced",
          file=sys.stderr)
    sys.exit(3)

rows.sort(key=lambda r: (r["steps"], r["box"], r["total"]), reverse=True)

if show_all and not quiet:
    for r in rows:
        flag = f"  MALFORMED={r['malformed']}" if r["malformed"] else ""
        print(f"  steps={r['steps']:<3} box={r['box']:<4} rows={r['total']:<5} "
              f"{os.path.basename(os.path.dirname(r['path']))}{flag}", file=sys.stderr)

best = rows[0]
# NON-VACUITY: a winner with zero step markers AND zero box-touching records is not evidence of
# anything. Say so on stderr and exit 3 (UNKNOWN) rather than let a caller measure a stub and
# report a confident number about it.
if best["steps"] == 0 and best["box"] == 0:
    print(f"VACUOUS: best of {len(rows)} artifacts still has 0 step markers and 0 box-touching "
          f"records ({best['path']}) — nothing to measure", file=sys.stderr)
    sys.exit(3)

print(best["path"])
PYEOF
