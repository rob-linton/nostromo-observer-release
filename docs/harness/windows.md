# Window management on macOS and Linux

Archived engineering notes. These excerpts describe behavior and test methods from the original implementation. They are not instructions for the review environment.

~~~~text
## macOS and Linux
- The v2 stack runs on both. `term/` has a Linux GTK target (`term/linux/`) beside `term/macos/`, and
  `startup.sh` and `term/startup.sh` pick the build target, launch path and process matching from
  `uname -s` / `uname -m`. `app/` (the observerd v1 UI) is macOS-only.
- App shortcuts are ⌘<key> on macOS and **Ctrl+Shift+<key>** on Linux (`term/lib/src/shortcuts.dart`):
  Super is grabbed by the window manager, and bare Ctrl combinations must reach the pty. Ctrl+C in
  particular stays SIGINT, which is how `send_control(C-c)` recovers a pane.
- On Linux `setDockIcon` sets the GTK window and taskbar icon; its PNGs must be at most 256×256, because
  X11 carries the icon uncompressed (`_NET_WM_ICON`, ARGB), and a 1024² image is silently dropped.
- Headless workers need a session-leader launcher: `setsid` on Linux, perl's `POSIX::setsid` on macOS
  (Effort.md).
- Kill terms on Linux with `pkill -x`, never `-f` (Startup.md). When counting live terms on Linux,
  exclude zombies: Ctrl+Shift+T detaches with a double fork and leaves a `<defunct>` intermediate.

## Window sizing at launch
Every term window sizes itself on launch. With an external monitor it opens at a third of that
monitor's width and half its height, at the top left of its usable area, cascaded by PID so stacked
windows stay distinct; the largest external display is chosen (a desktop Mac with no built-in panel
uses its largest display). With no external monitor it keeps the default frame. This overrides any
saved frame. The code is native and must stay in step across the two platforms (`.claude/rules/term.md`).

## Layout presets
- **⌘L / Ctrl+Shift+L** opens a small preset picker (list, Apply, Delete, "Save current as…") in any term
  window and on the launch screen. It saves the display, position and size of every term window under
  a name ("home", "work") and snaps them back later, for example after an office move.
- The broker coordinates, because one window's shortcut acts on the whole fleet. **Save** broadcasts
  `ServerToTerm::QueryGeometry`; each term replies `TermToServer::Geometry` with its frame and a stable
  display fingerprint (all top-left, global); the broker writes `~/.observer-term/layouts.json`. **Apply**
  sends `ServerToTerm::ApplyGeometry` to each matching live pane.
- Panes match on `(cwd, role)`, so a relaunched term in the same folder gets its old slot. Apply is
  manual only (nothing snaps on launch). A saved entry with no live pane is skipped, a live pane with no
  entry is left alone, and a missing display degrades from fingerprint id to name and size to a clamped
  absolute position, so a window never lands off-screen.
- HTTP: `GET /layouts`, `POST /layouts/:name/save`, `POST /layouts/:name/apply`,
  `DELETE /layouts/:name` (`broker/src/layout.rs`, `routes.rs`). Geometry frames bypass the send guards:
  they are display-only.
~~~~
