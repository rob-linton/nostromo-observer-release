#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# refresh.sh — re-pull the current ~/.nostromo-review-agent NOSTROMO state INTO this package,
# so a future `git commit` carries the latest doctrine to the next machine.
# Run this on the SOURCE machine (the one whose ~/.nostromo-review-agent is authoritative).
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HERE/.." && pwd)"
CLAUDE_DIR="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
SLUG="$(printf '%s' "$REPO_DIR" | sed 's#/#-#g')"
MEM_SRC="$CLAUDE_DIR/projects/$SLUG/memory"

[ -d "$MEM_SRC" ] || { echo "no memory dir at $MEM_SRC" >&2; exit 1; }

rm -f "$HERE/memory/"*.md
cp -f "$MEM_SRC/"*.md "$HERE/memory/"
cp -f "$CLAUDE_DIR/CLAUDE.md" "$HERE/global-CLAUDE.md"
mkdir -p "$HERE/skills/haos-demo"
cp -f "$CLAUDE_DIR/skills/haos-demo/SKILL.md" "$HERE/skills/haos-demo/SKILL.md"

echo "refreshed: memory ($(ls "$HERE/memory/"*.md | wc -l | tr -d ' ') files), global-CLAUDE.md, haos-demo skill"
echo "review with: git -C '$REPO_DIR' status nostromo-transfer/"
