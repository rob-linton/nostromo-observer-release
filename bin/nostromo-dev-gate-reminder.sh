#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# nostromo-dev-gate-reminder.sh — compose the DEV-GATE REMINDER for one worker.
#
# Operator directive 2026-09-23: every block of work the XO sends a worker must
# remind it to run its OWN development-gate slash commands (/check-your-plan
# before coding, /check-your-work after implementing, /check-gaps before
# committing) — but ONLY commands that actually exist for that worker. The
# sampleproject clones ship them; other repos may not, and telling a worker to run
# a command it doesn't have wastes a turn.
#
# Usage:  bin/nostromo-dev-gate-reminder.sh <worker-clone-abs-path>
#         bin/nostromo-dev-gate-reminder.sh --list <worker-clone-abs-path>
#
# Prints ONE line (no embedded newlines) to append to the dispatch payload, or
# NOTHING when the clone has none of check-your-plan / check-your-work /
# check-gaps — the caller then sends the work without a reminder. `--list`
# prints the available gate commands, one per line, instead.
#
# A command counts as available when the worker's `claude` can resolve it: a
# project command/skill in the clone, or a user-level one in $HOME/.nostromo-review-agent
# (workers run under the same login as the XO that spawned them).
#
# PILOT (operator ruling 2026-11-06): when the XO's MASTER_PLAN says `PROCESS: pilot`
# (bin/nostromo-plan-state.py --process; NOSTROMO_MASTER_PLAN overrides the path), the
# reminder is the pilot rule instead: one combined review, one pass, only HIGH blocks,
# merge on green, a passing test suffices. `--list` is unchanged.
#
# Exit: 0 = composed (possibly empty); 2 = usage error / clone path missing.
# This is a payload composer, not a gate: it never reports pass/fail.

set -euo pipefail

list=0
if [ "${1:-}" = "--list" ]; then
  list=1
  shift
fi
clone="${1:-}"
if [ -z "$clone" ] || [ ! -d "$clone" ]; then
  echo "usage: $0 [--list] <worker-clone-abs-path>" >&2
  exit 2
fi

has_cmd() {
  local n="$1"
  [ -f "$clone/.nostromo-review-agent/commands/$n.md" ] ||
    [ -f "$clone/.nostromo-review-agent/skills/$n/SKILL.md" ] ||
    [ -f "$HOME/.nostromo-review-agent/commands/$n.md" ] ||
    [ -f "$HOME/.nostromo-review-agent/skills/$n/SKILL.md" ]
}

gates=(check-your-plan check-your-work check-gaps check-security commit-pull-push)
avail=()
for g in "${gates[@]}"; do
  if has_cmd "$g"; then avail+=("$g"); fi
done

if [ "$list" -eq 1 ]; then
  for g in ${avail[@]+"${avail[@]}"}; do echo "$g"; done
  exit 0
fi

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
process="$(python3 "$here/nostromo-plan-state.py" --process 2>/dev/null || echo standard)"
if [ "$process" = "pilot" ]; then
  printf '%s\n' "PILOT RULES (MASTER_PLAN PROCESS: pilot): ship the smallest change that delivers the step and extends something a user can call; run ONE combined review (one reviewer subagent covering correctness, security and fit to this brief), ONE pass, no re-review; fix only HIGH findings in this PR and list MED/LOW as one line in the PR body; a passing test suffices (no red repro, no full-surface run; deny+allow tests only for authn, authz, tenancy and keys); merge when build and tests are green. End your turn naming the review you ran and any HIGH it found."
  exit 0
fi

has() {
  local g
  for g in ${avail[@]+"${avail[@]}"}; do [ "$g" = "$1" ] && return 0; done
  return 1
}

# The reminder exists to drive the three core gates; without any of them there
# is nothing to remind the worker of.
if ! has check-your-plan && ! has check-your-work && ! has check-gaps; then
  exit 0
fi

parts=()
has check-your-plan &&
  parts+=("BEFORE coding, write your plan and run /check-your-plan on it - apply or justify EVERY finding")
has check-your-work &&
  parts+=("after implementing, run /check-your-work and fix every finding")
has check-gaps &&
  parts+=("before committing, run /check-gaps against the plan and close every gap")
has check-security &&
  parts+=("run /check-security")
parts+=("run the full tests")
has commit-pull-push &&
  parts+=("ship with /commit-pull-push")

out="DEV GATES (mandatory on this work; these are your repo's own slash commands - invoke them yourself via the Skill tool, passing your plan file path): "
for i in "${!parts[@]}"; do
  [ "$i" -gt 0 ] && out+="; "
  out+="${parts[$i]}"
done
out+=". End your turn by naming each gate you ran and what it found."
printf '%s\n' "$out"
