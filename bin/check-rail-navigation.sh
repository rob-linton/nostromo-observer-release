#!/usr/bin/env bash
# A rendered measurement, not a grep: this asserts the rail changes MODE, which only a real browser
# can show. Shell entrypoint because that is the path named in the intent ledger.
R="$(cd "$(dirname "$0")/.." && pwd)"
exec node "$R/bin/check-rail-navigation.mjs" "$@"
