#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-coordination-hints-live.sh — the bias channel must address panes that EXIST.
#
# WHY (2026-08-01, adversary panel run 4, critic finding). bin/check-coordination-hints.sh exits 1
# only on empty/unparseable/bad-valid_until, so after a fleet restart it scored MET on FIVE DEAD
# KEYS — "a channel that reports success exactly when it has stopped working", which is the defect
# class it was written to catch. Keys are now LABELS (they survive restarts); this asserts every
# key resolves to a pane the broker is actually holding.
set -uo pipefail
TOK=$(cat "$HOME/.observer-term-review/token" 2>/dev/null) || { echo "no broker token — cannot verify"; exit 2; }
ROSTER=$(curl -s -m 6 -H "Authorization: Bearer $TOK" http://127.0.0.1:8910/panes 2>/dev/null) || true
[ -n "$ROSTER" ] || { echo "broker unreachable — cannot verify, not passing"; exit 2; }
python3 - "$ROSTER" <<'PY'
import json,sys
roster=json.loads(sys.argv[1])
# The hints file is keyed by pane_id (UUID). Comparing keys against LABELS made this
# check fail 100% of the time since it was written — it could never pass. Fixed 2026-08-02.
ids={p['pane_id'] for p in roster if p.get('role')!='controller'}
labels={p['label'] for p in roster if p.get('role')!='controller'}
h=json.load(open('/Users/reviewer/src/nostromo-observer/reports/orchestrator/coordination-hints.json'))
keys=[k for k in h if not k.startswith('_')]
if not ids: print("roster has ZERO worker panes — premise empty, refusing to pass"); sys.exit(2)
if not keys:   print("hints file has ZERO keys — the channel is empty, not healthy"); sys.exit(1)
dead=[k for k in keys if k not in ids]
if dead: print(f"{len(dead)} of {len(keys)} hint keys name NO live pane: {dead}"); sys.exit(1)
print(f"all {len(keys)} hint keys resolve to live panes ({sorted(labels)})"); sys.exit(0)
PY
