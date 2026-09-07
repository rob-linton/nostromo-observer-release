#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Wall-scale hazard (cso-w6, flagged 2026-09-07): every ship_terminal_ws socket subscribed
# to ONE shared broadcast channel (screen.rs) and filtered by pane_id, so a busy pane made
# `Lagged(n)` fire on aggregate output and spuriously resynced every OTHER pane's tile.
# w1's multi-tile SIMPLE modes open many sockets at once, so this must be per-pane.
#
# Asserts the data path delivers per-pane. Proven-RED-first: on the shared-channel design
# `subscribe()` takes no pane id and the struct holds a single `tx` sender.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SC="$REPO/flagbridge/src/screen.rs"
SV="$REPO/flagbridge/src/server.rs"
fail=0

grep -qE 'fn subscribe\(&self, pane_id: *&str\)' "$SC" \
  || { echo "FAIL: PaneScreens::subscribe() is not per-pane (no pane_id arg) — one shared channel"; fail=1; }
grep -qE 'channels: *Mutex<HashMap<String, *broadcast::Sender' "$SC" \
  || { echo "FAIL: no per-pane channel map (channels: HashMap<String, Sender>)"; fail=1; }
grep -qE '^\s*tx: *broadcast::Sender<PaneChunk>,' "$SC" \
  && { echo "FAIL: a single shared 'tx' sender still exists — that is the shared-channel design"; fail=1; }
grep -qE 'screens\.subscribe\(&pane\)' "$SV" \
  || { echo "FAIL: ship_terminal_ws does not subscribe per-pane (screens.subscribe(&pane))"; fail=1; }
grep -qE 'chunk\.pane_id == pane' "$SV" \
  && { echo "FAIL: ship_terminal_ws still filters by pane_id — implies a shared channel"; fail=1; }

[ "$fail" = 0 ] && echo "PASS: terminal output is delivered per-pane; a busy pane cannot lag other tiles"
exit "$fail"
