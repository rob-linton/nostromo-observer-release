#!/usr/bin/env bash
printf "%s\n" 'Account transfer is disabled in this review.' >&2
return 78 2>/dev/null || exit 78

#
# setup-box.sh — install Claude Code on THIS box and bootstrap its auth by
# copying an OAuth token (option C). Run it AS the box user you want Claude under
# (NOT root — Claude installs into your own $HOME). Idempotent.
#
#   bash setup-box.sh [path-to-credentials.json]
#     default token source: ./credentials.json next to this script (put it on the USB).
#
set -euo pipefail
KIT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
TOKEN_SRC="${1:-$KIT/credentials.json}"

log(){ printf '\033[01;32m[setup-box]\033[0m %s\n' "$*"; }
warn(){ printf '\033[01;33m[setup-box] WARN:\033[0m %s\n' "$*" >&2; }
die(){ printf '\033[01;31m[setup-box] ERROR:\033[0m %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -ne 0 ] || die "run as your normal user, not root — Claude installs into \$HOME."

# 1. install the Claude CLI (idempotent; self-updating)
if command -v claude >/dev/null 2>&1 || [ -x "$HOME/.local/bin/claude" ]; then
  log "claude already installed ($(readlink -f "$HOME/.local/bin/claude" 2>/dev/null || command -v claude))"
else
  command -v curl >/dev/null 2>&1 || { sudo apt-get update -y && sudo apt-get install -y curl; }
  log "installing Claude Code …"
  curl -fsSL https://claude.ai/install.sh | bash || die "installer failed"
fi
grep -qF '.local/bin' "$HOME/.bashrc" 2>/dev/null || printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$HOME/.bashrc"
export PATH="$HOME/.local/bin:$PATH"
command -v claude >/dev/null 2>&1 || die "claude not on PATH after install"

# Account provisioning is disabled.

# 3. verify it actually authenticates (a real call — DON'T assume)
log "verifying authentication with a live call …"
OUT="$(timeout 60 claude -p "reply with exactly: SETUP_BOX_AUTH_OK" 2>err.txt < /dev/null || true)"
if printf '%s' "$OUT" | grep -q 'SETUP_BOX_AUTH_OK'; then
  log "AUTH OK ✓ — claude is authenticated on this box ($(claude --version 2>/dev/null))"
else
  warn "auth check did not confirm (output: ${OUT:-<empty>}; $(tail -1 err.txt 2>/dev/null))."
  warn "If it's an auth error, run 'claude' and complete /login, or check the token is fresh."
fi
rm -f err.txt
cat <<'NEXT'

── READY ────────────────────────────────────────────────────────────────────
 Run the task menu on this box:   bash menu.sh
 Or just talk to Claude directly: claude
──────────────────────────────────────────────────────────────────────────────
NEXT
