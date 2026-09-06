#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/flagbridge-gate.sh — one-command wrapper for the Flag Bridge console multi-width UX
# gate (ux-spec §8). Runs bin/flagbridge-gate.mjs in the foreground against the live
# console over raw CDP (no downloads, no installs). Exit is non-zero on any failed check
# not tagged expected_red.
#
#   bin/flagbridge-gate.sh
#   FLAGBRIDGE_GATE_URL=https://127.0.0.1:8930 bin/flagbridge-gate.sh
#
# Needs: node >= 22 (built-in WebSocket) and a local Chrome/Chromium; reads
# FLAGBRIDGE_PASS via `sudo -n cat /home/reviewer/.nostromo-flag-review/env` (never printed).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if ! command -v node >/dev/null 2>&1; then
  echo "flagbridge-gate: node not found (need >= 22)" >&2
  exit 2
fi
NODE_MAJOR="$(node -p 'process.versions.node.split(".")[0]')"
if [ "$NODE_MAJOR" -lt 22 ]; then
  echo "flagbridge-gate: node >= 22 required for the built-in WebSocket (found $(node --version))" >&2
  exit 2
fi
exec node "$HERE/flagbridge-gate.mjs" "$@"
