#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Selftest for bin/check-console-served.sh — proves the runner DISCRIMINATES.
#
# The claim the runner makes is "this item is / is not on the operator's screen". A runner
# that answered the same way regardless of what the console serves would look identical on a
# good day and be worthless on a bad one. So this stands up a fixture console that serves a
# CHOSEN git revision of the viewer and asserts the runner's answer CHANGES with it:
#
#   fixture serves the commit BEFORE a feature landed  -> that item must read SERVED=FAIL
#   fixture serves origin/main                         -> that item must read SERVED=PASS
#
# while the TREE column stays PASS in both runs, because the tree never moves. That pair is
# the whole point: tree-green with served-red is exactly the state the operator kept being
# told was "done".
#
# It mutates NOTHING. No repo file is edited (flagbridge/viewer is w1's), no service is
# touched, no binary installed — the divergence comes from what the fixture serves, and the
# selftest asserts the two fixtures genuinely differ before trusting either verdict.
#
# Usage: bin/check-console-served-selftest.sh   (0 = the runner discriminates, 1 = it does not)
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
RUNNER="$HERE/check-console-served.sh"
ROOT="${TMPDIR:-/tmp}/nostromo-served-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT"
trap 'kill "${SRV:-}" 2>/dev/null; rm -rf "$ROOT"' EXIT
PASS=0; FAIL=0; ARMS=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }
GREP() { command grep "$@"; }

[ -x "$RUNNER" ] || { echo "FATAL: $RUNNER missing"; exit 2; }
git -C "$REPO" fetch origin main --quiet 2>/dev/null || { echo "FATAL: cannot fetch origin/main"; exit 2; }

# The subject: the newest origin/main commit that changed the inbox badge rule. Chosen by
# CONTENT, not by a pinned sha, so this keeps working as main moves.
ITEM="check-inbox-unread-badge"
FEAT=$(git -C "$REPO" log --format=%H -20 origin/main -- flagbridge/viewer/index.html \
       | while read -r c; do
           if git -C "$REPO" show "$c" -- flagbridge/viewer/index.html 2>/dev/null \
              | GREP -qE '^\+.*(unread|inbox)-?(badge|count|pip)'; then echo "$c"; break; fi
         done)
[ -n "$FEAT" ] || { echo "FATAL: no recent origin/main commit touches the inbox badge — cannot build the before/after pair"; exit 2; }
echo "feature commit: $(git -C "$REPO" log -1 --format='%h %s' "$FEAT" | cut -c1-80)"

mkdir -p "$ROOT/old/assets" "$ROOT/new/assets"
git -C "$REPO" show "$FEAT~1:flagbridge/viewer/index.html"      >"$ROOT/old/index.html"
git -C "$REPO" show "$FEAT~1:flagbridge/viewer/assets/app.js"   >"$ROOT/old/assets/app.js"
git -C "$REPO" show "origin/main:flagbridge/viewer/index.html"    >"$ROOT/new/index.html"
git -C "$REPO" show "origin/main:flagbridge/viewer/assets/app.js" >"$ROOT/new/assets/app.js"

# CONFIRM THE TWO FIXTURES ACTUALLY DIFFER. If they were identical, both arms would agree and
# the "it discriminates" conclusion would be drawn from no data at all — the unmutated-mutation
# trap, which reads exactly like a real result.
if cmp -s "$ROOT/old/index.html" "$ROOT/new/index.html"; then
  echo "FATAL: the before/after index.html are identical — nothing to discriminate"; exit 2
fi
printf 'fixture bytes differ: old sha %s (%s B) vs new sha %s (%s B)\n' \
  "$(sha256sum "$ROOT/old/index.html" | cut -c1-12)" "$(stat -c %s "$ROOT/old/index.html")" \
  "$(sha256sum "$ROOT/new/index.html" | cut -c1-12)" "$(stat -c %s "$ROOT/new/index.html")"

cat >"$ROOT/fixture.py" <<'PY'
import sys, os
from http.server import BaseHTTPRequestHandler, HTTPServer
ROOT = sys.argv[2]
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body=b"", ctype="text/html"):
        self.send_response(code)
        self.send_header("content-type", ctype)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        if body: self.wfile.write(body)
    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        self.rfile.read(n)
        if self.path == "/login":
            self.send_response(200)
            self.send_header("set-cookie", "sid=fixture; Path=/")
            self.send_header("content-length", "2")
            self.end_headers(); self.wfile.write(b"ok")
        else:
            self._send(404)
    def do_GET(self):
        p = self.path.split("?")[0]
        f = os.path.join(ROOT, "index.html") if p == "/" else os.path.join(ROOT, p.lstrip("/"))
        if os.path.isfile(f):
            self._send(200, open(f, "rb").read(),
                       "application/javascript" if f.endswith(".js") else "text/html")
        else:
            self._send(404)
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY

