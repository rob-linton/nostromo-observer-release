#!/usr/bin/env bash
# check-intent-ledger.sh — RUN every directive's observable. Do not narrate it.
#
# WHY THIS EXISTS (2026-07-31). The intent ledger stored a PROSE `measured:` field and a
# `last_checked:` timestamp that /super-tick stamped every hour. For eight consecutive hours the
# timestamp advanced while the measurement never re-ran — the orchestrator re-asserted the previous
# conclusion instead of re-deriving it, and scored a directive VIOLATED for a whole night on a raw
# record count that never applied its own written exclusion.
#
# COVERAGE FIX (2026-09-06). This checked ONLY operator-intent-ledger.json, so the ~13 directives
# in directive-ack-ledger.json were never mechanically checked and "coverage 2/2 COMPLIANT" was
# measured against 2 of ~15. It now loads BOTH ledgers and reports TRUE coverage =
# (directives with a runnable check_cmd) / (total non-superseded across BOTH). The non-vacuity
# guard trips whenever coverage < 100% (not only at total==0): could-not-tell is not a pass.
#
# The LIVE ledgers are in the CONTROLLER repo (the worker-clone copies are gitignored/stale).
# Override with $NOSTROMO_ORCH_REPORTS, or $LEDGER / $ACK for a single file (used by --self-test).
#
# Usage:  bin/check-intent-ledger.sh [--json] [--write] [--self-test]
#   --json   emit the result rows as JSON on stdout
#   --write  RUN + stamp check_result/check_exit into BOTH operator-intent-ledger.json AND
#            directive-ack-ledger.json (run + stamp EVERY fire — hand-stamping check_exit is
#            the banned "freshness field that never re-runs"). This closes the panel-[0]/[1]
#            wiring gap: the keystone (check-intent-digest-grounded.sh) grounds a 'met' claim
#            only on a RECORDED PASSING check, so the ack ledger's check_exit must be stamped
#            by a real run, not a label. Atomic .tmp + rename each file.
set -uo pipefail

ORCH="${NOSTROMO_ORCH_REPORTS:-$HOME/src/nostromo-observer/reports/orchestrator}"
LEDGER="${LEDGER:-$ORCH/operator-intent-ledger.json}"
ACK="${ACK:-$ORCH/directive-ack-ledger.json}"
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
# Each arm must FAIL (non-zero); if any arm passes, the self-test fails loudly.
if [ "${SELF_TEST:-0}" = "1" ]; then
  fails=0; arms=0
  _arm() { arms=$((arms+1)); if eval "$2" >/dev/null 2>&1; then echo "  RED ARM PASSED (bad): $1"; fails=$((fails+1)); else echo "  ok red arm: $1"; fi; }
  _arm "missing ledger refused"        "LEDGER=/nonexistent/x.json bash $0"
  _arm "unknown flag refused"          "bash $0 --not-a-real-flag"
  # A VIOLATED directive must make the whole check exit 1 (with an empty ack so only the
  # violation is under test).
  _vfix=$(mktemp); printf '%s' '{"directives":[{"id":"selftest-forced-violation","check_cmd":"exit 1"}]}' > "$_vfix"
  _afix=$(mktemp); printf '%s' '{"directives":[]}' > "$_afix"
  _arm "violated directive exits 1"    "LEDGER=$_vfix ACK=$_afix bash $0"
  # Coverage < 100% (a non-superseded directive with NO check_cmd) must trip the non-vacuity
  # guard (exit 3) — the KEY coverage fix. Ack empty so total==1, ran==0 → coverage 0/1.
  _ufix=$(mktemp); printf '%s' '{"directives":[{"id":"selftest-no-observable"}]}' > "$_ufix"
  _arm "coverage<100% trips non-vacuity" "LEDGER=$_ufix ACK=$_afix bash $0"
  rm -f "$_vfix" "$_afix" "$_ufix"
  echo "self-test: $arms red arms, $fails passed-when-they-should-have-failed"
  [ "$arms" -gt 0 ] || { echo "VACUOUS self-test: zero arms exercised" >&2; exit 2; }
  if [ "$fails" -eq 0 ]; then exit 0; else exit 1; fi
