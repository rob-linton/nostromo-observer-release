# Setting up a Linux login (the operator1 way)

A reproduction runbook for standing up **another Linux login on this machine** to
match how the `operator1` login is set up — terminal (Ghostty), Claude Code,
git/GitHub, the Chrome keyring fix, and the NOSTROMO stack.

**Audience: a Claude Code session running in a *fresh* login.** Read top to
bottom and run the commands; each step says what it does, the exact command, and
how to verify. Everything here is **non-default** — stock Ubuntu / stock Claude
Code behaviour is deliberately omitted.

This is a **guide only** — nothing is copied across from `operator1`. Each login
installs its own toolchains and authenticates its own accounts.

---

## 🔑 THE GOLDEN RULE — never copy a secret between logins

Every login authenticates **itself**. Do **not** copy any of these files or their
values from another login — mint each one in place:

| Secret | Lives in | How the new login gets it |
|---|---|---|
| Claude OAuth token | `~/.claude/.credentials.json` (`0600`) | run `claude` → `/login` |
| GitHub token | `~/.config/gh/hosts.yml` (`0600`) | `gh auth login --insecure-storage` |
| Broker bearer token | `~/.observer-term/token` (`0600`) | minted automatically on first `./startup.sh` |
| Account-usage vault | `~/.observer-term/usage-accounts.json` (`0600`) | populated per-login via the term's ACCOUNTS panel |

Config files (settings.json, statusline script, ghostty config, .gitconfig) are
**not** secret and are reproduced verbatim below.

---

## TL;DR — the whole sequence

Substitute your own name/email/account where flagged. Assumes Ubuntu + an XFCE/X11
desktop and that you are logged in as the target user (never `sudo`, never as
another user).

```bash
# 1. OS packages
sudo apt-get update
sudo apt-get install -y build-essential clang cmake ninja-build pkg-config \
  libgtk-3-dev curl git jq zenity gh fonts-jetbrains-mono

# 2. Toolchains
curl --proto '=https' --tlsv1.2 -sSf https://service.invalid/reference | sh -s -- -y   # Rust
. "$HOME/.cargo/env"; rustup default 1.96.0; cargo install cargo-audit cargo-vet
git clone https://service.invalid/reference "$HOME/flutter"          # Flutter
git -C "$HOME/flutter" checkout 3.44.8
export PATH="$HOME/flutter/bin:$PATH"; flutter config --enable-linux-desktop
# Claude CLI: install via Anthropic's official installer (see §6a), then /login
# Ghostty + Chrome: install via their normal packages if not present

# 3. Shell PATHs (§3), 4. Ghostty (§4), 5. git/gh (§5), 6. Claude Code (§6),
#    7. Chrome keyring fix (§7) — see each section below.

# 8. NOSTROMO stack
mkdir -p ~/src && cd ~/src
git clone https://service.invalid/reference
cd nostromo-observer
cp MASTER_PLAN.example.md MASTER_PLAN.md
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md
./setup.sh                                   # writes .env with session-tagged ports
export DISPLAY=:1.0 ; ./startup.sh           # broker → observerd → term → bridge
```

---

## 1. OS packages

NOSTROMO's term build (Flutter/GTK) and the toolchains need these. `jq` is
required by the Claude status-line script; `zenity` by some GUI flows; `gh` is the
GitHub CLI; `fonts-jetbrains-mono` backs the Ghostty font line.

```bash
sudo apt-get update
sudo apt-get install -y build-essential clang cmake ninja-build pkg-config \
  libgtk-3-dev curl git jq zenity gh fonts-jetbrains-mono
```

Verify: `for b in clang cmake ninja pkg-config jq gh git; do command -v $b || echo "MISSING $b"; done`

---

## 2. Toolchains

### 2a. Rust (rustup, pinned 1.96.0)

`operator1` runs rustup-managed Rust with default toolchain **1.96.0**, plus
`cargo-audit` and `cargo-vet`.

```bash
curl --proto '=https' --tlsv1.2 -sSf https://service.invalid/reference | sh -s -- -y
. "$HOME/.cargo/env"
rustup default 1.96.0
cargo install cargo-audit cargo-vet
```

Verify: `rustc --version` → `rustc 1.96.0`; `rustup show` lists `1.96.0 (default)`.

### 2b. Flutter (git checkout 3.44.8, Linux desktop enabled)

