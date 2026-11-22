#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reclaim-disk.sh — tick Step-0 disk guard for the NOSTROMO worker fleet.
#
# The fleet clones' Rust `target/` dirs balloon during parallel builds
# (observed 2026-08-05: ~205 GB accumulated → the data volume hit 100% and the
# whole fleet — including the controller's own Bash tool — ENOSPC-wedged, unable
# even to write a task-output file). This guard runs every /tick: it checks the
# data volume and, at/above a threshold, reclaims space by deleting regeneratable
# `target/` dirs — LARGEST first, stopping as soon as usage drops back under the
# warn line — so it frees only as much as needed and interrupts the fewest
# in-flight builds. `target/` is always regeneratable (the next build recompiles
# cold); nothing else is ever touched.
#
# ~/.Trash is SURFACED, never auto-emptied (it is user data) — per the global
# disk-hygiene rule: on macOS, Finder routes deletes there and it can hide
# hundreds of GB that `du -h -d 2 ~` scans miss entirely.
#
# Thresholds (env-tunable): DISK_WARN_PCT (default 85), DISK_RECOVER_PCT (90).
# DRY_RUN=1 previews without deleting. Exit 0 ALWAYS (fire-and-forget; never
# blocks the tick). On Linux, cargo targets under /var/tmp are REPORTED, never
# deleted (RECLAIM_VARTMP_ROOTS, default /var/tmp; RECLAIM_VARTMP_MIN_MB, 1024;
# RECLAIM_OS overrides `uname -s` for the selftest).
set -uo pipefail

# Source the repo .env so DISK_WARN_PCT / DISK_RECOVER_PCT overrides take effect regardless of caller.
# The tick invokes this bare (no env export), so without this the .env thresholds were INERT — the
# guard kept firing at the default 90% and wiped in-flight builds mid-compile (guard-vs-build
# oscillation). Fixed 2026-08-06. Harmless if .env is absent.
_ENV="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)/.env"
[ -f "$_ENV" ] && { set -a; . "$_ENV" 2>/dev/null || true; set +a; }

WARN_PCT="${DISK_WARN_PCT:-85}"
RECOVER_PCT="${DISK_RECOVER_PCT:-90}"
DRY="${DRY_RUN:-0}"
# ALL SIX clones — sampleproject through sampleproject6. sampleproject6 was MISSED until
# 2026-08-14: it is not a live fleet pane, so its `backend/target` grew to 24 GB
# and the guard never touched it, then reported "pressure is ELSEWHERE" while a
# reclaimable 24 GB sat right there. Keep this list == every ~/src/sampleproject* clone.
#
# THE CLONE LIST FOLLOWS THE PLAN (reclaim-disk-hardcoded-sampleproject-clones, 8 filings 12-22 Nov): on the samplecluster
# fleet the hardcoded sampleproject list made the guard report "pressure is ELSEWHERE" at 90% and clean nothing.
# Order: RECLAIM_CLONES (space- or colon-separated ~/src names), else `reclaim_clones` (a list of names) in
# reports/orchestrator/floor-config.json (NOSTROMO_REPORTS_DIR overrides the dir), else the sampleproject list.
# The guard prints which source it used. Set the key when a new plan's lanes start.
_CFG="${NOSTROMO_REPORTS_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")/.." 2>/dev/null && pwd)/reports/orchestrator}/floor-config.json"
_RC="${RECLAIM_CLONES:-}"
if [ -n "$_RC" ]; then
  read -r -a CLONES <<< "${_RC//:/ }"; CLONES_FROM="RECLAIM_CLONES"
elif _CFG_CLONES="$(python3 -c 'import json,sys; v=json.load(open(sys.argv[1])).get("reclaim_clones"); assert isinstance(v,list) and v and all(isinstance(x,str) and x and "/" not in x for x in v); print(" ".join(v))' "$_CFG" 2>/dev/null)" && [ -n "$_CFG_CLONES" ]; then
  read -r -a CLONES <<< "$_CFG_CLONES"; CLONES_FROM="floor-config reclaim_clones"
else
  CLONES=(sampleproject sampleproject2 sampleproject3 sampleproject4 sampleproject5 sampleproject6); CLONES_FROM="default (sampleproject; set floor-config reclaim_clones)"
