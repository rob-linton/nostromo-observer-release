#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Selftest for bin/check-deploy-current.sh.
#
# WHY THIS FILE EXISTS. On 2026-09-07 the deploy-currency check compared the installed
# binary's MTIME against the newest origin/main commit time and printed:
#
#   PASS: deployed binary (11:12:27) is at or past the newest flagbridge commit 4573e69 (09:58:13)
#
# while that binary contained none of 4573e69. Newer is not contains. The check was repaired
# to assert CONTENT, and every RED proof of the repair was run by hand. A manual catch that is
# not codified is a guaranteed re-regression, so those proofs live here.
#
# Every fixture is built from GIT BLOBS (origin/main and its parent), never from a build
# artifact in some clone's target/ -- those are transient, and a selftest that depends on one
# stops being able to go red the moment it is cleaned. Nothing here touches /usr/local/bin,
# /home/flag, the live service, or the ledger.
#
# Usage: bin/check-deploy-current-selftest.sh    (0 = every arm behaved, 1 = one did not)
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
CHECK="$HERE/check-deploy-current.sh"
ROOT="${TMPDIR:-/tmp}/nostromo-deploy-current-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT/www"
trap 'kill "${SRV:-}" 2>/dev/null; rm -rf "$ROOT"' EXIT

PASS=0; FAIL=0; ARMS=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

# expect <label> <want_rc> -- <cmd...>   $? measured DIRECTLY, never through a pipe.
expect() {
  local label="$1" want="$2"; shift 3
  ARMS=$((ARMS+1))
  "$@" >"$ROOT/out" 2>&1
  local rc=$?
  if [ "$rc" = "$want" ]; then ok "$(printf '%-52s rc=%s' "$label" "$rc")"
  else bad "$(printf '%-52s rc=%s want=%s :: %s' "$label" "$rc" "$want" "$(tail -1 "$ROOT/out" | head -c 200)")"; fi
}

# assert the last run's output does / does not contain a phrase — a red for the WRONG REASON
# is worse than a false green, because a failure is normally trusted.
says()     { ARMS=$((ARMS+1)); if command grep -qF -- "$1" "$ROOT/out"; then ok "message says: $1"; else bad "message did NOT say: $1 :: $(tail -1 "$ROOT/out" | head -c 200)"; fi; }
says_not() { ARMS=$((ARMS+1)); if command grep -qF -- "$1" "$ROOT/out"; then bad "message wrongly said: $1"; else ok "message correctly avoids: $1"; fi; }

[ -x "$CHECK" ] || { echo "FATAL: $CHECK missing or not executable"; exit 2; }

# ---- learn what the check selected today, rather than re-deriving it and drifting --------
if ! "$CHECK" --print-selection >"$ROOT/sel.tsv" 2>"$ROOT/sel.err"; then
  echo "FATAL: --print-selection failed: $(head -2 "$ROOT/sel.err")"; exit 2
fi
# The binary probe and the SERVED probe are not always the same file. When the newest viewer
# commit touches only an auth-gated path (index.html serves at "/" behind the session gate),
# the check keeps that commit for the binary assertion and walks back for a served one. The
# two halves therefore need two fixtures built from two different blobs — conflating them
# made this selftest report CHECK_BROKEN the first time a commit did exactly that.
BCOMMIT=""; BPATH=""
SCOMMIT=""; SPATH=""; ROUTE=""
while IFS=$'\t' read -r kind commit path route _b64; do
  case "$kind" in
    BINPROBE)    BCOMMIT="$commit"; BPATH="$path" ;;
    SERVEDPROBE) SCOMMIT="$commit"; SPATH="$path"; ROUTE="$route" ;;
  esac
done <"$ROOT/sel.tsv"
if [ -z "$BCOMMIT" ]; then
  echo "FATAL: no BINPROBE in the selection — nothing to assert"; exit 2
fi
if [ -z "$SCOMMIT" ]; then
  echo "FATAL: no SERVEDPROBE in the selection — the served half cannot be exercised"; exit 2
fi
echo "binary probe: $BCOMMIT  $BPATH"
echo "served probe: $SCOMMIT  $SPATH  route $ROUTE"

# ---- fixtures, straight from git ---------------------------------------------------------
# CURRENT carries the probe and the control; STALE is the same file one commit earlier, so it
# carries the control but NOT the probe — precisely the 11:12:27 defect, reproducible forever.
# BINARY subjects, from $BPATH. current = probe + control; stale = the same file one commit
# earlier, which carries the control but NOT the probe (the check verifies a probe is absent
# from the parent blob, so this is guaranteed) — precisely the 11:12:27 defect.
git -C "$REPO" show "origin/main:$BPATH" >"$ROOT/current" 2>/dev/null || { echo "FATAL: cannot read origin/main:$BPATH"; exit 2; }
git -C "$REPO" show "$BCOMMIT~1:$BPATH"  >"$ROOT/stale"   2>/dev/null || { echo "FATAL: cannot read $BCOMMIT~1:$BPATH"; exit 2; }
# SERVED subjects, from $SPATH.
git -C "$REPO" show "origin/main:$SPATH" >"$ROOT/srv-current" 2>/dev/null || { echo "FATAL: cannot read origin/main:$SPATH"; exit 2; }
git -C "$REPO" show "$SCOMMIT~1:$SPATH"  >"$ROOT/srv-stale"   2>/dev/null || { echo "FATAL: cannot read $SCOMMIT~1:$SPATH"; exit 2; }
printf 'this file contains neither the probe nor the control\n' >"$ROOT/unreadable"
chmod +x "$ROOT/current" "$ROOT/stale" "$ROOT/unreadable"

