#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# bin/nostromo-flagbridge-autodeploy.sh — OP-1: deploy the flagbridge CONSOLE and the Flag XO
# DRIVER when a commit that changes them lands on origin/main. One poll = one deploy decision
# per component.
#
# WHY THIS EXISTS. The controller hand-built-and-installed nostromo-flagbridge four times in
# one session because merges sat unserved: the "deploy owner" pattern lapses whenever that pane
# is mid-build on something else. This removes the human from the loop for the common case (a
# merge that must be served), while keeping the two hard rules that make a deploy safe here.
#
# TWO COMPONENTS, ONE POLL (added 2026-09-07). The console (nostromo-flagbridge, serves the
# LCARS page on :8930) and the Flag XO driver (nostromo-flagxo, the headless session that POSTs
# the beat + the raw event stream the console re-exposes at /api/flagxo/events) are separate
# binaries and separate systemd units, built from the SAME flagbridge crate. Before this, only
# the console was auto-deployed, so a driver-source merge (e.g. #539, which taught the driver to
# emit recent_events) left the running driver stale and /api/flagxo/events dark at count:0 even
# though the console that reads it was current. Each poll now evaluates BOTH components against
# their OWN trigger paths and OWN state file; either can deploy without the other, and both
# builds share the single cargo lock so they never run concurrently (the OOM/CPU rule).
#
# THE TWO HARD RULES, both structural here rather than remembered:
#
#   1. NEVER build from a stale checkout. Six clones share the install paths in /usr/local/bin.
#      A deploy from a clone behind main can install a binary that POST-DATES the merge it is
#      supposed to carry while containing NONE of it, and an mtime check calls it current. So
#      this builds in a DEDICATED worktree that it hard-resets to the exact origin/main SHA
#      before every build — the build source can never lag the thing it claims to deploy.
#
#   2. NEVER two builds at once (the OOM/CPU rule — parallel cargo across clones has OOM-killed
#      this session's own harness). Two locks: a non-blocking deploy lock so an overlapping
#      timer firing SKIPS rather than stacks, and the shared cargo lock so a build never runs
#      concurrently with any other clone's cargo (or the sibling component's build). LTO-off,
#      niced, -j capped.
#
# CONFIRMATION IS PART OF THE DEPLOY. After install+restart each component runs its confirm gate:
#   console: check-deploy-current.sh — the newest origin/main flagbridge/viewer/ bytes are in
#            the INSTALLED BINARY and in the SERVED TLS page.
#   driver : check-flagxo-driver-current.sh — the RUNNING service process is executing the
#            freshly-installed binary (sha of /proc/<pid>/exe == installed == just-built).
# A component's state file advances ONLY to a CONFIRMED serve, so the next poll retries a
# failure rather than believing a lie.
#
# Idempotent: if a component's state == origin/main, or the new range does not touch that
# component's trigger paths, it does nothing for that component. Safe to run every couple of min.
#
# Modes:
#   (default)     one poll → deploy-if-needed for BOTH components. This is what the timer runs.
#   --dry-run     decide and print for both, but never build/install/restart.
#   --status      print current state (served shas, origin/main, drift) for both and exit.
#
# Env overrides (all have box-sensible defaults):
#   AD_WORKTREE        the dedicated build checkout        (default ~/.nostromo-flagbridge-deploy)
#   AD_STATE           console last-served sha             (default ~/.observer-term-review/flagbridge-autodeploy.state)
#   AD_STATE_FLAGXO    driver  last-served sha             (default ~/.observer-term-review/flagbridge-autodeploy.flagxo.state)
#   AD_LOG             append-only action log              (default ~/.observer-term-review/flagbridge-autodeploy.log)
#   AD_LOCK            non-blocking deploy lock            (default /tmp/nostromo-flagbridge-autodeploy.lock)
#   AD_CARGO_LOCK      shared cargo lock                   (default /tmp/nostromo-cargo.lock)
#   AD_BIN             console install destination         (default /usr/local/bin/nostromo-flagbridge)
#   AD_BIN_FLAGXO      driver  install destination         (default /usr/local/bin/nostromo-flagxo)
#   AD_UNIT            console systemd unit                (default nostromo-flagbridge.service)
#   AD_UNIT_FLAGXO     driver  systemd unit                (default nostromo-flagxo.service)
#   AD_JOBS            cargo -j                            (default 4)
#   AD_CHECK           console confirm gate     (default the worktree's bin/check-deploy-current.sh)
#   AD_CHECK_FLAGXO    driver  confirm gate     (default the worktree's bin/check-flagxo-driver-current.sh)

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# AD_SRCREPO lets the unit name a STABLE clone to create the worktree from, so the script works
# when installed at /usr/local/bin (where $HERE/.. is not a repo). Only used if the worktree
# must be (re)created; a live worktree needs no source repo.
SRC_REPO="${AD_SRCREPO:-$(cd "$HERE/.." 2>/dev/null && pwd || echo /home/reviewer/src/nostromo-observer)}"

