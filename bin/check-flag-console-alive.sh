#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-flag-console-alive.sh — is the Flag Bridge console still ALIVE? (§9.8, PART 1)
#
# WHY THIS EXISTS:
#   The console's fleet heartbeat (a Slack post every fleet-tick, flagbridge/src/digest.rs)
#   is the OPERATOR's view — its absence is caught only by a human noticing a missing
#   message, and it does not run at all unless Slack is configured. The plan names this
#   check twice (MASTER_PLAN.md §9.8) as the mechanical member of the console's
#   watchdog-set, so a silent console death (crash, OOM-kill, deadlock, hung runtime) turns
#   into an ALARM the instrument runner / intent ledger can act on, independent of Slack.
#
# WHAT IT READS:
#   The console's console-liveness task (flagbridge/src/server.rs) stamps
#   `$NOSTROMO_REVIEW_FLAGBRIDGE_DIR/console-heartbeat` with its own now_ms() every ~10 s. A dead runtime
#   stops advancing that file, so its age is a direct, forge-proof liveness signal: a hung
#   console cannot write a fresh timestamp. (This is the same shape as
#   bin/check-loop-liveness.sh, which reads the newest /tick decision row's mtime.)
#
# CONTRACT (as specified for §9.8 PART 1):
#   exit 0 = ALIVE  — a heartbeat fresher than the staleness window.
#   exit 1 = STALE or ABSENT — the file is too old, missing, unreadable, or unparseable.
#
#   There is deliberately NO exit-2 CHECK_BROKEN escape hatch here. This is a DEATH probe:
#   any state in which it cannot confirm liveness (no file, can't read it, garbage content)
#   is one in which the console is not demonstrably alive, so it must fail toward the alarm.
#   A vacuous "couldn't measure" would re-introduce exactly the silent death §9.8 removes.
#
# ENV:
#   NOSTROMO_REVIEW_FLAGBRIDGE_DIR              console state dir (default /home/reviewer/.nostromo-flag-review)
#   FLAG_CONSOLE_HEARTBEAT      full path override for the heartbeat file (wins over the dir)
#   FLAG_CONSOLE_MAX_AGE_SECS   staleness window, seconds (default 90 = 3 fleet-ticks;
#                               the console writes every ~10 s, so 90 s tolerates many
#                               missed writes before alarming — no false positives)
set -uo pipefail

DIR="${NOSTROMO_REVIEW_FLAGBRIDGE_DIR:-/home/reviewer/.nostromo-flag}"
HB="${FLAG_CONSOLE_HEARTBEAT:-$DIR/console-heartbeat}"
MAX_AGE="${FLAG_CONSOLE_MAX_AGE_SECS:-90}"

if [ ! -f "$HB" ]; then
  echo "STALE: no console heartbeat at $HB — console never started or has died"
  exit 1
fi
if [ ! -r "$HB" ]; then
  echo "STALE: console heartbeat $HB is not readable — cannot confirm the console is alive"
  exit 1
fi

ms="$(cat "$HB" 2>/dev/null | tr -d '[:space:]')"
if ! [[ "$ms" =~ ^[0-9]+$ ]]; then
  echo "STALE: console heartbeat $HB holds no valid timestamp ('${ms:0:40}') — treating as not-alive"
  exit 1
fi

hb_s=$(( ms / 1000 ))
now_s="$(date +%s)"
age=$(( now_s - hb_s ))
# A heartbeat stamped in the future (clock skew / a bad write) is not a valid liveness
# proof either — clamp negatives to "stale" rather than reporting a spuriously fresh age.
if [ "$age" -lt 0 ]; then
  echo "STALE: console heartbeat is ${age}s in the future (clock skew?) — cannot confirm alive"
  exit 1
fi

if [ "$age" -le "$MAX_AGE" ]; then
  echo "ALIVE: console heartbeat ${age}s old (<= ${MAX_AGE}s window) — console is up ($HB)"
  exit 0
else
  echo "STALE: console heartbeat ${age}s old (> ${MAX_AGE}s window) — console appears DEAD ($HB)"
  exit 1
fi
