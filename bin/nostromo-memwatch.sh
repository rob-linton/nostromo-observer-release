#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-memwatch.sh — memory-leak watch for the NOSTROMO v2 stack.
#
# WHY THIS EXISTS
#   A leak is a TREND, not a reading. One `top` snapshot cannot distinguish
#   "this process legitimately uses 400 MB" from "this process is 400 MB on its
#   way to 4 GB". So this script takes ONE cheap sample per invocation, appends
#   it to a JSONL series, and re-derives the growth slope over the whole series.
#   Run it from the hourly /nostromo-watchdog fire; the series is what answers
#   the question.
#
# WHAT IT MEASURES
#   phys_footprint (macOS `top`'s MEM column / Activity Monitor's "Memory"),
#   NOT `ps` RSS. macOS memory-compresses and swaps idle pages, so a process
#   holding 4.6 GB can report ~17 MB RSS — RSS-based watching silently misses
#   the worst offenders. Same lesson as bin/reap-rust-analyzer.sh.
#   On Linux there is no phys_footprint; we fall back to RSS from `ps` (which
#   IS the right metric there) and stamp `metric` in each row so the two are
#   never silently compared.
#
# WHAT IT WATCHES
#   1. TRACKED — the NOSTROMO stack binaries (per-PID trend + alarms).
#   2. HOGS    — any process on the box at/over --hog-mb, sampled too, so a leak
#                OUTSIDE the stack (rust-analyzer, a VM, a browser) still builds
#                a series. "Not sure where" is the usual starting point.
#   3. SYSTEM  — box-wide used/free so whole-machine pressure is visible.
#
# IT NEVER KILLS OR RESTARTS ANYTHING. Read + record + report only. Restarting
# a term is an operator action (it relaunches a GUI app and would drop that
# pane's worker session); the watchdog alerts, the operator decides.
#
# USAGE
#   bin/nostromo-memwatch.sh              # sample + append + report
#   bin/nostromo-memwatch.sh --report     # analyse existing series, no new sample
#   bin/nostromo-memwatch.sh --sample     # sample + append, no report
#   bin/nostromo-memwatch.sh --json       # machine-readable report on stdout
#   bin/nostromo-memwatch.sh --hog-mb 300 # widen the system-wide hog net
#
# EXIT CODE: 0 = OK/WATCH (informational), 3 = LEAK verdict, 1 = usage/env error.
# The last stdout line is always `VERDICT: OK|WATCH|LEAK` for cheap grepping.

set -euo pipefail
# Never exit in silence: a `set -e` stop names its line on stderr, which the watchdog fire
# shows (memwatch-empty-rc1: the fire read only "rc=1: no output").
trap 'echo "nostromo-memwatch: ERROR line $LINENO: a command failed (rc=$?)" >&2' ERR

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG="${MEMWATCH_LOG:-$REPO_ROOT/reports/orchestrator/nostromo-memwatch.jsonl}"

DO_SAMPLE=1
DO_REPORT=1
AS_JSON=0
HOG_MB="${MEMWATCH_HOG_MB:-500}"
PRUNE_DAYS="${MEMWATCH_PRUNE_DAYS:-14}"

while [ $# -gt 0 ]; do
  case "$1" in
    --report|--report-only) DO_SAMPLE=0 ;;
    --sample|--sample-only)  DO_REPORT=0 ;;
    --json)                  AS_JSON=1 ;;
    --hog-mb)                HOG_MB="${2:?--hog-mb needs a value}"; shift ;;
    --prune-days)            PRUNE_DAYS="${2:?--prune-days needs a value}"; shift ;;
    -h|--help)               sed -n '2,40p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1 (try --help)" >&2; exit 1 ;;
  esac
  shift
done

mkdir -p "$(dirname "$LOG")"

# Processes whose series get trend alarms. Matched against the FULL command
# line, so the macOS .app bundle path and a bare Linux binary both hit.
TRACKED_RE='nostromo-term|nostromo-broker|nostromo-observer|nostromo-bridge|session_observer'