AD_WORKTREE="${AD_WORKTREE:-$HOME/.nostromo-flagbridge-deploy}"
AD_STATE="${AD_STATE:-$HOME/.observer-term-review/flagbridge-autodeploy.state}"
AD_STATE_FLAGXO="${AD_STATE_FLAGXO:-$HOME/.observer-term-review/flagbridge-autodeploy.flagxo.state}"
AD_LOG="${AD_LOG:-$HOME/.observer-term-review/flagbridge-autodeploy.log}"
AD_LOCK="${AD_LOCK:-/tmp/nostromo-flagbridge-autodeploy.lock}"
AD_CARGO_LOCK="${AD_CARGO_LOCK:-/tmp/nostromo-cargo.lock}"
AD_BIN="${AD_BIN:-/usr/local/bin/nostromo-flagbridge}"
AD_BIN_FLAGXO="${AD_BIN_FLAGXO:-/usr/local/bin/nostromo-flagxo}"
AD_UNIT="${AD_UNIT:-nostromo-flagbridge.service}"
AD_UNIT_FLAGXO="${AD_UNIT_FLAGXO:-nostromo-flagxo.service}"
AD_JOBS="${AD_JOBS:-4}"
AD_CHECK="${AD_CHECK:-$AD_WORKTREE/bin/check-deploy-current.sh}"
AD_CHECK_FLAGXO="${AD_CHECK_FLAGXO:-$AD_WORKTREE/bin/check-flagxo-driver-current.sh}"
AD_CARGO_LOCK_WAIT="${AD_CARGO_LOCK_WAIT:-3600}"   # seconds to wait for the shared cargo lock
AD_HEARTBEAT="${AD_HEARTBEAT:-$HOME/.observer-term-review/flagbridge-autodeploy.heartbeat}"

# The DRIVER's trigger paths — the source whose change alters the nostromo-flagxo binary's
# behaviour. The bin links flagbridge::flagxo + flagbridge::model + the nostromo-headless path
# dep, and a Cargo manifest/lock change can move any dep. KEEP THIS IN SYNC with the same list
# in bin/nostromo-instrument-flagbridge-autodeploy-live.py (I22 signal 4). Over-triggering (a
# redundant driver rebuild) is safe and cheap under the warm target; under-triggering ships a
# stale driver, which is the whole failure this closes.
FLAGXO_TRIGGER=(
  nostromo-headless/
  flagbridge/src/flagxo/
  flagbridge/flagxo-home/
  flagbridge/src/model.rs
  flagbridge/Cargo.toml
  flagbridge/Cargo.lock
)
# The CONSOLE's trigger is unchanged from the proven single-component behaviour: any flagbridge/
# change. (flagxo/*.rs sits under flagbridge/ too, so a driver-source change still rebuilds the
# console as it always did — harmless; the console just carries the new lib bytes.)
CONSOLE_TRIGGER=( flagbridge/ )

MODE="deploy"
case "${1:-}" in
  --dry-run) MODE="dryrun" ;;
  --status)  MODE="status" ;;
  "" )       MODE="deploy" ;;
  * ) echo "usage: $0 [--dry-run | --status]" >&2; exit 2 ;;
esac

mkdir -p "$(dirname "$AD_STATE")" "$(dirname "$AD_LOG")"

log() {
  # Timestamped, appended, and echoed. The log is the record of what the machine did on the
  # operator's behalf; it never carries a secret (this deploy handles none).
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
  git -C "$SRC_REPO" worktree add --detach "$AD_WORKTREE" origin/main \
    || die "git worktree add failed"
}

