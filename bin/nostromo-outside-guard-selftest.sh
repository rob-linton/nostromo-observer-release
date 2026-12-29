#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-outside-guard-selftest.sh — prove the outside-session guard's frozen-usage decision.
# Runs the guard in --dry-run against synthetic usage JSON (NOSTROMO_USAGE_JSON_FILE) with a
# throwaway state dir, so it never restarts the real broker. The disk step runs in DRY mode.
#   A  every logged-in account stale > 30 min      -> "DRY would restart the broker"
#   B  one logged-in account fresh                 -> no restart line
#   C  a needs_login account never counts as fresh or stale: the others decide
#   D  a bounce inside the cooldown                -> "bounce SKIPPED"
#   E  the helper reports an error                 -> "could not measure", no restart
#   F  the guard exits 0 in every case
#   R1 limit-stopped >= grace, active usable        -> "DRY would resume the controller"
#   R2 active account still capped                  -> "resume WAITING", no resume
#   R3 last record is a normal turn (not stopped)   -> no controller line at all
#   R4 limit stop younger than the grace            -> no resume
#   R5 a resume inside the cooldown                 -> "resume SKIPPED"
#   R6 a trailing system record after the stop      -> still resumes (system records skipped)
#   R7 a resume >= 4 min old, still limit-stopped   -> "RESUME FAILED" + a critical escalation, once per resume
#   R8 a resume < 4 min old                        -> no failure report yet
#   R9 transcript chosen by newest record, not mtime -> resumes from the controller's file
#   R10 a transcript larger than the guard's read window (it reads the END, never the whole file) -> still resumes
#   R11 the last record alone is larger than the window -> the window grows, still resumes
#   S1 newest decision row >= 60 min old            -> "SILENT" + one high escalation
#   S2 the same outage on the next run              -> no second escalation
#   S1p/S2p the same outage                         -> the operator is paged once ("DRY would page")
#   S3 newest decision row fresh                     -> no SILENT line
#   S4 no decision log at all                        -> no SILENT line
#   S5 old decision rows, a fresh floor run          -> no SILENT line (a tick with no crew)
#   S6 newest loop event a standdown, rows 90 min old -> no SILENT line, no row, the stand-down logged once
#   S7 stood up 70 min ago, no tick since             -> SILENT, timed from the standup (70 min)
#   S8 stood up 2 min ago after a long stand-down     -> no SILENT line (the stand-down is not an outage)
#   S9 an old stand-down closed by a standup          -> SILENT as before (non-vacuity)
#   A1 401 stop >= grace, a refresh-capable reserve  -> "DRY would swap the broker to local@x"
#   A2 a borrowed reserve with MORE headroom          -> never chosen (it cannot refresh)
#   A3 one critical escalation per 401 episode        -> filed once across two runs
#   A4 every other account borrowed                   -> "NO refresh-capable account"
#   A5 a 401 younger than the grace                   -> no AUTH line
#   A6 a swap inside the cooldown                     -> "swap to local@x SKIPPED"
#   L1-L3 an active account on its long-lived token     -> never a freeze, never "could not measure"; reserves still judged
#   L4-L6 limit-stopped on a long-lived account         -> "DRY would mark it capped and rotate"; cooldown; a marked one WAITS
#   L7-L8 401 with only long-lived reserves              -> swap to an unexpired one (the active's own first), never an expired one
#   L9-L10 401, the dead login reads needs_login         -> the active's own long-lived token before a refresh-capable reserve
#   K1 active in a live 429 back-off (12 Oct)          -> "429 back-off", no restart
#   K2 all old, Retry-After 0 stamp 91 s past (13 Oct) -> "429 back-off", no restart
#   K3 active never measured, in back-off              -> "429 back-off", not "could not measure"
#   K4 a 429 stamp 20 min past (poller stopped)        -> restart (non-vacuity)
#   K5 a reserve in back-off, the active frozen        -> restart
#   X1 xo-silent row, decision rows resumed            -> one stood_down close with the gap recorded
#   X2 the next run                                    -> no second close
#   X3 still silent (no row after the gap began)       -> no close
#   X4 resumed, but the row was filed < 5 min ago      -> no close yet (escalation-aging refuses it)
#   X5 resumed by a floor run only                     -> closed, resumed_by floor-run
#   X6 the row already carries a decision close        -> no guard close
#   X6b/c an unbacked hand `resolved` close (M6 shape) -> the guard closes it; escalation-aging agrees
#   X7 escalation-aging reads the X1 row as resolved, the X3 row as open
#   X8 a critical guard row (auth-stopped) is never closed by this step
# Exit 0 = all pass, 1 = a check failed.
set -uo pipefail
G="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/nostromo-outside-guard.sh"
[ -f "$G" ] || { echo "selftest: no guard at $G"; exit 1; }
F="$(mktemp -d "${TMPDIR:-/var/tmp}/outside-guard-selftest.XXXXXX")" || exit 1
trap 'rm -rf "$F"' EXIT
fail=0; n=0