# ---------------------------------------------------------------- sample ----
if [ "$DO_SAMPLE" = 1 ]; then
  UNAME="$(uname -s)"
  TS="$(date '+%Y-%m-%dT%H:%M:%S%z')"
  TS_UNIX="$(date '+%s')"

  if [ "$UNAME" = "Darwin" ]; then
    METRIC="phys_footprint"
    # One snapshot of every process's footprint. `top`'s command column is
    # TRUNCATED (~16 chars — "nostromo-observer" arrives as "nostromo-observe"),
    # so we never match on it: we take PIDs from `ps` (full command line) and
    # look the MB up BY PID here.
    TOPOUT="$(top -l 1 -stats pid,mem,command 2>/dev/null || true)"
  else
    METRIC="rss"
    TOPOUT=""
  fi

  # footprint MB for a pid (0 if absent).
  # NOTE sub(/\*$/): macOS `top` suffixes the PID column with "*", so a naive
  # `$1 == p` never matches and every lookup silently returns 0.
  fp_mb() {
    if [ "$UNAME" != "Darwin" ]; then
      awk -v p="$1" '$1 == p { printf "%.1f", $2/1024; f=1 } END { if (!f) print 0 }' \
        <(ps -axo pid=,rss=)
      return
    fi
    printf '%s\n' "$TOPOUT" | awk -v p="$1" '
      function tomb(s,   u, n) {
        u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
        if (u == "K") return n / 1024;
        if (u == "M") return n;
        if (u == "G") return n * 1024;
        if (u == "B") return n / 1048576;
        return (s + 0) / 1048576;
      }
      { pid = $1; sub(/\*$/, "", pid) }
      pid == p { printf "%.1f", tomb($2); found = 1 }
      END { if (!found) print 0 }'
  }

  # macOS `ps` has NO `etimes` keyword (verified: "ps: etimes: keyword not
  # found"), so elapsed time must be parsed from `etime`'s [[DD-]HH:]MM:SS.
  # uptime matters: it segments the series, so a PID reused after a restart
  # can't be glued onto the dead process's trend line.
  etime_s() {
    printf '%s\n' "$1" | awk -F: '
      { d = 0; s = $0
        if (s ~ /-/) { split(s, a, "-"); d = a[1] + 0; s = a[2]; n = split(s, t, ":") }
        else { n = split(s, t, ":") }
        if (n == 3) print d*86400 + t[1]*3600 + t[2]*60 + t[3];
        else if (n == 2) print d*86400 + t[1]*60 + t[2];
        else print 0 }'
  }

  ROWS=""
  emit() { ROWS="${ROWS}$1"$'\n'; }

  # Executable basename for a pid. Uses `comm` (the executable path, no args)
  # rather than the first whitespace-token of the command line: real paths
  # contain spaces (/Library/Application Support/... reported itself as
  # "Application", hiding a 7.6 GB VM behind a meaningless name).
  # A process can exit between the `ps -axo` listing and this lookup (a short-lived command
  # whose line matches TRACKED_RE, or a rustc hog finishing). `ps -p <gone pid>` then exits 1,
  # pipefail made the assignment fail and `set -e` ended the script with no output and rc 1
  # (memwatch-empty-rc1, memwatch-intermittent-rc1-no-output). A gone pid yields "".
  proc_name() { { ps -o comm= -p "$1" 2>/dev/null || true; } | sed 's#.*/##' | tr -d '\n'; }

  # 1. TRACKED — the NOSTROMO stack.
  while IFS='|' read -r pid etime cmd; do
    [ -n "${pid:-}" ] || continue
    mb="$(fp_mb "$pid")"
    up="$(etime_s "$etime")"
    proc="$(proc_name "$pid")"
    [ -n "$proc" ] || continue   # exited since the listing: no reading to record
    emit "$(printf '{"ts":"%s","ts_unix":%s,"metric":"%s","class":"tracked","proc":"%s","pid":%s,"uptime_s":%s,"mb":%s}' \
      "$TS" "$TS_UNIX" "$METRIC" "$proc" "$pid" "$up" "$mb")"
  done < <(ps -axo pid=,etime=,command= \
            | grep -E "$TRACKED_RE" \
            | grep -v -e grep -e nostromo-memwatch \
            | awk '{pid=$1; et=$2; $1=""; $2=""; sub(/^ +/,""); print pid "|" et "|" $0}')

  # 2. HOGS — anything on the box at/over the threshold, stack or not. This is
  #    the net that catches "we have a leak somewhere, not sure where".
  if [ "$UNAME" = "Darwin" ]; then
    hog_pids="$(printf '%s\n' "$TOPOUT" | awk -v lim="$HOG_MB" '
      function tomb(s,   u, n) {
        u = substr(s, length(s), 1); n = substr(s, 1, length(s) - 1) + 0;
        if (u == "K") return n / 1024;
        if (u == "M") return n;
        if (u == "G") return n * 1024;
        if (u == "B") return n / 1048576;
        return (s + 0) / 1048576;
      }
      # Skip top(1)`s own header block (PhysMem:/SharedLibs:/Disks: etc) — those
      # lines have no numeric PID.
      $1 ~ /^[0-9]+\*?$/ { pid = $1; sub(/\*$/, "", pid); if (tomb($2) >= lim) print pid }')"
  else
    hog_pids="$(ps -axo pid=,rss= | awk -v lim="$HOG_MB" '$2/1024 >= lim { print $1 }')"
  fi

  for pid in $hog_pids; do
    # NOTE: no -a/-x here. `ps -axo … -p <pid>` IGNORES the -p filter and dumps
    # the whole table, so `head -1` silently returned launchd for every hog —
    # every non-stack process was mislabelled on the first run.
    line="$(ps -o pid=,etime=,command= -p "$pid" 2>/dev/null | head -1 || true)"
    [ -n "$line" ] || continue
    etime="$(printf '%s' "$line" | awk '{print $2}')"
    cmd="$(printf '%s' "$line" | awk '{$1="";$2="";sub(/^ +/,"");print}')"
    printf '%s' "$cmd" | grep -qE "$TRACKED_RE" && continue   # already emitted above
    mb="$(fp_mb "$pid")"
    up="$(etime_s "$etime")"
    proc="$(proc_name "$pid")"
    [ -n "$proc" ] || continue   # exited since the listing: no reading to record
    emit "$(printf '{"ts":"%s","ts_unix":%s,"metric":"%s","class":"hog","proc":"%s","pid":%s,"uptime_s":%s,"mb":%s}' \
      "$TS" "$TS_UNIX" "$METRIC" "$proc" "$pid" "$up" "$mb")"
  done

  # 3. SYSTEM — box-wide pressure, so a stack process that is merely a passenger
  #    in a machine-wide squeeze is not mistaken for the cause.
  if [ "$UNAME" = "Darwin" ]; then
    free_pct="$(memory_pressure 2>/dev/null | awk -F': *' '/free percentage/ {gsub(/%/,"",$2); print $2+0; exit}')"
    # `top` prints PhysMem as "30720M" or "29G" depending on scale — a bare
    # `$2+0` reads "29G" as 29, understating the box by three orders of
    # magnitude. Convert the unit.
    used_mb="$(printf '%s\n' "$TOPOUT" | awk '
      /^PhysMem:/ {
        v = $2; u = substr(v, length(v), 1); n = v + 0;
        if (u == "G") n *= 1024; else if (u == "K") n /= 1024;
        printf "%.0f", n; exit }')"
    swap_used_mb="$(sysctl -n vm.swapusage 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="used") {gsub(/M|\.[0-9]+M/,"",$(i+2)); print $(i+2)+0; exit}}')"
  else
    free_pct="$(free -m 2>/dev/null | awk '/^Mem:/ {printf "%.0f", $7/$2*100; exit}')"
    used_mb="$(free -m 2>/dev/null | awk '/^Mem:/ {print $3; exit}')"
    swap_used_mb="$(free -m 2>/dev/null | awk '/^Swap:/ {print $3; exit}')"
  fi
  emit "$(printf '{"ts":"%s","ts_unix":%s,"metric":"%s","class":"system","proc":"_system","pid":0,"uptime_s":0,"mb":%s,"free_pct":%s,"swap_used_mb":%s}' \
    "$TS" "$TS_UNIX" "$METRIC" "${used_mb:-0}" "${free_pct:-0}" "${swap_used_mb:-0}")"

  printf '%s' "$ROWS" >> "$LOG"
