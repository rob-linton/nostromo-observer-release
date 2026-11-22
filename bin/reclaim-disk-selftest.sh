#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reclaim-disk-selftest.sh — proves the disk guard's GENTLE phase reaches every CHECKOUT of a
# clone (the clone itself AND its git worktrees, inside or outside ~/src), not only the clone.
#
# Builds a throwaway HOME holding one clone with two worktrees (one outside ~/src) plus a
# pruned-away worktree, runs the guard with DRY_RUN=1 and thresholds forced low, and checks
# what it would delete:
#   A1  the clone's own incremental/            (non-vacuity: the gentle phase ran at all)
#   A2  a ~/src worktree's incremental/
#   A3  an out-of-~/src worktree's incremental/
#   A4  a worktree's stale test binary (>100 MB, untouched >2 h)
#   A5  NOT a fresh test binary (just built)
#   A7  a test binary untouched for 30 min (the 10-min default, not the old 2 h floor)
#   A6  the guard exits 0 with a worktree whose directory is gone
#   B1  a clone whose only user WAITS on the cargo lock is not build-busy: its incremental/ goes
#   B2  a clone whose user HOLDS the cargo lock stays build-busy: its incremental/ is kept
#   B3  a waiter whose cwd is elsewhere but whose ARGUMENTS name the clone: its target is not swept
#   (B1 is RED on the pre-fix guard, which counted every lock waiter as a live build; B3 is RED
#   on the guard that read only the waiter's cwd and environment.)
#   V1-V8 (reclaim-disk-misses-var-tmp-targets): on Linux, with no clone target to clean, the guard
#   REPORTS (never deletes) idle cargo targets under /var/tmp with size and age, and the /proc check
#   to run before deleting one; a uv cache with the same CACHEDIR.TAG signature is not a cargo target;
#   no macOS tmutil advice on Linux; Darwin keeps it. V6 runs NON-dry and proves nothing was deleted.
#
# RED on the pre-fix guard (A2-A4 fail: it iterated the six clone names only), GREEN on the fix.
#   bash bin/reclaim-disk-selftest.sh [path/to/reclaim-disk.sh]
# Exit 0 = all pass, 1 = a check failed, 2 = the fixture could not be built.
set -uo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SUT="${1:-$SELF_DIR/reclaim-disk.sh}"
[ -f "$SUT" ] || { echo "selftest: no script at $SUT"; exit 2; }

F="$(mktemp -d "${TMPDIR:-/var/tmp}/reclaim-selftest.XXXXXX")" || exit 2
trap 'rm -rf "$F"' EXIT

C="$F/src/sampleproject"
W1="$F/src/sampleproject-wt-a"
W2="$F/cache/gap-wt/sampleproject"
W3="$F/src/sampleproject-wt-gone"
G=(git -c user.name=selftest -c user.email=selftest@invalid -c init.defaultBranch=main)

mkdir -p "$C" "$F/cache/gap-wt" "$F/bin" || exit 2
"${G[@]}" -C "$C" init -q || exit 2
echo x > "$C/README" && "${G[@]}" -C "$C" add README && "${G[@]}" -C "$C" commit -q -m init || exit 2
"${G[@]}" -C "$C" worktree add -q -b wt-a "$W1" || exit 2
"${G[@]}" -C "$C" worktree add -q -b wt-gap "$W2" || exit 2
"${G[@]}" -C "$C" worktree add -q -b wt-gone "$W3" || exit 2
rm -rf "$W3"   # listed by `git worktree list` but no longer on disk

mkdir -p "$C/backend/target/debug/incremental" \
         "$W1/backend/target/debug/incremental" "$W1/backend/target/debug/deps" \
         "$W2/target/release/incremental" || exit 2
for d in "$C/backend/target/debug/incremental" "$W1/backend/target/debug/incremental" \
         "$W2/target/release/incremental"; do
  head -c 4096 /dev/zero > "$d/cache.bin" || exit 2
done
STALE="$W1/backend/target/debug/deps/stale_test-abc"
FRESH="$W1/backend/target/debug/deps/fresh_test-def"
HALFHOUR="$W1/backend/target/debug/deps/halfhour_test-ghi"
truncate -s 150M "$STALE" "$FRESH" "$HALFHOUR" && chmod +x "$STALE" "$FRESH" "$HALFHOUR" || exit 2
touch -d '3 hours ago' "$STALE" || exit 2
touch -d '30 minutes ago' "$HALFHOUR" || exit 2