fi

# SKIP LIST. RECLAIM_SKIP_DIRS (space- or colon-separated clone names or paths) protects a
# checkout from the whole-target sweep below, e.g. a clone mid-rehearsal whose build must not
# go cold.
#
# The sweep used to skip every clone that was the cwd of ANY process (ACTIVE-CLONE PROTECTION,
# 2026-09-20). With a headless worker in every clone that meant every clone, so the sweep could
# never act: on 2026-09-24 / reached 97% while two 22-26 GB clone targets had no compiler using
# them, and the XO removed them by hand. A live worker is not a live build, so the sweep now
# skips a target only when a live compiler uses it (target_build_busy, below), an executable
# under it is running, or its checkout is skip-listed. Removing an idle target costs a cold
# rebuild, never lost work, and it only happens at >= RECOVER_PCT after the gentle phase.
_RSD="${RECLAIM_SKIP_DIRS:-}"           # set -u safe: RECLAIM_SKIP_DIRS is usually unset
_SKIP_ENV=" ${_RSD//:/ } "
skip_listed() {  # $1 = checkout path; true if RECLAIM_SKIP_DIRS names it (by path or basename)
  local cdir="$1" base; base="$(basename "$cdir")"
  case "$_SKIP_ENV" in *" $cdir "*|*" $base "*) return 0;; esac
  return 1
}

used_pct() { df -h "$HOME" | awk 'NR==2{gsub("%","",$5); print $5}'; }
avail()    { df -h "$HOME" | awk 'NR==2{print $4}'; }

U=$(used_pct)
[ -z "$U" ] && { echo "reclaim-disk: could not read df for \$HOME; skipping"; exit 0; }

# Healthy — stay silent so a clean tick prints nothing.
[ "$U" -lt "$WARN_PCT" ] && exit 0

TRASH=$(du -sh "$HOME/.Trash" 2>/dev/null | awk '{print $1}')

# WARN band: pressure building, not yet at the recover line. Alert only.
if [ "$U" -lt "$RECOVER_PCT" ]; then
  echo "reclaim-disk: WARN ${U}% used (avail $(avail)); ~/.Trash=${TRASH:-0}; no clean yet (recover at ${RECOVER_PCT}%)"
  exit 0
fi

echo "reclaim-disk: RECOVER ${U}% used (avail $(avail)) >= ${RECOVER_PCT}% — reclaiming rust target/ (regeneratable; in-flight builds on cleaned clones re-run cold)"

