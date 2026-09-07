#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Rendered + theme-seeded: the nav rail must exist and navigate in every theme, not just LCARS.
R="$(cd "$(dirname "$0")/.." && pwd)"
exec node "$R/bin/check-rail-in-every-theme.mjs" "$@"
