#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/nostromo-flagbridge-autodeploy.sh — OP-1: deploy the flagbridge binary when a
# commit touching flagbridge/ lands on origin/main. One poll = one deploy decision.
#
# WHY THIS EXISTS. The controller hand-built-and-installed nostromo-flagbridge four times
# in one session because merges sat unserved: the "deploy owner" pattern lapses whenever
# that pane is mid-build on something else. This removes the human from the loop for the
# common case (a merge that must be served), while keeping the two hard rules that make a
# deploy safe on this shared box.
#
# THE TWO HARD RULES, both structural here rather than remembered:
#
#   1. NEVER build from a stale checkout. Six clones share one install path
#      (/usr/local/bin/nostromo-flagbridge). On 2026-09-07 11:12 a deploy from a clone four
#      commits behind main installed a binary that POST-DATED the merge it was supposed to
#      carry while containing NONE of it, and the mtime check called it current. So this
#      builds in a DEDICATED worktree that it hard-resets to the exact origin/main SHA
#      before every build — the build source can never lag the thing it claims to deploy.
#
#   2. NEVER two builds at once (the OOM/CPU rule — parallel cargo across clones has OOM-
#      killed this session's own harness). Two locks: a non-blocking deploy lock so an
#      overlapping timer firing SKIPS rather than stacks, and the shared cargo lock so the
#      build never runs concurrently with any other clone's cargo. Build is LTO-off, niced,
#      -j capped.
#
# CONFIRMATION IS PART OF THE DEPLOY. After install+restart it runs check-deploy-current.sh,
# which asserts the newest origin/main flagbridge/viewer/ bytes are present in the INSTALLED
# BINARY and in the SERVED page over TLS. A deploy that does not confirm does not advance the
# state file, so the next poll retries rather than believing a lie.
#
# Idempotent: if origin/main has not advanced since the last SERVED sha, or the new range
# does not touch flagbridge/, it does nothing. Safe to run every couple of minutes.
#
# Modes:
#   (default)     one poll → deploy-if-needed. This is what the timer runs.
#   --dry-run     decide and print, but never build/install/restart. Safe to run anytime.
#   --status      print the current state (served sha, origin/main sha, drift) and exit.
#
# Env overrides (all have box-sensible defaults):
#   AD_WORKTREE   the dedicated build checkout            (default ~/.nostromo-flagbridge-deploy)
#   AD_STATE      last-served sha                         (default ~/.observer-term-review/flagbridge-autodeploy.state)
#   AD_LOG        append-only action log                  (default ~/.observer-term-review/flagbridge-autodeploy.log)
#   AD_LOCK       non-blocking deploy lock                (default /tmp/nostromo-flagbridge-autodeploy.lock)
#   AD_CARGO_LOCK shared cargo lock                       (default /tmp/nostromo-cargo.lock)
#   AD_BIN        install destination                     (default /usr/local/bin/nostromo-flagbridge)
#   AD_UNIT       systemd unit to restart                 (default nostromo-flagbridge.service)
#   AD_JOBS       cargo -j                                (default 4)
#   AD_CHECK      the confirm gate           (default the worktree's bin/check-deploy-current.sh)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# AD_SRCREPO lets the unit name a STABLE clone to create the worktree from, so the
# script works when installed at /usr/local/bin (where $HERE/.. is not a repo). Only used
# if the worktree must be (re)created; a live worktree needs no source repo.
SRC_REPO="${AD_SRCREPO:-$(cd "$HERE/.." 2>/dev/null && pwd || echo /home/reviewer/src/nostromo-observer)}"