# GENTLE PHASE FIRST (2026-09-24). With a worker pane in every clone, every clone is ACTIVE
# (its worker's cwd), so the whole-target sweep below skips them all and the guard reclaimed
# NOTHING: / hit 100% at 01:26 and 98% at 03:31 and both were reclaimed by hand. A live WORKER
# is not a live BUILD, though, and most of the space is compiler cache that regenerates
# without recompiling dependencies: target/{debug,release}/incremental (~40% of a target;
# 58 GB across three clones at 03:34). So before the sweep, and for EVERY clone including
# active ones, delete incremental/ in any target dir no live compiler is using, largest first,
# stopping once back under WARN. Then, only if still over, stale test binaries (>100 MB,
# untouched for STALE_BIN_MIN minutes, not executing). The whole-target sweep of idle clones
# stays as the last resort.
#
# STALE_BIN_MIN defaults to 10 (was a fixed 120). A debug integration-test binary here is
# 1-2 GB, and on 2026-09-24 three active targets held ~100 GB of them. A 2 h age floor spared
# nearly all of them while the disk climbed ~3 GB/min, so the guard could not keep up. The age
# floor is not what protects a live run: target_build_busy() skips any target a live
# cargo/rustc is using, which covers a `cargo test` between building and running its
# binaries, and an executing binary is skipped by name. A deleted test binary costs a relink on
# its next run, not a recompile.
#
# A target dir is BUILD-BUSY when a live cargo / rustc / clippy-driver / rustdoc names it in
# CARGO_TARGET_DIR, or has no CARGO_TARGET_DIR and its cwd under the clone; or when a process
# holding or waiting on the fleet cargo lock has its cwd under the clone (see below). (A rustc compiling a
# dependency runs with its cwd in ~/.cargo/registry, so the parent cargo's cwd is what
# identifies the clone.) Deleting incremental/ under a live compile could break it; under an
# idle compiler it only makes the next build slower.
#
# A lane that is only WAITING for the lock is not building (escalation
# tick-disk-guard-blind-under-lock-queue, 2026-09-24): with ~10 jobs queued, every target counted as
# busy and at 91% the guard freed nothing, while one lane compiled. So the lock's WAITERS (the "->"
# lines for its inode in /proc/locks) go to _LOCK_QUEUED instead: the gentle phase may clear their
# incremental/ and stale test binaries (the next build relinks or recompiles only the crate), and
# the whole-target sweep still skips them. The HOLDER and its children stay build-busy.
_LOCK_FILE="${NOSTROMO_CARGO_LOCK:-/tmp/nostromo-cargo.lock}"
# The CARGO_TARGET_DIR a lock-holding or lock-waiting SCRIPT will build into. /proc/<pid>/environ is
# the environment at exec, so a script that runs `export CARGO_TARGET_DIR=...` AFTER it starts (the
# build train's run-train.sh, the XO's re-run batches) shows none there, and its cwd is usually a log
# or scratch dir. 2026-09-24 18:45: the gentle phase removed sampleproject6's incremental/ while the XO's
# re-run batch held the lock and compiled into it (its build failed "failed to move dependency
# graph"). So read every script file named in the process's command line and resolve simple
# NAME=/abs assignments (with $NAME / ${NAME} expansion) to the CARGO_TARGET_DIR value it sets.
_script_targets() {  # $1 = pid; prints absolute CARGO_TARGET_DIR values its scripts assign
  tr '\0' '\n' 2>/dev/null < "/proc/$1/cmdline" | while IFS= read -r _a; do
    case "$_a" in /*|./*|*.sh) ;; *) continue;; esac
    case "$_a" in /*) _f="$_a";; *) _f="$(readlink "/proc/$1/cwd" 2>/dev/null)/$_a";; esac
    [ -f "$_f" ] && [ -r "$_f" ] || continue
    [ "$(stat -c %s "$_f" 2>/dev/null || echo 0)" -le 1048576 ] || continue
    awk '
      function expand(v,   out, name, rest) {
        gsub(/["\047]/, "", v); out = ""
        while (match(v, /\$\{?[A-Za-z_][A-Za-z0-9_]*\}?/)) {
          name = substr(v, RSTART, RLENGTH); gsub(/[${}]/, "", name)
          out = out substr(v, 1, RSTART - 1) ((name in val) ? val[name] : "\001")
          v = substr(v, RSTART + RLENGTH)
        }
        return out v
      }
      { line = $0; sub(/#.*/, "", line)
        while (match(line, /(^|[ \t;(])[A-Za-z_][A-Za-z0-9_]*=("[^"]*"|\047[^\047]*\047|[^ \t;)]+)/)) {
          tok = substr(line, RSTART, RLENGTH); line = substr(line, RSTART + RLENGTH)
          sub(/^[ \t;(]/, "", tok); eq = index(tok, "=")
          n = substr(tok, 1, eq - 1); x = expand(substr(tok, eq + 1))
          if (x !~ /\001/) val[n] = x
          if (n == "CARGO_TARGET_DIR" && x ~ /^\//) print x
        } }' "$_f" 2>/dev/null
  done
}
# Every /proc/<pid> read puts 2>/dev/null BEFORE its `<`: redirections apply left to right, so with `< file 2>/dev/null`
# the shell itself printed "/proc/<pid>/cmdline: No such file or directory" for a process that exited mid-scan
# (reclaim-disk-proc-race-noise, tick-prelude disk output 2026-11-02 17:00).
compute_busy() {  # (re)computes _LOCK_WAITERS, _BUILD_BUSY and _LOCK_QUEUED from the live process table
_LOCK_INO="$(stat -c %i "$_LOCK_FILE" 2>/dev/null)"
_LOCK_WAITERS=" $( [ -n "$_LOCK_INO" ] && awk -v ino="$_LOCK_INO" '$2=="->" { for (i=3;i<=NF;i++) { n=split($i,a,":"); if (n==3 && a[3]==ino) { print $(i-1); break } } }' /proc/locks 2>/dev/null | tr '\n' ' ') "
_BUILD_BUSY="$( for _p in $(pgrep -x cargo; pgrep -x rustc; pgrep -x clippy-driver; pgrep -x rustdoc); do
    # CARGO_TARGET_DIR wins over cwd: a cargo started in a clone with CARGO_TARGET_DIR set to a
    # proof target elsewhere (~/.cache, /var/tmp) never writes the clone's own target.
    _ctd="$(tr '\0' '\n' 2>/dev/null < "/proc/$_p/environ" | sed -n 's/^CARGO_TARGET_DIR=//p' | head -1)"
    if [ -n "$_ctd" ]; then printf '%s\n' "$_ctd"; else readlink "/proc/$_p/cwd" 2>/dev/null; fi
  done
  # A lane script that HOLDS or WAITS ON the fleet cargo lock is mid-build even while no
  # compiler runs: it builds between steps, and a later step may use the default target. Each
  # process with the lock file open counts like a compiler (its CARGO_TARGET_DIR, else its cwd).
  # 2026-09-24: /tmp/g042-final.sh held the lock between cargo steps; its target was removed as
  # idle, and its final clippy rebuilt 712 crates cold while six lane jobs waited on the lock.
  # One find pass, not a readlink subprocess per open fd: compute_busy now runs before every delete.
  for _fd in $(find /proc/[0-9]*/fd -maxdepth 1 -lname "$_LOCK_FILE" 2>/dev/null); do
    _p="${_fd#/proc/}"; _p="${_p%%/*}"
    case "$_LOCK_WAITERS" in *" $_p "*) continue;; esac   # waiting, not building: see _LOCK_QUEUED
    _ctd="$(tr '\0' '\n' 2>/dev/null < "/proc/$_p/environ" | sed -n 's/^CARGO_TARGET_DIR=//p' | head -1)"
    readlink "/proc/$_p/cwd" 2>/dev/null
    [ -n "$_ctd" ] && printf '%s\n' "$_ctd"
    _script_targets "$_p"
    tr '\0' '\n' 2>/dev/null < "/proc/$_p/cmdline" | tr ' ' '\n' | tr -d "\"';" | while IFS= read -r _a; do
      case "$_a" in /?*) [ -d "$_a" ] && printf '%s\n' "${_a%/}";; esac
    done
  done | sort -u )"
