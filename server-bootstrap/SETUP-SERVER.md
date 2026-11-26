# SETUP-SERVER.md — reproduce the NOSTROMO server on this Linux login

**You are a fresh Claude Code session on a brand-new Linux login.** Your job is
to make this box match the reference `operator1` server: toolchains, Claude Code
config, git/GitHub, the Chrome keyring fix, and the full NOSTROMO stack (broker +
observerd + term + bridge).

The **authoritative, verbatim runbook** is `setting-up-linux/README.md` **inside
the repo you will clone in Phase 8**. This file is the *driver*: it sequences the
work, flags every step a human must do, and defines the verification gates. When
anything here differs from `setting-up-linux/README.md`, **the in-repo README
wins** (it is the maintained source of truth) — so clone early and read it.

---

## 🔑 THE GOLDEN RULE — never copy a secret between logins

Every login authenticates **itself**. Do **not** copy any of these from another
login or another box — mint each one in place:

| Secret | Lives in | How this login gets it |
|---|---|---|
| Claude OAuth token | `~/.claude/.credentials.json` (`0600`) | `claude` → `/login` |
| GitHub token | `~/.config/gh/hosts.yml` (`0600`) | `gh auth login --insecure-storage` |
| Broker bearer token | `~/.observer-term/token` (`0600`) | minted automatically on first `./startup.sh` |
| Account-usage vault | `~/.observer-term/usage-accounts.json` (`0600`) | populated per-login via the term's ACCOUNTS panel |

Config files (settings.json, statusline, ghostty config, .gitconfig) are **not**
secret and are reproduced verbatim from `setting-up-linux/README.md`.

---

## Prerequisites (human-run bootstrap, BEFORE you can start at all)

These MUST happen before Claude can run, because Claude's OAuth `/login` needs a
browser + desktop and a fresh Ubuntu Server has neither. Run in this order:

1. **`bash install-desktop.sh`** (run as a sudo-capable user) — provisions the
   reference box's desktop model: XFCE + **TigerVNC**, one desktop per account
   `operator1..9` locked to its own display/port (`:N` → `590N`), plus Google
   Chrome (+ the Chrome-keyring fix). A fresh Ubuntu Server has no X server and
   no browser, so this is what makes the OAuth browser (and, later, the Flutter
   `term/` GUI) possible. Then each user sets their own VNC password
   (`vncpasswd`) and connects over VNC to **`<box>:590N`** (TLS-encrypted; e.g.
   operator1 → 5901). RDP/xrdp is deliberately off.
2. **`bash install-claude.sh`** — installs the Claude CLI and puts `~/.local/bin`
   on PATH.
3. **`claude` → `/login`** — the human signs this login into its **own** Claude
   account (Max 20x to match the reference). Chrome opens for the OAuth flow.
   You (Claude) cannot do this step — it needs the browser.

> If you'd rather not open a VNC desktop *just* to log in, there is a lighter
> alternative: SSH into the box from a machine that has a browser, with the
> OAuth callback port forwarded, and complete `/login` there. But this box needs
> XFCE anyway for the NOSTROMO `term/` GUI, so `install-desktop.sh` (VNC) is the
> recommended path and is not wasted work. (For VNC itself over an untrusted
> network, tunnel it too: `ssh -L 590N:localhost:590N <box>`.)

## Ground rules for you (the agent)

1. **Run as this user — never `sudo` to another user, never run the whole thing
   as root.** Only the `apt-get` package steps use `sudo`; **pause and ask the
   human** before the first `sudo` (they may need to type a password) and before
   any **interactive login** (`gh auth login`, `claude /login`).
2. **Substitute real values** where the runbook says so: git `user.name` /
   `user.email`. Ask the human for these — do not invent them.
3. **Verify every phase** with the `Verify:` command from the README before
   moving on. If a verify fails, stop and report; don't paper over it.
4. **Do NOT reproduce the known typos / stale lines** the README calls out: the
   bare `export` line in `.bashrc`, and the stale
   `safe.directory = /home/reviewer/flutter`.
5. Work top-to-bottom. Report a one-line status after each phase.

---

## The sequence (each maps to a section of `setting-up-linux/README.md`)

Clone the repo first so you have the authoritative README, then follow it.

### Phase 0 — get the authoritative runbook
```bash
command -v git || (sudo apt-get update && sudo apt-get install -y git)   # ask before sudo
mkdir -p ~/src && cd ~/src
git clone https://service.invalid/reference
cd nostromo-observer
```
Now **open `setting-up-linux/README.md` and use it as the source of truth** for
every command block below.

### Phase 1 — OS packages  (README §1)  · needs sudo → ask first
`build-essential clang cmake ninja-build pkg-config libgtk-3-dev curl git jq
zenity gh fonts-jetbrains-mono`.
Verify: `for b in clang cmake ninja pkg-config jq gh git; do command -v $b || echo "MISSING $b"; done`

### Phase 2 — toolchains  (README §2)
- **Rust** via rustup, default **1.96.0**, plus `cargo-audit` + `cargo-vet`.
- **Flutter** as a **git clone** at `~/flutter`, tag **3.44.8**, Linux desktop on.
  (Clone, NOT tarball/snap — so a corrupted SDK is repairable with
  `git -C ~/flutter checkout -- .`.)
