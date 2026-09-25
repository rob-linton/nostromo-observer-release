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
#   3. resume a controller stopped by a usage limit once the broker's active account is usable
#      (a rate_limit stop only; never a deliberate stop), at most once per 30 minutes;
#   4. one log line per action to reports/orchestrator/outside-guard.log.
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
elif any(a.get("active") and a.get("measured_age_min") > lim for a in live):
    # The ACTIVE account alone can freeze while the reserves keep refreshing (panelwf63a9:K2:
    # 3 h 20 min on 2026-09-24). Failover reads only that account, so this is a freeze too.
    act = [a.get("measured_age_min") for a in live if a.get("active")]
    print("frozen active %s" % ",".join("%g" % x for x in act))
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

# 3. Resume a controller that a usage limit stopped (outage 2026-09-24 05:32-09:25 local).
# A limit hit on the controller's account ends its turn with a synthetic rate_limit message, and
# when the reset is more than 24 h out Claude Code stops auto-continuing ("Automatic continue
# stopped ... will not resume on its own"). That day the broker swapped to an account with
# headroom at 06:21, yet no scheduled /tick ran until 09:25: the whole fleet sat idle ~3 h with
# capacity available, because nothing outside the stopped session starts its next turn.
# Resume ONLY that failure: the controller's newest conversational record is a rate_limit error
# at least RESUME_GRACE_MIN old, the broker's ACTIVE account is usable now, and no resume was
# sent in the last RESUME_COOLDOWN_MIN. A deliberate stop never matches (its last record is not
# a rate_limit error), and the broker still refuses while someone is typing in the controller.
RESUME_STAMP="$STATE_DIR/.outside-guard-last-resume"
RESUME_GRACE_MIN="${NOSTROMO_GUARD_RESUME_GRACE_MIN:-10}"
RESUME_COOLDOWN_MIN="${NOSTROMO_GUARD_RESUME_COOLDOWN_MIN:-30}"
RESUME_VERIFY_MIN="${NOSTROMO_GUARD_RESUME_VERIFY_MIN:-4}"
BROKER="${OBSERVER_TERM_BROKER_URL:-http://127.0.0.1:8910}"
TOKF="${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token"
if [ -n "${NOSTROMO_CONTROLLER_TRANSCRIPT:-}" ]; then tx="$NOSTROMO_CONTROLLER_TRANSCRIPT"
else
  # paneld31b:K4: pick the transcript whose NEWEST conversation record is latest, not the file most
  # recently modified. A second, idle `claude` in this repo touches its own transcript (mtime moves)
  # without writing new records, so `ls -t | head -1` could pick it and read the wrong session.
  PROJ="${NOSTROMO_CONTROLLER_PROJECT_DIR:-$HOME/.nostromo-review-agent/projects/$(printf '%s' "$REPO" | sed 's#/#-#g')}"
  tx="$(PROJ="$PROJ" python3 -c '
import glob, json, os, time
best, best_ts = "", ""
for f in glob.glob(os.path.join(os.environ["PROJ"], "*.jsonl")):
    try:
        if time.time() - os.path.getmtime(f) > 3 * 86400:
            continue
        lines = open(f, errors="ignore").read().splitlines()[-400:]
    except Exception:
        continue
    for l in reversed(lines):
        try:
            r = json.loads(l)
        except Exception:
            continue
        if r.get("isSidechain") or r.get("type") not in ("user", "assistant"):
            continue
        ts = str(r.get("timestamp") or "")
        if ts > best_ts:
            best, best_ts = f, ts
        break
print(best)
' 2>/dev/null)"
fi
stopped="$(TX="$tx" GRACE="$RESUME_GRACE_MIN" python3 -c '
import datetime, json, os
try:
    lines = open(os.environ.get("TX") or "", errors="ignore").read().splitlines()[-400:]
except Exception:
    print("no-transcript"); raise SystemExit
last = None
for l in reversed(lines):
    try:
        r = json.loads(l)
    except Exception:
        continue
    if r.get("isSidechain") or r.get("type") not in ("user", "assistant"):
        continue
    last = r
    break
if last is None:
    print("no-record"); raise SystemExit
if not (last.get("type") == "assistant" and last.get("isApiErrorMessage") and last.get("error") == "rate_limit"):
    print("running"); raise SystemExit
try:
    t = datetime.datetime.fromisoformat(str(last.get("timestamp")).replace("Z", "+00:00"))
except Exception:
    print("no-record"); raise SystemExit