# ---- confirm gates (component-specific; run AFTER install+restart) ----------------
confirm_console() { FLAGBRIDGE_REPO="$AD_WORKTREE" "$AD_CHECK"; }
# FLAGXO_BUILT is exported by the deploy loop so the driver confirm can assert installed==built.
confirm_flagxo()  { FLAGXO_BIN="$AD_BIN_FLAGXO" FLAGXO_UNIT="$AD_UNIT_FLAGXO" "$AD_CHECK_FLAGXO"; }

# ---- deploy ONE component --------------------------------------------------------
# Caller sets these globals before calling:
#   C_NAME C_BINNAME C_INSTALL C_UNIT C_STATE C_CONFIRM_FN C_FIRSTRUN_ADOPT   (scalars)
#   C_TRIGGER   (array of pathspecs)
# Returns 0 on "current or successfully served", 1 on a real failure (logged; the poll's overall
# exit reflects it, and the next poll retries — the sibling component still gets its turn).
deploy_component() {
  local target last reason touched
  git -C "$AD_WORKTREE" fetch origin main --quiet || { log "[$C_NAME] git fetch origin main failed — skipping this component"; return 1; }
  target="$(git -C "$AD_WORKTREE" rev-parse origin/main)" || { log "[$C_NAME] cannot resolve origin/main"; return 1; }
  last="$(cat "$C_STATE" 2>/dev/null || true)"

  if [ -n "$last" ] && [ "$last" = "$target" ]; then
    [ "$MODE" = "dryrun" ] && log "[dry-run][$C_NAME] up to date: served=$target — nothing to do"
    return 0
  fi

  if [ -z "$last" ]; then
    # First run, or state lost. A component whose confirm gate is a genuine currency oracle
    # (console: check-deploy-current) may ADOPT reality without building when already current.
    # A component whose confirm only proves running==installed (driver) CANNOT tell current
    # from stale without building, so it builds to be safe.
    if [ "${C_FIRSTRUN_ADOPT:-1}" = "1" ] && "$C_CONFIRM_FN" >/dev/null 2>&1; then
      log "[$C_NAME] first run: live already current at $target — adopting state, no build"
      [ "$MODE" = "deploy" ] && printf '%s\n' "$target" > "$C_STATE"
      return 0
    fi
    reason="first run (no state) — building to guarantee $C_NAME currency"
  else
    touched="$(git -C "$AD_WORKTREE" diff --name-only "$last" "$target" -- "${C_TRIGGER[@]}" 2>/dev/null)"
    if [ -z "$touched" ]; then
      log "[$C_NAME] origin/main advanced $last -> $target but no $C_NAME trigger paths changed — advancing state, no build"
      [ "$MODE" = "deploy" ] && printf '%s\n' "$target" > "$C_STATE"
      return 0
    fi
    reason="$C_NAME trigger changed in $last..$target ($(printf '%s\n' "$touched" | grep -c .) file(s))"
  fi

  if [ "$MODE" = "dryrun" ]; then
    log "[dry-run][$C_NAME] WOULD DEPLOY $target — $reason"
    return 0
  fi

  log "[$C_NAME] DEPLOY START -> $target — $reason"

  # Build → install → confirm, IN A LOOP that re-checks origin/main and rebuilds if a trigger
  # merge landed while we were building (same two guarantees the console has always had):
  #   (1) target is re-fetched + re-resolved IMMEDIATELY before the build, UNDER the cargo lock,
  #       so we never build a ref that went stale while queued; and
  #   (2) AFTER install, origin/main is re-checked — if it advanced under this component's
  #       trigger, LOOP and rebuild, so the served bytes ALWAYS contain the newest merge.
  local MAX_LOOPS="${AD_MAX_LOOPS:-6}"
  local served="" iter=0 crc newtip built i rfrc brc adv
  while [ "$iter" -lt "$MAX_LOOPS" ]; do
    iter=$((iter + 1))

    # (1) Acquire the cargo lock (rule 2) and re-resolve origin/main UNDER it.
    exec 8>"$AD_CARGO_LOCK" || { log "[$C_NAME] cannot open cargo lock $AD_CARGO_LOCK"; return 1; }
    if ! flock -w "$AD_CARGO_LOCK_WAIT" 8; then
      exec 8>&-; log "[$C_NAME] timed out (${AD_CARGO_LOCK_WAIT}s) on the cargo lock — another build holds it"; return 1
    fi
    git -C "$AD_WORKTREE" fetch origin main --quiet; rfrc=$?
    if [ "$rfrc" -ne 0 ]; then exec 8>&-; log "[$C_NAME] re-fetch under the lock exited $rfrc"; return 1; fi
    target="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
    if [ -n "$served" ] && [ "$served" = "$target" ]; then exec 8>&-; break; fi

    git -C "$AD_WORKTREE" reset --hard "$target" --quiet || { exec 8>&-; log "[$C_NAME] reset --hard $target failed"; return 1; }
    log "[$C_NAME] building $target (--bin $C_BINNAME, LTO off, -j$AD_JOBS; cargo lock held; pass $iter/$MAX_LOOPS) …"
    env CARGO_PROFILE_RELEASE_LTO=off nice -n 15 \
      cargo build --release -j "$AD_JOBS" \
        --manifest-path "$AD_WORKTREE/flagbridge/Cargo.toml" \
        --bin "$C_BINNAME" >>"$AD_LOG" 2>&1
    brc=$?
    exec 8>&-   # release the cargo lock — install/restart/confirm/re-fetch do not build
    [ "$brc" -eq 0 ] || { log "[$C_NAME] cargo build exited $brc — NOT installing; the live binary is untouched"; return 1; }

    built="$AD_WORKTREE/flagbridge/target/release/$C_BINNAME"
    [ -x "$built" ] || { log "[$C_NAME] build reported success but $built is missing"; return 1; }

    log "[$C_NAME] installing $built -> $C_INSTALL"
    sudo -n install -m 0755 "$built" "$C_INSTALL" || { log "[$C_NAME] install to $C_INSTALL failed (sudo?)"; return 1; }
    log "[$C_NAME] restarting $C_UNIT"
    sudo -n systemctl restart "$C_UNIT" || { log "[$C_NAME] systemctl restart $C_UNIT failed"; return 1; }
    for i in $(seq 1 20); do systemctl is-active --quiet "$C_UNIT" && break; sleep 0.5; done
    systemctl is-active --quiet "$C_UNIT" || { log "[$C_NAME] $C_UNIT did not return to active after restart"; return 1; }

    log "[$C_NAME] confirming …"
    FLAGXO_BUILT="$built" "$C_CONFIRM_FN" >>"$AD_LOG" 2>&1
    crc=$?

    # (2) Did origin/main advance under THIS component's trigger during build+install+confirm?
    git -C "$AD_WORKTREE" fetch origin main --quiet
    newtip="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
    adv=""
    if [ "$newtip" != "$target" ]; then
      adv="$(git -C "$AD_WORKTREE" diff --name-only "$target" "$newtip" -- "${C_TRIGGER[@]}" 2>/dev/null)"
    fi

    if [ "$crc" -eq 0 ]; then
      served="$target"
      log "[$C_NAME] CONFIRMED served $target (pass $iter)"
      if [ "$newtip" = "$target" ]; then break; fi
      if [ -n "$adv" ]; then
        log "[$C_NAME] origin/main advanced $target -> $newtip under the trigger during the deploy — looping to serve the newest"
        continue
      fi
      log "[$C_NAME] origin/main advanced $target -> $newtip but NOT under the trigger — $target is current"
      served="$newtip"; break
    else
      if [ -n "$adv" ]; then
        log "[$C_NAME] confirm did not pass for $target, but origin/main advanced to $newtip under the trigger during the build — looping to build the newest"
        continue
      fi
      log "[$C_NAME] confirm exit $crc for $target and origin/main did NOT advance — the served bytes do not contain $target (a real deploy failure); state NOT advanced, next poll retries"
      return 1
    fi
  done

  if [ -z "$served" ]; then
    log "[$C_NAME] completed $MAX_LOOPS build passes with no confirmed serve — origin/main is churning faster than a build finishes; the next poll continues catching up"
    return 1
  fi
  git -C "$AD_WORKTREE" fetch origin main --quiet
  newtip="$(git -C "$AD_WORKTREE" rev-parse origin/main)"
  if [ "$newtip" != "$served" ] && [ -n "$(git -C "$AD_WORKTREE" diff --name-only "$served" "$newtip" -- "${C_TRIGGER[@]}" 2>/dev/null)" ]; then
    log "[$C_NAME] WARNING: served $served but origin/main is already $newtip (trigger) after $MAX_LOOPS passes — the next poll will catch up"
  fi
  printf '%s\n' "$served" > "$C_STATE"   # state advances ONLY to a CONFIRMED serve
  log "[$C_NAME] DEPLOY DONE -> $served (after $iter build pass(es))"
  return 0
}

