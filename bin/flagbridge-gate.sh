#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/flagbridge-gate.sh — one-command wrapper for the Flag Bridge console multi-width UX
# gate (ux-spec §8). Runs bin/flagbridge-gate.mjs in the foreground over raw CDP (no
# downloads, no installs). Exit is non-zero on any failed check not tagged expected_red.
#
#   bin/flagbridge-gate.sh                                    # spawns a console from THIS TREE
#   FLAGBRIDGE_GATE_URL=https://127.0.0.1:8930 bin/flagbridge-gate.sh   # drive the LIVE console
#
# The default is the tree, not production: pointing at the deployed console and reporting
# the verdict as "current main" is how a forgotten env var becomes a false verdict. The
# `target_serves_current_tree` check reports the target's provenance either way.
#
# Needs: node >= 22 (built-in WebSocket) and a local Chrome/Chromium, plus a built console
# binary for the default (cd flagbridge && cargo build --bin nostromo-flagbridge). Only the
# external-URL path reads FLAGBRIDGE_PASS via `sudo -n cat` (never printed).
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