Flutter is a **git checkout** at `~/flutter` (tag **3.44.8**) with the Linux
desktop target on. Install it as a git clone (NOT the tarball/snap) — that is what
lets you repair a corrupted SDK later with `git -C "$HOME/flutter" checkout -- .`
(a partial SDK makes every term build fail with thousands of bogus errors).

```bash
git clone https://service.invalid/reference "$HOME/flutter"
git -C "$HOME/flutter" checkout 3.44.8
export PATH="$HOME/flutter/bin:$PATH"
flutter config --enable-linux-desktop
```

Verify: `flutter --version`; `cat ~/.config/flutter/settings` shows
`"enable-linux-desktop": true`; `dart --version` resolves under `~/flutter/bin`.

### 2c. Claude CLI, Ghostty, Chrome

- **Claude CLI** — install via Anthropic's official installer; it lands as a
  symlink `~/.local/bin/claude → ~/.local/share/claude/versions/<ver>` (self-updating).
  Login/config in §6.
- **Ghostty** — install the Ghostty terminal (here `/usr/bin/ghostty`). Config in §4.
- **Google Chrome** — install the `google-chrome-stable` package (Chrome's
  installer also makes it the default browser via `update-alternatives`, which is
  what the `claude` OAuth flow opens). Keyring fix in §7.

---

## 3. Shell & environment (`~/.bashrc` + `~/.profile`)

The **only** shell customizations are three toolchain PATH entries — everything
else (aliases `ll`/`la`/`grep` colors, history vars, base `PS1`, `.bash_logout`)
is stock Ubuntu and must **not** be treated as a customization.

> ⚠️ The live `operator1` `.bashrc` has a typo — a bare `export` on its own line,
> which dumps all exported vars to stdout on every shell start. The snippet below
> is the **corrected** form.

```bash
cat >> "$HOME/.bashrc" <<'EOF'

# --- toolchain PATHs ---
export PATH="$HOME/.local/bin:$PATH"                 # claude CLI
[ -f "$HOME/.cargo/env" ] && . "$HOME/.cargo/env"    # rust (self-guarded, idempotent)
export PATH="$HOME/flutter/bin:$PATH"                # flutter + dart
EOF

# login shells (they don't source .bashrc): put cargo on PATH too
grep -qF '.cargo/env' "$HOME/.profile" || printf '. "$HOME/.cargo/env"\n' >> "$HOME/.profile"
```

`~/.pub-cache/bin` is deliberately **not** on PATH (no globally-activated Dart
tools). `gh` is the apt package at `/usr/bin/gh`, not in `~/.local/bin`.

Verify (new shell): `type -p claude cargo rustc flutter dart` all resolve.

---

## 4. Ghostty terminal config

One non-secret plaintext file — no keybind/theme/include files (the
`Catppuccin Mocha` theme and `JetBrains Mono` font ship inside Ghostty). The
"Shift+Enter" behaviour lives in the NOSTROMO Flutter `term/` app, **not** here.

```bash
mkdir -p "$HOME/.config/ghostty"
cat > "$HOME/.config/ghostty/config" <<'EOF'
# Ghostty configuration
# Reload without restart : Ctrl+Shift+,
theme = Catppuccin Mocha
font-family = JetBrains Mono
font-size = 12
background-opacity = 0.95
window-padding-x = 8
window-padding-y = 8
window-save-state = always
cursor-style = block
cursor-style-blink = true
scrollback-limit = 10000000
confirm-close-surface = true
copy-on-select = clipboard
EOF
```

Notable choices: dark Catppuccin Mocha; JetBrains Mono 12 (ligatures on by
default); 95% background opacity; 8px padding; window geometry remembered across
launches; blinking block cursor; ~10M-byte scrollback; confirm-before-close of a
surface with a running process; **select-to-copy straight to the system
clipboard**.

Verify:
```bash
ghostty +show-config | grep -E 'theme|font-family|copy-on-select|scrollback-limit'
```
In a running window, `Ctrl+Shift+,` reloads without restart.

---

## 5. Git identity + GitHub CLI auth

The load-bearing customization is routing `git` HTTPS auth through `gh` so plain
`git push`/`pull`/`clone` work with no PAT prompt.

[Operational commands omitted from the review edition.]

