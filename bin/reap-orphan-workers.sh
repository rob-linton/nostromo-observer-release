#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# reap-orphan-workers.sh — kill orphaned NOSTROMO headless worker processes.
#
# A Phase-C headless worker is a `claude … --input-format stream-json` process
# the term spawns via `setsid` (so it's its OWN process-group leader). When the
# term window is killed with `pkill` (e.g. `term/startup.sh --restart`), the
# term's Dart `dispose()` — which normally calls `_headless.stop()` — does NOT
# run, and a pty-less child gets no kernel SIGHUP, so the `claude` process
# SURVIVES as an orphan (ppid=1). This reaps those leftovers.
#
# SAFETY — scoped HARD to OUR OWN workers, so it can NEVER touch another login's
# or the host's other `claude` processes (the operator's absolute constraint):
#   * our effective uid only (a non-root kill can't cross users anyway);
#   * ONLY processes whose env carries NOSTROMO_WORKER_MARKER with OUR broker
#     token prefix (`nostromo:<first-8-of-~/.observer-term-review/token>:`). The
#     controller pty, this dev session, other users' claude, and unrelated tools
#     carry no such marker, so they're never matched.
#   * kill the process GROUP only when the pid IS its own group leader (setsid
#     guarantees this), so we never signal a group we don't own.
#   * NEVER `pkill -f`, NEVER sudo.
# (Same-user multiple clones share ~/.observer-term-review/token, so they share the
# marker prefix and this treats them as one instance — acceptable; different
# users never match.)
#
# Usage: bin/reap-orphan-workers.sh          # reap now
#        DRY_RUN=1 bin/reap-orphan-workers.sh # list what WOULD be reaped, kill nothing
set -uo pipefail

MY_UID="$(id -u)"
TOKEN_FILE="${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token"
DRY_RUN="${DRY_RUN:-0}"

if [ ! -r "$TOKEN_FILE" ]; then
  echo "reap: no broker token at $TOKEN_FILE — cannot scope to our workers; nothing done"
  exit 0
fi
TOK_PREFIX="$(cut -c1-8 "$TOKEN_FILE" 2>/dev/null || true)"
if [ -z "${TOK_PREFIX:-}" ]; then
  echo "reap: empty token prefix; nothing done"
  exit 0
fi
MARKER="nostromo:${TOK_PREFIX}:"

# Read a pid's NOSTROMO_WORKER_MARKER (Linux /proc, macOS `ps eww`). Empty if none.
marker_of() {
  local pid="$1"
  if [ -r "/proc/$pid/environ" ]; then
    tr '\0' '\n' < "/proc/$pid/environ" 2>/dev/null \
      | sed -n 's/^NOSTROMO_WORKER_MARKER=//p' | head -1
  else
    # macOS fallback: env vars appear space-separated in `ps eww` output.
    ps eww -p "$pid" -o command= 2>/dev/null | tr ' ' '\n' \
      | sed -n 's/^NOSTROMO_WORKER_MARKER=//p' | head -1
  fi
}

# Is this pid its own process-group leader (i.e. setsid'd)? Only then group-kill.
is_group_leader() {
  local pid="$1" pgid
  pgid="$(ps -o pgid= -p "$pid" 2>/dev/null | tr -d ' ')"
  [ -n "$pgid" ] && [ "$pgid" = "$pid" ]
}

victims=()
while IFS= read -r pid; do
  [ -n "$pid" ] || continue
  m="$(marker_of "$pid")"
  case "$m" in
    "${MARKER}"*) victims+=("$pid") ;;
  esac
done < <(pgrep -u "$MY_UID" -x claude 2>/dev/null || true)

if [ "${#victims[@]}" -eq 0 ]; then
  echo "reap: no NOSTROMO headless workers found (marker ${MARKER}*)"
  exit 0
fi

echo "reap: ${#victims[@]} NOSTROMO headless worker process(es) matched (marker ${MARKER}*): ${victims[*]}"
if [ "$DRY_RUN" = "1" ]; then
  echo "reap: DRY_RUN=1 — nothing killed"
  exit 0
fi

_sig() {  # _sig <SIGNAL> <pid>
  local sig="$1" pid="$2"
  if is_group_leader "$pid"; then
    kill "-$sig" "-$pid" 2>/dev/null || true   # whole group (pid == pgid)
  else
    kill "-$sig" "$pid" 2>/dev/null || true    # fallback: just the pid
  fi
}

for pid in "${victims[@]}"; do _sig TERM "$pid"; done
sleep 2
for pid in "${victims[@]}"; do kill -0 "$pid" 2>/dev/null && _sig KILL "$pid"; done
sleep 0.3

remaining=0
for pid in "${victims[@]}"; do kill -0 "$pid" 2>/dev/null && remaining=$((remaining+1)); done
echo "reap: done — reaped $(( ${#victims[@]} - remaining ))/${#victims[@]} ($remaining still alive)"
[ "$remaining" -eq 0 ]
