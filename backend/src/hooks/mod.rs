pub mod install;

/// The nine hook events we install handlers for, matching PLAN.md §3.1
/// (no `PostToolUseFailure` / `PermissionRequest` — those are not real events).
pub const HOOK_EVENTS: &[&str] = &[
    "SessionStart",
    "SessionEnd",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Notification",
    "Stop",
    "SubagentStop",
    "PreCompact",
];

/// Shell script for the real (post-Phase-0.5) hook command.
/// Lives at `<OBSERVER_DIR>/hook/emit.sh` — distinct from the Phase 0.5 capture
/// script at `<OBSERVER_DIR>/capture/emit.sh`.
///
/// The `__OBSERVER_DIR__` and `__OBSERVER_EVENT_URL__` placeholders are
/// substituted at install time (`install.rs::write_emit_sh`) with the concrete
/// data dir + daemon URL derived from `OBSERVER_DIR` / `NOSTROMO_REVIEW_BIND`. This is
/// what lets multiple logged-in sessions each run their own observerd on a
/// distinct port: every user's hooks POST to THEIR daemon, not a shared 8787.
pub const EMIT_SH: &str = r#"#!/usr/bin/env bash
# emit.sh — POST hook events to this session's observerd (port baked at install).
set -u
HOOK_EVENT="${1:-unknown}"
INPUT="$(cat)"
TS=$(date +%s.%N 2>/dev/null || perl -MTime::HiRes=time -e 'printf "%.6f\n", time')
PID_FILE="__OBSERVER_DIR__/daemon.pid"
JSONL_FILE="__OBSERVER_DIR__/events.jsonl.$$"

if command -v jq >/dev/null 2>&1; then
  ENRICHED=$(jq -c --arg ts "$TS" --arg he "$HOOK_EVENT" \
    '. + {_ts: ($ts|tonumber), _hook_event: $he}' <<<"$INPUT" 2>/dev/null || echo "$INPUT")
else
  ENRICHED="$INPUT"
fi

# Daemon-up fast path. Absent or stale pid-file = offline; skip curl.
if [ -f "$PID_FILE" ] && kill -0 "$(cat "$PID_FILE" 2>/dev/null)" 2>/dev/null; then
  if curl -fsS --max-time 0.25 -X POST \
       -H 'Content-Type: application/json' \
       --data-binary "$ENRICHED" \
       "__OBSERVER_EVENT_URL__/event?hook=$HOOK_EVENT" >/dev/null 2>&1; then
    exit 0
  fi
fi

# Fallback: per-PID JSONL.
echo "$ENRICHED" >> "$JSONL_FILE"
exit 0
"#;
