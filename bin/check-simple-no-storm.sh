#!/usr/bin/env bash
# bin/check-simple-no-storm.sh — the SIMPLE-view on-open scroll-storm regression gate.
#
# A SIMPLE sub-tile is a non-scrollable <pre> glance. The historical backlog reaches it as `out`
# frames delivered OVER TIME (a reconnect backfill replayed as out, or an active pane's live
# stream after the one on-connect `snap`). The pre-fix client re-rendered the tail on EVERY such
# frame, so the tile visibly scrolled through hundreds of historical lines on open — the operator's
# "buffer storm". The fix coalesces the out stream to a few jump-to-tail renders.
#
# This drives bin/flagbridge-simple-storm.mjs, which stands up a FAKE per-pane ws server (the
# operator's live console at :8930 is NEVER touched), replays a large scrollback as the realistic
# time-spread `out` backlog, and FAILS if any tile re-renders more than the storm threshold.
# Proven RED against the pre-fix leading-throttle client (~18-20 renders) and GREEN against the fix
# (~4). exec so the node exit code is the gate's exit code (no pipe to mask it).
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec node "$HERE/flagbridge-simple-storm.mjs" --assert "$@"
