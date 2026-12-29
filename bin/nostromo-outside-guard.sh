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
#      FROZEN_MIN (30) minutes, restart the broker in place (bin/nostromo-broker-restart-nobuild.sh, run
#      in its own systemd user scope so the new broker is not left in this unit's cgroup),
#      at most once per BOUNCE_COOLDOWN_MIN (60) minutes; never for an account in a 429 back-off
#      (its `rate_limited_until_ms` ahead or under BACKOFF_GRACE_MIN past): that is logged only;
#   3. resume a controller stopped by a usage limit once the broker's active account is usable
#      (an active account on its long-lived token, whose usage the poller cannot read, is first marked
#      capped and rotated to the next account through POST /usage/capped; operator, 23 Dec 2026)
#      (3b: on a revoked login, swap the broker to a refresh-capable account or one with an unexpired
#      long-lived token, the active account's own first; panel222b:C0)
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
BACKOFF_GRACE_MIN="${NOSTROMO_GUARD_BACKOFF_GRACE_MIN:-5}"   # bin/nostromo-usage.py BACKOFF_GRACE_MIN
DRY=0
UNIT_SRC="$REPO/ops/systemd"
UNIT_DST="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

log() { mkdir -p "$STATE_DIR" 2>/dev/null; printf '%s %s\n' "$(date '+%Y-%m-%dT%H:%M:%S%z')" "$*" >> "$LOG"; }
# page <text>: one Slack line to the operator's -ask channel through the broker's slack_send
# (bin/nostromo-guard-page.py), plus notify-send for a desktop that is still up. Never fatal.
page() {
  local pout
  if [ "$DRY" = 1 ]; then log "page: DRY would page: $1"; return 0; fi
  notify-send "NOSTROMO" "$1" 2>/dev/null || true
  if pout="$(timeout 60 python3 "$REPO/bin/nostromo-guard-page.py" "$1" 2>&1)"; then log "page: $pout"
  else log "page: NOT sent (${pout:-helper failed})"; fi
}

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
verdict="$(printf '%s' "$usage" | FROZEN_MIN="$FROZEN_MIN" BACKOFF_GRACE_MIN="$BACKOFF_GRACE_MIN" python3 -c '
import datetime, json, os, sys, time
try:
    d = json.load(sys.stdin)
except Exception:
    print("unmeasured"); sys.exit(0)
if d.get("error"):
    print("unmeasured"); sys.exit(0)
lim = float(os.environ["FROZEN_MIN"])
now_ms = time.time() * 1000
grace_ms = float(os.environ["BACKOFF_GRACE_MIN"]) * 60000
def backoff(a):
    # outside-guard-bounces-broker-on-429 (12 + 13 Oct): a non-zero rate_limited_until_ms means the
    # last poll answered 429 and the broker is waiting out Retry-After (#982). Retry-After is almost
    # always 0, so the stamp is a few seconds past the 429 and is history until the next 180 s poll:
    # count it while ahead or under BACKOFF_GRACE_MIN past. Older, the poller stopped after a 429.
    try:
        u = float(a.get("rate_limited_until_ms") or 0)
    except (TypeError, ValueError):
        return False
    return u > 0 and u > now_ms - grace_ms
def bo(accts):
    out = []
    for a in accts:
        u = float(a.get("rate_limited_until_ms"))
        out.append("%s until %s (Retry-After %ss)" % (a.get("email"),
                   datetime.datetime.fromtimestamp(u / 1000).strftime("%H:%M"), a.get("retry_after_secs", "?")))
    return "backoff " + ", ".join(out)
