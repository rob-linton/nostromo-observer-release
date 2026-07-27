# NOSTROMO — observer + orchestrator for parallel Claude Code sessions

A local, macOS-only toolkit for **running and watching many Claude Code CLI
sessions in parallel**. It has two independent stacks that share this repo:

1. **observerd (v1)** — a passive, hook-driven observability daemon. Claude Code
   fires hooks → the daemon ingests them → a desktop card UI shows every session's
   live state with audio + visual alerts. Read-only; it never touches your sessions.
2. **Orchestrator (v2)** — an active pty broker + terminal app. Each terminal
   window forks a pty and runs `claude` inside it, so the broker can both read every
   byte and inject keystrokes. A **controller** session drives the fleet on a loop
   (`/tick`), keeping worker panes moving, coordinating cross-worker git pulls, and
   self-healing common stalls.

You can run either stack alone. `./startup.sh` brings up the v2 stack (broker +
observerd daemon + one terminal + remote bridge) in one command.

> **New to this repo?** Read `QUICKSTART.md` for the five-minute path, `PLAN.md` +
> `STATUS.md` for observerd's design and phase state, `SECURITY.md` for the threat
> model, and `CLAUDE.md` for the full architecture + the orchestrator operating
> doctrine. The rest of this file is install + run.

---

## Components & ports

| Component | Dir | Process | Default bind | What it is |
|---|---|---|---|---|
| Broker | `broker/` | `nostromo-broker` | `127.0.0.1:8910` | Owns the pty of every session; bearer-auth HTTP + WebSocket + MCP server at `/mcp` |
| Terminal | `term/` | `nostromo-term` | — (macOS app) | Flutter app; each window forks a pty running `claude`, bridges it to the broker, renders the NOSTROMO-LINK sidebar |
| observerd | `backend/` | `nostromo-observer` | `127.0.0.1:8787` | Rust daemon; ingests Claude Code hooks → SQLite → WebSocket |
| Bridge | `bridge/` | `nostromo-bridge` | `0.0.0.0:8911` | Optional password-gated remote viewer that reverse-proxies the broker (e.g. over WireGuard) |
| Card UI | `app/` | `session_observer` | — (macOS app) | Optional Flutter desktop app: observerd's visual dashboard. Launched separately, not by `startup.sh` |

---

## Prerequisites

**Platform: macOS only.** The stack uses macOS app bundles, Launch Services
(`lsappinfo`), `osascript`, and the Flutter macOS desktop target. There is no
Linux/Windows path today. The Rust daemons are portable and run anywhere; the
UX is what's macOS-bound — see [Running on Linux (porting notes)](#running-on-linux-porting-notes)
if you're on Linux.

Install these before first run:

| Tool | Why | Install |
|---|---|---|
| **Xcode** + Command Line Tools | Flutter macOS builds (`xcodebuild`); deployment target 10.15 | Xcode from the App Store, then `xcode-select --install` |
| **Rust 1.93+** | builds `broker`, `backend`, `bridge` | install via [rustup.rs](https://service.invalid/reference) |
| **Flutter** (stable; Dart SDK `^3.11.4`) | builds `term` (and `app`) | see flutter.dev/get-started; put `flutter` on `PATH` |
| **CocoaPods** | pulled in by `flutter build macos` | `sudo gem install cocoapods` or `brew install cocoapods` |
| **`claude` CLI** | **hard runtime dep** — spawned inside every terminal pty | install Claude Code and ensure `claude` is on `PATH` |

**Optional** (only needed if you drive the orchestrator workflows, not to run the
stack): `gh` (GitHub CLI — PR/issue slash commands), `jq` (JSON in helper scripts),
`blake3` CLI (notification dedup in `/tick`/`/super-tick`). `osascript`, `curl`,
`pkill`/`pgrep`, `git` are already on macOS. `aws`/`az` are **not** required by this
repo.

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

`startup.sh` has two modes:

- **`./startup.sh`** (default) — **fresh restart**: tears down any running instances
  and restarts all four components on the latest build. You get exactly one of each.
- **`./startup.sh --restart`** (aliases `--ensure` / `--no-teardown`) — **fill the
  gaps**: never restarts a running service, only starts what's missing. Use this to
  top up a partially-up stack without disturbing live terminal windows.

> ⚠️ **`./startup.sh` with no flags will tear down and restart everything**, including
> any live terminal panes. If a fleet is already running and you only want to add a
> window or restart one dead service, use `--restart`.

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
| `OBSERVER_TERM_TOKEN` in the controller pty env | term injects it from the token file so `.mcp.json` resolves | **No** — automatic |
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
| `OBSERVER_PROFILE` | `debug` | cargo profile for observerd (`debug`\|`release`) |
| `OBSERVER_PROMPT_LOG_DIR` | `<repo>/logs/prompts` | daily prompt-log mirror dir |
| `OBSERVER_RUST_LOG` | `info,observerd=debug` | observerd tracing filter |
| `BROKER_PROFILE` / `BROKER_BIND` / `BROKER_LOG` | `debug` / `127.0.0.1:8910` / `$HOME/.observer-term/broker.log` | broker |
| `TERM_PROFILE` | `debug` | flutter build profile for the terminal |
| `BRIDGE_PROFILE` / `BRIDGE_BIND` | `debug` / `0.0.0.0:8911` | bridge (see Security) |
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
- Worker panes have **no MCP access** — only the controller can inject. See
  `SECURITY.md` for the full threat model, guard precedence, and the fleet-wide
  bus-sidebar visibility trade-off.

---

## Using the orchestrator

Spawn windows from the terminal app's launch screen (**Spawn worker** / **Spawn
controller**), or let `startup.sh` open one. In the **controller** window's Claude
session:

```
/orchestrate                 # start the reactive loop (runs /tick on an interval)
/super-orchestrate           # optional: hourly /super-tick deep-research loop
```

- `/tick` — one reactive pass over every pane: reads screens, keeps idle/stuck panes
  moving, coordinates cross-worker git pulls, rewrites `ORCHESTRATOR_STATUS.md`.
- `/super-tick` — hourly deep pass: re-reads the master plan, audits plan-fidelity,
  writes coordination hints the next `/tick` consumes.
- `/nostromo-watchdog` — broker + controller self-healing loop (bounces a dead
  broker, un-sticks the controller); run it on its own `/loop`.
- `/orchestrate-stop` / `/super-orchestrate-stop` — stop the loops (workers keep
  running; you can take over typing directly).
- `/pause <label>` / `/unpause <label>`, `/send <label> <text>`, `/control <label>
  <key>`, `/status`, `/report` — manual controls and status.

Drop into any worker window and type directly — the term marks you "user-active" for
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
```

Each subdir also has its own `startup.sh` (`./broker/startup.sh`,
`./term/startup.sh`, `./bridge/startup.sh`) that builds and launches just that piece.
`term/startup.sh` bounces the broker by default; pass `--no-broker` to attach to a
running one.

---

## Running on Linux (porting notes)

The repo is complete and self-contained, but **Nostromo does not run end-to-end on
Linux today** — the interactive layer is macOS-only. This is an **OS** limitation,
not a CPU one: **x86_64 vs ARM makes no difference** (the Rust side has no
arch-specific or `target_os = "macos"` code, and the macOS front-end wouldn't build
on Linux regardless of CPU).

### What already works on Linux (x86_64 or ARM)

The three **Rust daemons** are portable (axum / tokio / sqlx, no macOS-specific
code) and build + run natively:

```bash
cd broker  && cargo run            # nostromo-broker  -> 127.0.0.1:8910
cd backend && cargo run -- serve   # nostromo-observer -> 127.0.0.1:8787
cd bridge  && cargo run            # nostromo-bridge   -> 0.0.0.0:8911
```

`cargo run -- install-hooks`, the auto-generated token / `events.db`, and the
`.env` config all work the same on Linux. You can drive the broker over its
HTTP / MCP / WebSocket API and view the fleet through the bridge in a browser.

### What does NOT work on Linux yet (the whole UX)

- **`term/` and `app/` are Flutter _macOS desktop_ apps.** Only `term/macos` and
  `app/macos` targets exist — there is no `linux/` target. They build with
  `flutter build macos` (Xcode + CocoaPods, macOS-only) and depend on macOS-native
  Swift (`term/macos/Runner/MainFlutterWindow.swift` window sizing,
  `AppDelegate.swift`, the `net.ExampleCompany.term/window` platform channel).
- **The startup scripts are macOS-specific** where they touch the term: `startup.sh`
  and `term/startup.sh` use `lsappinfo`, launch the `.app/Contents/MacOS/…` binary
  directly, and use `osascript` for notifications.

Because the `term` app is the **only** thing that forks a pty, spawns `claude`, and
lets you create worker/controller panes and run the `/tick` loop, a Linux box can
run the daemons but has **no way to spawn or drive panes** — i.e. no operable
orchestrator — until the front-end is ported.

### Porting the front-end to Linux (the actual work)

This is real work, not a config flag. Rough order:

1. **Add a Linux desktop target** to `term/` (and optionally `app/`):
   `flutter create --platforms=linux .` from inside the app dir. Confirm
   `flutter build linux` succeeds.
2. **Reimplement the macOS-native pieces for GTK/Linux.** The window sizing +
   dock-icon + title logic currently lives in macOS Swift
   (`MainFlutterWindow.swift`, `AppDelegate.swift`) behind the
   `net.ExampleCompany.term/window` `MethodChannel`; provide a Linux (GTK) implementation
   of that channel, or stub it so the app runs without native window control.
3. **Port the startup scripts.** Replace `lsappinfo` window-counting, the
   `.app/Contents/MacOS/…` launch path, and `osascript` notifications in
   `startup.sh` / `term/startup.sh` with Linux equivalents (`pgrep`/`pkill` on the
   Linux binary path, `notify-send` or nothing for notifications). The Rust
   sub-scripts (`broker/`, `bridge/`) are already portable.
4. **Verify the Flutter plugins have Linux implementations.** `flutter_pty` and
   `xterm` do support Linux (so the core pty + terminal render should port), but
   `app/`'s `window_manager` / `screen_retriever` / `tray_manager` need their Linux
   backends confirmed (or the features gated off on Linux).

Once the `term` app builds and launches on Linux and can spawn a pty running
`claude`, the rest of the stack (broker, bus, orchestrator loop) is platform-neutral
and should work as-is.