fi

[ -f "$LEDGER" ] || { echo "FATAL: no intent ledger at $LEDGER" >&2; exit 2; }
[ -f "$ACK" ]    || { echo "FATAL: no ack ledger at $ACK (needed for TRUE coverage)" >&2; exit 2; }

python3 - "$LEDGER" "$ACK" "$JSON" "$WRITE" <<'PYEOF'
import json, os, subprocess, sys, datetime

intent_path, ack_path = sys.argv[1], sys.argv[2]
want_json, want_write = sys.argv[3] == "1", sys.argv[4] == "1"

def load(p):
    try:
        return json.load(open(p))
    except Exception as e:
        print(f"FATAL: cannot read ledger {p}: {e}", file=sys.stderr)
        sys.exit(2)

intent, ack = load(intent_path), load(ack_path)
now = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()

rows, ran, unknown, total = [], 0, 0, 0

def process(directives, src):
    global ran, unknown, total
    for e in directives:
        status0 = str(e.get("status", "")).lower()
        did = e.get("id", "?")
        # RETIREMENT MUST BE READ FROM THE FIELD THE RETIRER WROTE. This tested only the
        # status STRING, so a row retired by stamping `superseded_at`/`superseded_by` (which
        # is what supersession records, and what the reconciler honours) was NOT recognised
        # here: the writer re-ran its check_cmd and re-stamped a status over the retirement,
        # every pass. That is how console-recheck-vs-mockup-no-overrun kept re-asserting MET
        # from a frozen 19:39 artifact after being retired — the retirement was recorded in a
        # field the writer does not read. Same shape as "a view is not a binding".
        if status0 == "superseded" or e.get("superseded_at") or e.get("superseded_by"):
            continue                      # not counted, not checked
        total += 1
        cmd = e.get("check_cmd")
        if not cmd:
            # NOT a pass. A directive with no runnable observable is a hole in the instrument.
            # Record the honest note; NEVER leave a stale check_exit that could read as passing.
            e["status"] = "UNKNOWN"
            e["check_result"] = "NO check_cmd — cannot be measured mechanically. Write one or leave UNKNOWN."
            e["last_checked"] = now
            e.pop("check_exit", None)
            unknown += 1
            rows.append({"id": did, "status": "UNKNOWN", "exit": None, "out": "", "src": src})
            continue
        p = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True, timeout=180)
        out = (p.stdout + p.stderr).strip()
        ran += 1
        if p.returncode == 0:
            status = "MET"
        elif p.returncode == 1:
            status = "VIOLATED"
        else:
            status = "CHECK_BROKEN"       # ran and broke != never had a check
            out = f"CHECK ITSELF FAILED (exit {p.returncode}): {out}"
        # Stamp the REAL run result into the directive (BOTH ledgers) — the same mechanism for
        # intent and ack. This is the RUN, not a hand-stamp; persisted only on --write below.
        e["status"] = status
        e["check_result"] = out[:2000]
        e["check_exit"] = p.returncode
        e["last_checked"] = now
        rows.append({"id": did, "status": status, "exit": p.returncode, "out": out[:400], "src": src})

process(intent.get("directives", []), "intent")
process(ack.get("directives", []), "ack")   # ack now RUN + stamped too (closes the wiring gap)

# NON-VACUITY GUARD (1/2): nothing to check at all.
if total == 0:
    print("VACUOUS: both ledgers hold zero non-superseded directives. This run proves nothing.",
          file=sys.stderr)
    sys.exit(3)

summary = {}
for r in rows:
    summary[r["status"]] = summary.get(r["status"], 0) + 1

# TRUE coverage across BOTH ledgers.
intent["_summary"] = summary
intent["_last_run"] = now
intent["_checks_ran"] = ran
intent["_checks_unrunnable"] = unknown
intent["_coverage"] = f"{ran}/{total} non-superseded directives (BOTH ledgers) have a runnable observable"