# outside-guard-bounced-on-nopoll (10 Dec 07:30Z): an account on the operator no-poll list is not
# polled on purpose, so its reading ages by design; it can never show a freeze (as in the watchdog
# and both preludes). Leave it out, or the guard bounces the broker 30 min into every pause.
live = [a for a in d.get("accounts") or [] if a.get("state") != "needs_login" and not a.get("nopoll")]
# Long-lived tokens (operator, 23 Dec 2026): an account on its long-lived token cannot be read by the
# usage poller at all (inference scope only), so its reading ages by design, like a no-poll account.
# Leave it out; with nothing else to judge, say so instead of "could not measure".
ll_active = [a for a in live if a.get("active") and a.get("usage_unmeasurable")]
live = [a for a in live if not a.get("usage_unmeasurable")]
# An INACTIVE account with no measurement age was never measured by this broker (a borrowed
# login): it cannot show a freeze, so it is left out rather than blinding the check
# (panel89b9:C0 - two borrowed logins read "unmeasured" on every run from 11:11 on 2026-09-26).
act_none = [a for a in live if a.get("active") and a.get("measured_age_min") is None]
inback = [a for a in live if backoff(a)]
live = [a for a in live if a.get("measured_age_min") is not None]
ages = [a.get("measured_age_min") for a in live]
if act_none and all(backoff(a) for a in act_none):
    # outside-guard-bounce-unmeasurable-active-2026-10-03: after a restart the active account has no
    # reading at all while its 429 back-off runs; that is not a broker fault either.
    print(bo(act_none))
elif ll_active and not live:
    print("longlived %s" % ll_active[0].get("email"))
elif not live or act_none:
    print("unmeasured")
elif all(x > lim for x in ages):
    # Every reading old, but a fresh 429 stamp proves the poller ran within the grace: not frozen.
    print(bo(inback) if inback else "frozen %s" % ",".join("%g" % x for x in ages))
elif any(a.get("active") and a.get("measured_age_min") > lim for a in live):
    # The ACTIVE account alone can freeze while the reserves keep refreshing (panelwf63a9:K2:
    # 3 h 20 min on 2026-09-24). Failover reads only that account, so this is a freeze too,
    # unless that account itself is in a 429 back-off (a reserve in back-off excuses nothing).
    act = [a for a in live if a.get("active") and a.get("measured_age_min") > lim]
    if all(backoff(a) for a in act):
        print(bo(act))
    else:
        print("frozen active %s" % ",".join("%g" % a.get("measured_age_min") for a in act))
else:
    print("ok")
' 2>/dev/null)"
verdict="${verdict:-unmeasured}"
# outside-guard-broker-in-unit-cgroup (journal 4 Oct 23:23-23:27, 31 Oct 21:35-21:39: "Unit process ...
# (nostromo-broker) remains running after unit stopped"). setsid leaves the session, not the cgroup, so a bounce
# from this oneshot service left the new broker inside nostromo-outside-guard.service, alive only because the
# unit says KillMode=process; any stop of the unit with the default KillMode=control-group kills it. The helper
# now runs in its own transient user scope, as startup.sh starts the stack (bin/nostromo-oom-scope.sh), so the
# broker it starts lives outside this unit. Without systemd-run or a user manager it runs as before.
restart_broker() {  # prints the restart helper's output; returns its exit code
  local helper="${NOSTROMO_GUARD_RESTART_HELPER:-$REPO/bin/nostromo-broker-restart-nobuild.sh}"
  if command -v systemd-run >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    # systemd-run --scope execs the helper itself, so the timeout also bounds a wedged user manager.
    timeout 60 systemd-run --user --scope --quiet --collect -p OOMPolicy=continue \
      --unit="nostromo-broker-bounce-$(date -u +%Y%m%dT%H%M%SZ)-$$" -- bash "$helper"
  else
    timeout 60 bash "$helper"
  fi
}
case "$verdict" in
  backoff*)
    log "usage: 429 back-off on ${verdict#backoff }; the broker waits out Retry-After itself (#982), a restart cannot fix a 429: NO bounce" ;;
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
      r="$(restart_broker 2>&1)"; rc=$?
      log "usage: broker restart rc=$rc: $(printf '%s' "$r" | tail -1)"
    fi ;;
  unmeasured)
    log "usage: could not measure (broker down or helper failed); no action" ;;
  longlived*)
    : "${verdict#longlived }: on its long-lived token; nothing the poller reads can freeze, so no bounce (not logged every run)" ;;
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
ROTATE_STAMP="$STATE_DIR/.outside-guard-last-rotate"
ROTATE_COOLDOWN_MIN="${NOSTROMO_GUARD_ROTATE_COOLDOWN_MIN:-10}"
# 3b (panel222b:C0/K0, 2026-09-26). A revoked login. On 2026-09-25 the broker failed the fleet over
# onto a BORROWED account (an access token lent by another host, no refresh token). At 15:00 local
# that token was revoked: every crew turn and every controller fire answered "401 OAuth access token
# has been revoked" for 17 h. This guard read the controller as "running" (it only knew rate_limit),
# the broker's failover only moves on utilisation, and the sync tool that moves off a dying borrowed
# login runs only inside /tick, which was dead. So when the controller's newest record is an
# authentication_failed error at least AUTH_GRACE_MIN old: swap the broker to an account that can
# refresh its own token (vault raw_oauth.refreshToken present; fresh, auto-enabled, not active; most
# 5h headroom first), at most once per AUTH_COOLDOWN_MIN, and file ONE critical escalation plus a
# desktop notification per episode. The broker writes the new login into the credentials file, so
# the controller's next scheduled fire and every crew turn authenticate again.
AUTH_GRACE_MIN="${NOSTROMO_GUARD_AUTH_GRACE_MIN:-3}"
AUTH_COOLDOWN_MIN="${NOSTROMO_GUARD_AUTH_COOLDOWN_MIN:-30}"
AUTH_STAMP="$STATE_DIR/.outside-guard-last-authswap"
AUTH_EPISODE="$STATE_DIR/.outside-guard-last-auth-episode"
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
def tail(p, n=400, win=16 * 1024 * 1024):
    # The last n lines, read from the END of the file. Reading a transcript whole to keep 400 lines cost
    # 8 to 12 GB every two minutes on files of 1 to 2 GB (backlog: outside-guard-reads-whole-transcripts-
    # every-two-minutes). The window grows only when it holds fewer than n whole lines.
    with open(p, "rb") as fh:
        size = fh.seek(0, 2)
        while True:
            start = max(0, size - win)
            fh.seek(start)
            lines = fh.read().decode("utf-8", "ignore").splitlines()
            if start == 0:
                return lines[-n:]
            if len(lines) > n:
                return lines[-n:]
            win *= 4
