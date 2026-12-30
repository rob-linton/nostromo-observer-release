# NOSTROMO — observer + orchestrator for parallel Claude Code sessions

A local toolkit for **running and watching many Claude Code CLI sessions in
parallel**, on macOS or Linux. It has two independent stacks that share this repo:

1. **observerd (v1)** — a passive, hook-driven observability daemon. Claude Code
   fires hooks → the daemon ingests them → a desktop card UI shows every session's
   live state with audio + visual alerts. Read-only; it never touches your sessions.
2. **Orchestrator (v2)** — an active pty broker + terminal app. Each terminal
   window forks a pty and runs `claude` inside it, so the broker can both read every
   byte and inject keystrokes. An **XO** session (the per-harness controller; wire
   role `controller`) drives the fleet on a loop (`/tick`), keeping the **Crew**
   (worker) panes moving, coordinating cross-Crew git pulls, and self-healing
   common stalls.

You can run either stack alone. `./startup.sh` brings up the v2 stack (broker +
observerd daemon + one terminal + remote bridge) in one command.

> **New to this repo?** Read `QUICKSTART.md` for the five-minute path, `PLAN.md`
> for observerd's design, `SECURITY.md` for the threat
> model, and `CLAUDE.md` for an overview, the orchestrator's core rules and an
> index of the skills that hold the rest of its doctrine. The rest of this file is install + run.

---

## Components & ports

| Component | Dir | Process | Default bind | What it is |
|---|---|---|---|---|
| Broker | `broker/` | `nostromo-broker` | `127.0.0.1:8910` | Owns the pty of every session; bearer-auth HTTP + WebSocket + MCP server at `/mcp` |
| Terminal | `term/` | `nostromo-term` | — (macOS app) | Flutter app; each window forks a pty running `claude`, bridges it to the broker, renders the NOSTROMO-LINK sidebar |
| observerd | `backend/` | `nostromo-observer` | `127.0.0.1:8787` | Rust daemon; ingests Claude Code hooks → SQLite → WebSocket |
| Bridge | `bridge/` | `nostromo-bridge` | `0.0.0.0:8911` | Optional password-gated remote viewer that reverse-proxies the broker (e.g. over WireGuard) |
| Card UI | `app/` | `session_observer` | — (macOS app) | Optional Flutter desktop app: observerd's visual dashboard. Launched separately, not by `startup.sh` |
| Flag Bridge console | `flagbridge/` | `nostromo-flagbridge` | `127.0.0.1:8930` (TLS) | Fleet console: dials N ships' bridges via a Docking Code, one browser dashboard (fleet wall / drill-in / Fleet Inbox / dock), loopback `/mcp` for the Flag XO. Runs as its own login (`flag`) — see `ARCHITECTURE.md` + `DEPLOY.md` |
| Flag XO | `flagbridge/` | `nostromo-flagxo` | — (loopback `/mcp` client) | Optional fleet-level AI tier: a headless `claude` under its own login (`flagxo`) that reads the fleet through the console's `/mcp` and posts advisories (`DEPLOY.md` §8) |

---

## Prerequisites

