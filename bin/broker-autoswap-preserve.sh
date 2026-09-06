#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# broker-autoswap-preserve.sh — carry the CURRENT auto-swap setting across the next broker
# restart, on a box whose broker predates the persistence fix.
#
# THE PROBLEM THIS SOLVES. Auto-swap was enabled at runtime. The running broker predates
# PR #435, so nothing it does will ever write that choice down: the setting exists only in
# one AtomicBool in a process. The next restart — which is exactly what installing the fix
# requires — starts from `usage-config.json`, finds no `autoswap` key, and comes up OFF.
# The operator would have to notice and re-enable it, and the failure mode if they don't is
# silent: the panel simply reads MANUAL again.
#
# So the key is placed BEFORE that restart. Then the new binary's first start reads it and
# comes up ON with no human step.
#
# SAFE TO RUN AGAINST A LIVE BOX, and this was measured rather than assumed:
#   - the pre-#435 binary was built from 3f854cb^ and run against a config carrying this key.
#     It started, reported autoswap=false (unchanged behaviour today), logged no parse
#     warning, and never rewrote the file. `UsageConfig` is `#[serde(default)]` with no
#     `deny_unknown_fields`, so the unknown key is ignored rather than rejected — the
#     operator's `prefer_last_emails` and comments keep working.
#   - the running broker never writes usage-config.json, so it cannot clobber this.
#   - a hand-written key is read identically to a broker-written one (direction 6 of
#     bin/broker-autoswap-persistence-proof.sh).
#
# WHAT IT CHANGES, precisely: one key is added; every pre-existing key keeps its exact value,
# verified key-by-key before the file is replaced. It is a JSON round-trip, not a byte-level
# splice, so whitespace is normalised to the same `indent=2` pretty-print the broker's own
# `persist_autoswap` produces — an array written on one line may reflow onto several. That
# reflow would happen at the broker's first write anyway; doing it here means no surprise diff
# later. The original is backed up next to the file regardless.
#
# IT IS NOT SUFFICIENT ON ITS OWN. The key only takes effect once a binary that KNOWS about
# it is running. If the next restart still uses the old binary, auto-swap comes up off no
# matter what this writes. File first, then the new binary — in either order, as long as both
# are in place before the restart that matters.
#
# Default is a DRY RUN. Pass --apply to write.
#
# Usage:
#   bash bin/broker-autoswap-preserve.sh                 # show the change, write nothing
#   bash bin/broker-autoswap-preserve.sh --apply         # write it
#   FLAGBRIDGE_UNUSED= AUTOSWAP=false bash ... --apply   # carry OFF instead of ON

set -uo pipefail

CONFIG="${USAGE_CONFIG:-$HOME/.observer-term-review/usage-config.json}"
WANT="${AUTOSWAP:-true}"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; }
c_info() { printf '        %s\n' "$1"; }

if [ "$WANT" != "true" ] && [ "$WANT" != "false" ]; then
  c_bad "AUTOSWAP must be 'true' or 'false', got '$WANT'"
  exit 2
fi

printf '\n\033[1m=== carry auto-swap=%s across the next broker restart ===\033[0m\n' "$WANT"
printf '        config: %s\n\n' "$CONFIG"

if [ ! -f "$CONFIG" ]; then
  c_bad "$CONFIG does not exist"
  c_info "Refusing to create it: on a live box an absent config usually means the broker uses"
  c_info "a different NOSTROMO_REVIEW_OBSERVER_TERM_DIR, and writing a new file here would have no effect at"
  c_info "all while looking like it worked. Find the real dir first."
  exit 2
fi

if ! python3 -c "import json,sys; json.load(open(sys.argv[1]))" "$CONFIG" 2>/dev/null; then
  c_bad "$CONFIG is not valid JSON — refusing to touch it"
  exit 2
fi

CURRENT="$(python3 -c "
import json,sys
d=json.load(open(sys.argv[1]))
print('ABSENT' if 'autoswap' not in d else str(d['autoswap']).lower())" "$CONFIG")"
c_ok "config parses; autoswap is currently: $CURRENT"

if [ "$CURRENT" = "$WANT" ]; then
  c_ok "already set to $WANT — nothing to do (this script is idempotent)"
  exit 0
fi

# The surgical merge: exactly one key changes, every other byte of the operator's file is
# preserved. Written to a temp and verified BEFORE it replaces anything.
TMP="$CONFIG.autoswap.tmp"
python3 - "$CONFIG" "$TMP" "$WANT" <<'PYEOF'
import collections, json, sys
src, dst, want = sys.argv[1], sys.argv[2], sys.argv[3] == "true"
doc = json.load(open(src), object_pairs_hook=collections.OrderedDict)
if not isinstance(doc, dict):
    sys.exit("config is not a JSON object")
doc["autoswap"] = want
open(dst, "w").write(json.dumps(doc, indent=2) + "\n")
PYEOF
if [ $? -ne 0 ]; then
  c_bad "could not build the new config"
  rm -f "$TMP"
  exit 2
fi

# Verify the CANDIDATE before it goes anywhere near the real path: right key, right value,
# and every original key still present.
VERDICT="$(python3 - "$CONFIG" "$TMP" "$WANT" <<'PYEOF'
import json, sys
old = json.load(open(sys.argv[1]))
new = json.load(open(sys.argv[2]))
want = sys.argv[3] == "true"
lost = [k for k in old if k not in new]
changed = [k for k in old if k in new and old[k] != new[k] and k != "autoswap"]
if lost:
    print("LOST:" + ",".join(lost))
elif changed:
    print("CHANGED:" + ",".join(changed))
elif new.get("autoswap") is not want:
    print("WRONGVALUE:" + str(new.get("autoswap")))
else:
    print("OK")
PYEOF
)"
if [ "$VERDICT" != "OK" ]; then
  c_bad "the candidate config is wrong ($VERDICT) — nothing was written"
  rm -f "$TMP"
  exit 2
fi
c_ok "candidate verified: adds \"autoswap\": $WANT; every existing key keeps its exact value"
c_info "Formatting is normalised to the same pretty-print the broker itself writes, so an"
c_info "array may reflow across lines. Values are identical — check the diff below and see."

echo
echo "  --- diff ---"
diff -u "$CONFIG" "$TMP" | sed 's/^/  /' | tail -20

if [ "$APPLY" -ne 1 ]; then
  rm -f "$TMP"
  echo
  c_info "DRY RUN — nothing written. Re-run with --apply to make the change."
  exit 0
fi

BACKUP="$CONFIG.bak.$(date +%Y%m%dT%H%M%S)"
cp -p "$CONFIG" "$BACKUP" || { c_bad "could not back up to $BACKUP"; rm -f "$TMP"; exit 2; }
# Preserve the operator's own mode rather than imposing one.
chmod --reference="$CONFIG" "$TMP" 2>/dev/null
mv -f "$TMP" "$CONFIG" || { c_bad "could not replace $CONFIG"; exit 2; }

FINAL="$(python3 -c "
import json,sys
print(str(json.load(open(sys.argv[1])).get('autoswap')).lower())" "$CONFIG")"
if [ "$FINAL" = "$WANT" ]; then
  echo
  c_ok "written: $CONFIG now carries \"autoswap\": $FINAL"
  c_info "backup:  $BACKUP"
  c_info "The NEXT broker start that runs a post-#435 binary will come up auto-swap=$WANT."
  c_info "A pre-#435 binary ignores the key and behaves exactly as it does today."
  exit 0
fi
c_bad "wrote the file but it reads back '$FINAL' — restore from $BACKUP"
exit 1