best, best_ts = "", ""
for f in glob.glob(os.path.join(os.environ["PROJ"], "*.jsonl")):
    try:
        if time.time() - os.path.getmtime(f) > 3 * 86400:
            continue
        lines = tail(f)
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
stopped="$(TX="$tx" GRACE="$RESUME_GRACE_MIN" AUTH_GRACE="$AUTH_GRACE_MIN" python3 -c '
import datetime, json, os
def tail(p, n=400, win=16 * 1024 * 1024):
    # The last n lines, read from the END of the file. Reading a transcript whole to keep 400 lines cost
    # 8 to 12 GB every two minutes on files of 1 to 2 GB (backlog: outside-guard-reads-whole-transcripts-
    # every-two-minutes). The window grows only when it holds fewer than n whole lines.
    with open(p, "rb") as fh:
        size = fh.seek(0, 2)
        while True:
            start = max(0, size - win)
            fh.seek(start)
            lines = fh.read().decode("utf-8", "ignore").splitlines()
            if start == 0:
                return lines[-n:]
            if len(lines) > n:
                return lines[-n:]
            win *= 4
try:
    lines = tail(os.environ.get("TX") or "")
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
err = last.get("error") if (last.get("type") == "assistant" and last.get("isApiErrorMessage")) else None
if err not in ("rate_limit", "authentication_failed"):
    print("running"); raise SystemExit
try:
    t = datetime.datetime.fromisoformat(str(last.get("timestamp")).replace("Z", "+00:00"))
except Exception:
    print("no-record"); raise SystemExit