# NON-VACUITY OF THE FIXTURES THEMSELVES. If a current/stale pair were identical, its arm
# could not fail and every red below would be meaningless — the empty-premise trap, one
# level up, inside the thing built to catch it.
if cmp -s "$ROOT/current" "$ROOT/stale"; then
  echo "FATAL: origin/main:$BPATH and $BCOMMIT~1:$BPATH are identical — the stale BINARY fixture cannot differ, so this selftest would be vacuous"; exit 2
fi
if cmp -s "$ROOT/srv-current" "$ROOT/srv-stale"; then
  echo "FATAL: origin/main:$SPATH and $SCOMMIT~1:$SPATH are identical — the stale SERVED fixture cannot differ, so this selftest would be vacuous"; exit 2
fi

serve() { # $1 = which fixture to publish at $ROUTE
  kill "${SRV:-}" 2>/dev/null; sleep 0.2
  rm -rf "$ROOT/www"; mkdir -p "$ROOT/www$(dirname "$ROUTE")"
  cp "$1" "$ROOT/www${ROUTE}"
  ( cd "$ROOT/www" && exec python3 -m http.server "$PORT" --bind 127.0.0.1 ) >"$ROOT/httpd.log" 2>&1 &
  SRV=$!
  local i
  for i in $(seq 1 60); do
    curl -s -o /dev/null "http://127.0.0.1:$PORT$ROUTE" && return 0
    sleep 0.1
  done
  echo "FATAL: fixture server never came up on $PORT"; exit 2
}
PORT="$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"
U="http://127.0.0.1:$PORT"

echo
echo "--- RED: the defect that shipped (binary lacks the newest viewer commit) ---"
expect "stale binary => FAIL" 1 -- env FLAGBRIDGE_INSTALLED="$ROOT/stale" FLAGBRIDGE_URL="$U" bash "$CHECK"
says "does NOT contain $BCOMMIT"
says_not "not greppable"

echo
echo "--- RED: binary current but the SERVED bytes are stale ---"
serve "$ROOT/srv-stale"
expect "stale served page => FAIL" 1 -- env FLAGBRIDGE_INSTALLED="$ROOT/current" FLAGBRIDGE_URL="$U" bash "$CHECK"
says "The operator's browser is receiving pre-"

echo
echo "--- RED: the staleness backstop fails on its own, with content current ---"
# A binary whose CONTENT is current but which predates the newest flagbridge/ commit: the case
# a viewer-only probe structurally cannot see (a flagbridge/src change).
cp "$ROOT/current" "$ROOT/old-but-correct"; chmod +x "$ROOT/old-but-correct"
touch -d '2020-01-01 00:00:00' "$ROOT/old-but-correct"
serve "$ROOT/srv-current"
expect "content ok but binary predates => FAIL" 1 -- env FLAGBRIDGE_INSTALLED="$ROOT/old-but-correct" FLAGBRIDGE_URL="$U" bash "$CHECK"
says "PREDATES"

echo
echo "--- CHECK_BROKEN: cannot tell, and must not cry 'stale' ---"
expect "unreadable subject => CHECK_BROKEN" 2 -- env FLAGBRIDGE_INSTALLED="$ROOT/unreadable" FLAGBRIDGE_URL="$U" bash "$CHECK"
says "cannot distinguish a stale deploy from an unreadable one"
says_not "built from a tree WITHOUT"

DEAD="$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"
expect "dead transport => CHECK_BROKEN" 2 -- env FLAGBRIDGE_INSTALLED="$ROOT/current" FLAGBRIDGE_URL="http://127.0.0.1:$DEAD" bash "$CHECK"
says_not "does NOT contain"

expect "vacuous premise => CHECK_BROKEN" 2 -- env FLAGBRIDGE_MIN_PROBE_LEN=100000 FLAGBRIDGE_INSTALLED="$ROOT/current" FLAGBRIDGE_URL="$U" bash "$CHECK"
says "no discriminating probe could be derived"

expect "unknown flag refused" 2 -- bash "$CHECK" --not-a-real-flag

echo
echo "--- GREEN: it must still be able to pass, or every red above proves nothing ---"
serve "$ROOT/srv-current"
expect "current binary + current served => PASS" 0 -- env FLAGBRIDGE_INSTALLED="$ROOT/current" FLAGBRIDGE_URL="$U" bash "$CHECK"

echo
if [ "$ARMS" -lt 10 ]; then
  echo "VACUOUS SELFTEST: only $ARMS assertions ran"; exit 2
fi
printf '%d assertions: %d pass, %d fail\n' "$ARMS" "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
