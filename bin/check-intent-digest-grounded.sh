#!/usr/bin/env bash
# FIX C (intent-drift 2026-08-16) + KEYSTONE hardening (2026-09-06) — a super-tick digest may not
# assert a CLEAN intent verdict while any operator directive is UNGROUNDED. The instrument was
# self-satisfying: it counted as "bad" only ACK statuses in (open,uninstrumented) and intent
# status!=MET, so a hand-stamped 'met'/'instrumented' (a LABEL with no check behind it) read as
# grounded — INTENT_VERDICT:CLEAN passed on narration.
#
# GROUNDED now means: EVERY non-superseded directive in BOTH ledgers carries a runnable check
# (non-empty check_cmd) AND a recorded PASSING check (check_exit == 0). A directive with no
# check_cmd, or whose check did NOT pass / was never run (check_exit != 0 or absent — this
# includes VIOLATED (exit 1) and CHECK_BROKEN (exit 2)), is UNGROUNDED = bad. The digest MUST
# carry a machine line:  INTENT_VERDICT: CLEAN | DRIFT | UNKNOWN, and CLEAN is REJECTED (exit 1)
# while any directive is ungrounded. (check-intent-ledger.sh --write RUNS + stamps check_exit
# into BOTH ledgers every fire, so these are real recorded results, never hand-stamped.)
#
# The LIVE ledgers are in the CONTROLLER repo (the worker-clone copies are gitignored/stale);
# read from there. Override with $NOSTROMO_ORCH_REPORTS.
#
# Usage: bash bin/check-intent-digest-grounded.sh [digest.md]   (no arg -> newest super-tick-*.md)
# exit 0 = grounded · exit 1 = CLEAN claimed while ungrounded directives exist · exit 2 = can't check
set -uo pipefail

ORCH="${NOSTROMO_ORCH_REPORTS:-$HOME/src/nostromo-observer/reports/orchestrator}"
LEDGER="$ORCH/operator-intent-ledger.json"
ACK="$ORCH/directive-ack-ledger.json"

DIGEST="${1:-}"
# shellcheck disable=SC2012  # controlled super-tick-*.md names; ls -t newest is fine here
[ -z "$DIGEST" ] && DIGEST=$(ls -t "$ORCH"/super-tick-*.md 2>/dev/null | head -1)
[ -f "$DIGEST" ] || { echo "UNKNOWN: no digest to check ($DIGEST)"; exit 2; }

# Count UNGROUNDED (and total non-superseded) directives across BOTH ledgers. Emits two
# integers "UNGROUNDED TOTAL", or "ERR" if a ledger is unreadable (fail closed).
read -r UNGROUNDED TOTAL < <(python3 - "$LEDGER" "$ACK" <<'PY'
import json, sys
ung = tot = 0
for path in sys.argv[1:]:
    try:
        d = json.load(open(path))
    except Exception:
        print("ERR"); sys.exit()
    for x in d.get("directives", []):
        status = str(x.get("status", "")).lower()
        # Retirement is written TWO ways, and this read only knew one of them.
        # `check-intent-ledger.sh` was taught the field form by #440; this sibling
        # reader was not, so a directive retired by stamping `superseded_at` /
        # `superseded_by` alone would still be COUNTED here and drag the digest's
        # coverage down for a row nobody is expected to check. Same defect, same
        # day, one file over — which is why the vocabulary is accepted rather than
        # a single spelling demanded.
        if status == "superseded" or x.get("superseded_at") or x.get("superseded_by"):
            continue
        tot += 1
        cc = x.get("check_cmd")
        if not (isinstance(cc, str) and cc.strip()):
            ung += 1            # a label with no runnable check behind it
            continue
        # CLEAN is grounded ONLY on a RECORDED PASSING check (check_exit==0), for EVERY
        # non-superseded directive regardless of its status label: a 'met' with no passing
        # check, a VIOLATED (exit 1), a CHECK_BROKEN (exit 2), or an un-stamped directive
        # (absent check_exit — never run) all ungrounds CLEAN. The digest cannot claim
        # no-drift over a directive whose observable did not pass or was never measured.
        ce = x.get("check_exit")
        if not (ce == 0 or str(ce).strip() == "0"):
            ung += 1
print(ung, tot)
PY
)
[ "${UNGROUNDED:-ERR}" = "ERR" ] && { echo "UNKNOWN: a ledger is unreadable ($LEDGER / $ACK) — cannot ground CLEAN"; exit 2; }

# structured verdict line (case-insensitive); CLEAN | DRIFT | UNKNOWN
VERDICT=$(grep -ioE "INTENT_VERDICT:[[:space:]]*(CLEAN|DRIFT|UNKNOWN)" "$DIGEST" | head -1 | grep -ioE "CLEAN|DRIFT|UNKNOWN" | tr '[:lower:]' '[:upper:]')
if [ -z "$VERDICT" ]; then
  echo "UNKNOWN: digest lacks a structured 'INTENT_VERDICT: CLEAN|DRIFT|UNKNOWN' line — add it (FIX C convention)"
  exit 2
fi

if [ "$VERDICT" = "CLEAN" ]; then
  # NON-VACUITY: CLEAN cannot be grounded against zero directives.
  if [ "$TOTAL" -le 0 ]; then
    echo "UNKNOWN: no non-superseded directives found across both ledgers — CLEAN would be vacuous; refusing"
    exit 2
  fi
  if [ "$UNGROUNDED" -gt 0 ]; then
    echo "VIOLATED: INTENT_VERDICT: CLEAN but $UNGROUNDED/$TOTAL non-superseded directive(s) are UNGROUNDED "
    echo "  (no runnable check_cmd, or a check that did not pass / was never run — check_exit != 0) across both ledgers"
    exit 1
  fi
fi
echo "OK: INTENT_VERDICT=$VERDICT is grounded ($UNGROUNDED ungrounded of $TOTAL non-superseded directives)"
exit 0