age = (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds() / 60
if err == "authentication_failed":
    # panel222b:C0: a revoked login (401) ends every fire with error=authentication_failed.
    # The timestamp keys one episode, so the escalation is filed once per outage.
    print(("auth-stopped %.0f %s" if age >= float(os.environ["AUTH_GRACE"]) else "auth-fresh %.0f %s") % (age, last.get("timestamp")))
else:
    print(("limit-stopped %.0f" if age >= float(os.environ["GRACE"]) else "limit-fresh %.0f") % age)
' 2>/dev/null)"
case "${stopped:-no-record}" in
  auth-stopped*)
    set -- $stopped; aage="$2"; aep="$3"
    if [ -n "${NOSTROMO_BROKER_USAGE_FILE:-}" ]; then busage="$(cat "$NOSTROMO_BROKER_USAGE_FILE" 2>/dev/null)"
    else busage="$(printf 'header = "Authorization: Bearer %s"\n' "$(cat "$TOKF" 2>/dev/null)" | timeout 10 curl -s --config - "$BROKER/usage" 2>/dev/null)"; fi
    target="$(printf '%s' "$busage" | VAULT="${NOSTROMO_GUARD_VAULT_FILE:-${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/usage-accounts.json}" python3 -c '
import json, os, sys
try:
    d = json.load(sys.stdin); v = json.load(open(os.environ["VAULT"])).get("accounts") or {}
except Exception:
    print("unmeasured"); raise SystemExit
import time
now_ms = time.time() * 1000
c, ll = [], []
for a in d.get("accounts") or []:
    k = a.get("account_key")
    exp = a.get("token_expires_at_ms") or 0
    capped = (a.get("capped_until_ms") or 0) > now_ms
    # Long-lived tokens (operator, 23 Dec 2026): an unexpired long-lived token outlives every browser
    # login, so it is a target by that kind plus expiry (never by an empty refreshToken). The ACTIVE
    # account is one too when its dead login was a browser login: the broker writes its own
    # long-lived token. Measured accounts go by weekly use, those with no reading last. The active
    # account counts even when it reads needs_login: that is its dead BROWSER login, and its own
    # long-lived token keeps every lane on the same account, so it is taken before any other.
    if exp > now_ms and not capped and a.get("auto_enabled", True) \
            and (a.get("is_active") or a.get("state") != "needs_login") \
            and not (a.get("is_active") and a.get("usage_unmeasurable")):
        known = a.get("state") == "fresh"
        ll.append((0 if a.get("is_active") else 1, 0 if known else 1,
                   (a.get("seven_day") or {}).get("utilization") or 0, k, a.get("email") or k))
    if a.get("is_active") or a.get("state") != "fresh" or not a.get("auto_enabled", True):
        continue
    if not ((v.get(k) or {}).get("raw_oauth") or {}).get("refreshToken"):
        continue  # a borrowed login cannot refresh; it is what died
    c.append(((a.get("five_hour") or {}).get("utilization") or 0, k, a.get("email") or k))
own = [x for x in ll if x[0] == 0]
if own:
    _, _, u, k, e = own[0]; print("target %s %s %.0f long-lived" % (k, e, u))
elif c:
    u, k, e = min(c); print("target %s %s %.0f refresh-capable" % (k, e, u))
elif ll:
    _, _, u, k, e = min(ll); print("target %s %s %.0f long-lived" % (k, e, u))
else:
    print("none")
' 2>/dev/null)"
    if [ "$(cat "$AUTH_EPISODE" 2>/dev/null)" != "$aep" ]; then
      echo "$aep" > "$AUTH_EPISODE"
      ESC="${NOSTROMO_GUARD_ESCALATIONS:-$STATE_DIR/escalations.jsonl}"
      AGE="$aage" EP="$aep" TGT="${target:-unmeasured}" python3 -c '
import datetime, json, os
ts = datetime.datetime.now().astimezone().replace(microsecond=0).isoformat()
print(json.dumps({"ts": ts, "pane_id": "ctrl", "label": "ctrl", "severity": "critical", "state": "open",
  "id": "outside-guard:auth-stopped-" + os.environ["EP"],
  "reason": "outage: the controller has answered every fire with a 401 authentication_failed for %s min (since %s): the active login is revoked or expired, and the crew on the same login are dead too. Guard swap decision: %s." % (os.environ["AGE"], os.environ["EP"], os.environ["TGT"])}))
' >> "$ESC" 2>/dev/null
      [ "$DRY" = 1 ] || notify-send "NOSTROMO" "Active Claude login rejected (401) for ${aage} min; fleet stopped. Guard: ${target:-unmeasured}" 2>/dev/null || true
      log "controller: AUTH-STOPPED ${aage} min (401 authentication_failed since $aep); filed a critical escalation"
    fi
    now=$(date +%s); alast=0
    [ -f "$AUTH_STAMP" ] && alast=$(cat "$AUTH_STAMP" 2>/dev/null || echo 0)
    case "$alast" in ''|*[!0-9]*) alast=0 ;; esac
    case "${target:-unmeasured}" in
      target*)
        set -- $target; tkey="$2"; temail="$3"; tkind="${5:-refresh-capable}"
        if [ $(( (now - alast) / 60 )) -lt "$AUTH_COOLDOWN_MIN" ]; then
          log "controller: auth-stopped ${aage} min; swap to $temail SKIPPED (last swap $(( (now - alast) / 60 )) min ago, cooldown ${AUTH_COOLDOWN_MIN} min)"
        elif [ "$DRY" = 1 ]; then
          log "controller: auth-stopped ${aage} min; DRY would swap the broker to $temail ($tkind)"
        else
          echo "$now" > "$AUTH_STAMP"
          code="$(printf 'header = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\n' "$(cat "$TOKF" 2>/dev/null)" \
            | timeout 20 curl -s -o /dev/null -w '%{http_code}' --config - -X POST --data "{\"target_key\":\"$tkey\"}" "$BROKER/usage/swap" 2>/dev/null)"
          log "controller: auth-stopped ${aage} min; swapped the broker to $temail ($tkind), http=${code:-none}"
        fi ;;
      none)
        log "controller: auth-stopped ${aage} min; NO refresh-capable account to swap to (every other account is borrowed, stale, disabled or active) and no unexpired long-lived token; an operator /login is needed" ;;
      *)
        log "controller: auth-stopped ${aage} min; the broker usage or the vault could not be read; no swap" ;;
    esac ;;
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
elif a[0].get("usage_unmeasurable") and not a[0].get("capped_until_local"):
    # Operator, 23 Dec 2026: an account on its long-lived token that the poller cannot read. The
    # rate_limit stop IS the reading: mark it capped and rotate (POST /usage/capped).
    print("rotate %s" % a[0].get("email"))