fi

# --------------------------------------------------------------- analyse ----
if [ "$DO_REPORT" = 0 ]; then
  exit 0
fi

# `|| exit $?` keeps the LEAK exit 3 (and a Python error's own traceback) out of the ERR trap.
MEMWATCH_LOG="$LOG" MEMWATCH_PRUNE_DAYS="$PRUNE_DAYS" MEMWATCH_AS_JSON="$AS_JSON" \
python3 - <<'PY' || exit $?
import json, os, sys, time
from collections import defaultdict

LOG   = os.environ["MEMWATCH_LOG"]
PRUNE = int(os.environ.get("MEMWATCH_PRUNE_DAYS", "14"))
ASJSON= os.environ.get("MEMWATCH_AS_JSON") == "1"

# Alarm shape. A leak is: sustained positive slope AND meaningful absolute
# growth AND still at its peak. All three, so a process that grew once to a
# plateau (normal warm-up) does not alarm forever.
MIN_SAMPLES   = int(os.environ.get("MEMWATCH_MIN_SAMPLES", "3"))
MIN_SPAN_MIN  = float(os.environ.get("MEMWATCH_MIN_SPAN_MIN", "45"))
SLOPE_WARN    = float(os.environ.get("MEMWATCH_SLOPE_WARN_MB_H", "15"))
SLOPE_ALARM   = float(os.environ.get("MEMWATCH_SLOPE_ALARM_MB_H", "40"))
GROWTH_WARN   = float(os.environ.get("MEMWATCH_GROWTH_WARN_MB", "50"))
GROWTH_ALARM  = float(os.environ.get("MEMWATCH_GROWTH_ALARM_MB", "150"))

