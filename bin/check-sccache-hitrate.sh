#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# sccache central-cache health gate — for the operator directive "install sccache and centralise
# the rust builds". The GOAL is cross-clone dedup: the 6 clones compile the same ~855-dep workspace,
# so a shared object cache avoids doing that work 6x.
#
# Exit 0 = MET      — sccache is configured AND, given real compile traffic, the Rust hit-rate >= floor.
# Exit 1 = VIOLATED — sccache configured + real traffic, but the Rust hit-rate is BELOW the floor
#                     (the cache is not achieving dedup — the thing the directive is about).
# Exit 2 = UNKNOWN  — cannot measure yet: sccache not configured, binary missing, OR the server has
#                     ZERO compile requests (freshly (re)started / no builds have run through it yet).
#                     0 requests is NOT a violation — it is "no data". Reporting VIOLATED on an empty
#                     cold cache is the vacuity defect (a check that fails when its input is empty).
#
# FIX 2026-08-28 (super-tick): the old one-liner grepped only "Cache hits rate (Rust)" and, when the
# server had 0 requests (rate shows "-"), awk defaulted r=0 and returned exit 1 — a FALSE VIOLATED
# while sccache was installed + configured + working. This script distinguishes "no data" (UNKNOWN)
# from "real low hit-rate" (VIOLATED).
set -uo pipefail

FLOOR="${SCCACHE_RUST_HITRATE_FLOOR:-15}"          # config only; lowering only loosens, raising tightens
SCCACHE="${HOME}/.cargo/bin/sccache"
CARGO_CFG="${HOME}/.cargo/config.toml"

# 1) configured as the rustc wrapper? (the directive's structural half)
if [ ! -x "$SCCACHE" ]; then
  echo "UNKNOWN: sccache binary not present at $SCCACHE — cannot measure."
  exit 2
fi
if ! grep -qE '^[[:space:]]*rustc-wrapper[[:space:]]*=.*sccache' "$CARGO_CFG" 2>/dev/null; then
  echo "VIOLATED: sccache is installed but NOT set as rustc-wrapper in $CARGO_CFG — builds are not centralised."
  exit 1
fi

# 2) pull real stats (this spawns/queries the server)
STATS="$("$SCCACHE" --show-stats 2>/dev/null)"
REQS="$(printf '%s\n' "$STATS" | awk -F'[[:space:]][[:space:]]+' '/^Compile requests[[:space:]]/{print $2; exit}')"
REQS="${REQS//[^0-9]/}"; REQS="${REQS:-0}"

if [ "$REQS" -eq 0 ]; then
  echo "UNKNOWN: sccache configured (rustc-wrapper set) + binary present, but 0 compile requests on the server (freshly (re)started / no builds through the cache yet). Not a violation — no data to compute a hit-rate."
  exit 2
fi

# 3) real traffic exists → measure the Rust hit-rate against the floor
RATE_LINE="$(printf '%s\n' "$STATS" | grep -iE 'Cache hits rate \(Rust\)|Cache hits rate' | head -1)"
RATE="$(printf '%s\n' "$RATE_LINE" | grep -oE '[0-9]+(\.[0-9]+)?' | tail -1)"
if [ -z "$RATE" ]; then
  echo "UNKNOWN: $REQS compile requests but no parseable Rust hit-rate line — cannot measure."
  exit 2
fi
awk -v r="$RATE" -v f="$FLOOR" -v n="$REQS" 'BEGIN{
  if (r+0 >= f+0) { printf "MET: sccache Rust hit-rate %.2f%% >= %d%% floor (%d compile requests)\n", r, f, n; exit 0 }
  else           { printf "VIOLATED: sccache Rust hit-rate %.2f%% < %d%% floor (%d requests) — shared cache not achieving dedup\n", r, f, n; exit 1 }
}'