elif a[0].get("unusable") or (a[0].get("five_hour_pct") or 0) >= 100 or (a[0].get("seven_day_pct") or 0) >= 100:
    print("capped %s" % a[0].get("email"))
else:
    print("usable %s" % a[0].get("email"))
' 2>/dev/null)"
    now=$(date +%s); last=0
    [ -f "$RESUME_STAMP" ] && last=$(cat "$RESUME_STAMP" 2>/dev/null || echo 0)
    case "$last" in ''|*[!0-9]*) last=0 ;; esac
    force_resume=0
    case "${acct:-unmeasured}" in
      rotate*)
        # The cap-driven switch (operator, 23 Dec 2026): at most once per ROTATE_COOLDOWN_MIN, so a
        # reserve that is capped too gets its own turn to prove it before the next rotation.
        rlast=0; [ -f "$ROTATE_STAMP" ] && rlast=$(cat "$ROTATE_STAMP" 2>/dev/null || echo 0)
        case "$rlast" in ''|*[!0-9]*) rlast=0 ;; esac
        if [ $(( (now - rlast) / 60 )) -lt "$ROTATE_COOLDOWN_MIN" ]; then
          log "controller: limit-stopped ${stopped#limit-stopped } min on ${acct#rotate } (long-lived, usage unmeasurable); rotation SKIPPED (last $(( (now - rlast) / 60 )) min ago, cooldown ${ROTATE_COOLDOWN_MIN} min)"
        elif [ "$DRY" = 1 ]; then
          log "controller: limit-stopped ${stopped#limit-stopped } min on ${acct#rotate } (long-lived, usage unmeasurable); DRY would mark it capped and rotate (POST /usage/capped), then resume"
        else
          echo "$now" > "$ROTATE_STAMP"
          if [ -n "${NOSTROMO_BROKER_CAPPED_FILE:-}" ]; then cresp="$(cat "$NOSTROMO_BROKER_CAPPED_FILE" 2>/dev/null)"
          else cresp="$(printf 'header = "Authorization: Bearer %s"\nheader = "Content-Type: application/json"\n' "$(cat "$TOKF" 2>/dev/null)" \
            | timeout 30 curl -s --config - -X POST --data '{}' "$BROKER/usage/capped" 2>/dev/null)"; fi
          rot="$(printf '%s' "$cresp" | python3 -c '
import json, sys
try:
    c = (json.load(sys.stdin).get("capped") or {})
except Exception:
    print("error unreadable"); raise SystemExit