AD_WORKTREE="${AD_WORKTREE:-$HOME/.nostromo-flagbridge-deploy}"
AD_STATE="${AD_STATE:-$HOME/.observer-term-review/flagbridge-autodeploy.state}"
AD_LOG="${AD_LOG:-$HOME/.observer-term-review/flagbridge-autodeploy.log}"
AD_LOCK="${AD_LOCK:-/tmp/nostromo-flagbridge-autodeploy.lock}"
AD_CARGO_LOCK="${AD_CARGO_LOCK:-/tmp/nostromo-cargo.lock}"
AD_BIN="${AD_BIN:-/usr/local/bin/nostromo-flagbridge}"
AD_UNIT="${AD_UNIT:-nostromo-flagbridge.service}"
AD_JOBS="${AD_JOBS:-4}"
AD_CHECK="${AD_CHECK:-$AD_WORKTREE/bin/check-deploy-current.sh}"
AD_CARGO_LOCK_WAIT="${AD_CARGO_LOCK_WAIT:-3600}"   # seconds to wait for the shared cargo lock
AD_HEARTBEAT="${AD_HEARTBEAT:-$HOME/.observer-term-review/flagbridge-autodeploy.heartbeat}"

MODE="deploy"
case "${1:-}" in
  --dry-run) MODE="dryrun" ;;
  --status)  MODE="status" ;;
  "" )       MODE="deploy" ;;
  * ) echo "usage: $0 [--dry-run | --status]" >&2; exit 2 ;;
esac

mkdir -p "$(dirname "$AD_STATE")" "$(dirname "$AD_LOG")"

log() {
  # Timestamped, appended, and echoed. The log is the record of what the machine did on
  # the operator's behalf; it never carries a secret (this deploy handles none).
  printf '%s  %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" | tee -a "$AD_LOG"
}
die() { log "FATAL: $*"; exit 1; }

# ---- the dedicated build checkout ------------------------------------------------
ensure_worktree() {
  if [ -d "$AD_WORKTREE/.git" ] || git -C "$AD_WORKTREE" rev-parse --git-dir >/dev/null 2>&1; then
    return 0
  fi
  log "creating dedicated deploy worktree at $AD_WORKTREE (from $SRC_REPO)"
  git -C "$SRC_REPO" fetch origin main --quiet || die "cannot fetch origin/main from $SRC_REPO"
  # --detach: the worktree is never on a branch, so it can be hard-reset to any SHA without
  # moving a branch anyone else uses. Isolated from $SRC_REPO's checked-out branch.
  git -C "$SRC_REPO" worktree add --detach "$AD_WORKTREE" origin/main \
    || die "git worktree add failed"
}