# A FRESH PORT PER ARM, and the served bytes are verified to be the ones intended.
# Reusing one port made arm 2 silently measure arm 1's server: the kill had not released the
# socket, the new python failed to bind and died, and the readiness curl was answered by the
# STILL-RUNNING old fixture. Both arms then reported the old console and the runner looked
# like it could not discriminate. A fixture that is not confirmed to be serving what you
# think is the same defect as a mutation that never landed.
serve() {
  if [ -n "${SRV:-}" ]; then kill "$SRV" 2>/dev/null; wait "$SRV" 2>/dev/null; fi
  PORT="$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"
  python3 "$ROOT/fixture.py" "$PORT" "$1" >/dev/null 2>&1 &
  SRV=$!
  local up=0 _
  for _ in $(seq 1 60); do curl -s -o /dev/null "http://127.0.0.1:$PORT/" && { up=1; break; }; sleep 0.1; done
  [ "$up" = 1 ] || { echo "FATAL: fixture console never came up on $PORT"; exit 2; }
  local want got
  want=$(sha256sum "$1/index.html" | cut -c1-16)
  got=$(curl -s "http://127.0.0.1:$PORT/" | sha256sum | cut -c1-16)
  if [ "$want" != "$got" ]; then
    echo "FATAL: the fixture on $PORT is serving $got, not the intended $want — a stale server answered"; exit 2
  fi
  ARMS=$((ARMS+1)); ok "fixture on $PORT serves the intended bytes ($got)"
}

# Sets TV/SV in THIS shell. It is deliberately not a command substitution: run_item calls
# serve(), which makes assertions, and a $(...) subshell would discard every counter it
# incremented — the selftest then under-reports its own coverage and trips its own vacuity
# guard while every arm actually passed.
TV=""; SV=""
run_item() { # $1 fixture dir
  serve "$1"
  FLAGBRIDGE_URL="http://127.0.0.1:$PORT" FLAGBRIDGE_PASS=fixture FLAGBRIDGE_RENDER=off \
    bash "$RUNNER" >"$ROOT/run.out" 2>&1 || true
  local parsed
  parsed=$(GREP -E "^$ITEM " "$ROOT/run.out" | head -1 \
    | awk '{for(i=1;i<=NF;i++) if($i=="PASS"||$i=="FAIL"||$i=="BROKEN"||$i=="NOT_MEASURED"||$i=="n/a"){a[++n]=$i}} END{print a[1], a[2]}')
  TV=${parsed%% *}; SV=${parsed##* }
  if [ -z "$TV" ] || [ -z "$SV" ]; then
    echo "FATAL: could not parse a verdict for $ITEM from the runner output:"; tail -5 "$ROOT/run.out"; exit 2
  fi
}

echo
echo "--- ARM 1: console serves the commit BEFORE the badge landed ---"
run_item "$ROOT/old"; t1="$TV"; s1="$SV"
printf '  %s: TREE=%s SERVED=%s\n' "$ITEM" "$t1" "$s1"
ARMS=$((ARMS+1)); [ "$t1" = "PASS" ] && ok "tree is green (the work merged)" || bad "tree should be PASS, got $t1"
ARMS=$((ARMS+1)); [ "$s1" = "FAIL" ] && ok "served is RED (it is not on the operator's screen)" || bad "served should be FAIL, got $s1"

echo
echo "--- ARM 2: console serves origin/main ---"
run_item "$ROOT/new"; t2="$TV"; s2="$SV"
printf '  %s: TREE=%s SERVED=%s\n' "$ITEM" "$t2" "$s2"
ARMS=$((ARMS+1)); [ "$t2" = "PASS" ] && ok "tree is green" || bad "tree should be PASS, got $t2"
ARMS=$((ARMS+1)); [ "$s2" = "PASS" ] && ok "served is green (it IS on the screen)" || bad "served should be PASS, got $s2"

echo
ARMS=$((ARMS+1))
if [ "$s1" != "$s2" ]; then ok "THE VERDICT CHANGED with what the console serves ($s1 -> $s2)"
else bad "the runner gave the SAME served verdict ($s1) for two different consoles — it does not discriminate"; fi

echo
echo "--- the repo was not mutated to produce this ---"
git -C "$REPO" diff --shortstat; echo "  (empty above = zero tracked files changed)"
n=$(git -C "$REPO" diff --shortstat | wc -c)
ARMS=$((ARMS+1)); [ "$n" -eq 0 ] && ok "git diff --shortstat is empty — the divergence came from the console, not an edit" || bad "the working tree was modified"

echo
[ "$ARMS" -ge 7 ] || { echo "VACUOUS SELFTEST: only $ARMS assertions"; exit 2; }
printf '%d assertions: %d pass, %d fail\n' "$ARMS" "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