acct() { printf '{"email":"%s","state":"%s","measured_age_min":%s}' "$1" "$2" "$3"; }
run() {  # $1 = case dir, $2 = usage json
  mkdir -p "$F/$1"; printf '%s' "$2" > "$F/$1/usage.json"
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
check() {  # $1 id, $2 case, $3 present|absent, $4 text
  n=$((n+1))
  if grep -qF -- "$4" "$F/$2/outside-guard.log" 2>/dev/null; then got=present; else got=absent; fi
  rc=$(cat "$F/$2/rc")
  if [ "$got" = "$3" ] && [ "$rc" = 0 ]; then echo "PASS $1 ($3: $4)"
  else echo "FAIL $1 (expected $3, got $got, rc=$rc: $4)"; fail=1; fi
}

run a "{\"accounts\":[$(acct x fresh 45),$(acct y fresh 40)]}"
check A a present "DRY would restart the broker"
run b "{\"accounts\":[$(acct x fresh 45),$(acct y fresh 1.2)]}"
check B b absent "restart the broker"
run c "{\"accounts\":[$(acct x fresh 1.0),$(acct z needs_login 2600)]}"
check C1 c absent "restart the broker"
run c2 "{\"accounts\":[$(acct x fresh 50),$(acct z needs_login 0.1)]}"
check C2 c2 present "DRY would restart the broker"
mkdir -p "$F/d"; date +%s > "$F/d/.outside-guard-last-bounce"
run d "{\"accounts\":[$(acct x fresh 45)]}"
check D d present "bounce SKIPPED"
run e '{"error":"could not read broker /usage","accounts":[]}'
check E e present "could not measure"
# panelwf63a9:K2: the ACTIVE account's reading is frozen while a reserve stays fresh.
run f '{"accounts":[{"email":"a@x","state":"fresh","measured_age_min":45,"active":true},{"email":"r@x","state":"fresh","measured_age_min":1.1,"active":false}]}'
check F1 f present "DRY would restart the broker"
check F2 f present "frozen active 45"
# ...and a stale RESERVE with a fresh active account is not a freeze.
run g '{"accounts":[{"email":"a@x","state":"fresh","measured_age_min":1.1,"active":true},{"email":"r@x","state":"fresh","measured_age_min":45,"active":false}]}'
check G g absent "restart the broker"
# panel89b9:C0: an inactive never-measured (borrowed) account must not blind the frozen check...
run h '{"accounts":[{"email":"a@x","state":"fresh","measured_age_min":45,"active":true},{"email":"b@x","state":"stale","measured_age_min":null,"active":false}]}'
check H1 h present "DRY would restart the broker"
run h2 '{"accounts":[{"email":"a@x","state":"fresh","measured_age_min":1.0,"active":true},{"email":"b@x","state":"stale","measured_age_min":null,"active":false}]}'
check H2 h2 absent "could not measure"
check H3 h2 absent "restart the broker"
# ...but an ACTIVE account with no measurement age still reads as unmeasured.
run h4 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":null,"active":true},{"email":"b@x","state":"fresh","measured_age_min":1.0,"active":false}]}'
check H4 h4 present "could not measure"
# K1-K6 (outside-guard-bounces-broker-on-429*, outside-guard-bounce-unmeasurable-active-2026-10-03):
# an account whose last poll answered 429 is the broker waiting out Retry-After (#982), not a frozen
# poller. A restart cannot fix it (it rotated every pane id on 3, 12 and 13 Oct): log it, never bounce.
nowms=$(( $(date +%s) * 1000 ))
# K1, 12 Oct 00:57 shape: active measured 31 min ago, Retry-After 3600, back-off 32 min ahead.
run k1 "{\"accounts\":[{\"email\":\"a@x\",\"state\":\"stale\",\"measured_age_min\":31,\"active\":true,\"rate_limited_until_ms\":$(( nowms + 1920000 )),\"retry_after_secs\":3600},{\"email\":\"r@x\",\"state\":\"fresh\",\"measured_age_min\":1.1,\"active\":false}]}"
check K1a k1 absent "restart the broker"
check K1b k1 present "429 back-off"
# K2, 13 Oct 05:59 shape: every account old, Retry-After 0, the stamp 91 s past (re-polled every 3 min).
run k2 "{\"accounts\":[{\"email\":\"a@x\",\"state\":\"stale\",\"measured_age_min\":45,\"active\":true,\"rate_limited_until_ms\":$(( nowms - 91000 )),\"retry_after_secs\":0},{\"email\":\"r@x\",\"state\":\"stale\",\"measured_age_min\":40,\"active\":false}]}"
check K2a k2 absent "restart the broker"
check K2b k2 present "429 back-off"
# K3: the active account never measured (after a restart) while in back-off: back-off, not "could not measure".
run k3 "{\"accounts\":[{\"email\":\"a@x\",\"state\":\"stale\",\"measured_age_min\":null,\"active\":true,\"rate_limited_until_ms\":$(( nowms + 600000 )),\"retry_after_secs\":600},{\"email\":\"r@x\",\"state\":\"fresh\",\"measured_age_min\":1.0,\"active\":false}]}"
check K3a k3 present "429 back-off"
check K3b k3 absent "could not measure"
# K4 non-vacuity: a stamp 20 min past means the poller stopped after a 429; that is a freeze again.
run k4 "{\"accounts\":[{\"email\":\"a@x\",\"state\":\"stale\",\"measured_age_min\":45,\"active\":true,\"rate_limited_until_ms\":$(( nowms - 1200000 )),\"retry_after_secs\":0},{\"email\":\"r@x\",\"state\":\"fresh\",\"measured_age_min\":1.1,\"active\":false}]}"
check K4 k4 present "DRY would restart the broker"
# K5: a RESERVE in back-off does not excuse a frozen ACTIVE account (only the account's own 429 does).
run k5 "{\"accounts\":[{\"email\":\"a@x\",\"state\":\"stale\",\"measured_age_min\":45,\"active\":true},{\"email\":\"r@x\",\"state\":\"stale\",\"measured_age_min\":1.1,\"active\":false,\"rate_limited_until_ms\":$(( nowms + 600000 )),\"retry_after_secs\":600}]}"
check K5 k5 present "DRY would restart the broker"

# N1-N3 (outside-guard-bounced-on-nopoll, 10 Dec 07:30Z): an account on the no-poll list ages by design.
# N1: the ACTIVE account paused and 32 min old, a reserve fresh: no bounce.
run n1 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":32,"active":true,"nopoll":true},{"email":"r@x","state":"fresh","measured_age_min":1.1,"active":false}]}'
check N1 n1 absent "restart the broker"
# N2: after a restart the paused active account has no reading at all: not "could not measure".
run n2 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":null,"active":true,"nopoll":true},{"email":"r@x","state":"fresh","measured_age_min":1.0,"active":false}]}'
check N2 n2 absent "could not measure"
# N3 non-vacuity: a paused reserve does not excuse a frozen, unpaused ACTIVE account.
run n3 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":45,"active":true},{"email":"r@x","state":"stale","measured_age_min":90,"active":false,"nopoll":true}]}'
check N3 n3 present "DRY would restart the broker"

# Controller resume (step 3). A usable active account, a limit-stopped transcript, a controller pane.
tx() {  # $1 case dir, $2 minutes ago, $3 kind: limit|normal, $4 add a trailing system record (1/0)
  mkdir -p "$F/$1"; ts="$(date -u -d "-$2 min" +%Y-%m-%dT%H:%M:%S.000Z)"
  if [ "$3" = limit ]; then
    printf '{"type":"assistant","isApiErrorMessage":true,"error":"rate_limit","timestamp":"%s","message":{"content":[{"type":"text","text":"You have hit your weekly limit"}]}}\n' "$ts" > "$F/$1/tx.jsonl"
  else
    printf '{"type":"assistant","timestamp":"%s","message":{"content":[{"type":"text","text":"tick done"}]}}\n' "$ts" > "$F/$1/tx.jsonl"
  fi
  [ "$4" = 1 ] && printf '{"type":"system","timestamp":"%s","content":"Automatic continue stopped"}\n' "$ts" >> "$F/$1/tx.jsonl"
  printf '[{"pane_id":"ctl-1","role":"controller","connected":true},{"pane_id":"w-1","role":"worker","connected":true}]' > "$F/$1/panes.json"
}
runr() {  # $1 case dir, $2 active-account usable|capped
  if [ "$2" = usable ]; then a='{"email":"u@x","state":"fresh","measured_age_min":1,"active":true,"five_hour_pct":2,"seven_day_pct":40}'
  else a='{"email":"c@x","state":"fresh","measured_age_min":1,"active":true,"unusable":true,"five_hour_pct":0,"seven_day_pct":100}'; fi
  printf '{"accounts":[%s]}' "$a" > "$F/$1/usage.json"
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_TRANSCRIPT="$F/$1/tx.jsonl" NOSTROMO_PANES_JSON_FILE="$F/$1/panes.json" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
tx r1 20 limit 0; runr r1 usable
check R1 r1 present "DRY would resume the controller (ctl-1) with /tick"
tx r2 20 limit 0; runr r2 capped
check R2a r2 present "resume WAITING"
check R2b r2 absent "would resume the controller"
tx r3 20 normal 0; runr r3 usable
check R3 r3 absent "controller:"
tx r4 3 limit 0; runr r4 usable
check R4 r4 absent "would resume the controller"
tx r5 20 limit 0; date +%s > "$F/r5/.outside-guard-last-resume"; runr r5 usable
check R5 r5 present "resume SKIPPED"
tx r7 20 limit 0; echo $(( $(date +%s) - 300 )) > "$F/r7/.outside-guard-last-resume"; runr r7 usable
check R7a r7 present "RESUME FAILED"
n=$((n+1)); if grep -q '"severity": "critical"' "$F/r7/escalations.jsonl" 2>/dev/null; then echo "PASS R7b (critical escalation filed)"; else echo "FAIL R7b (no escalation row)"; fail=1; fi
runr r7 usable
n=$((n+1)); c=$(grep -c 'RESUME FAILED' "$F/r7/outside-guard.log"); if [ "$c" = 1 ]; then echo "PASS R7c (reported once per resume)"; else echo "FAIL R7c (reported $c times)"; fail=1; fi
tx r8 20 limit 0; echo $(( $(date +%s) - 60 )) > "$F/r8/.outside-guard-last-resume"; runr r8 usable
check R8 r8 absent "RESUME FAILED"
tx r6 20 limit 1; runr r6 usable
check R6 r6 present "DRY would resume the controller (ctl-1) with /tick"

# R9 (paneld31b:K4): the controller transcript is chosen by its newest RECORD, not by file mtime.
# An idle second session's file is touched last (newest mtime) but its newest record is 2 days old;
# the real controller file holds a 20-min-old limit stop. The guard must pick the controller file.
mkdir -p "$F/r9/proj"
ts_ctl=$(date -u -d '-20 min' +%Y-%m-%dT%H:%M:%S.000Z); ts_old=$(date -u -d '-2 days' +%Y-%m-%dT%H:%M:%S.000Z)
printf '{"type":"assistant","isApiErrorMessage":true,"error":"rate_limit","timestamp":"%s","message":{"content":[{"type":"text","text":"You have hit your weekly limit"}]}}\n' "$ts_ctl" > "$F/r9/proj/ctl.jsonl"
touch -d '-15 min' "$F/r9/proj/ctl.jsonl"
printf '{"type":"assistant","timestamp":"%s","message":{"content":[{"type":"text","text":"idle"}]}}\n' "$ts_old" > "$F/r9/proj/idle.jsonl"
touch "$F/r9/proj/idle.jsonl"
printf '[{"pane_id":"ctl-1","role":"controller","connected":true},{"pane_id":"w-1","role":"worker","connected":true}]' > "$F/r9/panes.json"
printf '{"accounts":[{"email":"u@x","state":"fresh","measured_age_min":1,"active":true,"five_hour_pct":2,"seven_day_pct":40}]}' > "$F/r9/usage.json"
NOSTROMO_USAGE_JSON_FILE="$F/r9/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/r9" \
  NOSTROMO_CONTROLLER_PROJECT_DIR="$F/r9/proj" NOSTROMO_PANES_JSON_FILE="$F/r9/panes.json" \
  bash "$G" --dry-run >/dev/null 2>&1
echo $? > "$F/r9/rc"
check R9 r9 present "DRY would resume the controller (ctl-1) with /tick"

# R10, R11: the guard reads only the end of a transcript (16 MB, growing when that holds too few lines).
# Reading each one whole cost 8 to 12 GB every two minutes on transcripts of 1 to 2 GB.
# R10: 17 MB in one old record, 500 small old records, then a 20-min-old limit stop: the cut falls inside
# the big record and the stop is still the last record read. R11: the limit stop itself is 17 MB.
big() {  # $1 case dir, $2 kind: tail|last
  mkdir -p "$F/$1/proj"
  python3 - "$F/$1/proj/ctl.jsonl" "$ts_ctl" "$ts_old" "$2" <<'PY'
import json, sys
path, ts_ctl, ts_old, kind = sys.argv[1:5]
pad = "x" * (17 * 1024 * 1024)
old = lambda text: json.dumps({"type": "assistant", "timestamp": ts_old, "message": {"content": [{"type": "text", "text": text}]}})
stop = lambda text: json.dumps({"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit", "timestamp": ts_ctl,
                                "message": {"content": [{"type": "text", "text": text}]}})
with open(path, "w") as fh:
    if kind == "tail":
        fh.write(old(pad) + "\n")
        for i in range(500):
            fh.write(old("tick %d done" % i) + "\n")
        fh.write(stop("You have hit your weekly limit") + "\n")
    else:
        fh.write(old("tick done") + "\n")
        fh.write(stop("You have hit your weekly limit " + pad) + "\n")
PY
  touch -d '-15 min' "$F/$1/proj/ctl.jsonl"
  printf '[{"pane_id":"ctl-1","role":"controller","connected":true},{"pane_id":"w-1","role":"worker","connected":true}]' > "$F/$1/panes.json"
  printf '{"accounts":[{"email":"u@x","state":"fresh","measured_age_min":1,"active":true,"five_hour_pct":2,"seven_day_pct":40}]}' > "$F/$1/usage.json"
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_PROJECT_DIR="$F/$1/proj" NOSTROMO_PANES_JSON_FILE="$F/$1/panes.json" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
big r10 tail
check R10 r10 present "DRY would resume the controller (ctl-1) with /tick"
big r11 last
check R11 r11 present "DRY would resume the controller (ctl-1) with /tick"

# S1-S4 (panel35f5:K1): a silent controller is filed once per outage, keyed on the newest row.
sil() {  # $1 case dir, $2 minutes ago of the newest decision row ("" = no log)
  mkdir -p "$F/$1"; printf '{"accounts":[]}' > "$F/$1/usage.json"
  if [ -n "$2" ]; then
    printf '{"ts":"%s","pane_id":"x"}\n{"ts":"%s","pane_id":"x"}\n' "$(date -d "-$(( $2 + 30 )) min" --iso-8601=seconds)" \
      "$(date -d "-$2 min" --iso-8601=seconds)" > "$F/$1/orchestrator-$(date +%Y-%m-%d).jsonl"
  fi
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_PROJECT_DIR="$F/$1/none" bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
sil s1 90
check S1 s1 present "controller: SILENT, no decision row or floor run for 90 min"
n=$((n+1)); c=$(grep -c '"severity": "high"' "$F/s1/escalations.jsonl" 2>/dev/null); if [ "$c" = 1 ]; then echo "PASS S1e (one high escalation)"; else echo "FAIL S1e ($c escalations)"; fail=1; fi
NOSTROMO_USAGE_JSON_FILE="$F/s1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/s1" NOSTROMO_CONTROLLER_PROJECT_DIR="$F/s1/none" bash "$G" --dry-run >/dev/null 2>&1
n=$((n+1)); c=$(grep -c 'xo-silent' "$F/s1/escalations.jsonl"); if [ "$c" = 1 ]; then echo "PASS S2 (filed once per outage)"; else echo "FAIL S2 (filed $c times)"; fail=1; fi
# S1p/S2p (xo-silent-alert-never-pages-operator-20261027): the outage is paged to the operator once, not only filed.
check S1p s1 present "page: DRY would page: NOSTROMO on"
n=$((n+1)); c=$(grep -c 'page: DRY would page' "$F/s1/outside-guard.log"); if [ "$c" = 1 ]; then echo "PASS S2p (paged once per outage)"; else echo "FAIL S2p (paged $c times)"; fail=1; fi
sil s3 10
check S3 s3 absent "SILENT"
sil s4 ""
check S4 s4 absent "SILENT"
mkdir -p "$F/s5/instruments"; printf '{"ts":"%s","close_or_block":"CLEAR"}\n' "$(date -d '-5 min' --iso-8601=seconds)" > "$F/s5/instruments/floor-history.jsonl"
sil s5 90
check S5 s5 absent "SILENT"
# S6-S9 (outside-guard-ignores-standdown: outside-guard:xo-silent-2026-11-03T15:07:48 was filed at 16:08, inside
# the 15:08:20 stand-down). The newest loop-events.jsonl row decides: a standdown with no later standup files nothing.
lev() {  # $1 case dir, then pairs: action minutes-ago
  local d="$1"; shift; : > "$F/$d/loop-events.jsonl"
  while [ $# -ge 2 ]; do
    printf '{"ts":"%s","action":"%s","by":"operator"}\n' "$(date -d "-$2 min" --iso-8601=seconds)" "$1" >> "$F/$d/loop-events.jsonl"
    shift 2
  done
}
mkdir -p "$F/s6"; lev s6 standup 300 standdown 89; sil s6 90
check S6 s6 absent "SILENT"
check S6b s6 present "loops stood down since"
n=$((n+1)); if [ ! -s "$F/s6/escalations.jsonl" ]; then echo "PASS S6c (no xo-silent row while stood down)"; else echo "FAIL S6c (filed: $(cat "$F/s6/escalations.jsonl"))"; fail=1; fi
sil s6 90
n=$((n+1)); c=$(grep -c 'loops stood down since' "$F/s6/outside-guard.log"); if [ "$c" = 1 ]; then echo "PASS S6d (the stand-down is logged once, not every 2 min)"; else echo "FAIL S6d (logged $c times)"; fail=1; fi
mkdir -p "$F/s7"; lev s7 standdown 89 standup 70; sil s7 90
check S7 s7 present "controller: SILENT, no decision row or floor run for 70 min"
mkdir -p "$F/s8"; lev s8 standdown 89 standup 2; sil s8 90
check S8 s8 absent "SILENT"
n=$((n+1)); if [ ! -s "$F/s8/escalations.jsonl" ]; then echo "PASS S8b (just stood up: the stand-down is not filed as an outage)"; else echo "FAIL S8b (filed: $(cat "$F/s8/escalations.jsonl"))"; fail=1; fi
mkdir -p "$F/s9"; lev s9 standdown 300 standup 200; sil s9 90
check S9 s9 present "controller: SILENT, no decision row or floor run for 90 min"

# A1-A6 (panel222b:C0/K0): a revoked login (401 authentication_failed) swaps the broker to an
# account that can refresh its own token, never to a borrowed one.
au() {  # $1 case dir, $2 minutes ago of the 401, $3 borrowed-only (1/0)
  mkdir -p "$F/$1"; ts="$(date -u -d "-$2 min" +%Y-%m-%dT%H:%M:%S.000Z)"
  printf '{"type":"assistant","isApiErrorMessage":true,"error":"authentication_failed","timestamp":"%s","message":{"content":[{"type":"text","text":"Please run /login · API Error: 401 OAuth access token has been revoked"}]}}\n' "$ts" > "$F/$1/tx.jsonl"
  printf '{"accounts":[{"email":"dead@x","state":"fresh","measured_age_min":1,"active":true}]}' > "$F/$1/usage.json"
  if [ "$3" = 1 ]; then loc='"k-local":{"raw_oauth":{"accessToken":"a"}}'; else loc='"k-local":{"raw_oauth":{"accessToken":"a","refreshToken":"r"}}'; fi
  printf '{"accounts":{"k-dead":{"raw_oauth":{"accessToken":"a"}},"k-borrowed":{"raw_oauth":{"accessToken":"a"}},%s}}' "$loc" > "$F/$1/vault.json"
  printf '{"accounts":[{"account_key":"k-dead","email":"dead@x","is_active":true,"state":"fresh","auto_enabled":true,"five_hour":{"utilization":10}},{"account_key":"k-borrowed","email":"borrowed@x","is_active":false,"state":"fresh","auto_enabled":true,"five_hour":{"utilization":0}},{"account_key":"k-local","email":"local@x","is_active":false,"state":"fresh","auto_enabled":true,"five_hour":{"utilization":30}}]}' > "$F/$1/busage.json"
}
runa() {
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_TRANSCRIPT="$F/$1/tx.jsonl" NOSTROMO_BROKER_USAGE_FILE="$F/$1/busage.json" \
    NOSTROMO_GUARD_VAULT_FILE="$F/$1/vault.json" NOSTROMO_GUARD_DECISION_DIR="$F/$1/none" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
au a1 20 0; runa a1
check A1 a1 present "DRY would swap the broker to local@x (refresh-capable)"
check A2 a1 absent "swap the broker to borrowed@x"
runa a1
n=$((n+1)); c=$(grep -c 'auth-stopped-' "$F/a1/escalations.jsonl" 2>/dev/null); if [ "$c" = 1 ] && grep -q '"severity": "critical"' "$F/a1/escalations.jsonl"; then echo "PASS A3 (one critical escalation per episode)"; else echo "FAIL A3 ($c escalations)"; fail=1; fi
au a4 20 1; runa a4
check A4 a4 present "NO refresh-capable account"
au a5 1 0; runa a5
check A5 a5 absent "auth-stopped"
au a6 20 0; date +%s > "$F/a6/.outside-guard-last-authswap"; runa a6
check A6 a6 present "swap to local@x SKIPPED"

# L1-L8 (long-lived tokens, operator 23 Dec 2026). An account on its long-lived token cannot be read
# by the usage poller, so it never shows a freeze; a rate_limit stop on it is the cap signal (rotate);
# and 3b may swap to an unexpired long-lived token, the active account's own first.
run l1 '{"accounts":[{"email":"a@x","state":"fresh","measured_age_min":300,"active":true,"usage_unmeasurable":true}]}'
check L1a l1 absent "restart the broker"
check L1b l1 absent "could not measure"
run l2 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":null,"active":true,"usage_unmeasurable":true},{"email":"r@x","state":"fresh","measured_age_min":1.1,"active":false}]}'
check L2a l2 absent "restart the broker"
check L2b l2 absent "could not measure"
run l3 '{"accounts":[{"email":"a@x","state":"stale","measured_age_min":null,"active":true,"usage_unmeasurable":true},{"email":"r@x","state":"fresh","measured_age_min":45,"active":false}]}'
check L3 l3 present "DRY would restart the broker"
runll() {  # $1 case dir, $2 active-account json
  printf '{"accounts":[%s]}' "$2" > "$F/$1/usage.json"
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_TRANSCRIPT="$F/$1/tx.jsonl" NOSTROMO_PANES_JSON_FILE="$F/$1/panes.json" \
    bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
tx l4 20 limit 0; runll l4 '{"email":"ll@x","state":"stale","active":true,"usage_unmeasurable":true,"unusable":false}'
check L4a l4 present "DRY would mark it capped and rotate (POST /usage/capped)"
check L4b l4 absent "resume WAITING"
tx l5 20 limit 0; date +%s > "$F/l5/.outside-guard-last-rotate"
runll l5 '{"email":"ll@x","state":"stale","active":true,"usage_unmeasurable":true}'
check L5 l5 present "rotation SKIPPED"
tx l6 20 limit 0; runll l6 '{"email":"ll@x","state":"stale","active":true,"usage_unmeasurable":true,"unusable":true,"capped_until_local":"21:00"}'
check L6a l6 present "resume WAITING"
check L6b l6 absent "rotate"
# 3b with long-lived reserves: no refresh-capable reserve; an expired token is never chosen; the
# active account's own long-lived token comes first.
ll3b() {  # $1 case dir, $2 active has its own unexpired long-lived token (1/0)
  mkdir -p "$F/$1"; ts="$(date -u -d "-20 min" +%Y-%m-%dT%H:%M:%S.000Z)"; nowms=$(( $(date +%s) * 1000 ))
  printf '{"type":"assistant","isApiErrorMessage":true,"error":"authentication_failed","timestamp":"%s","message":{"content":[{"type":"text","text":"401"}]}}\n' "$ts" > "$F/$1/tx.jsonl"
  printf '{"accounts":[{"email":"dead@x","state":"fresh","measured_age_min":1,"active":true}]}' > "$F/$1/usage.json"
  printf '{"accounts":{"k-dead":{"raw_oauth":{"accessToken":"a","refreshToken":"r"}},"k-ll":{},"k-old":{}}}' > "$F/$1/vault.json"
  if [ "$2" = 1 ]; then dexp=$(( nowms + 86400000 )); else dexp=null; fi
  printf '{"accounts":[{"account_key":"k-dead","email":"dead@x","is_active":true,"state":"stale","auto_enabled":true,"token_expires_at_ms":%s},{"account_key":"k-old","email":"old@x","is_active":false,"state":"stale","auto_enabled":true,"usage_unmeasurable":true,"token_expires_at_ms":%s},{"account_key":"k-ll","email":"ll@x","is_active":false,"state":"stale","auto_enabled":true,"usage_unmeasurable":true,"token_expires_at_ms":%s}]}' \
    "$dexp" "$(( nowms - 1000 ))" "$(( nowms + 86400000 ))" > "$F/$1/busage.json"
}
ll3b l7 0; runa l7
check L7a l7 present "DRY would swap the broker to ll@x (long-lived)"
check L7b l7 absent "old@x"
ll3b l8 1; runa l8
check L8 l8 present "DRY would swap the broker to dead@x (long-lived)"
# L9 (review of 4604282b, MED 5): the realistic case. The dead login reads needs_login, and a
# refresh-capable reserve exists: the active account's own long-lived token still comes first
# (the same account, so no lane changes account).
ll3b l9 1
python3 - "$F/l9" <<'PY'
import json, sys
d = sys.argv[1]
b = json.load(open(d + "/busage.json"))
b["accounts"][0]["state"] = "needs_login"
b["accounts"].append({"account_key": "k-rc", "email": "rc@x", "is_active": False, "state": "fresh",
                      "auto_enabled": True, "five_hour": {"utilization": 1}})
json.dump(b, open(d + "/busage.json", "w"))
v = json.load(open(d + "/vault.json"))
v["accounts"]["k-rc"] = {"raw_oauth": {"accessToken": "a2", "refreshToken": "r2"}}
json.dump(v, open(d + "/vault.json", "w"))
PY
runa l9
check L9a l9 present "DRY would swap the broker to dead@x (long-lived)"
check L9b l9 absent "rc@x"
# L10: with no own token, a refresh-capable reserve still wins over another long-lived one.
ll3b l10 0
python3 - "$F/l10" <<'PY'
import json, sys
d = sys.argv[1]
b = json.load(open(d + "/busage.json"))
b["accounts"].append({"account_key": "k-rc", "email": "rc@x", "is_active": False, "state": "fresh",
                      "auto_enabled": True, "five_hour": {"utilization": 1}})
json.dump(b, open(d + "/busage.json", "w"))
v = json.load(open(d + "/vault.json"))
v["accounts"]["k-rc"] = {"raw_oauth": {"accessToken": "a2", "refreshToken": "r2"}}
json.dump(v, open(d + "/vault.json", "w"))
PY
runa l10
check L10 l10 present "DRY would swap the broker to rc@x (refresh-capable)"

# X1-X8 (panelwfe9a99a:M4, panelwf2e97e5:M6, panelwfd58218:M4, panelwf0670d8:M1): an xo-silent outage
# row is closed by the guard itself once decision rows or floor runs resume, in the stood_down shape
# escalation-aging honours, with the gap recorded; never while the silence holds, and once per row.
I10="$(dirname "$G")/nostromo-instrument-escalation-aging.py"
xo() {  # $1 case dir, $2 min ago the silence began, $3 min ago the row was filed, $4 min ago of the first
        # resumed row ("" = still silent), $5 where it resumed: dec|floor
  mkdir -p "$F/$1/instruments"; printf '{"accounts":[]}' > "$F/$1/usage.json"
  from="$(date -d "-$2 min" --iso-8601=seconds)"
  printf '{"ts":"%s","pane_id":"x"}\n' "$from" >> "$F/$1/orchestrator-$(date -d "-$2 min" +%Y-%m-%d).jsonl"
  echo "$from" > "$F/$1/.outside-guard-last-silent"; echo "$from" > "$F/$1/from"
  printf '{"ts":"%s","pane_id":"ctrl","label":"ctrl","severity":"high","state":"open","id":"outside-guard:xo-silent-%s","reason":"outage: no controller decision row or floor run for 60 min (newest row %s)."}\n' \
    "$(date -d "-$3 min" --iso-8601=seconds)" "$from" "$from" > "$F/$1/escalations.jsonl"
  [ -n "$4" ] || return 0
  to="$(date -d "-$4 min" --iso-8601=seconds)"; echo "$to" > "$F/$1/to"
  if [ "$5" = floor ]; then
    printf '{"ts":"%s","close_or_block":"CLEAR"}\n' "$to" > "$F/$1/instruments/floor-history.jsonl"
  else
    printf '{"ts":"%s","pane_id":"x"}\n' "$to" >> "$F/$1/orchestrator-$(date -d "-$4 min" +%Y-%m-%d).jsonl"
  fi
}
runx() {
  NOSTROMO_USAGE_JSON_FILE="$F/$1/usage.json" NOSTROMO_GUARD_STATE_DIR="$F/$1" \
    NOSTROMO_CONTROLLER_PROJECT_DIR="$F/$1/none" bash "$G" --dry-run >/dev/null 2>&1
  echo $? > "$F/$1/rc"
}
closes() {  # $1 case dir: the number of rows that close an xo-silent id
  c=$(grep -c '"closes": "outside-guard:xo-silent-' "$F/$1/escalations.jsonl" 2>/dev/null); echo "${c:-0}"
}
xo x1 130 70 10 dec
printf '{"ts":"%s","pane_id":"ctrl","label":"ctrl","severity":"critical","state":"open","id":"outside-guard:auth-stopped-2026-10-23T13:07:21.391Z","reason":"outage: 401"}\n' \
  "$(date -d '-70 min' --iso-8601=seconds)" >> "$F/x1/escalations.jsonl"
runx x1
check X1a x1 present "stood down outage row outside-guard:xo-silent-"
n=$((n+1)); if FROM="$(cat "$F/x1/from")" TO="$(cat "$F/x1/to")" python3 -c '
import json, os, sys
rows = [json.loads(l) for l in open(sys.argv[1]) if l.strip()]
c = [r for r in rows if str(r.get("closes", "")).startswith("outside-guard:xo-silent-")]
ok = (len(c) == 1 and c[0]["closes"] == "outside-guard:xo-silent-" + os.environ["FROM"]
      and c[0]["state"] == "stood_down" and c[0]["label"] == "resolution" and c[0]["by"] == "outside-guard"
      and c[0]["gap_from"] == os.environ["FROM"] and c[0]["gap_to"] == os.environ["TO"]
      and c[0]["resumed_ts"] == os.environ["TO"] and c[0]["gap_min"] == 120 and c[0]["resumed_by"] == "decision-row"
      and len(c[0]["close_reason"]) >= 40)
sys.exit(0 if ok else 1)
' "$F/x1/escalations.jsonl"; then echo "PASS X1b (one stood_down close, gap 120 min recorded)"; else echo "FAIL X1b (close row missing or wrong)"; fail=1; fi
runx x1
n=$((n+1)); c=$(closes x1); if [ "$c" = 1 ]; then echo "PASS X2 (closed once)"; else echo "FAIL X2 ($c closes)"; fail=1; fi
xo x3 130 70 "" dec; runx x3
n=$((n+1)); c=$(closes x3); if [ "$c" = 0 ]; then echo "PASS X3 (still silent: not closed)"; else echo "FAIL X3 ($c closes)"; fail=1; fi
xo x4 70 2 1 dec; runx x4
n=$((n+1)); c=$(closes x4); if [ "$c" = 0 ]; then echo "PASS X4 (filed < 5 min ago: not closed yet)"; else echo "FAIL X4 ($c closes)"; fail=1; fi
xo x5 130 70 10 floor; runx x5
n=$((n+1)); if grep -q '"resumed_by": "floor-run"' "$F/x5/escalations.jsonl" 2>/dev/null && [ "$(closes x5)" = 1 ]; then echo "PASS X5 (resumed by a floor run: closed)"; else echo "FAIL X5 ($(closes x5) closes)"; fail=1; fi
xo x6 130 70 10 dec
printf '{"ts":"%s","label":"resolution","closes":"outside-guard:xo-silent-%s","state":"stood_down","close_reason":"the XO recorded this outage by hand with its cause from the journal"}\n' \
  "$(date -d '-5 min' --iso-8601=seconds)" "$(cat "$F/x6/from")" >> "$F/x6/escalations.jsonl"
runx x6
n=$((n+1)); c=$(grep -c '"by": "outside-guard"' "$F/x6/escalations.jsonl"); if [ "$c" = 0 ]; then echo "PASS X6 (an existing stood_down close is left alone)"; else echo "FAIL X6 ($c guard closes)"; fail=1; fi
# X6b/c (panelwf2e97e5:M6, live 2026-10-05): a hand `resolved` close with no backing artifact is refused by
# escalation-aging (resolved-unbacked), so the row stayed overdue. The guard still closes it.
xo x6b 130 70 10 dec
printf '{"ts":"%s","label":"resolution","closes":"outside-guard:xo-silent-%s","state":"resolved","close_reason":"Cause from data: power loss; the previous boot journal ends mid-stream."}\n' \
  "$(date -d '-5 min' --iso-8601=seconds)" "$(cat "$F/x6b/from")" >> "$F/x6b/escalations.jsonl"
runx x6b
n=$((n+1)); c=$(grep -c '"by": "outside-guard"' "$F/x6b/escalations.jsonl"); if [ "$c" = 1 ]; then echo "PASS X6b (an unbacked resolved close does not stop the guard close)"; else echo "FAIL X6b ($c guard closes)"; fail=1; fi
aged() {  # $1 escalations file: the rows escalation-aging reports open past a 0.5 h high threshold
  # (close_with names each by its id; the guard's rows all carry label "ctrl")
  NOSTROMO_ESCALATION_AGE_H=1 python3 -c '
import importlib.util, pathlib, sys
s = importlib.util.spec_from_file_location("i10", sys.argv[1]); m = importlib.util.module_from_spec(s); s.loader.exec_module(m)
print(" ".join(f.get("close_with", "") for f in m.analyze(pathlib.Path(sys.argv[2])).get("findings", [])))
' "$I10" "$1" 2>&1
}
n=$((n+1)); a1="$(aged "$F/x1/escalations.jsonl")"; a3="$(aged "$F/x3/escalations.jsonl")"
case "$a1" in *xo-silent*) x7=open ;; *) x7=resolved ;; esac
case "$a3" in *outside-guard:xo-silent-*) x7n=open ;; *) x7n=resolved ;; esac
if [ "$x7" = resolved ] && [ "$x7n" = open ]; then echo "PASS X7 (escalation-aging: X1 row resolved, X3 row still open)"
else echo "FAIL X7 (escalation-aging: X1 $x7 [$a1], X3 $x7n [$a3])"; fail=1; fi
n=$((n+1)); a6="$(aged "$F/x6b/escalations.jsonl")"
case "$a6" in *xo-silent*) echo "FAIL X6c (escalation-aging: X6b row still open [$a6])"; fail=1 ;; *) echo "PASS X6c (escalation-aging: X6b row resolved)" ;; esac
n=$((n+1)); if grep -q '"closes": "outside-guard:auth-stopped' "$F/x1/escalations.jsonl"; then echo "FAIL X8 (critical auth-stopped row closed)"; fail=1; else echo "PASS X8 (critical auth-stopped row left open)"; fi

# U1-U3 (outside-guard-broker-in-unit-cgroup): the bounce starts the broker from inside the oneshot service, and
# setsid does not leave the service's cgroup ("Unit process ... (nostromo-broker) remains running after unit
# stopped", 4 and 31 Oct). The guard's restart_broker is run alone (extracted from the guard, so nothing else
# runs) against stub systemd-run / systemctl and a stub helper: never the real broker.
mkdir -p "$F/u/bin" || exit 1
printf '#!/bin/sh\necho "systemd-run $*" >> "%s/u/calls"\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n' "$F" > "$F/u/bin/systemd-run"
printf '#!/bin/sh\nexit 0\n' > "$F/u/bin/systemctl"
printf 'echo "helper ran"; exit 7\n' > "$F/u/helper.sh"
chmod +x "$F/u/bin/systemd-run" "$F/u/bin/systemctl"
RB="$(sed -n '/^restart_broker() {/,/^}/p' "$G")"
out="$(PATH="$F/u/bin:$PATH" NOSTROMO_GUARD_RESTART_HELPER="$F/u/helper.sh" bash -c "$RB"'
restart_broker; echo "rc=$?"' 2>&1)"
n=$((n+1)); if grep -q -- '--user --scope' "$F/u/calls" 2>/dev/null && printf '%s' "$out" | grep -q 'helper ran' \
   && printf '%s' "$out" | grep -q 'rc=7'; then echo "PASS U1 (the bounce runs the helper in its own systemd-run --user --scope, rc kept)"
else echo "FAIL U1 (no user scope for the bounce: calls=[$(cat "$F/u/calls" 2>/dev/null)] out=[$out])"; fail=1; fi
n=$((n+1)); if grep -q 'unit=nostromo-broker-bounce-' "$F/u/calls" 2>/dev/null && grep -q 'OOMPolicy=continue' "$F/u/calls"; then
  echo "PASS U2 (the scope is named nostromo-broker-bounce-* with OOMPolicy=continue, as the stack's own scope)"
else echo "FAIL U2 (scope name or OOMPolicy missing: [$(cat "$F/u/calls" 2>/dev/null)])"; fail=1; fi
printf '#!/bin/sh\nexit 1\n' > "$F/u/bin/systemctl"; : > "$F/u/calls"   # no user manager: run as before
out="$(PATH="$F/u/bin:$PATH" NOSTROMO_GUARD_RESTART_HELPER="$F/u/helper.sh" bash -c "$RB"'
restart_broker; echo "rc=$?"' 2>&1)"
n=$((n+1)); if [ ! -s "$F/u/calls" ] && printf '%s' "$out" | grep -q 'rc=7'; then echo "PASS U3 (no user manager: the helper runs directly)"
else echo "FAIL U3 (calls=[$(cat "$F/u/calls")] out=[$out])"; fail=1; fi

echo "selftest: $([ $fail = 0 ] && echo PASS || echo FAIL) ($n checks)"
exit $fail
