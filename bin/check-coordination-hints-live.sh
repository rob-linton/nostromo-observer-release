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
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Session-aware: honor the per-instance broker dir + URL (multi-instance support).
TOK=$(cat "${NOSTROMO_REVIEW_OBSERVER_TERM_DIR:-$HOME/.observer-term}/token" 2>/dev/null) || { echo "no broker token — cannot verify"; exit 2; }
BROKER_URL="${OBSERVER_TERM_BROKER_URL:-http://127.0.0.1:8910}"
ROSTER=$(curl -s -m 6 -H "Authorization: Bearer $TOK" "$BROKER_URL/panes" 2>/dev/null) || true
[ -n "$ROSTER" ] || { echo "broker unreachable — cannot verify, not passing"; exit 2; }
python3 - "$ROSTER" "$R" <<'PY'
import json,sys
roster=json.loads(sys.argv[1])
# The hints file is keyed by pane_id (UUID). Comparing keys against LABELS made this
# check fail 100% of the time since it was written — it could never pass. Fixed 2026-08-02.
ids={p['pane_id'] for p in roster if p.get('role')!='controller'}
labels={p['label'] for p in roster if p.get('role')!='controller'}
# AN UNREADABLE HINTS FILE IS "CANNOT VERIFY", NOT "DEAD KEYS". This was a bare
# json.load(): a missing or corrupt file raised, python exited 1, and the caller read that
# as the VIOLATED branch below — "N hint keys name NO live pane" — sending a reader to
# debug pane identity when the channel file simply was not there. Both halves of this
# script already distinguish could-not-look (exit 2) from a finding; the file read was the
# one path that did not.
p=sys.argv[2]+'/reports/orchestrator/coordination-hints.json'
try:
    h=json.load(open(p))
except FileNotFoundError:
    print(f"hints file absent ({p}) — cannot verify the channel, not passing and not "
          f"reporting dead keys"); sys.exit(2)
except (ValueError, OSError) as e:
    print(f"hints file unreadable/unparseable ({e}) — cannot verify, not passing"); sys.exit(2)
if not isinstance(h, dict):
    print("hints file is not a JSON object — cannot verify, not passing"); sys.exit(2)
keys=[k for k in h if not k.startswith('_')]
if not ids: print("roster has ZERO worker panes — premise empty, refusing to pass"); sys.exit(2)
if not keys:   print("hints file has ZERO keys — the channel is empty, not healthy"); sys.exit(1)
dead=[k for k in keys if k not in ids]
if dead: print(f"{len(dead)} of {len(keys)} hint keys name NO live pane: {dead}"); sys.exit(1)
print(f"all {len(keys)} hint keys resolve to live panes ({sorted(labels)})"); sys.exit(0)
PY
