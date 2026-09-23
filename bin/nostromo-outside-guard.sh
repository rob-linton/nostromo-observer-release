#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# nostromo-outside-guard.sh — the self-heals that must keep running when the XO cannot.
#
# WHY (adversary panel wf_16fc904b-e18 K0, 2026-09-24). Every self-healing step lived inside the
# controller session: the disk guard ran only from /tick Step 0, and the frozen-usage broker
# bounce (#784) only from /tick and the watchdog. From 03:23 to 06:40 that session was capped
# along with the fleet, every loop fire returned "You've hit your session limit", and nothing
# ran. The disk went from 75% to 100% with zero guard runs, and the broker's usage poller froze
# at 04:29 so autoswap could not move to the account whose window reset at 06:20. Fixes that
# run only inside the session cannot catch a repeat of the outage that exposed them.
#
# This script runs from a systemd USER timer (ops/systemd/nostromo-outside-guard.timer, every
# 2 min), independent of any Claude session. Each run:
#   1. bin/reclaim-disk.sh with its normal thresholds (gentle phase first; never touches a target
#      a live compiler is using; whole targets only for idle clones);
#   2. the frozen-usage check: if EVERY logged-in account's broker reading is older than
#      FROZEN_MIN (30) minutes, restart the broker in place (bin/nostromo-broker-restart-nobuild.sh),
#      at most once per BOUNCE_COOLDOWN_MIN (60) minutes;
#   3. one log line per action to reports/orchestrator/outside-guard.log.
# Each step has a timeout; the script always exits 0 so the timer never backs off.
#
# USAGE
#   bin/nostromo-outside-guard.sh              one guard pass (what the timer runs)
#   bin/nostromo-outside-guard.sh --dry-run    decide and log, but act on nothing
#   bin/nostromo-outside-guard.sh --install    install + enable the user timer for THIS repo path
#   bin/nostromo-outside-guard.sh --uninstall  disable + remove the user timer
# ENV (tests)
#   NOSTROMO_USAGE_JSON_FILE   read usage JSON from this file instead of bin/nostromo-usage.py
#   NOSTROMO_GUARD_STATE_DIR   where the log + bounce stamp live (default reports/orchestrator)
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE_DIR="${NOSTROMO_GUARD_STATE_DIR:-$REPO/reports/orchestrator}"
LOG="$STATE_DIR/outside-guard.log"
STAMP="$STATE_DIR/.outside-guard-last-bounce"
FROZEN_MIN="${NOSTROMO_GUARD_FROZEN_MIN:-30}"
BOUNCE_COOLDOWN_MIN="${NOSTROMO_GUARD_BOUNCE_COOLDOWN_MIN:-60}"
DRY=0
UNIT_SRC="$REPO/ops/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

log() { mkdir -p "$STATE_DIR" 2>/dev/null; printf '%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" >> "$LOG"; }

case "${1:-}" in
  --dry-run) DRY=1 ;;
  --install)
    mkdir -p "$UNIT_DST" || exit 1
    for u in nostromo-outside-guard.service nostromo-outside-guard.timer; do
      sed "s#@REPO@#$REPO#g" "$UNIT_SRC/$u" > "$UNIT_DST/$u" || exit 1
    done
    systemctl --user daemon-reload && systemctl --user enable --now nostromo-outside-guard.timer || exit 1
    systemctl --user list-timers --no-pager nostromo-outside-guard.timer
    exit 0 ;;
  --uninstall)
    systemctl --user disable --now nostromo-outside-guard.timer 2>/dev/null
    rm -f "$UNIT_DST/nostromo-outside-guard.service" "$UNIT_DST/nostromo-outside-guard.timer"
    systemctl --user daemon-reload
    exit 0 ;;
  "") ;;
  *) echo "usage: $0 [--dry-run|--install|--uninstall]" >&2; exit 2 ;;
esac

# 1. Disk guard. Its own output is logged only when it acted or warned (a healthy disk is silent).
if [ "$DRY" = 1 ]; then
  out="$(DRY_RUN=1 timeout 120 bash "$REPO/bin/reclaim-disk.sh" 2>&1)"
else
  out="$(timeout 300 bash "$REPO/bin/reclaim-disk.sh" 2>&1)"
fi
[ -n "$out" ] && printf '%s\n' "$out" | while IFS= read -r l; do log "disk: $l"; done

# 2. Frozen usage poller.
if [ -n "${NOSTROMO_USAGE_JSON_FILE:-}" ]; then
  usage="$(cat "$NOSTROMO_USAGE_JSON_FILE" 2>/dev/null)"
else
  usage="$(timeout 30 python3 "$REPO/bin/nostromo-usage.py" --json --no-record 2>/dev/null)"
fi
verdict="$(printf '%s' "$usage" | FROZEN_MIN="$FROZEN_MIN" python3 -c '
import json, os, sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("unmeasured"); sys.exit(0)
if d.get("error"):
    print("unmeasured"); sys.exit(0)
lim = float(os.environ["FROZEN_MIN"])
live = [a for a in d.get("accounts") or [] if a.get("state") != "needs_login"]
ages = [a.get("measured_age_min") for a in live]
if not live or any(x is None for x in ages):
    print("unmeasured")
elif all(x > lim for x in ages):
    print("frozen %s" % ",".join("%g" % x for x in ages))
else:
    print("ok")
' 2>/dev/null)"
verdict="${verdict:-unmeasured}"
case "$verdict" in
  frozen*)
    now=$(date +%s); last=0
    [ -f "$STAMP" ] && last=$(cat "$STAMP" 2>/dev/null || echo 0)
    case "$last" in ''|*[!0-9]*) last=0 ;; esac
    if [ $(( (now - last) / 60 )) -lt "$BOUNCE_COOLDOWN_MIN" ]; then
      log "usage: $verdict min old; bounce SKIPPED (last bounce $(( (now - last) / 60 )) min ago, cooldown ${BOUNCE_COOLDOWN_MIN} min)"
    elif [ "$DRY" = 1 ]; then
      log "usage: $verdict min old; DRY would restart the broker in place"
    else
      log "usage: $verdict min old; restarting the broker in place"
      echo "$now" > "$STAMP"
      r="$(timeout 60 bash "$REPO/bin/nostromo-broker-restart-nobuild.sh" 2>&1)"; rc=$?
      log "usage: broker restart rc=$rc: $(printf '%s' "$r" | tail -1)"
    fi ;;
  unmeasured)
    log "usage: could not measure (broker down or helper failed); no action" ;;
esac
exit 0