CEILING = {   # absolute MB at which a process is a problem regardless of slope
    "nostromo-term":     1500,
    "session_observer":  1500,
    "nostromo-broker":    500,
    "nostromo-observer":  500,
    "nostromo-bridge":    300,
}
CEILING_DEFAULT = 8000   # for untracked hogs

rows = []
now  = time.time()
cut  = now - PRUNE * 86400
try:
    with open(LOG) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if r.get("ts_unix", 0) >= cut:
                rows.append(r)
except FileNotFoundError:
    print("memwatch: no series yet")
    print("VERDICT: OK")
    sys.exit(0)

# Prune in place so the file stays bounded (rewrite only if we dropped rows).
try:
    with open(LOG) as fh:
        total = sum(1 for _ in fh)
    if total > len(rows):
        with open(LOG + ".tmp", "w") as fh:
            for r in rows:
                fh.write(json.dumps(r, separators=(",", ":")) + "\n")
        os.replace(LOG + ".tmp", LOG)
except OSError:
    pass

# Segment by (proc, pid), splitting whenever uptime goes BACKWARDS — that is a
# restart (or a reused pid), and gluing the two would invent a fake trend.
series = defaultdict(list)
for r in sorted(rows, key=lambda r: r.get("ts_unix", 0)):
    if r.get("class") == "system":
        continue
    key = (r.get("proc"), r.get("pid"))
    s = series[key]
    if s and r.get("uptime_s", 0) < s[-1].get("uptime_s", 0):
        s.clear()
    s.append(r)

def slope_mb_per_h(pts):
    """Least-squares slope of mb over hours. None if degenerate."""
    n = len(pts)
    if n < 2:
        return None
    xs = [p["ts_unix"] / 3600.0 for p in pts]
    ys = [float(p["mb"]) for p in pts]
    mx = sum(xs) / n
    my = sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den