age = (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 60
print(("limit-stopped %.0f" if age >= float(os.environ["GRACE"]) else "limit-fresh %.0f") % age)
' 2>/dev/null)"
case "${stopped:-no-record}" in
  limit-stopped*)
    acct="$(printf '%s' "$usage" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    print("unmeasured"); raise SystemExit
a = [x for x in d.get("accounts") or [] if x.get("active")]
if not a:
    print("unmeasured")
elif a[0].get("unusable") or (a[0].get("five_hour_pct") or 0) >= 100 or (a[0].get("seven_day_pct") or 0) >= 100:
    print("capped %s" % a[0].get("email"))
else:
    print("usable %s" % a[0].get("email"))
' 2>/dev/null)"
    now=$(date +%s); last=0
    [ -f "$RESUME_STAMP" ] && last=$(cat "$RESUME_STAMP" 2>/dev/null || echo 0)
    case "$last" in ''|*[!0-9]*) last=0 ;; esac
    case "${acct:-unmeasured}" in
      usable*)
        if [ $(( (now - last) / 60 )) -lt "$RESUME_COOLDOWN_MIN" ]; then
          log "controller: ${stopped#limit-stopped } min since a limit stop, ${acct}; resume SKIPPED (last resume $(( (now - last) / 60 )) min ago, cooldown ${RESUME_COOLDOWN_MIN} min)"
          # Verify the resume took (adversary panel wf_a9db463b-67b C0, 2026-09-24): a resume only
          # proves bytes reached the pty. If the newest record is STILL the rate_limit error
          # RESUME_VERIFY_MIN after the resume, no turn started. Say so loudly, once per resume:
          # log it and file a critical escalation, so a failed resume can never pass as a fix.
          if [ "$last" -gt 0 ] && [ $(( (now - last) / 60 )) -ge "$RESUME_VERIFY_MIN" ] \
             && [ "$(cat "$RESUME_STAMP.reported" 2>/dev/null)" != "$last" ]; then
            echo "$last" > "$RESUME_STAMP.reported"
            log "controller: RESUME FAILED: /tick sent $(( (now - last) / 60 )) min ago started no turn (newest record is still the rate_limit error)"
            ESC="${NOSTROMO_GUARD_ESCALATIONS:-$STATE_DIR/escalations.jsonl}"
            LAST="$last" python3 -c '
import datetime, json, os
ts = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
print(json.dumps({"ts": ts, "pane_id": "ctrl", "label": "ctrl", "severity": "critical", "state": "open",
  "id": "outside-guard:resume-failed-" + os.environ["LAST"],
  "reason": "outage: the outside guard resumed the usage-limit-stopped controller with /tick, but no turn started (the newest transcript record is still the rate_limit error). The controller stays dark until someone submits a turn by hand."}))
' >> "$ESC" 2>/dev/null
          fi
        else
          if [ -n "${NOSTROMO_PANES_JSON_FILE:-}" ]; then panes="$(cat "$NOSTROMO_PANES_JSON_FILE" 2>/dev/null)"
          else panes="$(printf 'header = "Authorization: Bearer %s"\n' "$(cat "$TOKF" 2>/dev/null)" | timeout 10 curl -s --config - "$BROKER/panes" 2>/dev/null)"; fi
          cid="$(printf '%s' "$panes" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except Exception:
    raise SystemExit
ps = d if isinstance(d, list) else d.get("panes") or []
c = [p for p in ps if p.get("role") == "controller" and p.get("connected", True)]
print(c[0]["pane_id"] if len(c) == 1 else "")
' 2>/dev/null)"
          if [ -z "$cid" ]; then
            log "controller: limit-stopped but no single connected controller pane on the broker; no action"
          elif [ "$DRY" = 1 ]; then
            log "controller: ${stopped#limit-stopped } min since a limit stop, ${acct}; DRY would resume the controller ($cid) with /tick"
          else
            echo "$now" > "$RESUME_STAMP"
            # Text, then its Enter as a SEPARATE /control call (adversary panel wf_a9db463b-67b C0,
            # 2026-09-24). `submit:true` did not submit on a controller: the broker's delayed Enter
            # re-checked guards without allow_controller, so the role guard dropped it while the
            # audit said submitted:true, and the 11:12 resume started no turn. /control carries
            # allow_controller itself, so this works on any broker, fixed or not.
            hdr="$(printf 'header = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\n' "$(cat "$TOKF" 2>/dev/null)")"
            code="$(printf '%s\n' "$hdr" | timeout 15 curl -s -o /dev/null -w '%{http_code}' --config - -X POST \
                -d '{"text":"/tick","allow_controller":true,"press_enter":false}' "$BROKER/panes/$cid/input" 2>/dev/null)"
            sleep 1
            ecode="$(printf '%s\n' "$hdr" | timeout 15 curl -s -o /dev/null -w '%{http_code}' --config - -X POST \
                -d '{"key":"enter","allow_controller":true}' "$BROKER/panes/$cid/control" 2>/dev/null)"
            log "controller: ${stopped#limit-stopped } min since a limit stop, ${acct}; resumed the controller ($cid) with /tick, http=${code:-none} enter_http=${ecode:-none}"
          fi
        fi ;;
      capped*)
        log "controller: limit-stopped ${stopped#limit-stopped } min; active account ${acct#capped } still capped; resume WAITING for the broker to swap" ;;
      *)
        log "controller: limit-stopped but the active account could not be measured; no action" ;;
    esac ;;
