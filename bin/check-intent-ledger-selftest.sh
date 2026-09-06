#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# Selftest for the two intent-ledger checks repaired on 2026-09-07.
#
# Both directives sat at CHECK_BROKEN — a status the ledger prints in the same
# column as MET and VIOLATED, so a reader skimming the column sees a row, not a
# hole. `flag-bridge-plan-execution` held a placeholder that declared it had no
# observable and exited 2 forever; `registration-screen-beautiful` refused because
# a signoff artifact read ok=true beside a superseded "REJECTED" verdict.
#
# Every case runs against fixtures this script owns, or against COPIES of the live
# plan. It never edits MASTER_PLAN, the ledger, the signoff artifact, or anything
# the console serves — forcing a verdict by editing a check's own input is the
# move these checks exist to make unnecessary.
#
# Usage: bin/check-intent-ledger-selftest.sh    (exit 0 = pass, 1 = fail)
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"
PY="${PYTHON:-python3}"
ROOT="${TMPDIR:-/tmp}/nostromo-intent-selftest-$(id -un)"
rm -rf "$ROOT"; mkdir -p "$ROOT/www"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf 'PASS  %s\n' "$*"; }
bad() { FAIL=$((FAIL+1)); printf 'FAIL  %s\n' "$*"; }

PLAN_CHECK="$REPO/bin/check-plan-stage-ledger.py"
REG_CHECK="$REPO/bin/check-registration-served.py"
LIVE_PLAN="${NOSTROMO_MASTER_PLAN:-/home/reviewer/src/nostromo-observer/MASTER_PLAN.md}"
LIVE_SIGNOFF="/home/reviewer/src/nostromo-observer/reports/orchestrator/chrome-verify-2026-09-06/registration-screens-signoff.json"

# expect <label> <want_rc> <cmd...>   — measures $? DIRECTLY, never through a pipe
expect() {
  local label="$1" want="$2"; shift 2
  "$@" >"$ROOT/last.out" 2>"$ROOT/last.err"
  local rc=$?
  if [ "$rc" = "$want" ]; then ok "$(printf '%-46s rc=%s' "$label" "$rc")"
  else bad "$(printf '%-46s rc=%s want=%s :: %s' "$label" "$rc" "$want" "$(head -c 160 "$ROOT/last.err")")"; fi
}

# ================================================== flag-bridge-plan-execution
if [ ! -f "$LIVE_PLAN" ]; then
  echo "NOTE  MASTER_PLAN absent at $LIVE_PLAN — plan-ledger cases skipped"
else
  expect "plan ledger: live plan is consistent" 0 "$PY" "$PLAN_CHECK"

  # RED: a ticked step citing a PR that was never merged on origin/main.
  sed 's/(PR: #195)/(PR: #99999901)/' "$LIVE_PLAN" > "$ROOT/plan-unmerged.md"
  if grep -qF '#99999901' "$ROOT/plan-unmerged.md"; then
    ok "mutation landed (unmerged PR cited)"
  else bad "mutation did NOT land — the next result would be no data, not a pass"; fi
  expect "plan ledger: unmerged cited PR -> VIOLATED" 1 \
    env NOSTROMO_MASTER_PLAN="$ROOT/plan-unmerged.md" "$PY" "$PLAN_CHECK"

  # RED: ticked box whose anchor still reads the plan's own NOT-STARTED marker.
  sed 's/^- \[x\] \[S0\.2\].*$/- [x] [S0.2] claimed done with no evidence ✅ (PR: —)/' \
    "$LIVE_PLAN" > "$ROOT/plan-dash.md"
  expect "plan ledger: ticked + dash anchor -> VIOLATED" 1 \
    env NOSTROMO_MASTER_PLAN="$ROOT/plan-dash.md" "$PY" "$PLAN_CHECK"

  # RED: checkbox and badge contradict each other.
  sed 's/^- \[x\] \[S1\.2\]\(.*\)✅/- [x] [S1.2]\1❌/' "$LIVE_PLAN" > "$ROOT/plan-badge.md"
  expect "plan ledger: badge vs checkbox -> VIOLATED" 1 \
    env NOSTROMO_MASTER_PLAN="$ROOT/plan-badge.md" "$PY" "$PLAN_CHECK"

  # TEETH: format drift must be CHECK_BROKEN. If the step regex stops matching,
  # the check would otherwise parse zero rows and report a serene MET over
  # nothing — a guard that reports success exactly when it stops working.
  sed 's/^- \[\([ x]\)\] \[S/- (\1) [S/' "$LIVE_PLAN" > "$ROOT/plan-drift.md"
  expect "plan ledger: format drift -> CHECK_BROKEN" 2 \
    env NOSTROMO_MASTER_PLAN="$ROOT/plan-drift.md" "$PY" "$PLAN_CHECK"

  # TEETH: no git oracle must be CHECK_BROKEN, never "all 49 cited PRs unmerged".
  expect "plan ledger: no git oracle -> CHECK_BROKEN" 2 \
    env NOSTROMO_REPO_ROOT="$ROOT/not-a-repo" "$PY" "$PLAN_CHECK"
fi

