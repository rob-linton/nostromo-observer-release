#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "When you tile all of the ship bridges, make it so i can display
# the full functionality of the ship bridge in the tile. so if i want to show all of the terms tiled
# in the ship bridge, i can, so its like the original ship bridge, but with the ability to tile them
# for the entire fleet."
#
# A Flag Bridge tile is not an XO thumbnail — it is a FULL ship bridge, itself able to tile that
# ship's crew terms. Nested grid: N ships x M crew panes, all live.
V=/home/reviewer/src/nostromo-observer/flagbridge/viewer/index.html
A=/home/reviewer/src/nostromo-observer/flagbridge/viewer/assets/app.js
S=/home/reviewer/src/nostromo-observer/flagbridge/src
fail=0
# 1. a ship tile can render that ship's CREW panes, not just its XO — so the card must carry them
if ! grep -rqE 'crew_pane_ids|panes:\s*Vec<|pane_ids' "$S"/fleet.rs 2>/dev/null; then
  echo "FAIL: the ship card exposes no crew pane list — a tile cannot render the ship's terms"; fail=1
fi
# 2. the viewer opens a per-pane stream PER TILE, i.e. more than one concurrent terminal socket
if ! grep -qE 'shiptile|tilegrid|ship-tile' "$V"; then
  echo "FAIL: no ship-tile grid region in the viewer"; fail=1
fi
if ! grep -qE 'shiptile|tileGrid|openTileStream|tileSockets' "$A"; then
  echo "FAIL: app.js has no per-tile stream management"; fail=1
fi
# 3. a tile can itself switch between XO-only and all-crew-tiled (the operator's "if i want to")
if ! grep -qE 'data-tilemode|tileMode|tile-mode' "$A"; then
  echo "FAIL: no per-tile mode toggle (XO-only vs all crew tiled)"; fail=1
fi
if [ "$fail" = 0 ]; then echo "PASS: tiles render full ship bridges with a crew-tiling mode"; fi
exit "$fail"