# ---- one poll: both components ---------------------------------------------------
main_deploy() {
  ensure_worktree
  # A single fetch up front so both components diff against the same freshly-fetched ref; each
  # re-fetches under the cargo lock before its own build regardless (guarantee (1)).
  git -C "$AD_WORKTREE" fetch origin main --quiet
  local frc=$?
  [ "$frc" -eq 0 ] || die "git fetch origin main exited $frc — cannot tell current from stale, refusing to deploy"

  local rc=0

  # CONSOLE — unchanged trigger/behaviour; its confirm is a genuine currency oracle so it may
  # adopt-without-build on first run.
  C_NAME="console"; C_BINNAME="nostromo-flagbridge"; C_INSTALL="$AD_BIN"; C_UNIT="$AD_UNIT"
  C_STATE="$AD_STATE"; C_CONFIRM_FN="confirm_console"; C_FIRSTRUN_ADOPT=1
  C_TRIGGER=( "${CONSOLE_TRIGGER[@]}" )
  deploy_component || rc=1

  # FLAG XO DRIVER — new. Its confirm only proves running==installed, so first-run builds to be
  # safe (C_FIRSTRUN_ADOPT=0).
  C_NAME="flagxo"; C_BINNAME="nostromo-flagxo"; C_INSTALL="$AD_BIN_FLAGXO"; C_UNIT="$AD_UNIT_FLAGXO"
  C_STATE="$AD_STATE_FLAGXO"; C_CONFIRM_FN="confirm_flagxo"; C_FIRSTRUN_ADOPT=0
  C_TRIGGER=( "${FLAGXO_TRIGGER[@]}" )
  deploy_component || rc=1

  return $rc
}