_LOCK_QUEUED="$( for _p in $_LOCK_WAITERS; do
    _ctd="$(tr '\0' '\n' 2>/dev/null < "/proc/$_p/environ" | sed -n 's/^CARGO_TARGET_DIR=//p' | head -1)"
    readlink "/proc/$_p/cwd" 2>/dev/null
    [ -n "$_ctd" ] && printf '%s\n' "$_ctd"
    # A waiter's script may set CARGO_TARGET_DIR only after it gets the lock, so neither its cwd nor
    # its environment names the target it will build into. Its arguments usually do (panelwf7eb:C8:
    # `flock <lock> /var/tmp/opsb/gated-build.sh libs /home/reviewer/src/sampleproject4/backend test`
    # waited with cwd /var/tmp/opsb, and the sweep deleted sampleproject4's target under it). Every
    # existing directory named in its command line counts too.
    tr '\0' '\n' 2>/dev/null < "/proc/$_p/cmdline" | tr ' ' '\n' | tr -d "\"';" | while IFS= read -r _a; do
      case "$_a" in /?*) [ -d "$_a" ] && printf '%s\n' "${_a%/}";; esac
    done
    _script_targets "$_p"
  done | sort -u )"
}
compute_busy
target_queued() {  # $1 = target dir, $2 = clone dir; true if a lane waiting on the cargo lock uses it
  local t="$1" c="$2" line
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    case "$line" in "$c"|"$c"/*|"$t"|"$t"/*) return 0;; esac
  done <<< "$_LOCK_QUEUED"
  return 1
}
target_build_busy() {  # $1 = target dir, $2 = clone dir; true if a live compiler uses it
  local t="$1" c="$2" line
  while IFS= read -r line; do
    [ -z "$line" ] && continue
    case "$line" in "$c"|"$c"/*|"$t"|"$t"/*) return 0;; esac
  done <<< "$_BUILD_BUSY"
  return 1
}
_RUNNING_EXES="$( for _l in /proc/[0-9]*/exe; do readlink "$_l" 2>/dev/null; done | sort -u )"

