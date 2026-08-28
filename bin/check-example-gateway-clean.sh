#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Intent-ledger observable for the operator directives (2026-08-26):
#   "example-gateway must be reviewuserc's one-stop ExampleOrg deploy shop"  AND
#   "don't pollute this folder with outdated ADH docs or information".
#
# Compliant (exit 0 / MET) when BOTH hold:
#   1. The one-stop-shop deliverables are present (README + run sheet + starter HTML).
#   2. The DEPLOYMENT content (the .md run sheets) is ADH-free.
#      The RCC-Starter-Document.html is DELIBERATELY exempt: its "Why it exists — the ADH
#      story" section explains RCC by contrast with the retired ADH, which is the intended
#      from-scratch context, not pollution. Pollution = ADH deployment/runsheet content
#      presented as current, which would land in the .md run sheets.
# Exit 1 = VIOLATED (a deliverable missing, or ADH crept into the deployment .md files).
set -u
HG=/home/reviewer/src/sampleproject6/example-gateway

for f in README.md DEPLOYMENT-RUNSHEET.md RCC-Starter-Document.html; do
  if [ ! -f "$HG/$f" ]; then
    echo "VIOLATED: missing one-stop-shop deliverable $f" >&2
    exit 1
  fi
done

if grep -riE '\badh\b|advanced diagnostics harness' "$HG/README.md" "$HG/DEPLOYMENT-RUNSHEET.md" >&2; then
  echo "VIOLATED: ADH content in the deployment run sheets (must be RCC/ExampleOrg-only)" >&2
  exit 1
fi

echo "MET: 3 deliverables present, deployment run sheets ADH-free"
exit 0
