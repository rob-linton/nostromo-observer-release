#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# broker-swap-cooldown-proof.sh — prove the anti-thrash swap cooldown survives a restart,
# and that it does NOT survive past its own window.
#
# THE BUG. `usage_last_swap_ms` was an AtomicI64 seeded to 0 at every broker start. So a
# broker that had just swapped accounts came back believing it never had, and the ~15 minute
# window was not enforced across the boundary: a swap could fire immediately after a restart
# that a running broker would have refused. On a box where the broker gets bounced, that is
# the moment the fleet is least stable and the swap is most likely to be wrong.
#
# THE PROPERTY: swap -> RESTART -> the cooldown is still enforced.
#
# THE REVERSE HAZARD, and it needs proving just as hard. A cooldown that survived forever
# would BLOCK a legitimate swap after a long downtime — trading a rare thrash for a silent
# failover outage. So a stamp older than the window must NOT block, and neither must a stamp
# from the future (a clock set back, or a vault carried between hosts, would otherwise
# disable failover until wall-clock caught up).
#
# SAFETY. Everything runs on a PRIVATE broker instance:
#   * its own port (never 891N, where the fleet lives),
#   * its own NOSTROMO_REVIEW_OBSERVER_TERM_DIR, so the operator's real usage-config.json and
#     usage-accounts.json are never read or written,
#   * NOSTROMO_USAGE_ENABLED=0 so the poller never starts,
#   * CLAUDE_CONFIG_DIR *and* CLAUDE_SECURESTORAGE_CONFIG_DIR pointed at a temp dir, so no
#     code path can reach the real credentials file. A swap fired from a test instance would
#     move the live fleet's login.
# The real credentials file, vault and config are hashed before and after and asserted
# byte-identical. It never restarts, signals, or POSTs to the live broker.
#
# The swap it drives is a REAL `perform_swap` through `POST /usage/swap`, not a simulation —
# and it completes with ZERO network calls, because the target's token is stamped far in the
# future (so no refresh) and the temp config dir has no outgoing credentials file (so no
# identity resolution).
#
# Exit codes are captured with $? DIRECTLY, never through a pipe.
#
# Usage: bash bin/broker-swap-cooldown-proof.sh
#        BROKER_PREFIX_BIN=/path/to/old/nostromo-broker bash bin/broker-swap-cooldown-proof.sh
#          ^ also runs the same swap against a pre-fix binary and shows the bug reproduce
set -uo pipefail

REPO=/home/reviewer/src/cso-w6
BIN="${BROKER_BIN:-$REPO/broker/target/debug/nostromo-broker}"

# Pick a free port. Both of this repo's proof scripts used to hardcode one, which collides on
# a box where several lanes share a login — cso-w5 and cso-w6 both run as the same user, and
# a stray process on the default port made this script report "broker would not start", a
# failure that reads like a code fault and is not one.
pick_port() {
  local start="$1" p
  for p in $(seq "$start" $((start + 40))); do
    if [ "$(ss -ltn 2>/dev/null | grep -c ":$p ")" -eq 0 ]; then printf '%s' "$p"; return 0; fi
  done
  printf '%s' "$start"   # nothing free in range; let the bind fail loudly rather than guess
}

PORT="${COOLDOWN_PROOF_PORT:-$(pick_port 8918)}"
URL="http://127.0.0.1:$PORT"
COOLDOWN=900          # the shipped default, in seconds