# A copy outside any repo, so no .env can override the forced thresholds.
cp "$SUT" "$F/bin/reclaim-disk.sh" || exit 2
OUT="$(HOME="$F" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
RC=$?

fail=0; n=0
check() {  # $1 = id, $2 = expect (present|absent), $3 = fixed string
  n=$((n+1))
  if printf '%s\n' "$OUT" | grep -qF -- "$3"; then got=present; else got=absent; fi
  if [ "$got" = "$2" ]; then echo "PASS $1 ($2: ${3#$F/})"
  else echo "FAIL $1 (expected $2, got $got: ${3#$F/})"; fail=1; fi
}
check A1 present "DRY would rm $C/backend/target/debug/incremental"
check A2 present "DRY would rm $W1/backend/target/debug/incremental"
check A3 present "DRY would rm $W2/target/release/incremental"
check A4 present "DRY would rm $STALE"
check A5 absent  "$FRESH"
check A7 present "DRY would rm $HALFHOUR"
n=$((n+1)); if [ "$RC" -eq 0 ]; then echo "PASS A6 (exit 0 with a missing worktree dir)"
else echo "FAIL A6 (exit $RC)"; fail=1; fi

# B1/B2: a fixture cargo lock with one holder and one waiter (tick-disk-guard-blind-under-lock-queue).
LOCK="$F/cargo.lock"; : > "$LOCK"
PIDS=(); LOCKS=()
# The lock fixtures wait on what the KERNEL says, never on a sleep (reclaim-disk-selftest-b3-flaky,
# 2026-11-05: B3 failed 4 runs in 8). Each flock runs in its own session (setsid execs in place, so
# $! is the flock, its pgid and its sid), and cleanup kills the whole group at once. The old cleanup ran
# `pkill -P <waiter>` and then `kill <waiter>`: killing B1's holder let B1's waiter take the lock and fork
# its `sleep 60` between the two, so that sleep was orphaned holding the lock with its cwd in the clone,
# and B3's guard run saw a live build there ("live compiler", not "queued on the cargo lock").
lock_state() {  # $1 = lock file, $2 = pid; prints holds|waits per /proc/locks, nothing if neither
  awk -v ino=":$(stat -c %i "$1")" -v pid="$2" '{ w = ($2 == "->")
    for (i = 1; i < NF; i++) if ($i == pid && substr($(i+1), length($(i+1)) - length(ino) + 1) == ino) {
      print (w ? "waits" : "holds"); exit } }' /proc/locks
}
await_lock() {  # $1 = lock file, $2 = pid, $3 = holds|waits; exit 2 if it never gets there
  local i
  for i in $(seq 400); do [ "$(lock_state "$1" "$2")" = "$3" ] && return 0; sleep 0.05; done
  echo "selftest: pid $2 never $3 $1"; exit 2
}
lock_flock() {  # $1 = lock file, $2 = cwd, rest = command: starts `flock <lock> <command>` there
  local l="$1" d="$2"; shift 2
  (cd "$d" && exec setsid flock "$l" "$@") >/dev/null 2>&1 & PIDS+=($!)
  case " ${LOCKS[*]} " in *" $l "*) ;; *) LOCKS+=("$l");; esac
}
cleanup_locks() {  # kill each flock's whole group (the flock AND its child, which inherits the lock fd)
  local p l i ino
  for p in "${PIDS[@]}"; do kill -TERM -- "-$p" 2>/dev/null; done
  for p in "${PIDS[@]}"; do wait "$p" 2>/dev/null; done
  PIDS=()
  for l in "${LOCKS[@]}"; do  # the next arm starts only once the kernel lists no holder or waiter
    ino="$(stat -c %i "$l" 2>/dev/null)" || continue
    for i in $(seq 400); do grep -qE ":$ino " /proc/locks || break; sleep 0.05; done
    grep -qE ":$ino " /proc/locks && { echo "selftest: $l still locked after cleanup"; exit 2; }
  done
  return 0
}
trap 'cleanup_locks >/dev/null 2>&1; rm -rf "$F"' EXIT
lock_flock "$LOCK" "$F" sleep 60; await_lock "$LOCK" "$!" holds   # holder, cwd outside any clone
lock_flock "$LOCK" "$C" sleep 60; await_lock "$LOCK" "$!" waits   # waiter, cwd in the clone
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B1 present "DRY would rm $C/backend/target/debug/incremental"
cleanup_locks
lock_flock "$LOCK" "$C" sleep 60; await_lock "$LOCK" "$!" holds   # holder, cwd in the clone
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B2 absent "DRY would rm $C/backend/target/debug/incremental"
cleanup_locks
# B3: a waiter whose cwd is outside the clone but whose command line names the clone keeps its
# target out of the whole-target sweep (panelwf7eb:C8).
lock_flock "$LOCK" "$F" sleep 60; await_lock "$LOCK" "$!" holds   # holder, outside any clone
lock_flock "$LOCK" "$F" bash -c 'sleep 60' _ "$C/backend"; await_lock "$LOCK" "$!" waits   # waiter
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B3 present "sampleproject/backend/target(queued on the cargo lock)"
check B3b absent "DRY would rm $C/backend/target ("
cleanup_locks
# B4: a HOLDER whose script sets CARGO_TARGET_DIR through a variable AFTER it starts (the build
# train's run-train.sh, the XO's re-run batches) and whose cwd is outside any clone. /proc/environ
# never shows that export, so only reading the script finds the target. 2026-09-24 18:45 the gentle
# phase removed a live build's incremental/ this way (st1845_high:reclaim-disk-live-build).
# It waits with the read builtin on a FIFO, so no child process carries the exported variable.
mkfifo "$F/holder.fifo"
printf 'T=%s/backend/target\nexport CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR=$T\nread -r -t 60 _ <> %s/holder.fifo\n' "$C" "$F" > "$F/holder.sh"
LOCK4="$F/cargo4.lock"; : > "$LOCK4"   # its own lock: nothing left over from B1-B3 can hold it
lock_flock "$LOCK4" "$F" bash "$F/holder.sh"; await_lock "$LOCK4" "$!" holds   # holder, cwd outside any clone
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK4" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B4 absent "DRY would rm $C/backend/target/debug/incremental"
check B4b absent "sampleproject/backend/target(queued on the cargo lock)"   # holding, not waiting: the arm tests a HOLDER
cleanup_locks