findings = []
for (proc, pid), pts in series.items():
    if not pts:
        continue
    last = pts[-1]
    # Only report processes that are still alive as of the newest sample.
    if last["ts_unix"] < max(r["ts_unix"] for r in rows) - 300:
        continue
    mb_first, mb_last = float(pts[0]["mb"]), float(last["mb"])
    mb_peak = max(float(p["mb"]) for p in pts)
    span_min = (last["ts_unix"] - pts[0]["ts_unix"]) / 60.0
    sl = slope_mb_per_h(pts)
    # A leak climbs THROUGHOUT. A normal warm-up climbs then flattens, and its
    # whole-series slope stays high for hours afterwards purely because of the
    # early ramp — which would warn forever on healthy processes. So require the
    # RECENT half to still be climbing before alarming on anything.
    recent = pts[-max(3, len(pts) // 2):]
    recent_sl = slope_mb_per_h(recent)
    ceil_mb = CEILING.get(proc, CEILING_DEFAULT)

    verdict, why = "OK", ""
    enough = len(pts) >= MIN_SAMPLES and span_min >= MIN_SPAN_MIN
    growth = mb_last - mb_first
    at_peak = mb_last >= mb_peak - 1.0
    climbing = sl is not None and recent_sl is not None and at_peak

    if mb_last >= ceil_mb:
        verdict, why = "LEAK", f"over ceiling {ceil_mb:.0f}MB"
    elif enough and climbing and sl >= SLOPE_ALARM and recent_sl >= SLOPE_WARN and growth >= GROWTH_ALARM:
        verdict, why = "LEAK", f"+{sl:.0f}MB/h over {span_min/60:.1f}h (recent {recent_sl:+.0f}MB/h), still climbing"
    elif enough and climbing and sl >= SLOPE_WARN and recent_sl >= SLOPE_WARN and growth >= GROWTH_WARN:
        verdict, why = "WATCH", f"+{sl:.0f}MB/h over {span_min/60:.1f}h (recent {recent_sl:+.0f}MB/h)"
    elif not enough:
        why = f"baseline ({len(pts)} sample(s), {span_min:.0f}m — need {MIN_SAMPLES}/{MIN_SPAN_MIN:.0f}m)"

    findings.append({
        "proc": proc, "pid": pid, "class": last.get("class"),
        "samples": len(pts), "span_min": round(span_min, 1),
        "mb_first": round(mb_first, 1), "mb_last": round(mb_last, 1),
        "mb_peak": round(mb_peak, 1),
        "slope_mb_per_h": None if sl is None else round(sl, 1),
        "verdict": verdict, "why": why,
    })

rank = {"LEAK": 0, "WATCH": 1, "OK": 2}
findings.sort(key=lambda f: (rank[f["verdict"]], -(f["slope_mb_per_h"] or 0), -f["mb_last"]))

sys_rows = [r for r in rows if r.get("class") == "system"]
overall = "LEAK" if any(f["verdict"] == "LEAK" for f in findings) else \
          "WATCH" if any(f["verdict"] == "WATCH" for f in findings) else "OK"

if ASJSON:
    print(json.dumps({"verdict": overall, "findings": findings,
                      "system": sys_rows[-1] if sys_rows else None}, indent=2))
else:
    metric = rows[-1].get("metric", "?") if rows else "?"
    print(f"memwatch ({metric}) — {len(findings)} live process(es), "
          f"{len(rows)} samples over {PRUNE}d")
    if sys_rows:
        s = sys_rows[-1]
        print(f"  system: {s.get('mb', 0):.0f}MB used · {s.get('free_pct', 0):.0f}% free "
              f"· swap {s.get('swap_used_mb', 0):.0f}MB")
    hdr = f"  {'proc':<20} {'pid':>7} {'now':>8} {'first':>8} {'peak':>8} {'MB/h':>7} {'n':>3} {'span':>7}  verdict"
    print(hdr)
    for f in findings:
        sl = "-" if f["slope_mb_per_h"] is None else f"{f['slope_mb_per_h']:+.0f}"
        mark = {"LEAK": "!! ", "WATCH": " ~ ", "OK": "   "}[f["verdict"]]
        print(f"{mark}{f['proc']:<20} {f['pid']:>7} {f['mb_last']:>7.0f}M {f['mb_first']:>7.0f}M "
              f"{f['mb_peak']:>7.0f}M {sl:>7} {f['samples']:>3} {f['span_min']:>6.0f}m  "
              f"{f['verdict']}{(' — ' + f['why']) if f['why'] else ''}")
    print(f"VERDICT: {overall}")

sys.exit(3 if overall == "LEAK" else 0)
PY
