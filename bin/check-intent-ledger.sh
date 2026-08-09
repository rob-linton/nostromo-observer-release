#!/usr/bin/env bash
# check-intent-ledger.sh — RUN every directive's observable. Do not narrate it.
#
# WHY THIS EXISTS (2026-07-31). The intent ledger stored a PROSE `measured:` field and a
# `last_checked:` timestamp that /super-tick stamped every hour. For eight consecutive hours the
# timestamp advanced while the measurement never re-ran — the orchestrator re-asserted the previous
# conclusion instead of re-deriving it, and scored a directive VIOLATED for a whole night on a raw
# record count that never applied its own written exclusion.
#
# A freshness field that updates without the check re-running is the vacuity defect, sitting inside
# the instrument built to catch drift. This script is the mechanical defeater: every directive
# carries a RUNNABLE command, this runs them, and status comes from exit codes rather than from
# anybody's reading. A directive whose observable cannot be expressed as a command is UNKNOWN,
# permanently and visibly — never MET by default.
#
# Usage:  bin/check-intent-ledger.sh [--json] [--write]
#   --json   emit the result rows as JSON on stdout
#   --write  write the results back into operator-intent-ledger.json (atomic .tmp + rename)
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LEDGER="${LEDGER:-$REPO_ROOT/reports/orchestrator/operator-intent-ledger.json}"
JSON=0; WRITE=0
for a in "$@"; do
  case "$a" in
    --json)  JSON=1 ;;
    --write) WRITE=1 ;;
    --self-test) SELF_TEST=1 ;;
    *) echo "unknown flag: $a" >&2; exit 2 ;;   # a flag accepted and ignored reads as coverage
  esac
done

# --self-test: prove the harness can actually go RED before trusting any green it reports.
# This flag was accepted and silently ignored for 40 minutes, three lines below this file's own
# comment saying "a flag accepted and ignored reads as coverage". An adversary found it. Now it
# has teeth: each arm must FAIL, and if any arm passes the self-test fails loudly.
if [ "${SELF_TEST:-0}" = "1" ]; then
  fails=0; arms=0
  _arm() { arms=$((arms+1)); if eval "$2" >/dev/null 2>&1; then echo "  RED ARM PASSED (bad): $1"; fails=$((fails+1)); else echo "  ok red arm: $1"; fi; }
  _arm "missing ledger refused"        "LEDGER=/nonexistent/x.json bash $0"
  _arm "unknown flag refused"          "bash $0 --not-a-real-flag"
  # The old arm used LEDGER=/dev/null, which dies at the line-48 file guard (a char device is
  # not -f), i.e. exit 2 (missing-ledger) — a DUPLICATE of arm 1, mislabelled. It never reached
  # the VIOLATED→exit-1 branch (line ~148), so the one exit path the ledger's verdict turns on
  # was UNTESTED. Point it at a fixture with a genuinely-violated directive (check_cmd exit 1)
  # so this arm proves the real thing: a VIOLATED directive makes the whole check exit 1.
  _vfix=$(mktemp); printf '%s' '{"directives":[{"id":"selftest-forced-violation","check_cmd":"exit 1"}]}' > "$_vfix"
  _arm "violated directive exits 1"    "LEDGER=$_vfix bash $0"
  rm -f "$_vfix"
  echo "self-test: $arms red arms, $fails passed-when-they-should-have-failed"
  [ "$arms" -gt 0 ] || { echo "VACUOUS self-test: zero arms exercised" >&2; exit 2; }
  exit $([ "$fails" -eq 0 ] && echo 0 || echo 1)
fi

[ -f "$LEDGER" ] || { echo "FATAL: no ledger at $LEDGER" >&2; exit 2; }

python3 - "$LEDGER" "$JSON" "$WRITE" <<'PYEOF'
import json, os, subprocess, sys, datetime

ledger_path, want_json, want_write = sys.argv[1], sys.argv[2] == "1", sys.argv[3] == "1"
d = json.load(open(ledger_path))
now = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()

rows, ran, unknown = [], 0, 0