# ================================================ registration-screen-beautiful
if [ ! -f "$LIVE_SIGNOFF" ]; then
  echo "NOTE  signoff artifact absent — registration cases skipped"
else
  # Serve the TREE's login.html: this is the page the console WOULD serve after a
  # redeploy, so it stands in for the fixed state without touching the console.
  git -C "$REPO" show origin/main:flagbridge/viewer/login.html > "$ROOT/www/login" 2>/dev/null
  if [ -s "$ROOT/www/login" ]; then
    # NOT `python3 -m http.server`: its "Serving HTTP on ... port N" banner is
    # BUFFERED when stdout is a file, so the port never appears in time and the
    # case fails for a reason that has nothing to do with the check under test.
    # This stub prints the bound port with flush=True before serving.
    cat > "$ROOT/stub.py" <<'PYEOF'
import sys
from http.server import SimpleHTTPRequestHandler, HTTPServer
import functools, os
os.chdir(sys.argv[1])
srv = HTTPServer(("127.0.0.1", 0), functools.partial(SimpleHTTPRequestHandler, directory=sys.argv[1]))
print(srv.server_port, flush=True)
srv.serve_forever()
PYEOF
    "$PY" "$ROOT/stub.py" "$ROOT/www" > "$ROOT/port" 2>"$ROOT/srv.log" &
    SRV=$!
    trap 'kill $SRV 2>/dev/null' EXIT
    for _ in $(seq 1 60); do [ -s "$ROOT/port" ] && break; sleep 0.1; done
    PORT="$(head -1 "$ROOT/port" 2>/dev/null)"
    # Prove it answers before any case depends on it, so a real check failure can
    # never be confused with a harness that is not up yet.
    if [ -n "$PORT" ]; then
      for _ in $(seq 1 50); do
        curl -fsS --max-time 1 "http://127.0.0.1:$PORT/login" >/dev/null 2>&1 && break
        sleep 0.1
      done
    fi
    if [ -n "$PORT" ]; then
      expect "registration: tree page (post-redeploy) -> MET" 0 \
        env FLAGBRIDGE_LOGIN_URL="http://127.0.0.1:$PORT/login" "$PY" "$REG_CHECK"

      # RED, and the subtle one: delete the real heading/flow/script but LEAVE the
      # HTML comment that contains the literal phrase. A comment-inclusive or
      # case-sensitive match would have passed this. Both bugs were in the first
      # draft of the check and were caught by proving the green path, not by
      # reading the code.
      "$PY" - "$ROOT/www/login" "$ROOT/www/gutted" <<'PYEOF'
import re, sys
src, dst = sys.argv[1], sys.argv[2]
b = open(src, encoding="utf-8").read()
b = b.replace('<h2 class="eyebrow flowhead" id="flowhead">What happens next</h2>', "")
b = b.replace('id="flow"', 'id="gone"').replace("stampSteps", "gone")
b = re.sub(r"nostromo-dock\.sh", "gone", b)
# The precise property this fixture must have: the phrase still exists in the raw
# bytes (inside the explanatory comment) but NOT in the visible page. That is
# exactly the shape a comment-inclusive matcher would wave through.
stripped = re.sub(r"<!--.*?-->", "", b, flags=re.S)
assert "what happens next" in b.lower(), "comment must survive, or this proves nothing"
assert "what happens next" not in stripped.lower(), "visible heading must be gone"
open(dst, "w", encoding="utf-8").write(b)
PYEOF
      expect "registration: content gutted, comment left -> VIOLATED" 1 \
        env FLAGBRIDGE_LOGIN_URL="http://127.0.0.1:$PORT/gutted" "$PY" "$REG_CHECK"
    else bad "stub server never reported a port"; fi
  else
    echo "NOTE  origin/main login.html unavailable — served-page cases skipped"
  fi

  expect "registration: surface unreachable -> CHECK_BROKEN" 2 \
    env FLAGBRIDGE_LOGIN_URL="http://127.0.0.1:1/login" "$PY" "$REG_CHECK"
  expect "registration: signoff missing -> CHECK_BROKEN" 2 \
    env REGISTRATION_SIGNOFF="$ROOT/no-such-signoff.json" "$PY" "$REG_CHECK"

  # A gap with no resolution while ok=true is the ORIGINAL contradiction, and must
  # still be CHECK_BROKEN rather than being waved through by the new logic.
  "$PY" - "$LIVE_SIGNOFF" "$ROOT/signoff-contradiction.json" <<'PYEOF'
import json, sys
r = json.load(open(sys.argv[1], encoding="utf-8"))
r["resolution"] = {}          # ok stays true, every gap now unresolved
json.dump(r, open(sys.argv[2], "w", encoding="utf-8"))
PYEOF
  expect "registration: ok=true + unresolved gaps -> CHECK_BROKEN" 2 \
    env REGISTRATION_SIGNOFF="$ROOT/signoff-contradiction.json" "$PY" "$REG_CHECK"
fi

# ============================================================== the survey tool
expect "crash-shape survey: lists without executing" 0 "$PY" "$REPO/bin/check-ledger-crash-shape.py"

echo "---- pass=$PASS fail=$FAIL"
[ "$FAIL" = 0 ]
