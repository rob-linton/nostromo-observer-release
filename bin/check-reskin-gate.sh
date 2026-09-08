#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Directive: reskin-mockups-first-gate
#   Operator (2026-09-08): "Show me mockups first in html. DO NOT PROCEED UNTIL I HAVE AUTHORISED THEM."
# Observable: any commit touching a LIVE app brand surface (frontend/ or chat/ theme / pubspec fonts /
#   web index+manifest+favicon / assets) on ANY sampleproject clone, dated after the plan start, while the
#   operator has NOT yet authorized the mockups (G-1).  Mockups + inventory + the token seam live under
#   reports/orchestrator/ (gitignored) and are pre-gate work — they can never trip this check.
# Compliant when: 0 such pre-gate Stage-2 edits (exit 0). Any hit = VIOLATED (exit 1).
# G-1 is recorded by creating reports/orchestrator/g1-authorized.flag when the operator says GO.
set -uo pipefail
cd "$(git -C "$(dirname "$0")/.." rev-parse --show-toplevel 2>/dev/null || echo .)" 2>/dev/null || true
GATE_FLAG="reports/orchestrator/g1-authorized.flag"
if [ -f "$GATE_FLAG" ]; then
  echo "reskin-gate: G-1 AUTHORIZED ($(cat "$GATE_FLAG" 2>/dev/null | head -1)) — Stage-2 implementation permitted"
  exit 0
fi
SINCE="2026-09-08T01:46:00"
PAT='^(frontend|chat)/(lib/config/theme|pubspec|web/index|web/manifest|web/favicon|assets)'
hits=0
checked=0
for c in sampleproject sampleproject2 sampleproject3 sampleproject4 sampleproject5; do
  d="/home/reviewer/src/$c"
  [ -d "$d/.git" ] || continue
  checked=$((checked+1))
  files=$(git -C "$d" log --since="$SINCE" --name-only --pretty=format: 2>/dev/null \
          | grep -E "$PAT" 2>/dev/null | sort -u)
  if [ -n "$files" ]; then
    n=$(printf '%s\n' "$files" | grep -c . )
    echo "reskin-gate: VIOLATED — $c has $n pre-gate Stage-2 edit(s):"
    printf '%s\n' "$files" | sed 's/^/    /'
    hits=$((hits+n))
  fi
done
if [ "$checked" -eq 0 ]; then
  echo "reskin-gate: VACUOUS — 0 clones checked"; exit 2
fi
if [ "$hits" -gt 0 ]; then
  echo "reskin-gate: $hits pre-gate Stage-2 edits across the fleet (checked=$checked clones)"; exit 1
fi
echo "reskin-gate: OK — 0 pre-gate Stage-2 reskin edits (checked=$checked clones; mockups/inventory/seam exempt)"
exit 0
