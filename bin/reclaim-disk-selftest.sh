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

fail=0
check() {  # $1 = id, $2 = expect (present|absent), $3 = fixed string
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
if [ "$RC" -eq 0 ]; then echo "PASS A6 (exit 0 with a missing worktree dir)"
else echo "FAIL A6 (exit $RC)"; fail=1; fi

# B1/B2: a fixture cargo lock with one holder and one waiter (tick-disk-guard-blind-under-lock-queue).
LOCK="$F/cargo.lock"; : > "$LOCK"
PIDS=()
cleanup_locks() {  # kill each flock AND its sleep child: the child inherits the lock fd
  for p in "${PIDS[@]}"; do pkill -P "$p" 2>/dev/null; kill "$p" 2>/dev/null; done
}
trap 'cleanup_locks; rm -rf "$F"' EXIT
(cd "$F" && exec flock "$LOCK" sleep 60) >/dev/null 2>&1 & PIDS+=($!)          # holder, cwd outside any clone
sleep 0.5
(cd "$C" && exec flock "$LOCK" sleep 60) >/dev/null 2>&1 & PIDS+=($!)          # waiter, cwd in the clone
sleep 0.5
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B1 present "DRY would rm $C/backend/target/debug/incremental"
cleanup_locks; PIDS=(); sleep 0.3
(cd "$C" && exec flock "$LOCK" sleep 60) >/dev/null 2>&1 & PIDS+=($!)          # holder, cwd in the clone
sleep 0.5
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B2 absent "DRY would rm $C/backend/target/debug/incremental"
cleanup_locks; PIDS=(); sleep 0.3
# B3: a waiter whose cwd is outside the clone but whose command line names the clone keeps its
# target out of the whole-target sweep (panelwf7eb:C8).
(cd "$F" && exec flock "$LOCK" sleep 60) >/dev/null 2>&1 & PIDS+=($!)          # holder, outside any clone
sleep 0.5
(cd "$F" && exec flock "$LOCK" bash -c 'sleep 60' _ "$C/backend") >/dev/null 2>&1 & PIDS+=($!)  # waiter
sleep 0.5
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B3 present "sampleproject/backend/target(queued on the cargo lock)"
check B3b absent "DRY would rm $C/backend/target ("
cleanup_locks; PIDS=(); sleep 0.3
# B4: a HOLDER whose script sets CARGO_TARGET_DIR through a variable AFTER it starts (the build
# train's run-train.sh, the XO's re-run batches) and whose cwd is outside any clone. /proc/environ
# never shows that export, so only reading the script finds the target. 2026-09-24 18:45 the gentle
# phase removed a live build's incremental/ this way (st1845_high:reclaim-disk-live-build).
# It waits with the read builtin on a FIFO, so no child process carries the exported variable.
mkfifo "$F/holder.fifo"
printf 'T=%s/backend/target\nexport CARGO_BUILD_JOBS=2 CARGO_TARGET_DIR=$T\nread -r -t 60 _ <> %s/holder.fifo\n' "$C" "$F" > "$F/holder.sh"
LOCK4="$F/cargo4.lock"; : > "$LOCK4"   # its own lock: nothing left over from B1-B3 can hold it
(cd "$F" && exec flock "$LOCK4" bash "$F/holder.sh") >/dev/null 2>&1 & PIDS+=($!)   # holder, cwd outside any clone
sleep 0.5
OUT="$(HOME="$F" NOSTROMO_CARGO_LOCK="$LOCK4" DISK_WARN_PCT=1 DISK_RECOVER_PCT=2 DRY_RUN=1 bash "$F/bin/reclaim-disk.sh" 2>&1)"
check B4 absent "DRY would rm $C/backend/target/debug/incremental"
check B4b absent "sampleproject/backend/target(queued on the cargo lock)"   # holding, not waiting: the arm tests a HOLDER
cleanup_locks

if [ "$fail" -ne 0 ]; then
  echo "--- guard output ---"; printf '%s\n' "$OUT" | sed "s#$F#<fixture>#g"
  echo "selftest: FAIL"; exit 1
fi
echo "selftest: PASS (13/13)"
exit 0
