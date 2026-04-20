#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

#
# Phase 0.5 fixture-capture helper.
#
# install:   back up ~/.nostromo-review-agent/settings.json, deep-merge capture hooks into it,
#            write ~/.observer-review/capture/emit.sh (the on-disk hook target).
# uninstall: restore ~/.nostromo-review-agent/settings.json from the most recent .bak.<ts>.
#
# The capture hook script itself appends one JSON line per hook event to
# /tmp/hooks.jsonl, in the format Phase 1's /event ingestion expects:
#   {..original payload.., "_hook_event": "<Name>", "_ts": <epoch.sub>}
#
# No daemon dependency. No jq dependency (uses printf + POSIX escaping).
# Aborts silently if /tmp/hooks.jsonl exceeds 100 MB (runaway-use guard).

set -euo pipefail

# -------- paths ----------------------------------------------------------
OBSERVER_DIR="$HOME/.observer-review"
CAPTURE_DIR="$OBSERVER_DIR/capture"
CAPTURE_HOOK="$CAPTURE_DIR/emit.sh"
SETTINGS="$HOME/.nostromo-review-agent/settings.json"
CAPTURE_OUT="/tmp/hooks.jsonl"
SIZE_CAP_BYTES=$((100 * 1024 * 1024))

# The authoritative hook event list from PLAN.md §3.1.
HOOK_EVENTS=(
  SessionStart SessionEnd UserPromptSubmit PreToolUse PostToolUse
  Notification Stop SubagentStop PreCompact
)

# -------- capture hook script --------------------------------------------
write_capture_hook() {
  mkdir -p "$CAPTURE_DIR"
  cat > "$CAPTURE_HOOK" <<'HOOK'
#!/usr/bin/env bash
# Phase 0.5 capture hook — writes one JSON line per event to /tmp/hooks.jsonl.
# Distinct from Phase 1's real ~/.observer-review/hook/emit.sh.
set -u
HOOK_EVENT="${1:-unknown}"
OUT_FILE="/tmp/hooks.jsonl"
SIZE_CAP=$((100 * 1024 * 1024))

# Runaway-use guard.
if [ -f "$OUT_FILE" ]; then
  SZ=$(/usr/bin/stat -f%z "$OUT_FILE" 2>/dev/null || /usr/bin/stat -c%s "$OUT_FILE" 2>/dev/null || echo 0)
  if [ "$SZ" -gt "$SIZE_CAP" ]; then
    echo "capture: $OUT_FILE exceeds 100 MB cap; dropping event" >&2
    exit 0
  fi
fi

BODY="$(cat)"
TS=$(date +%s.%N 2>/dev/null || perl -MTime::HiRes=time -e 'printf "%.6f\n", time' 2>/dev/null || date +%s)

# Merge _hook_event + _ts into the body. Prefer jq when present; otherwise
# emit a simple wrapper object that Phase 1 ingest can still understand via
# the ?hook= query-param convention when replayed.
if command -v jq >/dev/null 2>&1; then
  printf '%s\n' "$BODY" \
    | jq -c --arg he "$HOOK_EVENT" --arg ts "$TS" \
        '. + {_hook_event: $he, _ts: ($ts|tonumber)}' \
        >> "$OUT_FILE" 2>/dev/null || {
      printf '{"_hook_event":"%s","_ts":%s,"_raw":%s}\n' \
        "$HOOK_EVENT" "$TS" "$(printf '%s' "$BODY" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))' 2>/dev/null || echo "\"\"")" \
        >> "$OUT_FILE"
    }
else
  # jq-absent fallback — emit a minimal wrapper. Phase 1 ingest normally
  # derives hook name from the ?hook= query param, but Phase 0.5 fixtures
  # are replayed via curl so we still need the hook name in-band; ingest's
  # #[serde(default)] tolerates the _raw-escaped form.
  ESC=$(printf '%s' "$BODY" | python3 -c 'import json,sys; print(json.dumps(sys.stdin.read()))' 2>/dev/null \
        || printf '""')
  printf '{"_hook_event":"%s","_ts":%s,"_raw":%s}\n' \
    "$HOOK_EVENT" "$TS" "$ESC" >> "$OUT_FILE"
fi
exit 0
HOOK
  chmod +x "$CAPTURE_HOOK"
}

# -------- settings.json merger -------------------------------------------
#
# For each hook event:
#   - if .hooks.<Event> absent       → create [ {matcher:"*", hooks:[...]} ]
#   - if .hooks.<Event> array present → append our matcher entry only if
#       no existing entry has a hook command matching $CAPTURE_HOOK path.
# Never truncates existing entries. Atomic via tmp-file + rename.
merge_settings() {
  local backup="$SETTINGS.bak.$(date +%s)"
  cp "$SETTINGS" "$backup"
  echo "backup: $backup" >&2

  local tmp
  tmp=$(mktemp "${SETTINGS}.tmp.XXXXXX")

  # Build the jq script that adds our entries idempotently.
  local events_json
  events_json=$(printf '%s\n' "${HOOK_EVENTS[@]}" | jq -R . | jq -s .)

  jq --arg cmd "$CAPTURE_HOOK" --argjson events "$events_json" '
    .hooks = (.hooks // {})
    | reduce $events[] as $e (
        .;
        .hooks[$e] = (
          (.hooks[$e] // []) as $existing
          | if any($existing[]?; .hooks[]? | .command == ($cmd + " " + $e))
            then $existing
            else $existing + [
              { matcher: "*",
                hooks: [ { type: "command", command: ($cmd + " " + $e), async: true } ]
              }
            ]
            end
        )
      )
  ' "$SETTINGS" > "$tmp"

  # Verify the output parses (defensive).
  jq -e . "$tmp" >/dev/null

  mv "$tmp" "$SETTINGS"
  echo "merged $CAPTURE_HOOK into $SETTINGS for ${#HOOK_EVENTS[@]} events" >&2
}

# -------- restore from newest backup -------------------------------------
restore_settings() {
  local newest
  newest=$(ls -1t "$SETTINGS".bak.* 2>/dev/null | head -1 || true)
  if [ -z "$newest" ]; then
    echo "no $SETTINGS.bak.* to restore from" >&2
    exit 1
  fi
  cp "$newest" "$SETTINGS"
  echo "restored $SETTINGS from $newest" >&2
}

# -------- dispatch --------------------------------------------------------
case "${1:-}" in
  install)
    if ! [ -f "$SETTINGS" ]; then
      echo "missing $SETTINGS — is Claude Code installed?" >&2
      exit 1
    fi
    if ! command -v jq >/dev/null 2>&1; then
      echo "jq required for install; brew install jq" >&2
      exit 1
    fi
    write_capture_hook
    merge_settings
    echo
    echo "Phase 0.5 capture installed."
    echo "  capture hook: $CAPTURE_HOOK"
    echo "  output:       $CAPTURE_OUT"
    echo "  backup:       $SETTINGS.bak.*"
    echo
    echo "Drive normal Claude Code usage for a day, then:"
    echo "  wc -l $CAPTURE_OUT                           # count events"
    echo "  jq -r '._hook_event' $CAPTURE_OUT | sort -u  # enumerate kinds"
    echo "  $0 uninstall                                 # restore settings.json"
    ;;
  uninstall)
    restore_settings
    ;;
  *)
    echo "usage: $0 {install|uninstall}" >&2
    exit 2
    ;;
esac
