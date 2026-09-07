#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator directive 2026-09-07: "keep deploying as you go so i can continue to visually verify
# as you go." The live console must not lag origin/main's flagbridge work.
#
# Compares the INSTALLED binary's mtime against the newest origin/main commit touching flagbridge/.
# The fetch is PART of the check — a comparison against a stale local ref reports "current" from
# stale data exactly when it can no longer tell.
R=/home/reviewer/src/nostromo-observer
BIN=/usr/local/bin/nostromo-flagbridge
if [ ! -x "$BIN" ]; then echo "FAIL: $BIN not installed"; exit 1; fi
# MEASURE THE FETCH. Its exit status was discarded, so a fetch that FAILED left the
# stale local ref resolving happily and the check reported a confident verdict from
# data it could not refresh — the exact failure the comment above forbids. Proven
# 2026-09-07: with the remote unreachable the fetch exits 128, `git log origin/main`
# still answers from the stale ref, and the check carries on. `$?` is read DIRECTLY,
# never through a pipe.
git -C "$R" fetch origin main --quiet 2>/dev/null
fetch_rc=$?
if [ "$fetch_rc" -ne 0 ]; then
  echo "CHECK_BROKEN: git fetch origin main exited $fetch_rc — origin/main may be stale, so 'deployed is current' cannot be told from 'could not look'"
  exit 2
fi
last_commit_epoch=$(git -C "$R" log -1 --format=%ct origin/main -- flagbridge/ 2>/dev/null)
if [ -z "$last_commit_epoch" ]; then
  echo "CHECK_BROKEN: could not read the newest origin/main commit touching flagbridge/"
  exit 2
fi
bin_epoch=$(stat -c %Y "$BIN" 2>/dev/null)
if [ -z "$bin_epoch" ]; then echo "CHECK_BROKEN: could not stat $BIN"; exit 2; fi
sha=$(git -C "$R" log -1 --format=%h origin/main -- flagbridge/ 2>/dev/null)
if [ "$bin_epoch" -ge "$last_commit_epoch" ]; then
  echo "PASS: deployed binary ($(date -d @"$bin_epoch" '+%Y-%m-%d %H:%M:%S')) is at or past the newest flagbridge commit $sha ($(date -d @"$last_commit_epoch" '+%Y-%m-%d %H:%M:%S'))"
  exit 0
fi
behind=$(( (last_commit_epoch - bin_epoch) / 60 ))
echo "FAIL: the live console is BEHIND — binary $(date -d @"$bin_epoch" '+%Y-%m-%d %H:%M:%S'), newest flagbridge commit $sha at $(date -d @"$last_commit_epoch" '+%Y-%m-%d %H:%M:%S') (${behind} min newer). The operator cannot see merged work."
exit 1
