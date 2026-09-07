#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Rendered, not grepped: "the button exists" is satisfied by markup, and what was asked for is a VIEW.
R="$(cd "$(dirname "$0")/.." && pwd)"
exec node "$R/bin/check-simple-view.mjs" "$@"
