#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# HARD RULE #1 mechanical guard — "NOTHING auto-tears-down" (operator, board-demo MASTER_PLAN).
# Asserts every live demo node is teardown-disarmed on AWS control-plane (VPN-independent):
#   instance-initiated-shutdown-behavior == stop   (a reboot/panic/OOM/shutdown must NOT terminate)
#   root EBS DeleteOnTermination           == false (even an explicit terminate must retain data)
# Exit 0 = all nodes disarmed (MET). Exit 1 = at least one node armed to tear down (VIOLATED).
# Exit 2 = check broken (AWS unreachable / instance not found) — a guard that can't verify is broken.
#
# Codifies the manual ALL_SAFE=1 verification (2026-08-10, panel wu9tam1pg omission finding: HARD
# RULE #1 was uninstrumented). Re-run any time; wired as the ledger check_cmd for
# bd-nothing-auto-tears-down so the hourly intent-ledger pass guards the operator's #1 rule.
set -uo pipefail
export AWS_PAGER=""
REGION="${DEMO_REGION:-ap-southeast-2}"
# ALL live demo-INFRA nodes that must persist under HARD RULE #1 — not just the 3 rack nodes
# (panel 2026-08-14 omission: the front-door caddy + the STEP-5 NAS box were unguarded). Override via DEMO_NODE_IDS.
# SCOPE NOTE: the LLM engines (AWS g6e i-0514de7db8e41abb1 in us-west-2; Azure H100 haos-cc-h100) auto-STOP by
# design — stop != terminate — so they are NOT terminate-disarm subjects of this guard; the Azure H100 is non-AWS
# and needs a separate `az` disarm check (tracked IR-14/IR-17). This guard covers the ap-se-2 persist-forever infra.
NODES="${DEMO_NODE_IDS:-i-0f397501ea87bd57c i-0d11bc8227f543b56 i-091de0b34666b5781 i-0189990145fd5220e i-066ea593b30914d0c}"
fail=0; broke=0; report=""
for id in $NODES; do
  sb=$(aws ec2 describe-instance-attribute --region "$REGION" --instance-id "$id" \
        --attribute instanceInitiatedShutdownBehavior \
        --query 'InstanceInitiatedShutdownBehavior.Value' --output text 2>/dev/null)
  st=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$id" \
        --query 'Reservations[0].Instances[0].State.Name' --output text 2>/dev/null)
  dot=$(aws ec2 describe-instances --region "$REGION" --instance-ids "$id" \
        --query 'Reservations[0].Instances[0].BlockDeviceMappings[*].Ebs.DeleteOnTermination' --output text 2>/dev/null)
  if [ -z "$sb" ] || [ -z "$st" ]; then broke=1; report+="  $id: UNVERIFIABLE (AWS unreachable / not found)\n"; continue; fi
  armed=""
  [ "$sb" = "stop" ] || armed+="shutdown=$sb "
  case "$dot" in *True*) armed+="DeleteOnTermination=true ";; esac
  if [ -n "$armed" ]; then fail=1; report+="  $id: ARMED ($armed) state=$st\n"; else report+="  $id: disarmed (stop / DoT=false) state=$st\n"; fi
done
printf "%b" "$report"
if [ "$broke" = 1 ]; then echo "CHECK BROKEN: one or more demo nodes could not be verified against AWS"; exit 2; fi
if [ "$fail" = 1 ]; then echo "VIOLATED: HARD RULE #1 — a demo node is armed to tear down (fix: modify-instance-attribute shutdown->stop / DoT->false)"; exit 1; fi
echo "MET: all demo nodes teardown-disarmed (shutdown=stop, root DeleteOnTermination=false) — HARD RULE #1 holds"; exit 0
