# Term window layout presets (save & restore per-office arrangements)

**Status:** ✅ Implemented in `source-revision-0194` (branch `claude/terminal-layout-persistence-ugv8aj`).
Broker side is built + clippy-clean + 25 tests green. The term app (Flutter + Swift +
GTK/C++) is written and reviewed by hand but still needs `flutter analyze` +
`flutter build macos` / a Linux build on a machine with the Flutter toolchain before
running.

## Context

Every NOSTROMO `term` window is its own OS process (one process = one window = one
pty). On launch each window sizes itself fresh from a native rule — ⅓ width × ½
height of the largest external monitor, top-left anchored, PID-cascaded
(`term/macos/Runner/MainFlutterWindow.swift::awakeFromNib`,
`term/linux/runner/my_application.cc::size_window_for_external_monitor`). **No
window geometry was ever saved.** So when the operator unplugged the laptop or
moved between home and work, macOS/the WM collapsed every window onto the primary
display, and they had to be dragged back into place by hand every time.

**Goal:** after arranging all term windows perfectly, save the arrangement as a
named preset ("home", "work"). Later — including after killing and relaunching
terms in the same folders — selecting a preset snaps every window back to its
saved **display + position + size**. It must be robust: a term that isn't running
is skipped, and an extra term with no saved slot is left alone — neither breaks
the apply.

**Decisions taken with the operator:**
- Trigger is **in-window only** — a keyboard shortcut + a small preset picker in
  each window. (No controller slash-commands / MCP tools this pass.)
- **Manual apply only** — windows come up at their default cascade positions and
  snap only when a preset is explicitly applied. (No auto-snap on launch.)
- **Match key = `(cwd, role)`** — cwd survives a kill/restart in the same folder,
  so a relaunched term re-matches its slot. Two windows in the same folder+role
  is a "you never double up" case (last-write-wins on save; best-effort on apply).