**Why `--insecure-storage`:** without it, newer `gh` keeps the token in the GNOME keyring on any box with a desktop. When that keyring is locked (nobody logged in at the desktop), every `gh` or `git` call over HTTPS makes the keyring try to show an unlock prompt, which fails on a headless box and leaks 2 file handles inside `gnome-keyring-daemon`. After about 1,024 the daemon wedges and every desktop or RDP login hangs (nodeb-operator1, 26 Nov 2026). With `--insecure-storage` the token lives only in `~/.config/gh/hosts.yml` (`0600`) and the keyring is never used. Check: `gh auth status` must say `(…/.config/gh/hosts.yml)`, not `(keyring)`. To move an existing keyring token: `gh auth token | gh auth login --hostname github.com --insecure-storage --with-token`.

> ⚠️ `operator1`'s `.gitconfig` carries a stale `safe.directory =
> /home/reviewer/flutter` (a *different*, non-existent user). **Do not copy it.**
> Only if you hit "detected dubious ownership" on a shared repo, add the correct
> path: `git config --global --add safe.directory "$HOME/flutter"`.

Verify:
[Operational commands omitted from the review edition.]

---

## 6. Claude Code

### 6a. Install

Install the Claude CLI via Anthropic's official installer. It self-updates the
versioned dir + the `~/.local/bin/claude` symlink (put on PATH by §3).

Verify: `readlink -f ~/.local/bin/claude` (→ a `versions/<ver>` path); `claude --version`.

### 6b. Log in — where the credentials live

Claude Code authenticates by **OAuth**, not an API key. The token set lives in
**`~/.claude/.credentials.json`** (mode `0600`), a single top-level object
`claudeAiOauth` with keys:
`accessToken`, `refreshToken`, `expiresAt`, `refreshTokenExpiresAt`, `scopes`,
`subscriptionType`, `rateLimitTier`.

`operator1` is on a **Claude Max** subscription — `subscriptionType = "max"`,
`rateLimitTier = "default_claude_max_20x"` (the "Max 20x" plan),
`scopes = user:file_upload, user:inference, user:mcp_servers, user:profile, user:sessions:claude_code`.

To reproduce, sign the new login into its **own** Max-20x account (never copy the
file):

```bash
claude          # first run triggers the interactive OAuth login
#   …or inside a session:  /login
```

Tokens auto-refresh. Verify (values stay redacted):
```bash
jq '.claudeAiOauth | {subscriptionType, rateLimitTier}' ~/.claude/.credentials.json
# → {"subscriptionType":"max","rateLimitTier":"default_claude_max_20x"}
```

> **Where the multiple Claude logins live:** on ONE machine, each Unix login has
> its own `$HOME`, so each has its own `~/.claude/.credentials.json` = its own
> Claude account. Switching accounts within one login is done by re-running
> `/login` (which overwrites that file). The NOSTROMO account-usage/failover
> feature (`/account-usage` skill) reads/refreshes these per-login credentials.

### 6c. `~/.claude/settings.json`

Pins model + effort + UI for **every** `claude` session in the login (not just
NOSTROMO panes). Reproduce verbatim (the `$HOME` expands to the new login's home):

[Operational commands omitted from the review edition.]

Key-by-key (all non-default): `model` pins Opus 4.8; `effortLevel: "xhigh"` is the
persistent effort for plain (non-NOSTROMO) sessions — NOSTROMO panes also get it
from their `--effort` launch flag (§6e); `tui: "default"` forces the
default renderer (the persistent half; the NOSTROMO controller also re-asserts
`/tui default` live at startup — §6e); `skipDangerousModePermissionPrompt: true` stops the
`--dangerously-skip-permissions` modal from hanging looped sessions; `theme:
"dark"`; `promptSuggestionEnabled: false` kills Claude Code's suggested-follow-up
"phantom prompts" for every session (§6e); **`sandbox: { "enabled": false }`
disables the Bash sandbox** so bash commands run unsandboxed (no per-command
`dangerouslyDisableSandbox`, no sandbox network/filesystem confinement) — a
user-scoped global for all projects; `statusLine` runs §6d.

Verify: `jq . ~/.claude/settings.json` parses; a new session's status line shows
the model/effort segments.

### 6d. `~/.claude/statusline-command.sh` (custom status line)

Renders `user@host:cwd · <branch> · <model> · <effort> · ctx <pct>%` — mimics the
bash PS1 and appends live session segments from the JSON Claude Code pipes on
stdin. Requires `jq`. Reproduce verbatim:

```bash
cat > ~/.claude/statusline-command.sh <<'EOF'
#!/bin/bash
# Claude Code status line: user@host:cwd · branch · model · effort · ctx%
input=$(cat)
printf '%s' "$input" > /tmp/statusline-debug.json 2>/dev/null