# ---- decide + (maybe) deploy -----------------------------------------------------
main_deploy() {
  ensure_worktree

  # Fetch, and read the rc DIRECTLY — a fetch that fails behind a pipe reports the pipe's
  # success, which is how a stale ref masquerades as current.
  git -C "$AD_WORKTREE" fetch origin main --quiet
  local frc=$?
  [ "$frc" -eq 0 ] || die "git fetch origin main exited $frc — cannot tell current from stale, refusing to deploy"

  local target last
  target="$(git -C "$AD_WORKTREE" rev-parse origin/main)" || die "cannot resolve origin/main"
  last="$(cat "$AD_STATE" 2>/dev/null || true)"

  if [ -n "$last" ] && [ "$last" = "$target" ]; then
    [ "$MODE" = "dryrun" ] && log "[dry-run] up to date: served=$target — nothing to do"
    return 0
  fi

  # Decide whether this advance is one we must serve.
  local reason=""
  if [ -z "$last" ]; then
    # First run, or state lost. Adopt reality: if the live console already serves current,
    # record and do nothing; only build if the confirm gate says the binary is behind.
    if FLAGBRIDGE_REPO="$AD_WORKTREE" "$AD_CHECK" >/dev/null 2>&1; then
      log "first run: live console already current at $target — adopting state, no build"
      [ "$MODE" = "deploy" ] && printf '%s\n' "$target" > "$AD_STATE"
      return 0
    fi
    reason="first run and the installed binary is behind origin/main"
  else
    # A range we can diff. Only flagbridge/ changes need a redeploy.
    local touched
    touched="$(git -C "$AD_WORKTREE" diff --name-only "$last" "$target" -- flagbridge/ 2>/dev/null)"
    if [ -z "$touched" ]; then
      log "origin/main advanced $last -> $target but nothing under flagbridge/ changed — advancing state, no build"
      [ "$MODE" = "deploy" ] && printf '%s\n' "$target" > "$AD_STATE"
      return 0
    fi
    reason="flagbridge/ changed in $last..$target ($(printf '%s\n' "$touched" | grep -c .) file(s))"
  fi

  if [ "$MODE" = "dryrun" ]; then
    log "[dry-run] WOULD DEPLOY $target — $reason"
    return 0
  fi

  log "DEPLOY START -> $target — $reason"

  # Build → install → confirm, IN A LOOP that re-checks origin/main and rebuilds if a
  # flagbridge/ merge landed while we were building. Without this, a merge that arrives
  # mid-build is served only on the NEXT 2-min poll, so the console can lag by a build's
  # worth of merges. Two guarantees the operator asked for:
  #   (1) the target is re-fetched + re-resolved IMMEDIATELY before the expensive build
  #       (under the cargo lock), so we never build a ref that went stale while queued; and
  #   (2) AFTER install, origin/main is re-checked — if it advanced under flagbridge/, we
  #       LOOP and rebuild, so the served bytes ALWAYS contain the newest merge.
  local MAX_LOOPS="${AD_MAX_LOOPS:-6}"
  local served="" iter=0 crc newtip built i rfrc
  while [ "$iter" -lt "$MAX_LOOPS" ]; do
    iter=$((iter + 1))

    # (1) Acquire the cargo lock (rule 2) and re-resolve origin/main UNDER it — the target
    # is whatever main is once we hold the lock, never a sha captured before the wait.
    exec 8>"$AD_CARGO_LOCK" || die "cannot open cargo lock $AD_CARGO_LOCK"
    if ! flock -w "$AD_CARGO_LOCK_WAIT" 8; then
      die "timed out (${AD_CARGO_LOCK_WAIT}s) waiting for the cargo lock — another build is holding it"
    fi
    git -C "$AD_WORKTREE" fetch origin main --quiet; rfrc=$?
    if [ "$rfrc" -ne 0 ]; then exec 8>&-; die "re-fetch under the lock exited $rfrc"; fi
    target="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
    if [ -n "$served" ] && [ "$served" = "$target" ]; then exec 8>&-; break; fi

    git -C "$AD_WORKTREE" reset --hard "$target" --quiet || { exec 8>&-; die "reset --hard $target failed"; }
    log "building $target (LTO off, -j$AD_JOBS; cargo lock held; pass $iter/$MAX_LOOPS) …"
    env CARGO_PROFILE_RELEASE_LTO=off nice -n 15       cargo build --release -j "$AD_JOBS"         --manifest-path "$AD_WORKTREE/flagbridge/Cargo.toml"         --bin nostromo-flagbridge >>"$AD_LOG" 2>&1
    local brc=$?
    exec 8>&-   # release the cargo lock — install/restart/confirm/re-fetch do not build
    [ "$brc" -eq 0 ] || die "cargo build exited $brc — NOT installing; the live binary is untouched"

    built="$AD_WORKTREE/flagbridge/target/release/nostromo-flagbridge"
    [ -x "$built" ] || die "build reported success but $built is missing"

    log "installing $built -> $AD_BIN"
    sudo -n install -m 0755 "$built" "$AD_BIN" || die "install to $AD_BIN failed (sudo?)"
    log "restarting $AD_UNIT"
    sudo -n systemctl restart "$AD_UNIT" || die "systemctl restart $AD_UNIT failed"
    for i in $(seq 1 20); do systemctl is-active --quiet "$AD_UNIT" && break; sleep 0.5; done
    systemctl is-active --quiet "$AD_UNIT" || die "$AD_UNIT did not return to active after restart"

    # CONFIRM: the gate asserts the newest origin/main flagbridge/viewer/ bytes are in the
    # INSTALLED BINARY and the SERVED page over TLS.
    log "confirming with check-deploy-current.sh …"
    FLAGBRIDGE_REPO="$AD_WORKTREE" "$AD_CHECK" >>"$AD_LOG" 2>&1
    crc=$?

    # (2) Did origin/main advance under flagbridge/ during build+install+confirm?
    git -C "$AD_WORKTREE" fetch origin main --quiet
    newtip="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
    local fb_advanced=""
    if [ "$newtip" != "$target" ]; then
      fb_advanced="$(git -C "$AD_WORKTREE" diff --name-only "$target" "$newtip" -- flagbridge/ 2>/dev/null)"
    fi

    if [ "$crc" -eq 0 ]; then
      served="$target"
      log "CONFIRMED served $target (pass $iter)"
      if [ "$newtip" = "$target" ]; then break; fi
      if [ -n "$fb_advanced" ]; then
        log "origin/main advanced $target -> $newtip under flagbridge/ during the deploy — looping to serve the newest"
        continue
      fi
      log "origin/main advanced $target -> $newtip but NOT under flagbridge/ — $target is current"
      served="$newtip"; break
    else
      # Confirm did not pass. If main moved past our sha under flagbridge/ mid-build, that
      # explains it — loop and build the newest. Otherwise the served bytes genuinely lack
      # what we built: a real failure, retried on the next poll.
      if [ -n "$fb_advanced" ]; then
        log "confirm did not pass for $target, but origin/main advanced to $newtip under flagbridge/ during the build — looping to build the newest"
        continue
      fi
      die "check-deploy-current exit $crc for $target and origin/main did NOT advance — the served bytes do not contain $target (a real deploy failure); state NOT advanced, next poll retries"
    fi
  done

  if [ -z "$served" ]; then
    die "completed $MAX_LOOPS build passes with no confirmed serve — origin/main is churning faster than a build finishes; the next poll continues catching up"
  fi
  # If we exhausted the passes while still behind, record what we DID serve and let the
  # 2-min poll finish the catch-up rather than looping unbounded.
  git -C "$AD_WORKTREE" fetch origin main --quiet
  newtip="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
  if [ "$newtip" != "$served" ] && [ -n "$(git -C "$AD_WORKTREE" diff --name-only "$served" "$newtip" -- flagbridge/ 2>/dev/null)" ]; then
    log "WARNING: served $served but origin/main is already $newtip (flagbridge/) after $MAX_LOOPS passes — the next poll will catch up"
  fi
  printf '%s\n' "$served" > "$AD_STATE"   # state advances ONLY to a CONFIRMED serve
  log "DEPLOY DONE -> $served (after $iter build pass(es))"
}