esac

# 4. A silent controller (escalation panel35f5:K1). Nothing detected fleet death: on 2026-09-24 the
# controller was gone 20:51-22:39 and no record of the gap existed until a human noticed. When the
# newest controller decision row (reports/orchestrator/orchestrator-*.jsonl) or floor run
# (instruments/floor-history.jsonl) is SILENT_MIN or more old, file ONE high escalation per
# outage (keyed on that newest row's ts), so the gap is on the
# record for the next tick and the operator surface. This cannot alarm anyone while the whole user
# session is down: with Linger=no this timer dies with it (the linger + alarm-destination half of
# K1 is the operator's decision). It covers the controller dying or stopping while the user
# manager lives (a crash, an OOM kill, a usage stop that never auto-continues).
SILENT_MIN="${NOSTROMO_GUARD_SILENT_MIN:-60}"
SILENT_STAMP="$STATE_DIR/.outside-guard-last-silent"
DEC_DIR="${NOSTROMO_GUARD_DECISION_DIR:-$STATE_DIR}"
silent="$(DEC_DIR="$DEC_DIR" SILENT_MIN="$SILENT_MIN" python3 -c '
import datetime, glob, json, os
newest = None
# Decision rows are per pane, so a tick with no crew running writes none; the floor appends a
# row to instruments/floor-history.jsonl on every tick, crew or no crew (tick-0118:guard-silent-zero-crew).
d = os.environ["DEC_DIR"]
for f in sorted(glob.glob(os.path.join(d, "orchestrator-*.jsonl")))[-2:] + [os.path.join(d, "instruments", "floor-history.jsonl")]:
    try:
        lines = [l for l in open(f, errors="ignore") if l.strip()]
    except OSError:
        continue
    for l in reversed(lines):
        try:
            ts = datetime.datetime.fromisoformat(json.loads(l)["ts"])
        except Exception:
            continue
        if ts.tzinfo is None:
            ts = ts.astimezone()
        newest = ts if newest is None or ts > newest else newest
        break
if newest is None:
    print("unmeasured")
else:
    age = (datetime.datetime.now(datetime.timezone.utc) - newest).total_seconds() / 60
    print(("silent %.0f %s" if age >= float(os.environ["SILENT_MIN"]) else "live %.0f %s") % (age, newest.isoformat()))
' 2>/dev/null)"
case "$silent" in
  silent*)
    set -- $silent; age="$2"; newest="$3"
    if [ "$(cat "$SILENT_STAMP" 2>/dev/null)" != "$newest" ]; then
      echo "$newest" > "$SILENT_STAMP"
      log "controller: SILENT, no decision row or floor run for $age min (newest $newest); filed a high escalation"
      ESC="${NOSTROMO_GUARD_ESCALATIONS:-$STATE_DIR/escalations.jsonl}"
      AGE="$age" NEWEST="$newest" python3 -c '
import datetime, json, os
ts = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
n = os.environ["NEWEST"]
print(json.dumps({"ts": ts, "pane_id": "ctrl", "label": "ctrl", "severity": "high", "state": "open",
  "id": "outside-guard:xo-silent-" + n,
  "reason": "outage: no controller decision row or floor run for %s min (newest row %s). The controller is dead, stopped or wedged; the fleet is unsupervised until a turn runs. On return, record the gap with its cause from the journal, then close this row." % (os.environ["AGE"], n)}))
' >> "$ESC" 2>/dev/null
    fi ;;
esac
exit 0