IFS=$'\t' read -r cwd model effort ctxpct <<INNER
$(printf '%s' "$input" | jq -r '[.cwd // .workspace.current_dir // "", .model.display_name // "", .effort.level // "", (.context_window.used_percentage // "")] | @tsv')
INNER
[ -z "$cwd" ] && cwd="$PWD"

case "$cwd" in
  "$HOME")   dir="~" ;;
  "$HOME"/*) dir="~${cwd#$HOME}" ;;
  *)         dir="$cwd" ;;
esac

user=$(whoami)
host=$(hostname -s)

chroot_prefix=""
[ -r /etc/debian_chroot ] && chroot_prefix="($(cat /etc/debian_chroot)) "

branch=""
if git -C "$cwd" rev-parse --git-dir >/dev/null 2>&1; then
  branch=$(git -C "$cwd" branch --show-current 2>/dev/null)
  [ -z "$branch" ] && branch="@$(git -C "$cwd" rev-parse --short HEAD 2>/dev/null)"
fi

e=$'\033'
grn="${e}[01;32m"; blu="${e}[01;34m"; ylw="${e}[01;33m"; cyn="${e}[01;36m"
mag="${e}[01;35m"; dim="${e}[02;37m"; red="${e}[01;31m"; wht="${e}[00;37m"; rst="${e}[00m"
sep=" ${dim}·${rst} "

out="${chroot_prefix}${grn}${user}@${host}${rst}:${blu}${dir}${rst}"
[ -n "$branch" ] && out="${out}${sep}${ylw}${branch}${rst}"
[ -n "$model"  ] && out="${out}${sep}${cyn}${model}${rst}"
[ -n "$effort" ] && out="${out}${sep}${mag}${effort}${rst}"

# Context-window fill gauge: grey (<60%) → yellow (60-84%) → red (≥85%)
if [ -n "$ctxpct" ] && [ "$ctxpct" -eq "$ctxpct" ] 2>/dev/null; then
  if   [ "$ctxpct" -ge 85 ]; then ctxcol="$red"
  elif [ "$ctxpct" -ge 60 ]; then ctxcol="$ylw"
  else                            ctxcol="$wht"
  fi
  out="${out}${sep}${ctxcol}ctx ${ctxpct}%${rst}"
fi

printf '%s' "$out"
EOF
chmod +x ~/.claude/statusline-command.sh
```

(The `/tmp/statusline-debug.json` write is a harmless debug artifact from the live
`operator1` file; drop that line if you prefer.)

Verify:
```bash
echo '{"cwd":"'"$HOME"'","model":{"display_name":"Opus 4.8"},"effort":{"level":"xhigh"},"context_window":{"used_percentage":42}}' \
  | bash ~/.claude/statusline-command.sh; echo
# → a colored line ending in: · Opus 4.8 · xhigh · ctx 42%
```

### 6e. Effort (xhigh) default, TUI, prompt suggestions

- **Effort = `xhigh`, set by the launch flag.** The persistent
  `effortLevel: "xhigh"` in settings.json (§6c) covers plain sessions; every pane
  the NOSTROMO term spawns (XO and Crew, pty or headless) is started as
  `claude --effort <level> --settings '{"ultracode":false}'`, default `xhigh`
  (the `--settings` override is needed because an `"ultracode": true` in ANY
  settings file would otherwise start the pane in ultracode despite `--effort`)
  — no `/effort` inject after the
  prompt is ready, no retry, no session-only mode (`/clear` keeps the launch
  level). Choose the level with
  `OBSERVER_TERM_EFFORT` in the repo-root `.env`: `low` / `medium` / `high` /
  `xhigh` / `max`; `0` / `false` / `off` / `no` / `none` / `default` (or empty)
  passes **no** `--effort` flag (session/account default); any other value
  warns on stderr and falls back to `xhigh` — including `ultracode`, refused on
  purpose (no ultracode), even though `claude` itself would accept it as an
  unlisted `--effort` alias. The legacy `OBSERVER_TERM_ULTRACODE=0` is still
  honoured when `OBSERVER_TERM_EFFORT` is unset (it drops the flag). A headless
  worker's only `/effort` turn is the read-only `/effort current` it is sent at
  spawn and on reconnect (a stream-json `claude` needs one stdin turn before it
  emits `init`). Leave `CLAUDE_CODE_EFFORT_LEVEL` unset: the term passes
  `CLAUDE_*` variables through to every pane, and that one overrides `--effort`.
- **`tui: "default"`** — persistent (§6c) and **enforced on every launch by
  `term/startup.sh`** (its `ensure_tui_default` step forces `"tui": "default"`,
  backing up + preserving other keys, and self-heals if flipped to `fullscreen`).
  **`fullscreen` breaks mouse text-selection / copy in the term** (xterm.dart can't
  select its output), so `default` is mandatory, not cosmetic. On top of the
  persistent key, the term injects `/tui default` once on the **controller** at
  startup as belt-and-braces (workers inherit the key; disable with
  `OBSERVER_TERM_TUI_DEFAULT=0`). It was briefly removed because a real `/tui`
  switch restarted+resumed the session and could wipe the old session-only effort
  inject; effort is now a launch flag, so there is no inject to protect (whether
  a real renderer-switch restart keeps the launch flag is unverified — check
  with `/effort current` if one happens).
- **Prompt suggestions OFF** — the NOSTROMO standing fix against "phantom prompts".
  Persisted in settings.json as `"promptSuggestionEnabled": false` (§6c), so every
  session — plain or NOSTROMO — starts with them off. (The term also re-asserts it
  live-per-pane; you can toggle in-session with `/config promptSuggestionEnabled=false`.)
- **Bash sandbox OFF** — `"sandbox": { "enabled": false }` in settings.json (§6c)
  runs all bash commands unsandboxed (no per-command `dangerouslyDisableSandbox`,
  no sandbox network/filesystem confinement). User-scoped global for all projects.

### 6f. Keybindings / plugins / MCP

- **Keybindings**: stock — `~/.claude/keybindings.json` does **not** exist; nothing
  to do. (The Flutter term app has its own in-app shortcuts in
  `term/lib/src/shortcuts.dart` — that's the wrapper, not Claude Code.)
- **Plugins**: none enabled. Claude Code auto-installs the official marketplace on
  first run (`officialMarketplaceAutoInstalled: true` in `~/.claude.json`);
  `enabledPlugins` is empty. Nothing to reproduce.
- **MCP servers**: no global/user MCP servers. The only one is **project-scoped** in
  the repo's tracked `.mcp.json` — a `term-broker` HTTP server whose URL + bearer
  token are **env-var-indirected** (`${NOSTROMO_BROKER_MCP_URL}`,
  `${OBSERVER_TERM_TOKEN}`), injected into the controller pane by the term. A fresh
  clone already has `.mcp.json`; the token is minted per-login (§8). Nothing to
  hand-configure.

---

## 7. Chrome keyring popup fix

On a login not started through a display manager that runs `pam_gnome_keyring`
(ssh+X, `su`, xrdp, bare `startx`), Chrome contacts the Secret Service to store
its os_crypt "Safe Storage" key, gnome-keyring has no collection to write to, and
it re-pops "create a new keyring" on **every** launch — and every `claude` OAuth
login opens a fresh Chrome, so it repeats endlessly. **Two** Chrome backends can
trigger it and the fix disables both:

- `--password-store=basic` — makes Chrome use its built-in obfuscated store
  instead of the legacy libsecret Secret-Service path.
- `--disable-features=DbusSecretPortal` — turns off the **`SecretPortalKeyProvider`**
  added in Chrome ~127+ (default-ON in Chrome 150). This is a *second* os_crypt
  key provider that talks to `org.freedesktop.portal.Secret` → gnome-keyring and
  is **not** gated by `--password-store`, so on modern Chrome the old basic-only
  fix stopped working. The tell that a box needs this is
  `"os_crypt":{"portal":{"prev_init_success":false}}` in
  `~/.config/google-chrome/Local State`. (Wire-confirmed with `dbus-monitor`:
  `basic` alone still fires `Secret.Service.CreateCollection` + `Secret.Prompt`;
  adding the feature flag → zero Secret/portal DBus calls for the same page load.)

Trade-off: Chrome obfuscates rather than keyring-encrypts its own
cookies/passwords — the accepted norm for a dev/OAuth browser on a single-user box.

Run the repo script **as yourself** (never sudo, never as another user) — it's
idempotent and self-scoped, and overrides **every** Chrome launcher present
(modern Chrome ships both `google-chrome.desktop` and `com.google.Chrome.desktop`):

```bash
cd ~/src/nostromo-observer          # after the clone in §8
bin/fix-chrome-keyring-prompt.sh               # apply + quit your own Chrome so the flags take effect
```

Equivalent one-liner if you don't yet have the repo (repeat for
`com.google.Chrome.desktop` if that launcher also exists):
```bash
FLAGS='--password-store=basic --disable-features=DbusSecretPortal'
mkdir -p ~/.local/share/applications
for d in google-chrome com.google.Chrome; do
  [ -f /usr/share/applications/$d.desktop ] &&
  sed -E "/^Exec=/ s#(^Exec=[^ ]+)#\1 $FLAGS#" \
      /usr/share/applications/$d.desktop \
      > ~/.local/share/applications/$d.desktop
done
update-desktop-database ~/.local/share/applications 2>/dev/null || true
pkill -u "$(id -u)" -x chrome 2>/dev/null || true
```

Verify (both flags on all three Exec lines of each override):
```bash
grep -E '^Exec=' ~/.local/share/applications/google-chrome.desktop
# each line carries --password-store=basic --disable-features=DbusSecretPortal
```

(The `claude-cli://` URL handler and Chrome-as-default-browser are set up
automatically by the `claude` CLI and the Chrome installer — no manual step, and
never hand-copy `operator1`'s user-specific `.desktop` files.)

---

## 8. NOSTROMO stack bootstrap

Login-level setup to run the full stack (broker + observerd + term + bridge),
coexisting with other logins. **Isolation model:** different Unix users are
isolated for free (each `$HOME` gives its own `~/.observer` + `~/.observer-term`);
the only shared resource is TCP ports, and `setup.sh` tags those per-login. The
authoritative detail is in the repo — **read, don't re-derive**:
`RUNSHEET.md` (full step-by-step + troubleshooting) and
`.claude/skills/nostromo-stack/MultiInstance.md`.

```bash
# clone the control repo (+ any worker project repos alongside)
mkdir -p ~/src && cd ~/src
git clone https://service.invalid/reference
cd nostromo-observer

# seed the gitignored per-operator orchestration docs
cp MASTER_PLAN.example.md MASTER_PLAN.md
cp ORCHESTRATOR_STATUS.example.md ORCHESTRATOR_STATUS.md

# derive this login's session index N and write .env with session-tagged ports
./setup.sh              # developerN → observerd 878N, broker 891N, bridge 892N
#   ./setup.sh --print  # preview only ;  ./setup.sh --session <1-9> to force

# (OPTIONAL, observerd v1 telemetry only) install hooks WITH the session env
# sourced so emit.sh bakes the right port — skip for the pure v2 orchestrator:
# ( set -a; . ./.env; set +a; cd backend && cargo run -- install-hooks )

# (OPTIONAL) non-default account-usage panel config:
# cp usage-config.example.json ~/.observer-term/usage-config.json

# bring the stack up (needs an X display)
export DISPLAY=:1.0
./startup.sh            # broker → observerd → one term → bridge, on this login's ports
```

Runtime dirs `~/.observer` (observerd db) and `~/.observer-term` (broker token,
logs, bus, layouts, usage vault) are created automatically on first `startup.sh`
and isolate by `$HOME` — nothing to pre-create. The broker mints its own
`~/.observer-term/token`.

Then: the term launch screen opens → **Spawn controller** → in its Claude session
run `/orchestrate` (and optionally `/super-orchestrate`).

Verify:
[Operational commands omitted from the review edition.]

Stop your stack (UID-scoped — never touches another login):
```bash
pkill -x nostromo-broker ; pkill -x nostromo-observ ; pkill -x nostromo-term ; pkill -x nostromo-bridge
```

---

## 9. XFCE desktop — panel + background color

This login runs an **XFCE** desktop (over X11/xrdp). Two deliberate customizations:
a solid dark desktop background and a two-panel layout. Both live in xfconf under
`~/.config/xfce4/xfconf/xfce-perchannel-xml/` and need a running XFCE session
(`export DISPLAY=:1.0` first).

### 9a. Desktop background — solid `#1E1E1E`

Background style is **solid color, no image**: `color-style=0` (solid),
`image-style=0` (None), `color1 = #1E1E1E` (RGBA `0.117647, 0.117647, 0.117647,
1.0` — i.e. RGB 30,30,30, a dark grey matching the dark theme).

**GUI way:** right-click desktop → *Desktop Settings* → *Background* tab → set
*Style* to **None** (solid color) and the color to `#1E1E1E`.

**Scripted way** (applies to every monitor/workspace backdrop that exists):
```bash
export DISPLAY=:1.0
for cs in $(xfconf-query -c xfce4-desktop -l | grep -E '/color-style$'); do
  base=${cs%/color-style}
  xfconf-query -c xfce4-desktop -p "$base/color-style" -s 0            # solid
  xfconf-query -c xfce4-desktop -p "$base/image-style" -s 0            # no image
  xfconf-query -c xfce4-desktop -p "$base/color1" \
    -t double -t double -t double -t double \
    -s 0.117647 -s 0.117647 -s 0.117647 -s 1.0 2>/dev/null || true     # #1E1E1E
done
```
Verify: `xfconf-query -c xfce4-desktop -p /backdrop/screen0/<monitor>/workspace0/color1`
returns the four `0.117647…/1.0` values (list monitors with
`xfconf-query -c xfce4-desktop -l | grep color1`).

### 9b. Panel layout — top bar + bottom autohide dock

`dark-mode = true`, and **two panels**:

- **panel-1 — top bar:** `position p=6` (top edge), `length=100` (full width),
  `size=43`px, `icon-size=24`, `nrows=1`, position-locked. Plugins, left→right:
  applications-menu, tasklist (window buttons), workspace pager, PulseAudio,
  power-manager, notifications, clock, and **system monitors** — systemload,
  cpugraph, fsguard — plus a screenshooter and the actions (log-out) button.
- **panel-2 — bottom dock:** `position p=10` (bottom, centered), `autohide-behavior=1`
  (intelligent autohide), `length=1` (shrinks to content), `size=48`px. Holds
  show-desktop, a row of app launchers, and a directory menu.

**Panel geometry** (the non-default choices) via xfconf-query:
```bash
export DISPLAY=:1.0
xfconf-query -c xfce4-panel -p /panels/dark-mode          -s true
# panel-1 (top bar)
xfconf-query -c xfce4-panel -p /panels/panel-1/position   -s 'p=6;x=0;y=0'
xfconf-query -c xfce4-panel -p /panels/panel-1/length     -t uint -s 100
xfconf-query -c xfce4-panel -p /panels/panel-1/size       -t uint -s 43
xfconf-query -c xfce4-panel -p /panels/panel-1/icon-size  -t uint -s 24
# panel-2 (bottom autohide dock)
xfconf-query -c xfce4-panel -p /panels/panel-2/position          -s 'p=10;x=0;y=0'
xfconf-query -c xfce4-panel -p /panels/panel-2/size              -t uint -s 48
xfconf-query -c xfce4-panel -p /panels/panel-2/autohide-behavior -t uint -s 1
xfce4-panel -r     # reload the panel to apply
```

**Exact layout (plugins + launcher targets):** the reliable way to reproduce the
*full* arrangement (all ~27 plugins in order, plus the launchers' app targets) is
to replicate the two config locations from a reference login and reload — do this
as yourself, matching your own launcher apps:
```bash
# on the REFERENCE login: tar czf /tmp/xfce-panel.tgz \
#   -C ~/.config/xfce4 panel xfconf/xfce-perchannel-xml/xfce4-panel.xml
# on the NEW login: extract into ~/.config/xfce4/ then:  xfce4-panel -r
```
The `panel/` dir holds each launcher's `.desktop` — the referenced apps must be
installed for those icons to work. Otherwise just rebuild via right-click panel →
*Panel* → *Preferences* following the layout above. (These are non-secret desktop
config; the guide describes them rather than shipping the files — copy them
yourself if you want a byte-exact panel.)

Verify: the top bar shows the system-monitor plugins (CPU graph, load, disk
guard); the bottom dock autohides and reveals launchers on hover.

---

## 10. Final verification checklist

[Operational commands omitted from the review edition.]

---

## Appendix — what is *stock* (do NOT reproduce as "customization")

Base `PS1`, all `ls`/`grep`/`ll`/`la`/`alert` aliases, history vars, `.bash_logout`;
Claude Code keybindings; the auto-installed official plugin marketplace; the
`claude-cli://` URL handler and Chrome-as-default-browser; `~/.config/gh/config.yml`
(`git_protocol: https` + `co` alias are gh defaults). And never reproduce the stale
`safe.directory = /home/reviewer/flutter` line — it points at a non-existent user.
