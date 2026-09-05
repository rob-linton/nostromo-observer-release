#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# install-flagxo-home.sh — lay the Flag XO runtime home into place (S8.2).
#
# Copies the flagxo-home/ templates (CLAUDE.md, FLEET_PLAN.md, .nostromo-review-agent/commands/*,
# .mcp.json, settings.json) into the Flag XO's runtime home and creates the plans/
# and reports/ working dirs. Idempotent: unchanged files are skipped; any file it
# would overwrite is backed up first (timestamped .bak). README.md is dev-facing
# meta-doc and is intentionally NOT installed.
#
# Usage:
#   install-flagxo-home.sh [--target DIR] [--dry-run] [--help]
#   FLAGXO_HOME=/path install-flagxo-home.sh        # env override for the target
# Default target: /home/reviewer/nostromo-flag
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$(cd "$SCRIPT_DIR/../flagxo-home" && pwd)"
TARGET="${FLAGXO_HOME:-/home/reviewer/nostromo-flag}"
DRY_RUN=0

usage() { sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; }

while [ $# -gt 0 ]; do
  case "$1" in
    --target) TARGET="${2:?--target needs a directory}"; shift 2 ;;
    --target=*) TARGET="${1#*=}"; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

# Runtime files to install (explicit list — shell globs skip dotfiles).
FILES=(
  "CLAUDE.md"
  "FLEET_PLAN.md"
  ".mcp.json"
  ".nostromo-review-agent/settings.json"
  ".nostromo-review-agent/commands/fleet-tick.md"
  ".nostromo-review-agent/commands/fleet-review.md"
  ".nostromo-review-agent/commands/flag-standup.md"
  ".nostromo-review-agent/commands/flag-standdown.md"
)
# Working dirs the Flag XO writes into: plans/ (Captain places next-plan bodies),
# reports/ (FLEET_STATUS + the console's hash-chained audit rows).
DIRS=("plans" "reports")

log() { printf '  %s\n' "$*"; }

echo "Flag XO home install"
echo "  source: $SRC"
echo "  target: $TARGET"
[ "$DRY_RUN" -eq 1 ] && echo "  (dry run — no changes made)"

# Preflight: every source file must exist before we touch the target.
for f in "${FILES[@]}"; do
  [ -f "$SRC/$f" ] || { echo "missing source file: $SRC/$f" >&2; exit 1; }
done

STAMP="$(date +%Y%m%d-%H%M%S)"

if [ "$DRY_RUN" -eq 0 ]; then
  mkdir -p "$TARGET"
  for d in "${DIRS[@]}"; do mkdir -p "$TARGET/$d"; done
fi

for f in "${FILES[@]}"; do
  dst="$TARGET/$f"
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ -f "$dst" ] && cmp -s "$SRC/$f" "$dst"; then
      log "would skip (unchanged): $f"
    else
      log "would install: $f"
    fi
    continue
  fi
  mkdir -p "$(dirname "$dst")"
  if [ -f "$dst" ]; then
    if cmp -s "$SRC/$f" "$dst"; then
      log "unchanged: $f"
      continue
    fi
    cp -p "$dst" "$dst.bak-$STAMP"
    log "backup:    $f -> $(basename "$dst").bak-$STAMP"
  fi
  install -m 0644 -D "$SRC/$f" "$dst"
  log "installed: $f"
done

echo "Done."
echo
echo "Still gated (this installer does NOT wire these):"
echo "  - S8.5 operator flagxo login: the dedicated 'flagxo' unix user + OS confinement"
echo "    (read-only home except reports/, no network egress but the console loopback +"
echo "    Anthropic, no ambient credentials). That OS boundary is the REAL Phase-0"
echo "    confinement. settings.json permissions.deny binds ONLY when 'claude' is launched"
echo "    WITHOUT; the S8.1 headless spawn currently forces"
echo "    bypass, so today the deny list is defense-in-depth, not the boundary."
echo "  - rmcp transport: the console's flag-bridge MCP endpoint that serves the S8.4 tools"
echo "    to this session. .mcp.json points at FLAG_BRIDGE_MCP_URL / FLAGBRIDGE_MCP_TOKEN;"
echo "    the console must expose /mcp and mint the token before the Flag XO can read."
