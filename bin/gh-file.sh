#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# gh-file.sh <repo-relative-path> [ref]
# Fetch a file's CURRENT content from the ExampleOrg/sampleproject remote's default branch
# (or an explicit ref) via the GitHub API — FETCH-FREE, no local clone dependency.
#
# WHY: several intent-ledger checks used to `git -C <clone> grep origin/main` a LOCAL
# clone whose origin/main can be hours stale (verification skill, WritingChecks.md: "a check that reads a
# LOCAL origin/main ref without fetching is VACUOUS"). This hits the real remote every
# run, so a regression merged after any clone's last pull is caught immediately.
#
# Prints the decoded file to stdout, exit 0 on success. On any failure (missing file,
# gh unauth, network) prints nothing and exits non-zero — callers treat that as
# CHECK_BROKEN, never fallback-green.
set -euo pipefail
path="${1:?usage: gh-file.sh <repo-relative-path> [ref]}"
ref="${2:-}"
repo="ExampleOrg/sampleproject"
if [ -n "$ref" ]; then
  gh api "repos/$repo/contents/$path?ref=$ref" --jq '.content' 2>/dev/null | base64 -d 2>/dev/null
else
  gh api "repos/$repo/contents/$path" --jq '.content' 2>/dev/null | base64 -d 2>/dev/null
fi
