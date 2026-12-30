#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Intent-ledger check: bd-demo-tested-on-windows
# Operator directive 2026-08-16 (~21:18 Melbourne): "smash out multiple demo test runs
# overnight ON WINDOWS. Keep the windows box running... it would be better to test the
# entire thing under windows."
#
# This instrument exists because the 21:45 super-tick READ that directive and wrote
# "being ACTIVELY FOLLOWED ... no drift" from IMPRESSION — with NO runnable observable.
# At that moment no Windows box existed (sd5 had recorded "BLOCKED, no box"; SMB was on Mac),
# so the honest verdict was VIOLATED. A directive with no check_cmd is invisible to the
# mechanical ledger and defaults to narration, which is exactly the failure this catches.
#
# Observable: a RUNNING Windows demo-client box (tag Name=demo-windows-client) in the demo region.
# exit 0 = MET (Windows demo surface is up)
# exit 1 = VIOLATED (operator requires the demo tested ON WINDOWS; no Windows box running)
# exit 2 = UNKNOWN (AWS control-plane unreachable — NEVER flap to VIOLATED on a network timeout;
#          heeds adversary-panel wtm4nrl4s finding #1: slow network checks flapping into false VIOLATED)
set -uo pipefail
REGION="${DEMO_REGION:-ap-southeast-2}"
OUT=$(timeout 25 aws ec2 describe-instances --region "$REGION" \
  --filters "Name=tag:Name,Values=demo-windows-client" "Name=instance-state-name,Values=running" \
  --query "Reservations[].Instances[].InstanceId" --output text 2>/dev/null)
rc=$?
if [ $rc -ne 0 ]; then
  echo "UNKNOWN: AWS control-plane unreachable (rc=$rc) — not flapping to VIOLATED"; exit 2
fi
if printf '%s' "$OUT" | grep -q '[a-z0-9]'; then
  # SCOPE OF THIS CHECK (narrowed after adversary-panel w9djl0q1h 2026-08-17 F3): it verifies ONLY that
  # the Windows demo box is up and kept running — that is what it can mechanically see. The SEPARATE,
  # heavier requirement "Windows ACL-SET + per-clearance zero-leak PROVEN on Windows" is NOT claimed
  # here; it is tracked authoritatively in reports/orchestrator/directive-ack-ledger.json
  # (demo-tested-on-windows, status=open, operator-confirmed demo-critical 2026-08-16 23:10) and
  # surfaced by /tick Step 0.6 every 10 min. So MET here == "box up", NOT "ACL proven" — no green-theatre.
  echo "MET: demo-windows-client running ($OUT) in $REGION — Windows box up + kept running (ACL-proof tracked separately in directive-ack, status open)"; exit 0
fi
echo "VIOLATED: no running demo-windows-client in $REGION — operator requires the demo box kept running on Windows"
exit 1
