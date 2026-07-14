#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# install.sh — restore the NOSTROMO private ~/.nostromo-review-agent state on a new machine.
#
# Idempotent. Copies the doctrine memory, global CLAUDE.md, and the haos-demo
# skill out of this transfer package into the correct ~/.nostromo-review-agent locations.
# The Claude Code memory dir is keyed by the project's cwd (path with '/' -> '-'),
# so this computes that slug from the repo location on THIS machine.
#
# Usage:
#   ./nostromo-transfer/install.sh            # infer repo dir = parent of this script
#   ./nostromo-transfer/install.sh /path/to/repo
#
# Nothing here contains live credentials — the broker regenerates
# ~/.observer-term-review/token on first start and .mcp.json only references it via env.
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${1:-$(cd "$HERE/.." && pwd)}"
CLAUDE_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"

# Claude Code derives the project slug by replacing every '/' in the abs path with '-'.
SLUG="$(printf '%s' "$REPO_DIR" | sed 's#/#-#g')"
MEM_DEST="$CLAUDE_DIR/projects/$SLUG/memory"

echo "Repo dir      : $REPO_DIR"
echo "Claude config : $CLAUDE_DIR"
echo "Memory dest   : $MEM_DEST"
echo

# 1) Doctrine memory (99 files incl. MEMORY.md index)
mkdir -p "$MEM_DEST"
cp -f "$HERE/memory/"*.md "$MEM_DEST/"
echo "[ok] memory     -> $MEM_DEST ($(ls "$HERE/memory/"*.md | wc -l | tr -d ' ') files)"

# 2) Global user-level CLAUDE.md.  Back up any existing one first.
if [ -f "$CLAUDE_DIR/CLAUDE.md" ] && ! cmp -s "$HERE/global-CLAUDE.md" "$CLAUDE_DIR/CLAUDE.md"; then
  cp -f "$CLAUDE_DIR/CLAUDE.md" "$CLAUDE_DIR/CLAUDE.md.bak.$(date +%s)"
  echo "[..] backed up existing $CLAUDE_DIR/CLAUDE.md"
fi
cp -f "$HERE/global-CLAUDE.md" "$CLAUDE_DIR/CLAUDE.md"
echo "[ok] CLAUDE.md  -> $CLAUDE_DIR/CLAUDE.md"

# 3) haos-demo skill
mkdir -p "$CLAUDE_DIR/skills/haos-demo"
cp -f "$HERE/skills/haos-demo/SKILL.md" "$CLAUDE_DIR/skills/haos-demo/SKILL.md"
echo "[ok] skill      -> $CLAUDE_DIR/skills/haos-demo/"

echo
echo "Done. Next steps on this machine:"
echo "  1. cd $REPO_DIR/backend && cargo run -- install-hooks   # writes observer hooks into settings.json"
echo "     (see settings.reference.json if you prefer to merge them by hand)"
echo "  2. ./broker/startup.sh   # regenerates ~/.observer-term-review/token"
echo "  3. ./term/startup.sh     # launches the fleet"