**Platform: macOS or Linux.** The orchestrator (v2) runs on both — the startup
scripts detect the host and pick the right build target, launch path and process
matching. Windows has no path today. The one remaining macOS-only piece is the
observerd **card UI** (`app/`); its daemon is portable. See
[Running on Linux](#running-on-linux) for the Linux prerequisites and the handful
of platform differences (shortcut modifier, window icon, fonts).

Install these before first run:

| Tool | Why | Install |
|---|---|---|
| **Xcode** + Command Line Tools *(macOS)* | Flutter macOS builds (`xcodebuild`); deployment target 10.15 | Xcode from the App Store, then `xcode-select --install` |
| **CocoaPods** *(macOS)* | pulled in by `flutter build macos` | `sudo gem install cocoapods` or `brew install cocoapods` |
| **GTK + build tools** *(Linux)* | Flutter Linux desktop builds | `sudo apt install clang cmake ninja-build pkg-config libgtk-3-dev` |
| **Rust 1.93+** | builds `broker`, `backend`, `bridge` | install via [rustup.rs](https://service.invalid/reference) |
| **Flutter** (stable; Dart SDK `^3.11.4`) | builds `term` (and `app`) | see flutter.dev/get-started; put `flutter` on `PATH` |
| **`claude` CLI** | **hard runtime dep** — spawned inside every terminal pty | install Claude Code and ensure `claude` is on `PATH` |

**Optional** (only needed if you drive the orchestrator workflows, not to run the
stack): `gh` (GitHub CLI — PR/issue slash commands), `jq` (JSON in helper scripts),
`blake3` CLI (notification dedup in `/tick`/`/super-tick`). `curl`, `pkill`/`pgrep`
and `git` ship with both macOS and Linux; `osascript` is macOS-only (its
notification calls simply no-op on Linux). On Linux also install `zenity` for the
directory picker. `aws`/`az` are **not** required by this repo.

**Rust version note:** there is no `rust-toolchain.toml`; the toolchain is pinned by
doctrine to **1.93** (`blake3` is hard-pinned to `=1.5.5` in `broker/` because 1.8+
needs rustc 1.95). Always build with `--locked` so the committed `Cargo.lock`
governs the dependency graph.

---

## Quick start

```bash
git clone <this-repo> ~/src/nostromo-observer
cd ~/src/nostromo-observer

# 1. Seed your private orchestration docs from the tracked starters (gitignored).
cp MASTER_PLAN.example.md MASTER_PLAN.md
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md

# 2. (observerd only) install the Claude Code hooks into ~/.claude/settings.json.
cd backend && cargo run -- install-hooks && cd ..

# 3. Bring up the whole v2 stack (broker → observerd → one terminal → bridge).
./startup.sh
```

`startup.sh` has two modes — flag semantics **match `term/startup.sh`** (aligned
2026-09-04; they used to be opposite):

- **`./startup.sh`** (default, aliases `--ensure` / `--no-teardown`) — **fill the
  gaps**: never restarts a running service, only starts what's missing. Use this to
  top up a partially-up stack without disturbing live terminal windows.
- **`./startup.sh --restart`** — **fresh restart**: tears down any running instances
  (killing term windows + reaping orphaned headless workers) and restarts all four
  components on the latest build. You get exactly one of each.

> ⚠️ **`./startup.sh --restart` tears down and restarts everything**, including any
> live terminal panes + running workers. Plain `./startup.sh` is the safe,
> non-destructive default. (`--restart` means the same thing in both this script and
> `term/startup.sh` now.)

**Stop everything:**
```bash
pkill -x nostromo-broker ; pkill -x nostromo-observer \
  ; pkill -f 'nostromo-term.app/Contents/MacOS/nostromo-term' \
  ; pkill -x nostromo-bridge
```

The observer **card UI** (`app/`) is intentionally *not* launched by `startup.sh`.
Run it separately with `cd app && flutter run -d macos` (if the app grows codegen
sources, run `dart run build_runner build --delete-conflicting-outputs` first).

---

## Mandatory runtime files (NOT in git)

Everything user- or machine-specific is **untracked** — so each clone keeps its own
and nothing private ships. Most are auto-generated on first run; a couple need one
manual step. A fresh clone needs the following to exist locally:

| File / thing | How it's created | Manual step? |
|---|---|---|
| `~/.observer-term/token` (32-byte hex, chmod 600) | broker mints it on first `./broker/startup.sh` | **No** — automatic |
| `OBSERVER_TERM_TOKEN` in the XO pty env | term injects it from the token file so `.mcp.json` resolves | **No** — automatic |
| `~/.observer/events.db` (+ `-wal`/`-shm`, chmod 600) | observerd creates it from `backend/migrations/0001_init.sql` | **No** — automatic |
| observerd hooks in `~/.claude/settings.json` | `cd backend && cargo run -- install-hooks` (atomic deep-merge; never rewrites your own blocks) | **Yes** — one command |
| `MASTER_PLAN.md` / `ORCHESTRATOR_STATUS.md` | `cp` from the tracked `*.example.md`; the orchestrator maintains them after | **Yes** — seed once |
| `.env` (repo root) | copy from `.env.example` — only to override defaults | Optional — defaults work |
| `bridge/.env` | create it **only if you expose the bridge**; you **must** set `BRIDGE_PASS` | Only if using the bridge |
| `reports/orchestrator/*` | `/tick` / `/super-tick` regenerate them | **No** — automatic |

To remove observerd's hooks later: `cd backend && cargo run -- uninstall-hooks`.

---

## Configuration (`.env`)

`.env` at the repo root is sourced by `startup.sh` (each sub-script also re-reads it).
Copy `.env.example` and uncomment what you want to override — **every variable has a
safe localhost default, so a fresh clone needs no `.env` at all**.

| Variable | Default | Purpose |
|---|---|---|
| `OBSERVER_BIND` | `127.0.0.1:8787` | observerd daemon bind (localhost only; no auth — don't widen it) |
| `OBSERVER_DIR` | `$HOME/.observer` | daemon data dir (events.db, jsonl, logs) |
| `OBSERVER_LOG` | `$OBSERVER_DIR/logs/daemon.log` | daemon combined log |
| `OBSERVER_PROFILE` | `release` | cargo profile for observerd (`release`\|`debug`) |
| `OBSERVER_PROMPT_LOG_DIR` | `<repo>/logs/prompts` | daily prompt-log mirror dir |
| `OBSERVER_RUST_LOG` | `info,observerd=debug` | observerd tracing filter |
| `BROKER_PROFILE` / `BROKER_BIND` / `BROKER_LOG` | `release` / `127.0.0.1:8910` / `$HOME/.observer-term/broker.log` | broker |
| `TERM_PROFILE` | `release` | flutter build profile for the terminal |
| `BRIDGE_PROFILE` / `BRIDGE_BIND` | `release` / `0.0.0.0:8911` | bridge (see Security) |
| `BRIDGE_USER` / `BRIDGE_PASS` | `captain` / `change-me` | bridge login (see Security) |
| `BROKER_HTTP` / `BROKER_WS` | `http://127.0.0.1:8910` / `ws://127.0.0.1:8910` | where the bridge proxies |
| `BRIDGE_SECURE_COOKIE` | unset | set `1` only if you front the bridge with HTTPS |

---

## Security (read before exposing anything)

- **Broker and observerd bind to `127.0.0.1` only** — localhost, no remote access.
  The broker is bearer-auth'd (`~/.observer-term/token`, chmod 600) and audits every
  guarded injection.
- **The bridge is the one remote-facing surface** and it defaults to
  **`0.0.0.0:8911` with `captain` / `change-me`.** Before you start it on any machine
  that isn't fully isolated:
  - **Set a real `BRIDGE_PASS`** (and ideally `BRIDGE_USER`) in `bridge/.env`, and/or
  - **Bind it to loopback or your WireGuard IP** via `BRIDGE_BIND`.
  - If you don't need remote viewing, just don't run the bridge (`startup.sh` starts
    it, but you can skip that stack).
- **Never commit a real `bridge/.env`** — it's gitignored; keep your password out of
  git and out of any zip/rsync copy of the repo.
- Crew panes have **no MCP access** — only the XO can inject. See
  `SECURITY.md` for the full threat model, guard precedence, and the fleet-wide
  bus-sidebar visibility trade-off.

---

## Using the orchestrator

Add Crew directories and start the XO from the terminal app's launch
screen (**Add crew slot** / **Start XO**), or let `startup.sh` open
one. In the **XO** (controller) window's Claude session:

```
/orchestrate                 # start the reactive loop (runs /tick on an interval)
/super-orchestrate           # optional: hourly /super-tick deep-research loop
```

- `/tick` — one reactive pass over every pane: reads screens, keeps idle/stuck panes
  moving, coordinates cross-Crew git pulls, rewrites `ORCHESTRATOR_STATUS.md`.
- `/super-tick` — hourly deep pass: re-reads the master plan, audits plan-fidelity,
  writes coordination hints the next `/tick` consumes.
- `/nostromo-watchdog` — broker + XO self-healing loop (bounces a dead
  broker, un-sticks the XO); run it on its own `/loop`.
- `/orchestrate-stop` / `/super-orchestrate-stop` — stop the loops (workers keep
  running; you can take over typing directly).
- `/pause <label>` / `/unpause <label>`, `/send <label> <text>`, `/control <label>
  <key>`, `/status`, `/report` — manual controls and status.

Drop into any Crew window and type directly — the term marks you "user-active" for
60 s and `/tick` leaves that pane alone until you stop.

---

## Per-component build & test

```bash
# Broker (Rust)
cd broker  && cargo build --locked && cargo test

# observerd (Rust)
cd backend && cargo build --locked && cargo test        # cargo run -- serve to run by hand
cd backend && cargo run -- install-hooks                # also: uninstall-hooks / status

# Bridge (Rust)
cd bridge  && cargo build --locked

# Terminal (Flutter, macOS)
cd term && flutter pub get && flutter analyze && flutter build macos --debug
cd term && flutter run -d macos                          # foreground with hot reload

# Card UI (Flutter, macOS) — optional, run separately
cd app  && flutter pub get && flutter analyze && flutter run -d macos

# Flag Bridge console + Flag XO (Rust; viewer is embedded, so viewer edits need a rebuild)
cd flagbridge && flock /tmp/nostromo-cargo.lock cargo build --release -j 4 && cargo test
cd flagbridge/viewer && node --test test/*.test.mjs            # viewer logic + served-surface gates
A11Y_STRICT=1 node --test flagbridge/viewer/test/served_a11y.test.mjs   # P3 a11y gate (RED until P3)
bin/flagbridge-gate.sh                                          # multi-width UX gate vs the LIVE console
```

Each subdir also has its own `startup.sh` (`./broker/startup.sh`,
`./term/startup.sh`, `./bridge/startup.sh`, `./flagbridge/startup.sh`) that builds and
launches just that piece.
`term/startup.sh` bounces the broker by default; pass `--no-broker` to attach to a
running one.

---

## Running on Linux

**The orchestrator (v2) runs end-to-end on Linux.** The three Rust daemons and the
`term` front-end all build and run natively; `startup.sh` and `term/startup.sh`
detect the host platform and do the right thing, so the same commands work on both
macOS and Linux. Verified on Ubuntu 24.04 / x86_64 (GTK 3.24, X11): term builds,
forks a pty, spawns `claude`, registers with the broker and drives the bus.

CPU architecture makes no difference — there is no arch-specific code anywhere in
the repo. `term/startup.sh` derives the Flutter output path from `uname -m`, so
x86_64 (`build/linux/x64/…`) and aarch64 (`build/linux/arm64/…`) both work.

### Prerequisites (Linux)

Instead of Xcode + CocoaPods:

```bash
sudo apt install clang cmake ninja-build pkg-config libgtk-3-dev \
                 curl git unzip xz-utils zip
sudo apt install zenity          # directory picker used by file_picker
```

Plus Rust (rustup) and the Flutter SDK on `PATH`, same as macOS. Confirm with
`flutter doctor` that **"Linux toolchain — develop for Linux desktop"** is green.

### Running it

Identical to macOS:

```bash
./broker/startup.sh     # nostromo-broker  -> 127.0.0.1:8910
./term/startup.sh       # builds `flutter build linux`, launches a term window
./startup.sh            # or bring up the whole stack
```

A GUI app needs a display — make sure `DISPLAY` (X11) or `WAYLAND_DISPLAY` is set.
Window placement uses `gtk_window_move`, which X11 honours and Wayland ignores by
design (the app still runs; the compositor just chooses the position).

**Stop everything on Linux** — note `-x`, *not* `-f`. A `pkill -f nostromo-term`
also matches the shell running that very command and kills the caller:

```bash
pkill -x nostromo-broker ; pkill -x nostromo-observer \
  ; pkill -x nostromo-term ; pkill -x nostromo-bridge
```

### Platform differences you will notice

- **Shortcut modifier.** macOS uses ⌘; Linux uses **Ctrl+Shift** (⌘T → Ctrl+Shift+T,
  and so on). Linux has no free modifier — Super is grabbed by the window manager,
  and bare Ctrl combos must reach the pty, since **Ctrl+C has to stay SIGINT** for
  both you and the orchestrator's `send_control(C-c)` hang recovery. Ctrl+Shift is
  what GNOME Terminal / Konsole / xfce4-terminal use for the same reason. The
  on-screen shortcut bar relabels itself per platform. See `term/lib/src/shortcuts.dart`.
- **Dock icon → window icon.** Linux has no per-window dock icon, so `setDockIcon`
  sets the window/taskbar icon (amber = XO, green = Crew) — the same
  at-a-glance role cue in the switcher.
- **Fonts.** `Menlo` is macOS-only; the sidebar falls back to DejaVu/Liberation Sans
  Mono via `term/lib/src/ui/mono_font.dart`. This matters because the NOSTROMO-LINK
  emblem and rules are built by counting monospace character widths — a proportional
  fallback visibly misaligns them.

### Still macOS-only

- **`app/` (the observerd card UI)** has no `linux/` target yet. Its
  `window_manager` / `screen_retriever` / `tray_manager` deps need their Linux
  backends confirmed (or gating) first. The observerd *daemon* itself is portable
  and runs fine — only the card UI is macOS-bound.
- **`osascript` notifications** in the orchestrator slash-commands. On Linux these
  simply no-op; `notify-send` is the drop-in if you want them.

## Reviewing the passive observer in isolation

The [backend](backend/) is the starting point for the observation path in this repository. The [private standalone observer](https://service.invalid/reference) preserves 19 dated milestones from April through August 2026. Its current example uses synthetic session events, SQLite and a local WebSocket viewer. It runs independently of the orchestration setup above.

In the standalone checkout, run `cargo run --locked` and open the loopback address printed by the process. Select **Start example**, retry the last event and verify the alert count stays at one. Resume the waiting session to check that the alert closes. The [protocol walkthrough](https://service.invalid/reference) explains event identity and state transitions.

A startup regression test sends a health request while old events are waiting for replay. It checks whether ingestion can start before replay finishes. Its local timeout bounds the test. It gives no production latency guarantee. See the [source history and exclusions](https://service.invalid/reference) before comparing earlier snapshots. Keep captured sessions, prompt logs, installation scripts and real orchestration settings private.