# V1-V8: /var/tmp cargo targets (2026-10-06 04:07: 91% used, "pressure is ELSEWHERE" plus macOS tmutil
# advice on this Linux box, while an idle 30.9 GiB /var/tmp/wauth/train-target sat unreported).
H2="$F/home2"; VT="$F/vartmp"; mkdir -p "$H2" || exit 2
CARGO_TAG='Signature: 8a477f597d28d172789f06886806bc55
# This file is a cache directory tag created by cargo.'
TRAIN="$VT/wauth/train-target"; WT="$VT/review-wt/broker/target"; UV="$VT/cbr-e/uv-cache"; TINY="$VT/tiny/target"
mkdir -p "$TRAIN/debug/deps" "$WT/debug/deps" "$UV/archive-v0" "$TINY/debug" || exit 2
printf '%s\n' "$CARGO_TAG" > "$TRAIN/CACHEDIR.TAG"; echo '{}' > "$TRAIN/.rustc_info.json"
printf '%s\n' "$CARGO_TAG" > "$WT/CACHEDIR.TAG"                       # a worktree target: tag + debug/, no .rustc_info.json
printf 'Signature: 8a477f597d28d172789f06886806bc55\n' > "$UV/CACHEDIR.TAG"  # uv/venv write the same signature, no debug/
printf '%s\n' "$CARGO_TAG" > "$TINY/CACHEDIR.TAG"
head -c 3145728 /dev/urandom > "$TRAIN/debug/deps/libbig.rlib"; head -c 2097152 /dev/urandom > "$WT/debug/deps/libwt.rlib"
head -c 3145728 /dev/urandom > "$UV/archive-v0/blob"
find "$TRAIN" "$WT" -exec touch -d '14 hours ago' {} +
VARGS=(HOME="$H2" RECLAIM_VARTMP_ROOTS="$VT" RECLAIM_VARTMP_MIN_MB=1 DISK_WARN_PCT=1 DISK_RECOVER_PCT=2)
OUT="$(env "${VARGS[@]}" RECLAIM_OS=Linux DRY_RUN=0 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check V1 present "/var/tmp cargo target $TRAIN"
check V2 present "/var/tmp cargo target $WT"
check V3 absent  "$UV"
check V4 absent  "$TINY "
check V5 present "last write 14h ago"
check V6 present "/proc/[0-9]*/environ"
check V7 absent  "tmutil"
n=$((n+1)); if [ -f "$TRAIN/debug/deps/libbig.rlib" ] && [ -f "$WT/debug/deps/libwt.rlib" ]; then echo "PASS V8 (report only: nothing under /var/tmp deleted on a non-dry run)"
else echo "FAIL V8 (a /var/tmp target was deleted)"; fail=1; fi
OUT="$(env "${VARGS[@]}" RECLAIM_OS=Darwin DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check V9 present "tmutil deletelocalsnapshots"