if want_write:
    # Persist BOTH ledgers — the intent stamping is unchanged; the ack ledger is now RUN +
    # stamped the same way (its per-directive check_result/check_exit set above), so the
    # keystone can ground a 'met' ack claim on a recorded passing check. All other ack fields
    # are preserved (only status/check_result/check_exit/last_checked are the instrument's).
    # Atomic tmp + rename each.
    ack["_last_run"] = now
    for path, obj in ((intent_path, intent), (ack_path, ack)):
        tmp = path + ".tmp"
        open(tmp, "w").write(json.dumps(obj, indent=1))
        os.replace(tmp, path)

if want_json:
    print(json.dumps({"summary": summary, "coverage": intent["_coverage"], "rows": rows}, indent=1))
else:
    print(f"ledger: {summary}   coverage: {intent['_coverage']}")
    for r in rows:
        mark = {"MET": "ok  ", "VIOLATED": "FAIL", "UNKNOWN": "??  ", "CHECK_BROKEN": "BROK"}[r["status"]]
        print(f"  {mark} [{r['src']}] {r['id']}")
        if r["status"] != "MET" and r["out"]:
            print(f"        {r['out'].splitlines()[0][:150]}")

# EXIT ORDERING IS LOAD-BEARING.
# 1) A measured violation dominates — hiding a proven failure behind "some was unmeasurable"
#    would be strictly worse.
if summary.get("VIOLATED"):
    sys.exit(1)
# 2) A broken check (ran and broke) outranks an absent one — a capability we HAD and lost.
if summary.get("CHECK_BROKEN"):
    ids = [r["id"] for r in rows if r["status"] == "CHECK_BROKEN"]
    print(f"INSTRUMENT REGRESSION: {len(ids)} check(s) RAN AND BROKE: {', '.join(ids)}. "
          f"Fix the check, do not re-file it as UNKNOWN.", file=sys.stderr)
    sys.exit(2)
# 3) NON-VACUITY GUARD (2/2): TRUE coverage must be 100% of non-superseded across BOTH ledgers
#    to claim compliant. Coverage < 100% => the instrument cannot see part of its own scope.
if ran < total:
    print(f"NOT COMPLIANT / VACUOUS: coverage {ran}/{total} (< 100%) — {unknown} non-superseded "
          f"directive(s) across BOTH ledgers have NO runnable check_cmd. Could-not-tell is not a "
          f"pass; write an observable or mark the directive superseded.", file=sys.stderr)
    sys.exit(3)
sys.exit(0)
PYEOF
PYEXIT=$?  # the check's REAL verdict (0 ok / 1 violated / 2-3 vacuous); the trailing --write block must NOT mask it (read-only was always exiting 0)

# BIND THE TWO LEDGERS. Stamping them independently is what let a MET survive beside a
# VIOLATED for the same id (console-recheck-vs-mockup-no-overrun, hourly, for 12.5h).
# Reconciling AFTER the stamp collapses each directive to one verdict, strictest wins.
# Only in --write mode: a read-only run must not mutate the ledgers it is inspecting.
if [ "${1:-}" = "--write" ]; then
  _rec="$(dirname "$0")/reconcile-directive-ledgers.py"
  if [ -f "$_rec" ]; then
    python3 "$_rec" --write-back >/tmp/.ledger-reconcile.$$ 2>&1
    _rc=$?
    # PRINT AND STORE MUST AGREE. The per-row lines above are what the CHECK returned; the
    # reconciler may then change what is STORED. A stamper that prints `ok` and stores
    # something else is worse than either alone — a reader's answer depends on where they
    # look. So every row the reconciliation moved is echoed here, in the same output, after
    # the fact. Silence below means printed == stored for every row.
    if grep -qE '^  (WROTE BACK|REFUSED)' /tmp/.ledger-reconcile.$$; then
      echo "---- reconciliation changed the STORED verdict for these rows (printed above != stored) ----"
      sed -n '/^  WROTE BACK/,$p' /tmp/.ledger-reconcile.$$
    fi
    rm -f /tmp/.ledger-reconcile.$$
    [ "$_rc" -gt 1 ] && echo "WARNING: ledger reconciliation exited $_rc (vacuous) — the two ledgers are NOT bound this pass" >&2
  fi
fi

exit "$PYEXIT"
