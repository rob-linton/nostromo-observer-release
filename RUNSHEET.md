> **Historical instructions.** This document describes the original environment. For the isolated example, use the [current README](README.md) and [security notes](SECURITY.md).

# RUNSHEET — bring up a parallel NOSTROMO instance on a shared host

This is the step-by-step to stand up a **second, independent NOSTROMO stack** on a
machine that is already running one, without clobbering the existing user. It is
written for **`operator2`** as the concrete example, but every step is
user-generic — `setup.sh` derives the session from the login name, so the same
runsheet works for `operator3…9` unchanged.

> **Why it's safe to run alongside `operator1`.** Different Unix users have
> different `$HOME`, so all on-disk state (`~/.observer`, `~/.observer-term`, the
> clones) is isolated automatically. The only shared resource is TCP ports, and
> `setup.sh` tags every port with the session index. `operator1` → `8781/8911/8921`;
> `operator2` → `8782/8912/8922`. `pkill` is UID-scoped, so a teardown by one
> user can never touch another's processes.

Run everything **as `operator2`** (log in / `su - operator2` / its own SSH
session). Commands assume a Linux host like this one (Ubuntu, GTK/X11). macOS
notes are called out inline.

---

## 0. What you're installing

| Piece | Version used here | Notes |
|---|---|---|
| Rust toolchain | 1.96.0 (1.93+ is fine) | builds `broker`, `backend`, `bridge` |
| Flutter (+ Dart) | 3.44.8 / Dart 3.12.2 | builds `term`; **install via git clone** (see §2) |
| `claude` CLI | latest | hard runtime dep — spawned inside every pty |
| GTK + build tools *(Linux)* | — | Flutter Linux desktop build |
| Two git repos | — | `nostromo-observer` (control) + `sampleproject` (worker project) |

---

## 1. OS prerequisites (Linux)

```bash
sudo apt update
sudo apt install -y clang cmake ninja-build pkg-config libgtk-3-dev \
                    curl git unzip xz-utils zip jq zenity
```

`zenity` is the directory picker the term uses; `jq` is used by the hook script
and helper scripts. On **macOS** instead: install Xcode + Command Line Tools
(`xcode-select --install`) and CocoaPods (`sudo gem install cocoapods`).

Make sure `claude` (Claude Code CLI) is installed and on `PATH`:

```bash
command -v claude   # must print a path; if not, install Claude Code first
```

---

## 2. Toolchains — install AND verify integrity

### Rust

```bash
curl --proto '=https' --tlsv1.2 -sSf https://service.invalid/reference | sh -s -- -y
. "$HOME/.cargo/env"
rustc --version && cargo --version    # expect 1.93+ (1.96.0 here)
```

### Flutter — clone via git (this matters)

Install Flutter as a **git checkout**, pinned to the same stable release, so the
SDK is self-repairing (see the critical check below):

```bash
git clone https://service.invalid/reference -b stable "$HOME/flutter"
echo 'export PATH="$HOME/flutter/bin:$PATH"' >> ~/.bashrc
export PATH="$HOME/flutter/bin:$PATH"
flutter --version          # expect 3.44.x stable / Dart 3.12.x
flutter doctor             # "Linux toolchain — develop for Linux desktop" should be green
```

### 🚨 CRITICAL — verify the Flutter SDK source is COMPLETE

A partially-populated Flutter checkout (framework source missing) makes **every**
Flutter build fail with thousands of `No such file or directory` errors and
`State`/`Widget`/`Color`/`TextStyle` "isn't a type" — which is easy to
misdiagnose as an app or dependency bug. It is not. Check it up front:

```bash
FL="$(dirname "$(dirname "$(readlink -f "$(command -v flutter)")")")"
find "$FL/packages/flutter/lib/src" -name '*.dart' | wc -l
# HEALTHY: hundreds+ .dart files.  BROKEN: 0 (or very few).
```

If it's near-zero, the SDK working tree had files deleted — restore from git HEAD:

```bash
git -C "$FL" status --short | head          # should show 'D' (deleted) lines if broken
git -C "$FL" checkout -- .                  # restores all tracked SDK files
find "$FL/packages/flutter/lib/src" -name '*.dart' | wc -l   # now hundreds+
```