print(("swapped %s" % c.get("target")) if c.get("swapped") else ("none %s" % (c.get("error") or "no target")))
' 2>/dev/null)"
          log "controller: limit-stopped on ${acct#rotate } (long-lived, usage unmeasurable); marked capped, rotation: ${rot:-error}"
          case "$rot" in swapped*) acct="usable ${rot#swapped }"; force_resume=1 ;; esac
        fi ;;
    esac
    case "${acct:-unmeasured}" in
      rotate*) ;;
      usable*)
        if [ "$force_resume" = 0 ] && [ $(( (now - last) / 60 )) -lt "$RESUME_COOLDOWN_MIN" ]; then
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
# record for the next tick and the operator surface, and page the operator's -ask channel (page()).
# With Linger=no this timer dies with the user session and nothing here can alarm anyone; noded has
# Linger=yes since 4 Dec 2026, and on 19 Dec the broker and this timer outlived the desktop. It covers
# the controller dying or stopping while the user manager lives (a desktop crash that takes the term
# windows with it, an OOM kill, a usage stop that never auto-continues).
# outside-guard-ignores-standdown (outside-guard:xo-silent-2026-11-03T15:07:48, filed 16:08 inside the 15:08:20
# stand-down): an operator or XO /nostromo-standdown stops the loops on purpose, so a silence while the newest
# loop-events.jsonl row (which /nostromo-standdown and /nostromo-standup append) is a standdown is not an outage
# and files nothing. After a standup the silence is timed from the standup, not from the last pre-stand-down row,
# so the first guard run after /nostromo-standup cannot file the stand-down itself as an outage. bin/nostromo-loop-
# stats.py reads the same file the same way (stood_down_spans).
SILENT_MIN="${NOSTROMO_GUARD_SILENT_MIN:-60}"
SILENT_STAMP="$STATE_DIR/.outside-guard-last-silent"
STANDDOWN_STAMP="$STATE_DIR/.outside-guard-last-standdown"
DEC_DIR="${NOSTROMO_GUARD_DECISION_DIR:-$STATE_DIR}"
LOOP_EVENTS="${NOSTROMO_GUARD_LOOP_EVENTS:-$STATE_DIR/loop-events.jsonl}"
silent="$(DEC_DIR="$DEC_DIR" SILENT_MIN="$SILENT_MIN" LOOP_EVENTS="$LOOP_EVENTS" python3 -c '
import datetime, glob, json, os
def when(s):
    try:
        t = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None
    return t if t.tzinfo else t.astimezone()
ev = []
try:
    for l in open(os.environ["LOOP_EVENTS"], errors="ignore"):
        try:
            r = json.loads(l)
        except Exception:
            continue
        t = when(r.get("ts")) if isinstance(r, dict) else None
        if t is not None and r.get("action") in ("standdown", "standup"):
            ev.append((t, r["action"]))
except OSError:
    pass
last = max(ev, key=lambda e: e[0]) if ev else None
if last and last[1] == "standdown":
    print("stood-down %s" % last[0].isoformat()); raise SystemExit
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
    if last and last[0] > newest:
        newest = last[0]   # the silence clock starts no earlier than the latest standup
    age = (datetime.datetime.now(datetime.timezone.utc) - newest).total_seconds() / 60
    print(("silent %.0f %s" if age >= float(os.environ["SILENT_MIN"]) else "live %.0f %s") % (age, newest.isoformat()))
' 2>/dev/null)"
case "$silent" in
  stood-down*)
    sd="${silent#stood-down }"
    if [ "$(cat "$STANDDOWN_STAMP" 2>/dev/null)" != "$sd" ]; then
      echo "$sd" > "$STANDDOWN_STAMP"
      log "controller: loops stood down since $sd (loop-events.jsonl, no later standup); silence is not an outage, nothing filed"
    fi ;;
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
      page "NOSTROMO on $(hostname -s): the XO has been silent for $age min (last tick $newest) and the loops are not stood down, so the fleet is unsupervised. If the desktop session died: log in, run ./startup.sh --restart in $REPO, then /nostromo-standup in the XO."
    fi ;;
esac

