#!/usr/bin/env bash
# FIX C (intent-drift 2026-08-16) — a super-tick digest may not assert a CLEAN intent verdict while any
# operator directive is VIOLATED or uninstrumented. The 21:45 digest wrote "being ACTIVELY FOLLOWED ...
# no drift" by impression while the fleet was on the wrong (Mac) surface.
#
# ROBUST design (v2): grounds on a STRUCTURED field, not prose. Prose-grepping "no drift" is polarity-blind
# — a digest that honestly says NOT "no drift" would false-positive (it did, on the first real run). The
# digest MUST carry a machine line:  INTENT_VERDICT: CLEAN | DRIFT | UNKNOWN
# and the verdict must be consistent with the ledger's exit codes.
#
# Usage: bash bin/check-intent-digest-grounded.sh [digest.md]   (no arg -> newest super-tick-*.md)
# exit 0 = grounded · exit 1 = CLEAN claimed while violations exist (UNGROUNDED) · exit 2 = can't check
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LEDGER="$ROOT/reports/orchestrator/operator-intent-ledger.json"
ACK="$ROOT/reports/orchestrator/directive-ack-ledger.json"

DIGEST="${1:-}"
[ -z "$DIGEST" ] && DIGEST=$(ls -t "$ROOT"/reports/orchestrator/super-tick-*.md 2>/dev/null | head -1)
[ -f "$DIGEST" ] || { echo "UNKNOWN: no digest to check ($DIGEST)"; exit 2; }

# operator-intent-ledger.json: CLEAN is grounded ONLY if EVERY directive is MET. Count the ones
# that are NOT MET (VIOLATED + UNKNOWN + IN_PROGRESS + any other status). The old check counted
# status=='VIOLATED', a value this ledger never carries, so CLEAN passed unconditionally.
# Fail closed (>=1) if the ledger can't be read — an unreadable ledger cannot ground CLEAN.
NONMET=$(python3 -c "
import json,sys
try: d=json.load(open('$LEDGER'))
except Exception: print(1); sys.exit()
print(sum(1 for x in d.get('directives',[]) if str(x.get('status','')).upper()!='MET'))" 2>/dev/null || echo 1)
# directive-ack-ledger.json: count still-open / uninstrumented acks (fail closed on read error).
UNINST=$(python3 -c "
import json,sys
try: d=json.load(open('$ACK'))
except Exception: print(1); sys.exit()
print(sum(1 for x in d.get('directives',[]) if str(x.get('status','')).lower() in ('open','uninstrumented')))" 2>/dev/null || echo 1)
BAD=$(( NONMET + UNINST ))

# structured verdict line (case-insensitive); CLEAN | DRIFT | UNKNOWN
VERDICT=$(grep -ioE "INTENT_VERDICT:[[:space:]]*(CLEAN|DRIFT|UNKNOWN)" "$DIGEST" | head -1 | grep -ioE "CLEAN|DRIFT|UNKNOWN" | tr 'a-z' 'A-Z')
if [ -z "$VERDICT" ]; then
  echo "UNKNOWN: digest lacks a structured 'INTENT_VERDICT: CLEAN|DRIFT|UNKNOWN' line — add it (FIX C convention)"
  exit 2
fi

if [ "$VERDICT" = "CLEAN" ] && [ "$BAD" -gt 0 ]; then
  echo "VIOLATED: digest asserts INTENT_VERDICT: CLEAN while intent-directives-not-MET=$NONMET + uninstrumented=$UNINST > 0 — ungrounded"
  exit 1
fi
echo "OK: INTENT_VERDICT=$VERDICT is grounded (intent-directives-not-MET=$NONMET, uninstrumented=$UNINST)"
exit 0