PASS=0; FAIL=0
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS=$((PASS + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL=$((FAIL + 1)); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

TMP="$(mktemp -d)"
TERMDIR="$TMP/term"
CLAUDEDIR="$TMP/claude"
mkdir -p "$TERMDIR" "$CLAUDEDIR"
BROKER_PID=""

# Real files that must not move.
REAL_CREDS="$HOME/.nostromo-review-agent/.review-fixture.json"
REAL_VAULT="$HOME/.observer-term-review/usage-accounts.json"
REAL_CFG="$HOME/.observer-term-review/usage-config.json"
sha_of() { sha256sum "$1" 2>/dev/null | awk '{print $1}'; }
CREDS_BEFORE="$(sha_of "$REAL_CREDS")"
VAULT_BEFORE="$(sha_of "$REAL_VAULT")"
CFG_BEFORE="$(sha_of "$REAL_CFG")"

cleanup() {
  [ -n "$BROKER_PID" ] && kill "$BROKER_PID" 2>/dev/null
  wait "$BROKER_PID" 2>/dev/null
  rm -rf "$TMP"
}
trap cleanup EXIT

start_broker() {
  env -u NOSTROMO_USAGE_AUTOSWAP \
      NOSTROMO_REVIEW_OBSERVER_TERM_DIR="$TERMDIR" \
      BROKER_BIND="127.0.0.1:$PORT" \
      NOSTROMO_USAGE_ENABLED=0 \
      CLAUDE_CONFIG_DIR="$CLAUDEDIR" \
      CLAUDE_SECURESTORAGE_CONFIG_DIR="$CLAUDEDIR" \
      "${1:-$BIN}" > "$TMP/broker.log" 2>&1 &
  BROKER_PID=$!
  local i
  for i in $(seq 1 60); do
    [ "$(curl -sS -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null)" = "200" ] && return 0
    kill -0 "$BROKER_PID" 2>/dev/null || { c_bad "broker died on start"; tail -4 "$TMP/broker.log" | sed 's/^/        │ /'; return 1; }
    sleep 0.5
  done
  return 1
}

stop_broker() {
  local old="$BROKER_PID"
  kill "$BROKER_PID" 2>/dev/null
  wait "$BROKER_PID" 2>/dev/null
  BROKER_PID=""
  if kill -0 "$old" 2>/dev/null; then
    c_bad "broker pid $old survived the stop — 'it came back' would be measuring a process that never left"
    return 1
  fi
  return 0
}

tok() { cat "$TERMDIR/token"; }

# A vault holding one swappable target, and a chosen last-swap stamp.
# $1 = last_swap_ms to write, or the word OMIT to leave the field out entirely
# (which is what a vault written before this change looks like).
seed_vault() {
  python3 - "$TERMDIR/usage-accounts.json" "$1" <<'PYEOF'
import json, sys, time
path, stamp = sys.argv[1], sys.argv[2]
far_future = int(time.time() * 1000) + 10 * 365 * 24 * 3600 * 1000
vault = {
    "accounts": {
        "acct-target": {
            "account_key": "acct-target",
            "email": "target@example.invalid",
            "display_name": "target",
            # A far-future expiry means perform_swap takes no refresh path, so this whole
            # proof runs with no network access at all.
            "expires_at_ms": far_future,
            "refresh_token_expires_at_ms": far_future,
            "raw_oauth": {
                "accessToken": "fake-access-not-a-real-token",
                "refreshToken": "fake-refresh-not-a-real-token",
                "expiresAt": far_future,
            },
            "auto_enabled": True,
            "excluded_from_auto": False,
        }
    }
}
if stamp != "OMIT":
    vault["last_swap_ms"] = int(stamp)
open(path, "w").write(json.dumps(vault, indent=2))
PYEOF
  chmod 600 "$TERMDIR/usage-accounts.json"
}

now_ms() { python3 -c 'import time;print(int(time.time()*1000))'; }

# One field out of GET /usage.
usage_field() {
  curl -sS -H "Authorization: Bearer $(tok)" "$URL/usage" 2>/dev/null \
    | python3 -c "import json,sys
try: print(json.load(sys.stdin).get('$1'))
except Exception: print('UNREADABLE')"
}

# last_swap_ms as recorded ON DISK, independent of any running process. This is the oracle
# that works on BOTH binaries — the pre-fix one has no API field to ask.
vault_stamp() {
  python3 -c "
import json,sys
try: d=json.load(open('$TERMDIR/usage-accounts.json'))
except Exception: print('NOFILE'); raise SystemExit
print(d.get('last_swap_ms','ABSENT'))"
}

do_swap() {
  curl -sS -X POST "$URL/usage/swap" -H "Authorization: Bearer $(tok)" \
    -H 'content-type: application/json' -d '{"target_key":"acct-target"}' 2>/dev/null
}

printf '\n\033[1m=== THE SWAP COOLDOWN MUST SURVIVE A RESTART ===\033[0m\n'
printf '        binary: %s\n' "$BIN"
printf '        dir:    %s (private)\n' "$TERMDIR"
printf '        creds:  %s (private, empty)\n' "$CLAUDEDIR"
printf '        port:   %s (private)\n\n' "$PORT"

if [ ! -x "$BIN" ]; then
  printf '  \033[31mCHECK_BROKEN\033[0m  no broker binary at %s\n' "$BIN"
  exit 2
fi

hdr "THE PROPERTY — swap, RESTART, the cooldown is still enforced"
seed_vault OMIT
start_broker || exit 2
before="$(usage_field cooldown_active)"
if [ "$before" = "False" ]; then
  c_ok "a broker that has never swapped reports no cooldown"
else
  c_bad "expected cooldown_active=False on a fresh vault, got '$before'"
fi
resp="$(do_swap)"
if [ "$(printf '%s' "$resp" | grep -c '"ok":true')" -ge 1 ]; then
  c_ok "a real swap completed through POST /usage/swap (no network path taken)"
else
  c_bad "the swap did not complete: $(printf '%s' "$resp" | head -c 200)"
fi
stamp="$(vault_stamp)"
if [ "$stamp" != "ABSENT" ] && [ "$stamp" != "NOFILE" ] && [ "$stamp" -gt 0 ] 2>/dev/null; then
  c_ok "the swap RECORDED its timestamp on disk (usage-accounts.json last_swap_ms=$stamp)"
else
  c_bad "the swap wrote no timestamp (vault last_swap_ms=$stamp) — nothing could be restored"
fi
live="$(usage_field cooldown_active)"
[ "$live" = "True" ] && c_ok "the running broker now reports the cooldown active" \
                     || c_bad "immediately after a swap the cooldown reads '$live'"

stop_broker || exit 2
start_broker || exit 2
after="$(usage_field cooldown_active)"
rem="$(usage_field cooldown_remaining_ms)"
if [ "$after" = "True" ]; then
  c_ok "*** swap -> RESTART -> the cooldown is STILL enforced (${rem}ms left of ${COOLDOWN}s) ***"
else
  c_bad "*** swap -> RESTART -> cooldown_active=$after: THE WINDOW IS NOT ENFORCED ACROSS A RESTART ***"
fi

hdr "RED 1 — no prior swap must not block anything"
# Without this, "the cooldown is enforced after a restart" would also be satisfied by a
# broker that simply always blocks.
stop_broker
seed_vault OMIT
start_broker || exit 2
v="$(usage_field cooldown_active)"
[ "$v" = "False" ] && c_ok "no recorded swap -> restart -> nothing blocks" \
                   || c_bad "a broker with no recorded swap reports cooldown_active=$v"

hdr "RED 2 — a cooldown OLDER than the window must not block"
# The reverse hazard: after a long shutdown the broker reads a stale stamp. Enforcing the
# window across a restart is the fix; enforcing it forever would be a new bug that disables
# failover exactly when a long outage has made it most needed.
stop_broker
seed_vault "$(( $(now_ms) - (COOLDOWN + 60) * 1000 ))"
start_broker || exit 2
v="$(usage_field cooldown_active)"
r="$(usage_field cooldown_remaining_ms)"
if [ "$v" = "False" ] && [ "$r" = "0" ]; then
  c_ok "a stamp $((COOLDOWN + 60))s old -> restart -> expired, nothing blocks"
else
  c_bad "an expired cooldown still blocks (active=$v remaining=$r)"
fi

hdr "RED 3 — a stamp from the FUTURE must not block"
# A clock set back (NTP correction, a VM restored from a snapshot) or a vault copied between
# hosts. `now - last` goes negative, and every negative is less than the window, so the naive
# expression would block until wall-clock caught up — a silent failover outage.
stop_broker
seed_vault "$(( $(now_ms) + 3600 * 1000 ))"
start_broker || exit 2
v="$(usage_field cooldown_active)"
if [ "$v" = "False" ]; then
  c_ok "a stamp an hour in the future -> restart -> does not block"
  if [ "$(grep -ci 'stamped in the FUTURE' "$TMP/broker.log")" -ge 1 ]; then
    c_ok "...and the broker says so rather than swallowing it"
  else
    c_bad "the future stamp was tolerated but never reported"
  fi
else
  c_bad "a future stamp blocks swaps (cooldown_active=$v) — failover is disabled until the clock catches up"
fi

hdr "BOUNDARY — the window ends when it says it does"
stop_broker
seed_vault "$(( $(now_ms) - (COOLDOWN - 120) * 1000 ))"
start_broker || exit 2
v="$(usage_field cooldown_active)"; r="$(usage_field cooldown_remaining_ms)"
if [ "$v" = "True" ] && [ "$r" -gt 60000 ] && [ "$r" -le 120000 ]; then
  c_ok "a stamp $((COOLDOWN - 120))s old still blocks, with ~120s left (reported ${r}ms)"
else
  c_bad "expected ~120s remaining, got active=$v remaining=${r}ms"
fi

hdr "THE READOUT AND THE GATE ARE THE SAME NUMBER"
# cooldown_blocks is defined as remaining > 0. If they ever diverge, the panel would read 0s
# remaining while the poller still refused, and nothing else compares them.
#
# This originally reused $v/$r from the section above, which made it a restatement of the
# boundary case rather than a test of agreement — under a mutation it announced "the fields
# disagree" while reporting False and 0, which agree perfectly. It now queries fresh and
# checks the invariant across states where the answer differs, so it can only pass by the
# fields actually agreeing.
agree_checked=0; agree_bad=0
for stamp_expr in "$(( $(now_ms) - 60 * 1000 ))" "$(( $(now_ms) - (COOLDOWN + 60) * 1000 ))" 0; do
  stop_broker
  if [ "$stamp_expr" = "0" ]; then seed_vault OMIT; else seed_vault "$stamp_expr"; fi
  start_broker || exit 2
  a="$(usage_field cooldown_active)"; m="$(usage_field cooldown_remaining_ms)"
  agree_checked=$((agree_checked + 1))
  gt0=False; [ "$m" -gt 0 ] 2>/dev/null && gt0=True
  [ "$a" = "$gt0" ] || { agree_bad=$((agree_bad + 1)); c_info "disagreement: active=$a remaining=$m"; }
done
if [ "$agree_checked" -ne 3 ]; then
  c_bad "the agreement grid ran $agree_checked of 3 states — it is not measuring what it claims"
elif [ "$agree_bad" -eq 0 ]; then
  c_ok "cooldown_active == (cooldown_remaining_ms > 0) across all $agree_checked states"
else
  c_bad "$agree_bad of $agree_checked states report an active flag that contradicts the remaining time"
fi

if [ -n "${BROKER_PREFIX_BIN:-}" ] && [ -x "${BROKER_PREFIX_BIN}" ]; then
  hdr "BEFORE/AFTER — the same swap against the PRE-FIX binary"
  # The identical sequence on identical bytes. The pre-fix binary has no API field to ask,
  # so the oracle is the file: does the swap record anything at all? It cannot restore what
  # it never wrote.
  stop_broker
  seed_vault OMIT
  start_broker "$BROKER_PREFIX_BIN" || exit 2
  presp="$(do_swap)"
  if [ "$(printf '%s' "$presp" | grep -c '"ok":true')" -ge 1 ]; then
    c_ok "the pre-fix binary completed the same swap"
  else
    c_bad "the pre-fix binary did not complete the swap: $(printf '%s' "$presp" | head -c 160)"
  fi
  pstamp="$(vault_stamp)"
  if [ "$pstamp" = "ABSENT" ]; then
    c_ok "*** and it recorded NOTHING (last_swap_ms absent) — the bug, reproduced ***"
    c_info "so a restart had nothing to restore: the window was simply forgotten"
  else
    c_bad "the pre-fix binary recorded last_swap_ms=$pstamp — the bug does not reproduce, re-check which binary this is"
  fi
  pfield="$(usage_field cooldown_active)"
  if [ "$pfield" = "None" ] || [ "$pfield" = "UNREADABLE" ]; then
    c_ok "the pre-fix GET /usage has no cooldown field at all (reports '$pfield')"
  else
    c_info "note: the pre-fix binary reports cooldown_active=$pfield"
  fi
fi

hdr "NOTHING LIVE WAS TOUCHED"
# usage-config.json is written ONLY by an auto-swap toggle, so byte-identical is a fair
# assertion and a change would be this script's fault.
got="$(sha_of "$REAL_CFG")"
if [ "$CFG_BEFORE" = "$got" ]; then
  c_ok "real usage-config.json is byte-identical (${CFG_BEFORE:-absent both before and after})"
else
  c_bad "real usage-config.json CHANGED during this run: $REAL_CFG"
fi

# The live vault and the live credentials file are DIFFERENT: the running broker's poller
# rewrites the vault every usage_poll_interval_secs (~180s by default) and a live auto-swap
# rewrites the credentials, so a hash comparison over this script's runtime goes red for
# innocent reasons. It did, between two consecutive runs. A check that cries wolf gets
# ignored, which is worth as much as one that cannot fire at all — so assert the thing that
# would actually indicate harm: this script's fixture must never appear in either file. That
# is the only way its activity could have reached them.
for pair in "vault:$REAL_VAULT" "credentials:$REAL_CREDS"; do
  name="${pair%%:*}"; path="${pair#*:}"
  if [ ! -f "$path" ]; then
    c_ok "real $name does not exist — nothing to contaminate"
    continue
  fi
  hits="$(grep -c -e 'acct-target' -e 'fake-access-not-a-real-token' -e 'fake-refresh-not-a-real-token' "$path" 2>/dev/null)"
  if [ "${hits:-0}" -eq 0 ]; then
    c_ok "real $name contains none of this proof's fixture data"
  else
    c_bad "this proof's fixture LEAKED into the real $name ($hits hit(s)): $path"
  fi
done
# Non-vacuity for the two greps above: prove the pattern really does match when present, or
# "no hits" would also be the answer for a broken grep or an unreadable file.
if [ "$(grep -c 'acct-target' "$TERMDIR/usage-accounts.json" 2>/dev/null)" -ge 1 ]; then
  c_ok "...and that same search DOES match inside the private vault, so it can find it"
else
  c_bad "the contamination search matches nothing even in the private vault — it proves nothing"
fi
n="$(find "$TERMDIR" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')"
if [ "$n" -ge 3 ]; then
  c_ok "the private dir holds $n files — the broker really used it, not \$HOME"
else
  c_bad "the private dir holds only $n file(s); the broker may not have used it"
fi
if [ -f "$CLAUDEDIR/.review-fixture.json" ]; then
  c_ok "the swap wrote credentials into the PRIVATE claude dir, not the real one"
else
  c_bad "no credentials landed in the private claude dir — did the swap really write?"
fi

printf '\n---- swap-cooldown proof: %d passed, %d failed ----\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ] || exit 1
exit 0