# 5. Close a silent-controller row once the controller is back (panelwfe9a99a:M4, panelwf2e97e5:M6,
# panelwfd58218:M4, panelwf0670d8:M1). Step 4 opened xo-silent rows and nothing closed them, so the
# escalation-aging gate kept every past outage as an overdue open row long after the XO returned.
# The condition is mechanical: the row's id names the newest row before the silence, and the outage
# is over once a decision row or floor run is stamped after it. The close is the shape
# bin/nostromo-escalation-close.py writes, state stood_down (the condition cleared; no code fixed it,
# so a `resolved` close would need a backing artifact the guard cannot cite), with the gap as fields:
# gap_from, gap_to (= resumed_ts, the first resumed row), gap_min, resumed_by. Never while the silence
# holds; never under 6 min after filing (escalation-aging refuses a decision close under 5); once per
# row, and not after a decision close (stood_down / superseded / operator_gated) someone else wrote. A
# hand `resolved` close does not stop it: unbacked, escalation-aging refuses it (resolved-unbacked;
# the 2026-10-04 power-loss row of panelwf2e97e5:M6 stayed overdue that way). The critical guard rows
# (auth-stopped, resume-failed) are left open: escalation-aging honours no stand-down of a critical,
# so they close by a backed resolve or a named supersede (panel266a:C0).
ESC="${NOSTROMO_GUARD_ESCALATIONS:-$STATE_DIR/escalations.jsonl}"
back="$(ESC="$ESC" DEC_DIR="$DEC_DIR" python3 -c '
import datetime, glob, json, os
P = "outside-guard:xo-silent-"
esc, d = os.environ["ESC"], os.environ["DEC_DIR"]
def ts(s):
    try:
        t = datetime.datetime.fromisoformat(str(s))
    except Exception:
        return None
    return t if t.tzinfo else t.astimezone()
rows = []
try:
    for l in open(esc, errors="ignore"):
        try:
            r = json.loads(l)
        except Exception:
            continue
        if isinstance(r, dict):
            rows.append(r)
except OSError:
    raise SystemExit
closed, opened = set(), {}
for r in rows:
    c = str(r.get("closes") or "").strip()
    if not c and str(r.get("reason") or "").startswith("resolved:"):
        c = str(r.get("reason"))[len("resolved:"):].strip()
    if c:
        if r.get("by") == "outside-guard" or str(r.get("state") or "") in ("stood_down", "superseded", "operator_gated"):
            closed.add(c)
    elif str(r.get("id") or "").startswith(P) and r.get("state") == "open":
        opened.setdefault(str(r["id"]), r)
now = datetime.datetime.now().astimezone().replace(microsecond=0)
todo = []
for i, r in opened.items():
    frm, filed = ts(i[len(P):]) if "T" in i[len(P):] else None, ts(r.get("ts"))
    if i in closed or frm is None or filed is None or (now - filed).total_seconds() < 360:
        continue
    todo.append((i, frm))
if not todo:
    raise SystemExit
day = (min(f for _, f in todo) - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
seen = []
srcs = [(f, "decision-row") for f in sorted(glob.glob(os.path.join(d, "orchestrator-*.jsonl")))
        if os.path.basename(f)[len("orchestrator-"):] >= day]
for f, kind in srcs + [(os.path.join(d, "instruments", "floor-history.jsonl"), "floor-run")]:
    try:
        for l in open(f, errors="ignore"):
            try:
                t = ts(json.loads(l)["ts"])
            except Exception:
                continue
            if t is not None:
                seen.append((t, kind))
    except OSError:
        continue
with open(esc, "a") as fh:
    for i, frm in todo:
        after = [s for s in seen if s[0] > frm]
        if not after:
            continue    # still silent: the condition that opened the row holds
        to, kind = min(after, key=lambda s: s[0])
        gap = (to - frm).total_seconds() / 60
        stamp = now.isoformat()
        fh.write(json.dumps({"ts": stamp, "label": "resolution", "reason": "resolved:" + i, "closes": i,
          "state": "stood_down", "by": "outside-guard", "closed_at": stamp, "closes_n": 1,
          "close_reason": "stood down by the outside guard: the controller is back, so this outage no longer holds. "
            "Silent %.0f min, from %s to the first %s at %s. The cause belongs in the record from the journal." % (
            gap, frm.isoformat(), kind.replace("-", " "), to.isoformat()),
          "gap_from": frm.isoformat(), "gap_to": to.isoformat(), "gap_min": round(gap),
          "resumed_ts": to.isoformat(), "resumed_by": kind}) + "\n")
        print("BACK after %.0f min silent (%s to %s, %s); stood down outage row %s" % (gap, frm.isoformat(), to.isoformat(), kind, i))
' 2>/dev/null)"
[ -n "$back" ] && printf '%s\n' "$back" | while IFS= read -r l; do log "controller: $l"; done
exit 0