main_status() {
  ensure_worktree
  git -C "$AD_WORKTREE" fetch origin main --quiet 2>/dev/null
  local target cons flagxo
  target="$(git -C "$AD_WORKTREE" rev-parse origin/main 2>/dev/null || echo unknown)"
  cons="$(cat "$AD_STATE" 2>/dev/null || echo '<none>')"
  flagxo="$(cat "$AD_STATE_FLAGXO" 2>/dev/null || echo '<none>')"
  echo "origin/main       : $target"
  echo "console served    : $cons   (in sync: $([ "$cons" = "$target" ] && echo yes || echo NO))"
  echo "flagxo  served    : $flagxo   (in sync: $([ "$flagxo" = "$target" ] && echo yes || echo NO))"
  echo "console bin       : $AD_BIN ($(stat -c '%y' "$AD_BIN" 2>/dev/null || echo missing))"
  echo "flagxo  bin       : $AD_BIN_FLAGXO ($(stat -c '%y' "$AD_BIN_FLAGXO" 2>/dev/null || echo missing))"
  echo "worktree          : $AD_WORKTREE"
  echo "log               : $AD_LOG"
}

case "$MODE" in
  # Read-only modes never mutate state and must not be blocked by a live deploy — so they do
  # NOT take the exclusive deploy lock.
  status) main_status ;;
  dryrun) main_deploy ;;
  *)
    # Liveness: record that the timer fired and invoked us, BEFORE the lock — so even a run that
    # skips (a build already in progress) proves the timer is alive. The I22 instrument reads
    # this file's mtime; a stale mtime means the timer stopped firing.
    : > "$AD_HEARTBEAT" 2>/dev/null || true
    # Serialize (rule 2, first half): a non-blocking deploy lock. An overlapping timer firing
    # SKIPS rather than stacking a second build behind the first.
    exec 9>"$AD_LOCK" || die "cannot open lock $AD_LOCK"
    if ! flock -n 9; then
      log "another autodeploy run holds $AD_LOCK — skipping this poll"
      exit 0
    fi
    main_deploy
    ;;
esac