# P1 (reclaim-disk-proc-race-noise): a compiler that exits between pgrep and the /proc read. A stub pgrep names a
# pid that has already exited; the guard must not print the shell's "No such file or directory" for it.
mkdir -p "$F/stub" || exit 2
sleep 0 & DEAD=$!; wait "$DEAD"
printf '#!/bin/sh\necho %s\n' "$DEAD" > "$F/stub/pgrep"; chmod +x "$F/stub/pgrep"
OUT="$(PATH="$F/stub:$PATH" HOME="$F" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check P1 absent "No such file or directory"
check P1b present "DRY would rm $C/backend/target/debug/incremental"   # non-vacuity: the guard got past the scan

# O1-O4 (disk-guard-blind-to-active-incremental, 2026-11-01): checkouts outside the CLONES list (the samplecluster lanes)
# hold GBs of incremental/. With no clone target to clean the guard must list them, say which is safe to remove
# (no live compiler, no cargo-lock holder) and which is a live build, and delete neither, even on a non-dry run.
H3="$F/home3"; OI="$H3/src/samplecluster/target/debug/incremental"; BI="$H3/src/samplecluster2-wt/target/debug/incremental"
mkdir -p "$OI" "$BI" "$F/vt-empty" || exit 2
"${G[@]}" -C "$H3/src/samplecluster" init -q && "${G[@]}" -C "$H3/src/samplecluster2-wt" init -q || exit 2
head -c 2097152 /dev/zero > "$OI/cache.bin"; head -c 2097152 /dev/zero > "$BI/cache.bin"
LOCK5="$F/cargo5.lock"; : > "$LOCK5"
lock_flock "$LOCK5" "$H3/src/samplecluster2-wt" sleep 60; await_lock "$LOCK5" "$!" holds   # holder: a live build there
OUT="$(HOME="$H3" NOSTROMO_CARGO_LOCK="$LOCK5" RECLAIM_VARTMP_ROOTS="$F/vt-empty" RECLAIM_OTHER_MIN_MB=1 \
       RECLAIM_OS=Linux DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=0 bash "$F/bin/reclaim-disk.sh" 2>&1)"
cleanup_locks
check O1 present "$OI 2M, no live compiler or cargo-lock holder: safe to remove"
check O2 present "$BI 2M, LIVE BUILD"
check O3 present "outside this guard's clones"
n=$((n+1)); if [ -f "$OI/cache.bin" ] && [ -f "$BI/cache.bin" ]; then echo "PASS O4 (report only: neither incremental/ deleted on a non-dry run)"
else echo "FAIL O4 (an incremental/ outside the guard's clones was deleted)"; fail=1; fi

# K1-K4 (reclaim-disk-hardcoded-sampleproject-clones): the clone list follows the plan. floor-config `reclaim_clones`
# brings the samplecluster lane into the sweep; RECLAIM_CLONES overrides it; a malformed key falls back to sampleproject and
# the ELSEWHERE line names the source. RED on the guard with the hardcoded sampleproject list (K1, K2, K4).
KR="$F/rep-k"; mkdir -p "$KR" || exit 2
KENV=(HOME="$H3" NOSTROMO_REPORTS_DIR="$KR" RECLAIM_VARTMP_ROOTS="$F/vt-empty" RECLAIM_OS=Linux DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1)
echo '{"reclaim_clones": ["samplecluster"]}' > "$KR/floor-config.json"
OUT="$(env "${KENV[@]}" bash "$F/bin/reclaim-disk.sh" 2>&1)"
check K1 present "DRY would rm $OI"
OUT="$(env "${KENV[@]}" RECLAIM_CLONES="samplecluster2-wt" bash "$F/bin/reclaim-disk.sh" 2>&1)"
check K2 present "DRY would rm $BI"
check K3 absent "DRY would rm $OI"
echo '{"reclaim_clones": "samplecluster"}' > "$KR/floor-config.json"
OUT="$(env "${KENV[@]}" bash "$F/bin/reclaim-disk.sh" 2>&1)"
check K4 present "from default (sampleproject; set floor-config reclaim_clones)"

if [ "$fail" -ne 0 ]; then
  echo "--- guard output ---"; printf '%s\n' "$OUT" | sed "s#$F#<fixture>#g"
  echo "selftest: FAIL"; exit 1
fi
echo "selftest: PASS ($n/$n)"
exit 0
