#!/usr/bin/env bash
# check-host-health.sh — sample the MACHINE the fleet runs on. Exit 0 MET, 1 VIOLATED, 2 UNKNOWN.
#
# WHY THIS EXISTS (2026-08-01, adversary panel run 4, completeness critic, CRITICAL).
# The critic found the failure mode invisible to all five lenses BY CONSTRUCTION: "not one
# instrument samples the machine the fleet runs on. Every gate the orchestrator owns is a
# document-reader pointed at documents the orchestrator itself writes."
#
# The measured cost, the same day: 8 orphaned zsh busy-loops at ~85% CPU each, ppid=1, ran for
# 37 HOURS, drove load average to 121, and took every pane PLUS the controller to
# connected=false. Every gate was green throughout. A super-tick digest fired 28 minutes before
# the collapse and reported nothing, because there was nothing pointed at the host.
#
# So this reads the box, not a report about the box. Two independent hazards:
#   (a) ORPHANED CPU SPINNERS — ppid==1 processes burning CPU with no parent to reap them.
#       This is the exact 37-hour leak, and it is invisible to every document-reader.
#   (b) SUSTAINED LOAD — read from the 5- and 15-MINUTE averages, never the 1-minute.
#
# The 1-minute average is excluded DELIBERATELY. On the day this was written the orchestrator
# announced "Host recovered — Load 121 -> 13.3" while the same string carried 64.17 and 86.56;
# it quoted the only one of the three figures that had had time to fall. A recovery claim must
# rest on the slow averages, because those are the ones a re-dispatch of five panes will hit.
set -uo pipefail

LOAD_WARN="${LOAD_WARN:-40}"          # sustained (5-min AND 15-min) load that means "not recovered"
SPIN_CPU="${SPIN_CPU:-50}"            # %CPU at which an orphan counts as a spinner
SPIN_MIN_SECS="${SPIN_MIN_SECS:-600}" # ...and how long it must have been alive to be a leak

read -r L1 L5 L15 < <(sysctl -n vm.loadavg 2>/dev/null | tr -d '{}')
if [ -z "${L15:-}" ]; then
  echo "could not read vm.loadavg — cannot sample the host, refusing to report health"
  exit 2
fi

# --- (a) orphaned CPU spinners: ppid==1, over the CPU bar, alive longer than the age bar -------
# etime comes as [[dd-]hh:]mm:ss; normalise to seconds so the age bar is a real threshold and not
# a string comparison that silently passes for "01-13:38:20".
#
# ppid==1 IS NOT "ORPHANED" ON macOS. Caught by testing this check's own green arm, which went RED
# against a healthy host and named mds_stores, ecosystemanalyticsd and logd. launchd is pid 1, so
# EVERY launchd-managed system daemon has ppid==1 by design — the condition I wrote matches most
# of the operating system. The 8 zsh loops had ppid==1 because their parent DIED; mds_stores has
# ppid==1 because launchd started it, and those are unrelated facts wearing the same number.
# I cannot separate them by ppid, so the discriminator is the EXECUTABLE: a leaked spinner is a
# user-space shell or interpreter, never a system daemon under /System, /usr/libexec or /usr/sbin.
# Narrow and honest beats broad and wrong — a check that cries wolf about Spotlight gets ignored
# wholesale, including on the day it is right.
# MEASURE AVERAGE UTILISATION, NOT THE INSTANT. `ps` %CPU is a decaying sample: a process that
# oscillates dodges a threshold whenever the check happens to land in a trough. Caught 2026-08-01 —
# nostromo-observer read 93.7% one minute and 32.2% the next, so this check called a healthy host
# while the very process it was written for sat above the bar most of the time. Instantaneous
# sampling of an oscillating value is the same defect as everything else this session: reading one
# observation as the state.
# cputime/elapsed cannot be dodged — it is the whole history of the process divided by its whole
# life. Reported alongside the instantaneous figure so a reader can see both.
SPINNERS=$(ps -Ao ppid,time,etime,pid,pcpu,comm 2>/dev/null | awk -v c="$SPIN_CPU" -v s="$SPIN_MIN_SECS" '
  function secs(x,   n,a,t,d,m,b,r) {
    n=split(x,a,"-"); t=(n==2)?a[2]:a[1]; d=(n==2)?a[1]:0
    m=split(t,b,":"); r=(m==3)? b[1]*3600+b[2]*60+b[3] : b[1]*60+b[2]
    return r + d*86400
  }
  NR>1 && $1==1 {
    cmd=$6
    if (cmd ~ /^\/System\// || cmd ~ /^\/usr\/libexec\// || cmd ~ /^\/usr\/sbin\// ||
        cmd ~ /^\/Library\// || cmd ~ /^\/Applications\//) next
    age=secs($3); cpu=secs($2)
    if (age < s || age <= 0) next
    avg = 100 * cpu / age
    if (avg >= c)
      printf "    pid=%s avg=%.0f%% (now %s%%) age=%s %s\n", $4, avg, $5, $3, cmd
  }')
NSPIN=$(printf '%s' "$SPINNERS" | grep -c . || true)

# --- non-vacuity: prove we can actually SEE processes. An empty ps is an unreadable host, not a
# clean one — the guard must never report health from a query that returned nothing.
TOTAL=$(ps -Ao pid 2>/dev/null | tail -n +2 | wc -l | tr -d ' ')
if [ "${TOTAL:-0}" -lt 20 ]; then
  echo "ps returned only ${TOTAL:-0} processes — the host is unreadable, not healthy"
  exit 2
fi

FAIL=0
if [ "$NSPIN" -gt 0 ]; then
  echo "ORPHANED CPU SPINNER(S): $NSPIN process(es) with ppid=1 over ${SPIN_CPU}% CPU for >${SPIN_MIN_SECS}s"
  printf '%s\n' "$SPINNERS"
  echo "  These have no parent to reap them and no document-reader can see them."
  FAIL=1
fi

# Sustained load: BOTH slow averages must be under the bar. Deliberately ignores the 1-minute.
if awk -v a="$L5" -v b="$L15" -v w="$LOAD_WARN" 'BEGIN{exit !(a+0>w && b+0>w)}'; then
  echo "SUSTAINED LOAD: 5-min=$L5 15-min=$L15 both over $LOAD_WARN (1-min=$L1 shown but NOT used)"
  echo "  A re-dispatch of five panes lands on the slow averages, not the fast one."
  FAIL=1
fi

[ "$FAIL" -eq 1 ] && exit 1
echo "host ok: ${TOTAL} procs, load 5m=$L5 15m=$L15 (1m=$L1 ignored by design), 0 orphaned spinners"
exit 0