main_status() {
  ensure_worktree
  git -C "$AD_WORKTREE" fetch origin main --quiet 2>/dev/null
  local target last
  target="$(git -C "$AD_WORKTREE" rev-parse origin/main 2>/dev/null || echo unknown)"
  last="$(cat "$AD_STATE" 2>/dev/null || echo '<none>')"
  echo "origin/main    : $target"
  echo "last served    : $last"
  echo "in sync        : $([ "$last" = "$target" ] && echo yes || echo NO)"
  echo "installed bin  : $AD_BIN ($(stat -c '%y' "$AD_BIN" 2>/dev/null || echo missing))"
  echo "worktree       : $AD_WORKTREE"
  echo "log            : $AD_LOG"
}

case "$MODE" in
  # Read-only modes never mutate state and must not be blocked by a live deploy — so they
  # do NOT take the exclusive deploy lock.
  status) main_status ;;
  dryrun) main_deploy ;;
  *)
    # Liveness: record that the timer fired and invoked us, BEFORE the lock — so even a
    # run that skips (a build already in progress) proves the timer is alive. The I19
    # instrument reads this file's mtime; a stale mtime means the timer stopped firing.
    : > "$AD_HEARTBEAT" 2>/dev/null || true
    # Serialize (rule 2, first half): a non-blocking deploy lock. An overlapping timer
    # firing SKIPS rather than stacking a second build behind the first.
    exec 9>"$AD_LOCK" || die "cannot open lock $AD_LOCK"
    if ! flock -n 9; then
      log "another autodeploy run holds $AD_LOCK — skipping this poll"
      exit 0
    fi
    main_deploy
    ;;
esac
