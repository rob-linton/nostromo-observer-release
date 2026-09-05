#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# install-claude.sh — install the Claude Code CLI on a fresh Linux login and put
# it on PATH. This is the ONLY thing a human runs by hand. Once `claude` works
# and you have logged it in, hand Claude the runbook SETUP-SERVER.md (in this
# same folder) to reproduce the rest of the server.
#
# Idempotent and self-scoped: run it AS YOURSELF — never `sudo`, never as another
# user. Safe to re-run (Claude self-updates, PATH edit is guarded).
#
set -euo pipefail

log()  { printf '\033[01;32m[install-claude]\033[0m %s\n' "$*"; }
warn() { printf '\033[01;33m[install-claude] WARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[01;31m[install-claude] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# ── 0. sanity: Linux, not root ──────────────────────────────────────────────
[ "$(uname -s)" = "Linux" ] || die "This installer is for Linux only (got $(uname -s))."
[ "$(id -u)" -ne 0 ] || die "Do NOT run as root/sudo — Claude installs into your own \$HOME. Re-run as yourself."

# ── 1. need curl (the native installer is a curl | bash) ────────────────────
if ! command -v curl >/dev/null 2>&1; then
  warn "curl not found."
  if command -v apt-get >/dev/null 2>&1; then
    log "Installing curl (sudo apt-get install -y curl) ..."
    sudo apt-get update && sudo apt-get install -y curl || die "could not install curl; install it and re-run"
  else
    die "curl is required and apt-get is unavailable; install curl manually and re-run."
  fi
fi

# ── 2. install the Claude Code CLI via Anthropic's official native installer ─
#    It lands as  ~/.local/bin/claude -> ~/.local/share/claude/versions/<ver>
#    (self-updating) — exactly the layout the reference box uses.
if command -v claude >/dev/null 2>&1 || [ -x "$HOME/.local/bin/claude" ]; then
  cur="$(readlink -f "$HOME/.local/bin/claude" 2>/dev/null || command -v claude)"
  log "claude already installed ($cur) — skipping download (it self-updates)."
else
  log "Installing Claude Code via the official installer: curl -fsSL https://claude.ai/install.sh | bash"
  curl -fsSL https://claude.ai/install.sh | bash \
    || die "Claude installer failed. Fallback: install Node 18+, then 'npm install -g @anthropic-ai/claude-code'."
fi

# ── 3. put ~/.local/bin on PATH via ~/.bashrc (idempotent) ──────────────────
#    Corrected single-line form — the reference box's .bashrc has a stray bare
#    `export` typo (dumps env on every shell start); we do NOT reproduce it.
BASHRC="$HOME/.bashrc"
if ! grep -qF '.local/bin' "$BASHRC" 2>/dev/null; then
  log "Adding ~/.local/bin to PATH in $BASHRC"
  {
    printf '\n# --- claude CLI on PATH (added by install-claude.sh) ---\n'
    printf 'export PATH="$HOME/.local/bin:$PATH"\n'
  } >> "$BASHRC"
else
  log "~/.local/bin already referenced in $BASHRC — leaving PATH as-is."
fi
# make it live in THIS shell too
export PATH="$HOME/.local/bin:$PATH"

# ── 4. verify ───────────────────────────────────────────────────────────────
if command -v claude >/dev/null 2>&1; then
  log "OK: $(command -v claude) -> $(readlink -f "$(command -v claude)" 2>/dev/null)"
  claude --version 2>/dev/null || warn "claude --version did not print; open a new shell and re-check."
else
  die "claude still not on PATH. Open a new shell (or 'source ~/.bashrc') and check 'command -v claude'."
fi

cat <<'NEXT'

── NEXT STEPS ──────────────────────────────────────────────────────────────
 1. Open a NEW terminal   (or:  source ~/.bashrc)   so PATH takes effect.
 2. Log THIS login into its OWN Claude account (never copy credentials):
        claude            # complete the interactive OAuth login in the browser
                          #   (or, inside a session:  /login )
 3. Reproduce the rest of the server — hand Claude the runbook:
        claude
        > Read SETUP-SERVER.md in this folder and carry it out step by step
          to make this box match the reference server. Ask me before any
          interactive login or sudo step.
─────────────────────────────────────────────────────────────────────────────
NEXT