> This exact failure was hit during the `operator1` bring-up: 8101 framework
> files had been deleted from the SDK working tree by an over-aggressive disk
> cleanup. `git checkout -- .` fixed it in one command. (Installing Flutter via
> `git clone` above is what makes this restore possible.)

---

## 3. Clone the two repos

```bash
mkdir -p "$HOME/src" && cd "$HOME/src"
git clone https://service.invalid/reference
git clone https://service.invalid/reference
```

- **`nostromo-observer`** — the NOSTROMO control stack (you run
  `setup.sh` / `startup.sh` here; the controller pane spawns in this repo).
- **`sampleproject`** — the worker project repo; worker panes are pointed at this
  when you spawn them. (Clone any other project repos your workers will operate
  on the same way.)

Everything below runs **inside the control repo** unless noted:

```bash
cd "$HOME/src/nostromo-observer"
```

---

## 4. Seed the private orchestration docs

These are gitignored per-operator files; seed them from the tracked starters:

```bash
cp MASTER_PLAN.example.md MASTER_PLAN.md
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md
```

---

## 5. Configure THIS session's instance — `./setup.sh`

```bash
./setup.sh            # derives the session index from the login name, writes .env
```

As `operator2` this prints session **2** and writes a gitignored `.env` with:

```
NOSTROMO_SESSION=2
OBSERVER_BIND=127.0.0.1:8782
BROKER_BIND=127.0.0.1:8912
BROKER_HTTP=http://127.0.0.1:8912
BROKER_WS=ws://127.0.0.1:8912
OBSERVER_TERM_BROKER_URL=http://127.0.0.1:8912
BRIDGE_BIND=127.0.0.1:8922
```

Preview without writing: `./setup.sh --print`. Force a specific index (e.g. if
the login has no trailing digit): `./setup.sh --session 2`. Regenerate an
existing `.env` (keeps a backup): `./setup.sh --force`.

---

## 6. Install observerd hooks (this session's port)

The hooks POST Claude Code events to **this** session's observerd, so the port is
baked into the hook script at install time. Run install-hooks **with the session
`.env` sourced** so `OBSERVER_BIND` (`:8782`) is picked up:

```bash
( set -a; . ./.env; set +a; cd backend && cargo run -- install-hooks )
```

Verify the baked URL:

```bash
grep -m1 '/event?hook=' ~/.observer/hook/emit.sh    # expect http://127.0.0.1:8782/...
```

(To remove later: `cd backend && cargo run -- uninstall-hooks`.)

---

## 7. Local build sanity — confirm everything compiles BEFORE launching

Do these once so the first `startup.sh` isn't your first build. This is also the
step that surfaces a broken Flutter SDK or pub cache early.

```bash
# Rust daemons (build with --locked so the committed Cargo.lock governs)
( cd broker  && cargo build --locked && cargo test )
( cd backend && cargo build --locked && cargo test )
( cd bridge  && cargo build --locked )

# Flutter term — the long pole. Confirm it BUILDS locally and intact.
( cd term && flutter pub get && flutter analyze lib/ && flutter build linux --debug )
```

Expected: the term ends with `✓ Built build/linux/x64/debug/bundle/nostromo-term`.

**If the term build fails**, in this order:
1. `No such file`/`isn't a type` cascades (thousands of errors) → the **Flutter
   SDK is incomplete**; redo the §2 integrity check + `git checkout -- .`.
2. A single package fails at CMake `add_subdirectory(../src)` missing, or a
   `stream_channel`/`async` "isn't a type" → **corrupt pub cache**; run
   `flutter pub cache repair` (re-downloads packages), then rebuild. (Seen here:
   `flutter_pty` was missing its `src/` dir — a partial download.)

On **macOS** the term target is `flutter build macos --debug` (needs Xcode +
CocoaPods).

---

## 8. Bring up the whole stack — `./startup.sh`

```bash
export DISPLAY=:1.0        # a GUI display MUST be set (X11); use your session's value
./startup.sh               # no params = fresh restart of all four components
```

