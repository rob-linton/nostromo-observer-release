#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# check-served-questions-panel.sh — OP-2's DoD, asserted against what the console ACTUALLY SERVES.
#
# WHY THIS EXISTS. `flagbridge/viewer/test/served_console.test.mjs` is named "served" and its
# docstring says "the served console mounts…", but it grades the TREE:
#
#     const read = (p) => readFileSync(join(here, '..', p), 'utf8');
#     const app  = read('assets/app.js');
#
# So it proves the questions panel exists in the repo, not that the running console serves it.
# Those are different claims, and on 2026-09-07 the difference was not academic: the console
# binary was rebuilt four times and every build had dropped the `/flagxo/beat` ingest route that
# an earlier build carried — a shipped feature vanished and no gate went red, because no gate
# was looking at the deployed artifact. This one looks at the deployed artifact.
#
# It is deliberately a script, not a node test: it needs a RUNNING console and its password, so
# it cannot live in the offline suite. Same family as bin/check-*.sh.
#
# EXIT  0 = the served console renders the OP-2 panel · 1 = a property is missing
#       2 = VACUOUS (console unreachable / login refused / asset empty) — a FAILURE, never a pass.
set -uo pipefail

URL="${FLAGBRIDGE_URL:-https://127.0.0.1:8930}"
ENVF="${FLAGBRIDGE_ENV:-/home/reviewer/.nostromo-flag-review/env}"
TREE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/flagbridge/viewer/assets/app.js"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT

PASS=0; FAIL=0
ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS+1)); }
bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL+1)); }
info() { printf '        %s\n' "$1"; }
vacuous() { printf '\033[31mVACUOUS\033[0m  %s\n' "$1"; exit 2; }

# ---- fetch what the console serves -----------------------------------------------------------
# The password is read into a variable and never printed. It is passed to curl through a JSON
# body built by python so a shell-special character in it cannot break the request.
# A TESTABILITY SEAM, and it announces itself. A check you cannot prove RED is worth what an
# unfailable one is worth, but a seam that lets it grade a local file is exactly the
# wrong-subject defect this script exists to catch — so when the seam is used it says so in the
# loudest terms available and stamps every line, and it is never the default.
if [ -n "${FLAGBRIDGE_SERVED_FIXTURE:-}" ]; then
  printf '\033[33m*** NOT GRADING THE SERVED CONSOLE *** reading %s instead (FLAGBRIDGE_SERVED_FIXTURE)\033[0m\n' \
    "$FLAGBRIDGE_SERVED_FIXTURE"
  [ -f "$FLAGBRIDGE_SERVED_FIXTURE" ] || vacuous "fixture $FLAGBRIDGE_SERVED_FIXTURE does not exist"
  cp "$FLAGBRIDGE_SERVED_FIXTURE" "$TMP/app.js"
  bytes="$(wc -c < "$TMP/app.js")"
  [ "$bytes" -ge 1024 ] || vacuous "fixture is only ${bytes}B"
  ok "read the FIXTURE (${bytes}B) — this verdict says NOTHING about the live console"
else
P="$(sudo -n sed -n 's/^FLAGBRIDGE_PASS=//p' "$ENVF" 2>/dev/null)"
[ -n "$P" ] || vacuous "no FLAGBRIDGE_PASS readable at $ENVF — cannot authenticate, so a green here would mean nothing"
code="$(curl -sk -c "$TMP/c" -o /dev/null -w '%{http_code}' -X POST "$URL/login" \
        -H 'Content-Type: application/json' \
        --data-binary "$(python3 -c 'import json,sys;print(json.dumps({"password":sys.argv[1]}))' "$P")" \
        --max-time 8)"
unset P
[ "$code" = "200" ] || vacuous "console login returned $code at $URL (plain http reads as 000 — this endpoint is TLS)"

acode="$(curl -sk -b "$TMP/c" -o "$TMP/app.js" -w '%{http_code}' "$URL/assets/app.js" --max-time 10)"
[ "$acode" = "200" ] || vacuous "GET /assets/app.js returned $acode"
bytes="$(wc -c < "$TMP/app.js")"
[ "$bytes" -ge 1024 ] || vacuous "served app.js is only ${bytes}B — an empty/error body cannot be graded"
ok "fetched the SERVED app.js from $URL (${bytes}B)"
fi

# ---- the OP-2 DoD, against the served bytes ---------------------------------------------------
# Each needle is anchored on a delimiter. A bare substring would let a longer identifier satisfy
# the check (`setBlockCollapsed` matching `setBlockCollapsedRENAMED` is how that bites).
want() { # $1 human name · $2 grep -E pattern
  if grep -Eq -- "$2" "$TMP/app.js"; then ok "$1"; else bad "$1 — pattern not in the SERVED asset: $2"; fi
}
echo
echo "OP-2 DoD, as SERVED:"
want "a per-question context paragraph"        'class="qcontext"'
want "…and it is fed from the question context field" 'c\.context'
want "multiple-choice radio options"           'type="radio"'
want "the preferred option is badged Recommended" 'o\.recommended.*class="rec"|class="rec"'
want "each option carries its one-line effect"  'o\.effect'
want "a Something else… free-text fallback"     '__free__'
want "a chosen option submits its option_key"   'option_key'
want "LEGACY no-option questions still render"  'placeholder="answer"'
want "answers POST to the answer route"         '/api/questions/'

# ---- provenance, reported not assumed ---------------------------------------------------------
echo
if [ -f "$TREE" ]; then
  s_served="$(sha256sum "$TMP/app.js" | cut -c1-16)"
  s_tree="$(sha256sum "$TREE" | cut -c1-16)"
  if [ "$s_served" = "$s_tree" ]; then
    info "provenance: served == tree ($s_served)"
  else
    # Drift is NOT a failure: the tree can legitimately be ahead of the last deploy. But it must
    # be VISIBLE, because it is the difference between "the repo has it" and "the box serves it".
    info "provenance: served $s_served != tree $s_tree — the console is serving a DIFFERENT build"
    info "            (not a failure; the assertions above graded the SERVED bytes, which is the point)"
  fi
else
  info "provenance: no tree copy at $TREE to compare against"
fi

printf '\n---- served questions panel: %d passed, %d failed ----\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