Because the trigger lives in a single window but must save/apply the **whole
fleet**, the broker (which already holds a WebSocket to every term and knows each
pane's cwd/role/label) is the coordinator: a window's shortcut hits a broker HTTP
endpoint, and the broker fans out over the existing per-pane WS.

## Data flow

- **Save** — window calls `POST /layouts/{name}/save` → broker broadcasts a
  `QueryGeometry` WS frame to every pane → each term reads its own native window
  geometry + display fingerprint and replies `Geometry` → broker collects replies
  (~750 ms timeout) and writes `layouts.json`, one entry per responding pane keyed
  by `(cwd, role)`.
- **Apply** — window calls `POST /layouts/{name}/apply` → for each saved entry the
  broker finds a live pane matching `(cwd, role)` and pushes an `ApplyGeometry`
  frame → the term resolves the saved display and moves/resizes itself.

## Robustness (the "don't freak out" requirements)

- **Missing term:** apply iterates saved entries, looks up a live pane; no match →
  skip silently. Save captures whatever replies arrive within the timeout; a term
  that never answers just isn't recorded.
- **Extra term:** apply only pushes to panes that matched a saved entry; unmatched
  live panes are untouched.
- **Same folder+role twice:** save records one entry per responding pane; on apply,
  matched panes are zipped to entries in deterministic registration order
  (`started_at_ms` then UUIDv7 `pane_id` — the same tiebreak
  `Registry::active_controller` uses), so two panes never stack on one slot.
- **Monitor absent / re-plugged (new display id):** each entry stores a stable
  display fingerprint **plus** position relative to that display's origin **plus**
  the absolute frame. On apply the term resolves the fingerprint by id, then by
  name+dimensions; if still unresolved it falls back to the absolute frame clamped
  into the union of currently-connected screens; if it still can't be made visible
  it leaves the window put. All non-fatal — a 3-monitor "work" preset applies
  sanely on a laptop-only session.

## Implementation

### 1. Broker — layout store (`broker/src/layout.rs`, new)

- `mod layout;` registered in `broker/src/main.rs`.
- Shared serde structs (defined here; `registry.rs`/`ws.rs` `use crate::layout::…`):
  - `DisplayFingerprint { id, name, width, height, origin_x, origin_y }` — `id` is
    the macOS CGDisplay UUID string or Linux `"manufacturer:model"`; `name` is the
    human-readable EDID/localized name; origins are top-left global.
  - `LayoutEntry { cwd, role, label, display, x_rel, y_rel, w, h, abs_x, abs_y }`.
  - `LayoutStore { active: Option<String>, presets: BTreeMap<String, Vec<LayoutEntry>> }`.
- Persisted to `observer_term_dir()?.join("layouts.json")` — reuses
  `state::observer_term_dir()`. **Atomic write**: `layouts.json.tmp`, `sync_all()`,
  `std::fs::rename`, mode 0600 (matching the broker's umask posture).
- Held on `AppState` as `layouts: Mutex<LayoutStore>`, loaded in `initialize()`.
- `plan_apply(entries, panes)` does the `(cwd, role)` matching + deterministic zip;
  covered by unit tests (round-trip, match, skip-missing/leave-extra, same-key zip,
  role-distinguishes-same-cwd).

### 2. Broker — WS protocol (`registry.rs`, `ws.rs`)

- `ServerToTerm::QueryGeometry { req_id }` and
  `ServerToTerm::ApplyGeometry { display, x_rel, y_rel, w, h, abs_x, abs_y }`.
- `TermToServer::Geometry { req_id, display, x_rel, y_rel, w, h, abs_x, abs_y }`.
- Broadcast to all panes mirrors `bus::broadcast_global_feed`; send to one pane
  uses `pane.try_send`. Geometry frames **bypass the send guards** (display-only
  telemetry — a controller window is positioned like any other, never injected).
- Reply collector: a `DashMap<u64, mpsc::UnboundedSender<GeometryReply>>` +
  `AtomicU64` req-id counter on `AppState`; the save handler installs a collector,
  broadcasts the query, awaits replies with the timeout, persists what arrived.

### 3. Broker — HTTP endpoints (`routes.rs`, authed router)

`GET /layouts` · `POST /layouts/:name/save` · `POST /layouts/:name/apply` ·
`DELETE /layouts/:name`. (No auto-apply on `/panes/register` — manual-apply-only.)

### 4. Term — native geometry (`net.ExampleCompany.term/window` channel)

- `getGeometry` → `{ display:{id,name,width,height,originX,originY}, xRel, yRel, w,
  h, absX, absY, displays:[…] }`; `applyGeometry(args)` resolves the display,
  computes the absolute top-left, clamps on-screen, sets the frame.
- macOS (`MainFlutterWindow.swift`): `self.frame`, `self.screen`,
  `CGDisplayCreateUUIDFromDisplayID`, `NSScreen.screens`, `setFrame`; bottom-origin
  flipped to top-left in Swift.
- Linux (`my_application.cc`): `gtk_window_get_position/size`,
  `gdk_display_get_monitor_at_window`, `gdk_monitor_get_manufacturer/model`,
  `gtk_window_move/resize`; GDK is already top-left, no flip.

### 5. Term — Dart glue (`main.dart`, `broker_client.dart`)

- Window-channel wrappers `getWindowGeometry` / `applyWindowGeometry`.
- `QueryGeometryCmd` / `ApplyGeometryCmd` inbound + decode arms, `sendGeometry`
  outbound, `saveLayout` / `applyLayout` / `listLayouts` / `deleteLayout` HTTP
  methods; handled in `_onBrokerInbound` (never touches the pty).

### 6. Term — in-window trigger UI (`main.dart`, `shortcuts.dart`, `ui/layout_picker.dart`)

- `appShortcut(LogicalKeyboardKey.keyL)` (⌘L / Ctrl+Shift+L), `LayoutIntent`
  wired into both `LaunchScreen` and `TerminalScreen`.
- `showLayoutPicker` modal: preset list with Apply / Delete + "Save current as…".
  Shortcut-bar hint added on both screens.

## Files

- **New:** `broker/src/layout.rs`, `term/lib/src/ui/layout_picker.dart`
- `broker/src/{main,state,registry,routes,ws}.rs`
- `term/lib/main.dart`, `term/lib/src/broker_client.dart`
- `term/macos/Runner/MainFlutterWindow.swift`, `term/linux/runner/my_application.cc`
- Docs: `CLAUDE.md` (feature note + `layouts.json` under the runtime files list)

## Verification

1. **Broker unit tests** (`cd broker && cargo test`): `LayoutStore` serde round-trip;
   `plan_apply` matches `(cwd, role)`, skips a missing pane, leaves an extra pane,
   and zips same-key panes deterministically. ✅ 25 tests pass.
2. **Native geometry sanity** (once Flutter is available): `getGeometry` returns
   top-left global coords that round-trip through `applyGeometry` (save → move →
   apply returns to the saved frame). `flutter analyze` clean.
3. **End-to-end, two monitors:** spawn a controller + ≥2 workers in distinct
   folders; arrange across displays; ⌘L → "Save as work". Drag them to one display;
   ⌘L → Apply "work" → every window snaps back to its display + position + size.
4. **Restart robustness:** `pkill -x nostromo-term`, relaunch the same workers in
   the same folders, Apply "work" → they snap back (cwd match across restart).
   Relaunch with one worker missing and one extra → the known ones place, the extra
   is left alone; no error in `broker.log`.
5. **Display-absent degradation:** apply a multi-monitor preset on a laptop-only
   session → windows land on-screen (fingerprint → name/dims → clamped-absolute
   fallback), never off-screen.