for e in d.get("directives", []):
    cmd = e.get("check_cmd")
    did = e.get("id", "?")

    if not cmd:
        # NOT a pass. A directive with no runnable observable is a hole in the instrument.
        e["status"] = "UNKNOWN"
        e["check_result"] = "NO check_cmd — cannot be measured mechanically. Write one or leave UNKNOWN."
        e["last_checked"] = now
        unknown += 1
        rows.append({"id": did, "status": "UNKNOWN", "exit": None, "out": ""})
        continue

    p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=180)
    out = (p.stdout + p.stderr).strip()
    ran += 1

    # Exit 0 == compliant. Exit 1 == violated. Anything else == the CHECK broke, which is
    # UNKNOWN, not compliant — a check that errors must never read as a pass.
    if p.returncode == 0:
        status = "MET"
    elif p.returncode == 1:
        status = "VIOLATED"
    else:
        # NOT "UNKNOWN". A directive whose check RAN and BROKE is a different fact from one
        # that never had a check, and pooling them is what hid this for a day: on 2026-08-03
        # an uncommitted edit to bin/adh-best-artifact.sh broke FIVE checks at once —
        # including goal-is-the-artifact, the operator's most-repeated directive — and every
        # one of them was filed as UNKNOWN, indistinguishable from the 15 that never had an
        # observable. The summary then told the operator those UNKNOWNs "have no runnable
        # observable", which was false for 5 of 20. A broken check is a REGRESSION IN THE
        # INSTRUMENT and has to be nameable as one.
        status = "CHECK_BROKEN"
        out = f"CHECK ITSELF FAILED (exit {p.returncode}): {out}"

    e["status"] = status
    e["check_result"] = out[:2000]
    e["check_exit"] = p.returncode
    e["last_checked"] = now
    rows.append({"id": did, "status": status, "exit": p.returncode, "out": out[:400]})

# NON-VACUITY GUARD. If nothing ran, this script proved nothing and must say so loudly rather
# than printing a clean summary over an empty result set.
total = len(d.get("directives", []))
if total == 0:
    print("VACUOUS: the ledger holds zero directives. This run proves nothing.", file=sys.stderr)
    sys.exit(3)
if ran == 0:
    print(f"VACUOUS: {total} directives, ZERO have a runnable check_cmd. "
          f"This run proves nothing.", file=sys.stderr)
    sys.exit(3)

summary = {}
for r in rows:
    summary[r["status"]] = summary.get(r["status"], 0) + 1
d["_summary"] = summary
d["_last_run"] = now
d["_checks_ran"] = ran
d["_checks_unrunnable"] = unknown
d["_coverage"] = f"{ran}/{total} directives have a runnable observable"

if want_write:
    tmp = ledger_path + ".tmp"
    open(tmp, "w").write(json.dumps(d, indent=1))
    os.replace(tmp, ledger_path)

if want_json:
    print(json.dumps({"summary": summary, "coverage": d["_coverage"], "rows": rows}, indent=1))
else:
    print(f"ledger: {summary}   coverage: {d['_coverage']}")
    for r in rows:
        mark = {"MET": "ok  ", "VIOLATED": "FAIL",
                "UNKNOWN": "??  ", "CHECK_BROKEN": "BROK"}[r["status"]]
        print(f"  {mark} {r['id']}")
        if r["status"] != "MET" and r["out"]:
            print(f"        {r['out'].splitlines()[0][:150]}")

# EXIT ORDERING IS LOAD-BEARING, and this line used to read
#     sys.exit(1 if summary.get("VIOLATED") else 0)
# which folded UNKNOWN into the PASS bucket at the one point anybody reads. This file's
# own header says a directive with no runnable observable is "UNKNOWN, permanently and
# visibly — never MET by default"; the per-row status honoured that and the VERDICT threw
# it away. Measured 2026-08-02: 23 MET / 20 UNKNOWN / 5 VIOLATED against 48 directives —
# so the moment those 5 were fixed this exited 0 and reported the programme COMPLIANT on
# an instrument that could not see 42% of its own scope. That is the same defect the
# ledger exists to catch, committed in the ledger's own summary line.
#
# A measured violation still dominates: hiding a proven failure behind "some of this was
# unmeasurable" would be strictly worse. UNKNOWN outranks MET only.
if summary.get("VIOLATED"):
    sys.exit(1)
# A BROKEN check outranks an absent one. An absent observable is a known hole we chose to
# leave; a broken observable is a capability we HAD and silently lost, and it is usually
# lost by our own edit — so it is the more urgent of the two and must be named separately.
if summary.get("CHECK_BROKEN"):
    ids = [r["id"] for r in rows if r["status"] == "CHECK_BROKEN"]
    print(f"INSTRUMENT REGRESSION: {len(ids)} check(s) RAN AND BROKE — these directives had a "
          f"working observable and no longer do: {', '.join(ids)}. This is not the same as "
          f"'no observable'; something changed under them. Fix the check, do not re-file it "
          f"as UNKNOWN.", file=sys.stderr)
    sys.exit(2)
if summary.get("UNKNOWN"):
    print(f"NOT COMPLIANT-BY-DEFAULT: {summary['UNKNOWN']} of {total} directives are "
          f"UNKNOWN — they have NO check_cmd at all, so this run cannot say the "
          f"programme is compliant. Could-not-tell is not a pass.", file=sys.stderr)
    sys.exit(2)
sys.exit(0)
PYEOF