# /var/tmp CARGO TARGETS: REPORT ONLY (reclaim-disk-misses-var-tmp-targets). On 2026-10-06 04:07 the
# guard said "pressure is ELSEWHERE" at 91% and offered macOS tmutil advice on this Linux box, while
# an idle 30.9 GiB /var/tmp/wauth/train-target (a build train's CARGO_TARGET_DIR) sat unseen; the XO
# freed it by hand (91% -> 81%). These belong to other lanes and harnesses and may be a live union's
# target, so they are listed, never deleted here. A cargo target is a dir with debug/ or release/
# plus .rustc_info.json or a CACHEDIR.TAG that says cargo: uv caches and venvs write the same
# CACHEDIR.TAG signature (/var/tmp/cbr-*/uv-cache, venv). "last write" is the newest mtime of the
# target's top-level dirs (deps/, .fingerprint/, build/), not a full scan.
_OS="${RECLAIM_OS:-$(uname -s)}"
report_vartmp_targets() {
  [ "$_OS" = "Linux" ] || return 0
  local min_kb=$(( ${RECLAIM_VARTMP_MIN_MB:-1024} * 1024 )) now d kb newest note rows=() found=" "
  now=$(date +%s)
  while IFS= read -r d; do
    [ -n "$d" ] || continue
    [ -d "$d/debug" ] || [ -d "$d/release" ] || continue
    [ -f "$d/.rustc_info.json" ] || grep -qs 'created by cargo' "$d/CACHEDIR.TAG" || continue
    _nested=0; for _f in $found; do case "$d" in "$_f"/*) _nested=1;; esac; done
    [ "$_nested" = 1 ] && continue
    found="$found$d "
    kb=$(du -sk "$d" 2>/dev/null | awk '{print $1}')
    [ -n "$kb" ] && [ "$kb" -ge "$min_kb" ] || continue
    newest=$(stat -c %Y "$d" "$d"/debug "$d"/release "$d"/debug/deps "$d"/release/deps "$d"/debug/.fingerprint \
             "$d"/release/.fingerprint "$d"/debug/build "$d"/release/build 2>/dev/null | sort -n | tail -1)
    note=""
    target_build_busy "$d" "$d" && note=" LIVE COMPILER uses it"
    target_queued "$d" "$d" && note=" queued on the cargo lock"
    rows+=("$kb|$d|$(( (now - ${newest:-$now}) / 3600 ))|$note")
  done < <(for _r in ${RECLAIM_VARTMP_ROOTS:-/var/tmp}; do
             find "$_r" -maxdepth 4 \( -name CACHEDIR.TAG -o -name .rustc_info.json \) -printf '%h\n' 2>/dev/null
           done | sort -u)
  if [ "${#rows[@]}" -eq 0 ]; then
    echo "reclaim-disk:   no cargo target >= ${RECLAIM_VARTMP_MIN_MB:-1024} MiB under ${RECLAIM_VARTMP_ROOTS:-/var/tmp}"
    return 0
  fi
  echo "reclaim-disk: /var/tmp cargo targets, largest first (REPORT ONLY: never deleted by this guard):"
  printf '%s\n' "${rows[@]}" | sort -t'|' -k1,1 -rn | while IFS='|' read -r kb d age note; do
    echo "reclaim-disk:   /var/tmp cargo target $d $(awk -v k="$kb" 'BEGIN{ if (k >= 1048576) printf "%.1fG", k/1048576; else printf "%.0fM", k/1024 }'), last write ${age}h ago$note"
  done
  echo "reclaim-disk:   before deleting a /var/tmp cargo target, check every /proc/*/environ, cwd and cmdline (and the scripts they name) for its path; lsof missed a live union on 2026-10-11: grep -lsF <path> /proc/[0-9]*/environ /proc/[0-9]*/cmdline; ls -l /proc/[0-9]*/cwd 2>/dev/null | grep -F <path>. Only then: cargo clean --target-dir <path>"
}