`startup.sh` starts, in order: broker → observerd → one term window → bridge, all
on this session's ports. The summary at the end should read `:8912 / :8782 /
:8922`.

### Verify ports + no clobber

```bash
# our three session-2 ports listening, all owned by us
ss -ltnp 2>/dev/null | grep -E ':(8782|8912|8922)'

# operator1's ports untouched, still owned by operator1
ss -ltn 2>/dev/null | grep -E ':(8781|8911|8921)'

# our data is under OUR $HOME (0600, isolated from other users)
ls -l ~/.observer/events.db ~/.observer-term/token
```

You should see `8782/8912/8922` as `operator2` and `8781/8911/8921` still up as
`operator1` — two full stacks side by side, zero overlap.

---

## 9. Spawn a controller (and optionally start the loop)

The term opens to a launch screen. Click **Spawn controller** (bottom button) —
it spawns `claude --dangerously-skip-permissions --effort xhigh --settings
'{"ultracode":false}'` in this repo
(the level comes from `OBSERVER_TERM_EFFORT` in `.env`, default `xhigh`). No
effort is injected afterwards; the only post-ready inject is the controller's
`/tui default`.
Within a couple of seconds the pane shows the NOSTROMO-LINK sidebar with
`ROSTER · 1 NODE  ctrl RDY` and `LINK ● ONLINE`.

Confirm the broker sees it:

[Operational commands omitted from the review edition.]

In the controller's Claude session, start orchestrating when ready:

```
/orchestrate                 # reactive /tick loop
/super-orchestrate           # optional hourly /super-tick deep pass
```

Spawn workers from the launch screen too (**Pick worker dir** → your
`~/src/sampleproject` clone → **Spawn worker**).

---

## 10. Stop everything (this user only)

```bash
pkill -x nostromo-broker ; pkill -x nostromo-observ \
  ; pkill -x nostromo-term ; pkill -x nostromo-bridge
```

On **macOS** the term match differs: `pkill -f 'nostromo-term.app/Contents/MacOS/nostromo-term'`
and the observer is not truncated (`pkill -x nostromo-observer`). Because `pkill`
is UID-scoped, this only stops **your** stack — `operator1`'s keeps running.

---

## 11. Troubleshooting (gotchas hit during the operator1 bring-up)

| Symptom | Cause | Fix |
|---|---|---|
| Flutter build: thousands of `No such file`, `State`/`Widget`/`Color` not a type | Flutter SDK source deleted from its git tree | `git -C "$FL" checkout -- .` (§2) |
| Flutter build: CMake `add_subdirectory(../src)` missing, or `stream_channel`/`async` "isn't a type" | Corrupt/partial pub cache download | `flutter pub cache repair`, then rebuild |
| Term window doesn't appear | No GUI display | `export DISPLAY=:1.0` (or your X display); GUI needs X11/Wayland |
| `broker token not found` in the term | broker not up yet / wrong dir | ensure `./broker/startup.sh` ran; token is `~/.observer-term/token` |
| observerd won't bind | port already taken by another user's default | you're not on a tagged port — re-run `./setup.sh` and use its `.env` |
| Hooks not reaching your observerd | `emit.sh` baked the wrong port | re-run install-hooks **with `.env` sourced** (§6) |
| `cargo` build pulls a too-new rustc | transitive dep MSRV | build `--locked`; the committed `Cargo.lock` is authoritative |

---

### One-look summary (operator2)

```bash
su - operator2
# §1 apt deps · §2 rust + flutter (git clone) + SDK integrity check
cd ~/src && git clone …/nostromo-observer.git && git clone …/sampleproject.git
cd ~/src/nostromo-observer
cp MASTER_PLAN.example.md MASTER_PLAN.md ; cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md
./setup.sh                                          # → .env with 8782/8912/8922
( set -a; . ./.env; set +a; cd backend && cargo run -- install-hooks )
( cd term && flutter pub get && flutter build linux --debug )   # confirm it builds
export DISPLAY=:1.0 ; ./startup.sh                  # bring it all up
# click "Spawn controller" in the term → /orchestrate
```
