# Flag Bridge viewer — reuse groundwork (S5.1)

The console's FLEET / SHIP / DOCK / XO WALL / QUESTIONS screens (S5.4–S5.6, §9.7)
reuse the existing remote-bridge viewer (`bridge/viewer/`) — the same xterm.js
grid, `snap`/`out` seq-dedupe render loop, NOSTROMO-LINK traffic rail, and
pause/focus machinery — wrapped in a fleet layer. This directory holds the pure,
framework-free logic that layer needs, tested under `node --test` so it can never
silently regress (§9.12: "UI ranking and decode logic live in pure JS modules").

## What ships now (S5.1 groundwork)

| File | Purpose | Tested by |
|---|---|---|
| `assets/nk1.mjs` | Docking-Code (§9.5) Bech32/BIP-173 decode + PREVIEW for the DOCK screen. Reports the failing character position; never renders the credential. | `test/nk1.test.mjs` |
| `assets/ranking.mjs` | FLEET card ordering (§9.4.3 severity taxonomy → attention-first, then summary age, then nickname). | `test/ranking.test.mjs` |

Run the tests:

```
cd flagbridge/viewer
node --test test/nk1.test.mjs test/ranking.test.mjs
```

## What is reused from `bridge/viewer/` (wired in S5.4+)

- `assets/xterm.js` / `xterm.css` — the terminal renderer for each pane tile.
- The `snap`/`out` render loop with per-pane seq-dedupe (`onFrame`/`applySnap`/
  `applyOut` in `bridge/viewer/assets/app.js`), the same invariant this crate's
  `BridgeAdapter` enforces on the Rust side.
- The headless NDJSON transcript renderer (`ndjEventToLines`/`writeHeadless`).
- The pause / focus / grid machinery — `setPaused` / `setZoom` / `setGridCols` / `fitTile`,
  ported by name so a parity audit finds them: frames buffer per tile while paused (a snap
  collapses the buffer), one pane focuses (`cyclePane`, `[`/`]` to move), COLS 1|2|3|4 is
  persisted, and each tile is scaled to its column (see the note below).
- The traffic rail — `renderCascade` (ROSTER · BUS THROUGHPUT · TRAFFIC) and `renderClients`
  (who else is on this bridge).

One deliberate divergence from the bridge: the bridge fits a pane by changing
`term.options.fontSize`. Measured on Chrome 150 (2026-09-06), mutating a LIVE xterm's
font permanently blanks its DOM-renderer rows at some widths — the buffer keeps every
line but nothing repaints it, and `refresh`/`write`/`resize`/`clearTextureAtlas`/`open`
all fail to bring it back. `fitTile` therefore scales the tile with `zoom` (or a
`transform` fallback) and never touches the font.

## What the console adds on top (S5.4+)

- Per-ship **namespacing**: pane ids are `<instance_id>/<pane_id>`, never bare ids
  (§9.4.3). The single-ship viewer keys panes by bare id; the fleet layer prefixes.
- **Nameplates** in the ship's colour, **arm-to-type** (`⌥⏎`), the XO second-arm
  confirm, line-based sends, PICKER mode (§9.7).
- The **FLEET** card list ranked by `ranking.mjs`, the **DOCK** screen driven by
  `nk1.mjs`, the **QUESTIONS** Fleet Inbox, and the **MISSION** drawer.

## Contracts to reconcile

- `nk1.mjs` is the browser twin of w2's `nostromo-wire` Rust codec (S3.1). Both must
  agree on §9.5's layout and the worked-example vector; `test/nk1.test.mjs` decodes
  that frozen vector byte-for-byte as an independent cross-check.
- `fingerprintPhrase` in `nk1.mjs` is **reconciled** with the broker's H2 identity
  (`broker/src/identity.rs` `fingerprint_phrase` + `FP_WORDS`, #233): the same 64-word
  list, the first 5 bytes of sha256(SPKI), each `byte % 64`. Because the Docking Code's
  pin is the first 12 bytes of that hash, the DOCK PREVIEW reproduces the exact words the
  ship shows — the eyeball match holds. The `FP_WORDS` list is copied verbatim from the
  broker; a cross-check test (`test/nk1.test.mjs`) guards them against drift, so if the
  broker's list ever changes this module must change with it.
- `flag-wire v1` gains `question`/`sub`/`unsub` when w2's S4.5 lands; the render
  layer consumes them then (this groundwork uses the frozen set minus those three).