Verify: `rustc --version` → 1.96.0; `flutter --version` → 3.44.8 + linux desktop.

### Phase 3 — shell PATHs  (README §3)
Three toolchain PATH entries in `~/.bashrc` (`~/.local/bin`, `~/.cargo/env`,
`~/flutter/bin`) + cargo on `~/.profile` for login shells. **Use the corrected
single-line `export PATH=...` form** (not the reference box's bare-`export` typo).
Verify (new shell): `type -p claude cargo rustc flutter dart` all resolve.

### Phase 4 — Ghostty terminal config  (README §4)
Write `~/.config/ghostty/config` verbatim (Catppuccin Mocha, JetBrains Mono 12,
copy-on-select clipboard, 10M scrollback, …). Install Ghostty first if absent.

### Phase 5 — git identity + GitHub CLI  (README §5)  · INTERACTIVE → ask first
- `git config --global user.name/user.email` — **ask the human for these**.
- `gh auth login --insecure-storage` (GitHub.com → HTTPS → browser; scopes repo, read:org, gist) —
  **human runs the browser step**.
  **Why `--insecure-storage`:** without it, newer `gh` keeps the token in the GNOME keyring on any box with a desktop. When that keyring is locked (nobody logged in at the desktop), every `gh` or `git` call over HTTPS makes the keyring try to show an unlock prompt, which fails on a headless box and leaks 2 file handles inside `gnome-keyring-daemon`. After about 1,024 the daemon wedges and every desktop or RDP login hangs (nodeb-operator1, 26 Nov 2026). With `--insecure-storage` the token lives only in `~/.config/gh/hosts.yml` (`0600`) and the keyring is never used. Check: `gh auth status` must say `(…/.config/gh/hosts.yml)`, not `(keyring)`. To move an existing keyring token: `gh auth token | gh auth login --hostname github.com --insecure-storage --with-token`.
- `gh auth setup-git` — wire git's HTTPS credential helper through gh.
Verify: `gh auth status`; `git ls-remote https://service.invalid/reference<you>/<private-repo>.git`
succeeds with no prompt.

### Phase 6 — Claude Code config  (README §6c–§6e)
The CLI is already installed + logged in (prereqs). Now reproduce **verbatim**:
- `~/.claude/settings.json` (§6c) — pins `claude-opus-4-8`, `effortLevel: xhigh`,
  `tui: default`, `promptSuggestionEnabled: false`, `sandbox.enabled: false`,
  `skipDangerousModePermissionPrompt: true`, dark theme, the statusLine command.
- `~/.claude/statusline-command.sh` (§6d) — copy verbatim, `chmod +x`.
Verify: `jq '{model,effortLevel,tui}' ~/.claude/settings.json`; run the statusline
self-test from §6d.

### Phase 7 — Chrome keyring popup fix  (README §7)
Chrome + a first pass of this fix were already applied by `install-desktop.sh`.
Re-run the repo's canonical, more-thorough version now that the repo is cloned
(idempotent): `bin/fix-chrome-keyring-prompt.sh` (ensures
`--password-store=basic --disable-features=DbusSecretPortal` on every Chrome
launcher). Verify: each `Exec=` line of the override carries both flags.

### Phase 8 — NOSTROMO stack bootstrap  (README §8)  · the payoff
Already in `~/src/nostromo-observer` from Phase 0. Then:
```bash
cp MASTER_PLAN.example.md MASTER_PLAN.md
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md
./setup.sh                 # derives session index N → .env with ports 878N/891N/892N
export DISPLAY=:1.0        # needs an X display
./startup.sh               # broker → observerd → term → bridge, on this login's ports
```
Runtime dirs `~/.observer` + `~/.observer-term` are created automatically and
isolate by `$HOME`; the broker mints its own `~/.observer-term/token`.
Verify (README §8/§10):
[Operational commands omitted from the review edition.]
Then in the term launch screen: **Spawn controller** → in its Claude session run
`/orchestrate` (and optionally `/super-orchestrate`).

### Phase 9 — XFCE desktop cosmetics  (README §9)  · OPTIONAL
XFCE itself is already installed (by `install-desktop.sh`); this phase is only
the *look*: solid `#1E1E1E` background + the two-panel layout. Purely cosmetic —
skip unless the human wants a byte-exact desktop. Needs the running XFCE session
(use the real `echo $DISPLAY` from your xrdp session, which may not be `:1.0`).

### Phase 10 — final verification  (README §10)
Run the full §10 checklist and report each line's result to the human.

---

## What you CANNOT do (hand these to the human)
- The Claude OAuth `/login` and the `gh auth login` browser flows (interactive).
- Typing the `sudo` password for the `apt-get` steps.
- Choosing the git `user.name` / `user.email` (ask).
- Standing up an X display if none exists (`DISPLAY`), and physically inserting
  any account into the term ACCOUNTS panel.

## Stop conditions
- Any `Verify:` step fails → stop, report the exact command + output, don't
  proceed to the next phase.
- A step wants a secret from another login/box → refuse (Golden Rule) and mint
  it in place instead.

When Phase 10 passes clean, this box matches the reference server. Report the
final checklist.