# Every CHECKOUT of every clone: the clone itself plus each of its git worktrees (2026-09-24).
# Lanes build in worktrees (sampleproject5-wt-g028, sampleproject6-g060, ~/.cache/nostromo-gap-wt/…),
# and a worktree without a shared CARGO_TARGET_DIR grows its own 8-30 GB target/. The clone-only
# loop never saw them: / reached 100% again at ~04:26 with ~57 GB of worktree targets the guard
# could not reach, and the XO reclaimed by hand. A worktree is judged exactly like a clone: its
# incremental/ and stale test binaries go only when no live compiler uses that target.
_CHECKOUTS="$( for d in "${CLONES[@]}"; do
    c="$HOME/src/$d"; [ -d "$c" ] || continue
    echo "$c"
    git -C "$c" worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p'
  done | awk 'NF && !seen[$0]++' )"

# OTHER CHECKOUTS' incremental/: REPORT ONLY (disk-guard-blind-to-active-incremental). The phases above know only
# the CLONES list. On 2026-11-01 (04:30, 05:00, 05:30) the guard said "no target/ dirs to clean" at 91% while the
# samplecluster lanes' clones and worktrees under ~/src held 5-10 GB of target/*/incremental, and the XO cleared it by
# hand under the cargo lock three times (df 91% -> 86%). Each such incremental/ is listed with whether removing it
# is safe now: no live compiler and no cargo-lock holder uses its target (target_build_busy, the gentle phase's own
# test; a lane only WAITING on the lock is not building). These lanes belong to other plans, so nothing here is
# deleted. RECLAIM_SRC_ROOT (default ~/src), RECLAIM_OTHER_MIN_MB (512).
report_other_incremental() {
  local min_kb=$(( ${RECLAIM_OTHER_MIN_MB:-512} * 1024 )) c t inc kb verdict rows=()
  while IFS= read -r c; do
    [ -n "$c" ] || continue
    printf '%s\n' "$_CHECKOUTS" | grep -qxF -- "$c" && continue
    for t in "$c/target" "$c/backend/target"; do
      for inc in "$t/debug/incremental" "$t/release/incremental"; do
        [ -d "$inc" ] || continue
        kb=$(du -sk "$inc" 2>/dev/null | awk '{print $1}')
        [ -n "$kb" ] && [ "$kb" -ge "$min_kb" ] || continue
        if target_build_busy "$t" "$c"; then verdict="LIVE BUILD (a compiler or the cargo-lock holder uses it): leave it"
        else verdict="no live compiler or cargo-lock holder: safe to remove (the next build recompiles only the workspace crates)"; fi
        rows+=("$kb|$inc|$verdict")
      done
    done
  done < <(for _d in "${RECLAIM_SRC_ROOT:-$HOME/src}"/*/; do _d="${_d%/}"; [ -e "$_d/.git" ] && echo "$_d"; done)
  [ "${#rows[@]}" -gt 0 ] || return 0
  echo "reclaim-disk: incremental/ in checkouts outside this guard's clones (${CLONES[*]}), largest first (REPORT ONLY: never deleted by this guard):"
  printf '%s\n' "${rows[@]}" | sort -t'|' -k1,1 -rn | while IFS='|' read -r kb inc verdict; do
    echo "reclaim-disk:   $inc $(awk -v k="$kb" 'BEGIN{ if (k >= 1048576) printf "%.1fG", k/1048576; else printf "%.0fM", k/1024 }'), $verdict"
  done
  echo "reclaim-disk:   re-check right before each rm -rf: no cargo / rustc / clippy-driver / rustdoc with that cwd or CARGO_TARGET_DIR, and no holder of the cargo lock building it (a build can start in between)"
}

GENTLE=()
busy_build=""
while IFS= read -r c; do
  [ -z "$c" ] && continue
  for t in "$c/backend/target" "$c/target"; do
    [ -d "$t" ] || continue
    if target_build_busy "$t" "$c"; then busy_build="$busy_build ${t#$HOME/src/}"; continue; fi
    for inc in "$t/debug/incremental" "$t/release/incremental"; do
      [ -d "$inc" ] || continue
      kb=$(du -sk "$inc" 2>/dev/null | awk '{print $1}')
      [ -n "$kb" ] && GENTLE+=("$kb|$inc")
    done
  done
done <<< "$_CHECKOUTS"
[ -n "$busy_build" ] && echo "reclaim-disk: gentle phase skips targets with a live compiler:$busy_build"

gentle_cleaned=""
if [ "${#GENTLE[@]}" -gt 0 ]; then
  while IFS='|' read -r kb path; do
    cur=$(used_pct)
    [ "$DRY" != "1" ] && [ -n "$cur" ] && [ "$cur" -lt "$WARN_PCT" ] && break
    h=$(du -sh "$path" 2>/dev/null | awk '{print $1}')
    # Re-check right before deleting: a build can start between the scan and this rm (18:45 above).
    compute_busy; _t="${path%/*/incremental}"
    if target_build_busy "$_t" "${_t%/target}" || target_build_busy "$_t" "${_t%/backend/target}"; then
      echo "reclaim-disk: skipped $path (a build started using it)"; continue
    fi
    if [ "$DRY" = "1" ]; then
      echo "  DRY would rm $path ($h)"
    else
      rm -rf "$path" 2>/dev/null && gentle_cleaned="$gentle_cleaned ${path#$HOME/src/}($h)"
    fi
  done < <(printf '%s\n' "${GENTLE[@]}" | sort -t'|' -k1,1 -rn)
fi

# Still over WARN: stale test binaries in the same idle-compiler targets.
cur=$(used_pct)
if [ "$DRY" = "1" ] || { [ -n "$cur" ] && [ "$cur" -ge "$WARN_PCT" ]; }; then
  while IFS= read -r c; do
    [ -z "$c" ] && continue
    for t in "$c/backend/target" "$c/target"; do
      [ -d "$t/debug/deps" ] || continue
      compute_busy
      target_build_busy "$t" "$c" && continue
      while IFS= read -r bin; do
        [ -z "$bin" ] && continue
        printf '%s\n' "$_RUNNING_EXES" | grep -qxF "$bin" && continue   # executing now
        if [ "$DRY" = "1" ]; then
          echo "  DRY would rm $bin ($(du -sh "$bin" 2>/dev/null | awk '{print $1}'))"
        else
          cur=$(used_pct); [ -n "$cur" ] && [ "$cur" -lt "$WARN_PCT" ] && break 3
          rm -f "$bin" 2>/dev/null && gentle_cleaned="$gentle_cleaned ${bin#$HOME/src/}"
        fi
      done < <(find "$t/debug/deps" -maxdepth 1 -type f -perm -u+x -size +100M -mmin +"${STALE_BIN_MIN:-10}" 2>/dev/null)
    done
  done <<< "$_CHECKOUTS"
fi

if [ "$DRY" != "1" ]; then
  echo "reclaim-disk: gentle phase cleaned:${gentle_cleaned:- none}; now $(used_pct)% used (avail $(avail))"
  cur=$(used_pct)
  if [ -n "$cur" ] && [ "$cur" -lt "$WARN_PCT" ]; then
    [ -n "$TRASH" ] && echo "reclaim-disk: NOTE ~/.Trash=${TRASH} — Finder → Empty Bin to reclaim more (NOT auto-emptied; user data)"
    exit 0
  fi
fi

# Enumerate every checkout's target dir (the clones and their worktrees) with its size (KB), for
# largest-first order. A target is skipped when a live compiler uses it, when an executable under
# it is running, or when its checkout is skip-listed (see SKIP LIST above).
ROWS=()
skipped=""
while IFS= read -r c; do
  [ -z "$c" ] && continue
  if skip_listed "$c"; then skipped="$skipped ${c#$HOME/src/}(skip-listed)"; continue; fi
  for t in "$c/backend/target" "$c/target"; do
    [ -d "$t" ] || continue
    if target_build_busy "$t" "$c"; then skipped="$skipped ${t#$HOME/src/}(live compiler)"; continue; fi
    if target_queued "$t" "$c"; then skipped="$skipped ${t#$HOME/src/}(queued on the cargo lock)"; continue; fi
    if printf '%s\n' "$_RUNNING_EXES" | grep -qF "$t/"; then skipped="$skipped ${t#$HOME/src/}(running binary)"; continue; fi
    kb=$(du -sk "$t" 2>/dev/null | awk '{print $1}')
    [ -n "$kb" ] && ROWS+=("$kb|$t")
  done
done <<< "$_CHECKOUTS"
[ -n "$skipped" ] && echo "reclaim-disk: whole-target sweep skips:$skipped"

if [ "${#ROWS[@]}" -eq 0 ] && [ -n "$skipped" ]; then
  # Every target/ is in use or skip-listed: never delete a live build's target/.
  echo "reclaim-disk: every target/ is in use or skip-listed; NOT removing any. The gentle phase above freed what it could. $(used_pct)% used, avail $(avail). Free space elsewhere or spin down an idle clone."
  report_other_incremental
  report_vartmp_targets
  exit 0
fi

if [ "${#ROWS[@]}" -eq 0 ]; then
  # No reclaimable target/ dirs — MEASURE the top non-target consumers so the operator
  # gets concrete numbers, not a vague "elsewhere" (2026-08-14: the real hog was 24 TM
  # local snapshots holding ~287 GB — invisible to a `du ~` scan). The Time Machine advice is macOS
  # only (reclaim-disk-misses-var-tmp-targets: it was offered on Linux); Linux lists /var/tmp targets.
  echo "reclaim-disk: no target/ dirs to clean in this guard's clones (${CLONES[*]}; from ${CLONES_FROM}) — pressure is ELSEWHERE (${U}% used, avail $(avail))."
  if [ "$_OS" = "Darwin" ]; then
    SNAPS=$(tmutil listlocalsnapshots / 2>/dev/null | grep -c com.apple)
    echo "reclaim-disk:   TOP SUSPECT — ${SNAPS:-0} Time Machine LOCAL snapshots. On macOS these RETAIN deleted blocks, so clearing target/ frees NOTHING in df until they are thinned."
    echo "reclaim-disk:   reclaim (reversible; TM regenerates next backup):  sudo tmutil deletelocalsnapshots /"
    echo "reclaim-disk:   ⚠ APFS reclaims snapshot space ASYNCHRONOUSLY — the df IMMEDIATELY after the delete lags; re-measure after ~30-60s before concluding it did not help (2026-08-14: a same-second df showed only ~1 GB freed while ~287 GB was reclaiming)."
    echo "reclaim-disk:   other candidates per global CLAUDE.md: iOS sims (/Library/Developer/CoreSimulator), Docker.raw, ~/Library/Caches. ~/.Trash=${TRASH:-0}."
  fi
  report_other_incremental
  report_vartmp_targets
  exit 0
fi

cleaned=""
# Largest first; re-check df each pass and STOP once back under WARN.
while IFS='|' read -r kb path; do
  cur=$(used_pct)
  [ -n "$cur" ] && [ "$cur" -lt "$WARN_PCT" ] && break
  h=$(du -sh "$path" 2>/dev/null | awk '{print $1}')
  compute_busy
  if target_build_busy "$path" "${path%/target}" || target_build_busy "$path" "${path%/backend/target}" \
     || target_queued "$path" "${path%/backend/target}"; then
    echo "reclaim-disk: skipped $path (a build started or queued on it)"; continue
  fi
  if [ "$DRY" = "1" ]; then
    echo "  DRY would rm $path ($h)"
  else
    rm -rf "$path" 2>/dev/null && cleaned="$cleaned ${path#$HOME/src/}($h)"
  fi
done < <(printf '%s\n' "${ROWS[@]}" | sort -t'|' -k1,1 -rn)

echo "reclaim-disk: cleaned:${cleaned:- none}; now $(used_pct)% used (avail $(avail))"
cur=$(used_pct)
[ "$DRY" != "1" ] && [ -n "$cur" ] && [ "$cur" -ge "$WARN_PCT" ] && { report_other_incremental; report_vartmp_targets; }
[ -n "$TRASH" ] && echo "reclaim-disk: NOTE ~/.Trash=${TRASH} — Finder → Empty Bin to reclaim more (NOT auto-emptied; user data)"
exit 0
