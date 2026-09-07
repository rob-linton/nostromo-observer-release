#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Operator 2026-09-07: "the flag bridge password seems to have changed? it should be <dev value>"
#
# ROOT CAUSE of a password that "changes by itself": server.rs:121 reads FLAGBRIDGE_PASS and, when
# it is UNSET **or EMPTY**, mints a random 12-hex password and only warns. systemd's
# `EnvironmentFile=-` (note the leading dash) means the unit starts happily with the file missing.
# So the invariant is: the env file must exist AND define a NON-EMPTY FLAGBRIDGE_PASS, or the next
# restart silently changes the password out from under the operator.
#
# This check NEVER reads, prints or compares the value — only that a non-empty one is defined.
ENVF=/home/reviewer/.nostromo-flag-review/env
fail=0
if ! systemctl is-active --quiet nostromo-flagbridge 2>/dev/null; then
  echo "SKIP: nostromo-flagbridge is not active on this host"; exit 0
fi
if ! sudo -n test -f "$ENVF" 2>/dev/null; then
  echo "FAIL: $ENVF does not exist — EnvironmentFile=- lets the unit start anyway and the password is regenerated on every restart"
  exit 1
fi
# non-empty value, without ever capturing it
if ! sudo -n grep -qE '^FLAGBRIDGE_PASS=.+$' "$ENVF" 2>/dev/null; then
  echo "FAIL: FLAGBRIDGE_PASS is absent or EMPTY in $ENVF — the random-fallback path will fire on the next restart"
  fail=1
fi
mode=$(sudo -n stat -c '%a' "$ENVF" 2>/dev/null)
owner=$(sudo -n stat -c '%U' "$ENVF" 2>/dev/null)
if [ "$mode" != "600" ]; then echo "FAIL: $ENVF mode is $mode, expected 600"; fail=1; fi
if [ "$owner" != "flag" ]; then echo "FAIL: $ENVF owner is $owner, expected flag"; fail=1; fi
if [ "$fail" = 0 ]; then echo "PASS: FLAGBRIDGE_PASS is defined non-empty, mode 600, owner flag — no regeneration on restart"; fi
exit "$fail"
