#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Build + run the NOSTROMO Flag Bridge console daemon (S5.3), for dev.
# Serves the viewer + browser API on FLAGBRIDGE_BIND (default 127.0.0.1:8930),
# PLAINTEXT on loopback — the console-identity TLS is a flagged TODO (see server.rs).
set -euo pipefail
cd "$(dirname "$0")"

# Source repo-root .env if present (session ports etc.); never fail if absent.
if [ -f ../.env ]; then set -a; . ../.env; set +a; fi
: "${FLAGBRIDGE_BIND:=127.0.0.1:8930}"
export FLAGBRIDGE_BIND

PROFILE="${OBSERVER_PROFILE:-debug}"
REL=""
BIN="target/debug/nostromo-flagbridge"
if [ "$PROFILE" = "release" ]; then REL="--release"; BIN="target/release/nostromo-flagbridge"; fi

echo "building nostromo-flagbridge ($PROFILE) …"
# Serialise behind the shared cargo flock + nice + jobs cap (OOM discipline).
flock /tmp/nostromo-cargo.lock nice -n 15 cargo build $REL --bin nostromo-flagbridge

if [ -z "${FLAGBRIDGE_PASS:-}" ]; then
  echo "note: FLAGBRIDGE_PASS unset — a one-time password will be logged at startup."
fi
echo "starting on $FLAGBRIDGE_BIND (plaintext loopback — TLS TODO)"
exec "$BIN"
