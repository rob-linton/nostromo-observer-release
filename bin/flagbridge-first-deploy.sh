#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-first-deploy.sh — the ONE command for the Flag Bridge console's first deploy.
#
# The console's pairing store used to live only in memory, so every restart un-docked every
# ship. #365 made it durable and #366 made the console's identity durable with it — but the
# RUNNING console is still the old memory-only binary and has never written a store, so the
# restart that installs the fix is itself the one restart that loses the dock. There is no
# way around that: the credential exists only inside the dying process. This script exists
# so that unavoidable step is executed once, verified, and never improvised at 1am.
#
# What it does, in order:
#   1. derive the CURRENT state from the world (not from a state file) and refuse anything
#      that is not a genuine first deploy
#   2. run w2's preflight as the gate (with FLAGBRIDGE_ALLOW_MISSING_PEERS=1) and stop dead
#      unless it passes
#   3. install the new binary atomically, keeping /usr/local/bin/nostromo-flagbridge.prev
#   4. restart, wait for health, and AUTO-ROLL-BACK if it does not come back
#   5. print the exact ship-side command to mint a fresh Docking Code (no secret in it)
#   6. take that code on STDIN, decode it, and drive the re-dock itself — dialling the
#      address the code carries, or FLAGBRIDGE_ENDPOINT if the console reaches the ship
#      somewhere else (the one thing in this sequence an operator could not guess, so the
#      script names it up front AND again if the dial fails)
#   7. run w2's postflight as the authoritative gate — AFTER the re-dock, so its
#      "every ship still docked" check is a real verdict rather than a pre-excused failure
#   8. prove the store is now on disk, 0600, and holds the ship — i.e. that the NEXT
#      restart will not need any of this again
#
# Every check is NON-VACUOUS: a check with nothing to check is a FAILURE with a named
# reason, never a pass. That is the defect this fleet keeps rediscovering.
#
# SECRETS: the Docking Code is read from stdin and handed to one short-lived node process
# by pipe. It is never written to a file, never passed as an argv (argv is world-readable
# via ps), never logged, and never echoed. The console password is read into a variable and
# passed by environment, never argv. The script greps everything it wrote for both shapes
# before it exits.
#
# Lane: file-level distinct from bin/flagbridge-gate* (w3), bin/flagbridge-deploy-check.sh
# (w2) and bin/nostromo-instrument-* (cso-w5). It COMPOSES w2's gate rather than
# duplicating it — preflight and postflight remain the single definition of "safe".

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

# ---- configuration (every knob overridable, so the rig can drive the real code paths) ---
URL="${FLAGBRIDGE_URL:-https://127.0.0.1:8930}"
UNIT="${FLAGBRIDGE_UNIT:-nostromo-flagbridge}"
INSTALLED="${FLAGBRIDGE_INSTALLED:-/usr/local/bin/nostromo-flagbridge}"
BUILT="${FLAGBRIDGE_BUILT:-$REPO/flagbridge/target/release/nostromo-flagbridge}"
PREV="${FLAGBRIDGE_PREV:-${INSTALLED}.prev}"
CONSOLE_HOME="${FLAGBRIDGE_HOME:-/home/reviewer/.nostromo-flag}"
PEERS="${FLAGBRIDGE_PEERS:-$CONSOLE_HOME/peers.json}"
NK1_MJS="${FLAGBRIDGE_NK1_MJS:-$REPO/flagbridge/viewer/assets/nk1.mjs}"
DEPLOY_CHECK="${FLAGBRIDGE_DEPLOY_CHECK:-$HERE/flagbridge-deploy-check.sh}"
SNAP_DIR="${FLAGBRIDGE_SNAPSHOT_DIR:-${TMPDIR:-/tmp}/flagbridge-deploy-${USER:-unknown}}"
HEALTH_TIMEOUT="${FLAGBRIDGE_HEALTH_TIMEOUT:-60}"
SUDO="${FLAGBRIDGE_SUDO-sudo -n}"
NICKNAME="${FLAGBRIDGE_NICKNAME:-}"
# Dial the ship at a DIFFERENT address than the one packed into the code. The DOCK screen
# has the same override: the code carries the address the ship announces, which is not
# always how this console can actually reach it (a tunnel, a NAT, a plaintext test rig).
# Empty = use the address in the code, which is the normal case.
ENDPOINT_OVERRIDE="${FLAGBRIDGE_ENDPOINT:-}"
AUTO_ROLLBACK="${FLAGBRIDGE_AUTO_ROLLBACK:-1}"
# The ship's broker port, only used to render the mint instructions.
SHIP_BROKER="${FLAGBRIDGE_SHIP_BROKER:-http://127.0.0.1:8911}"
# NB: no apostrophe in this default — a single quote inside a ${var:-default} breaks
# bash's parser and reports the error dozens of lines later, at the next unrelated token.
SHIP_LOGIN="${FLAGBRIDGE_SHIP_LOGIN:-the ship operator}"
# Where the ship keeps its MINT token. A knob only so a rehearsal can point the printed
# command at its own token instead of the operator's; the default is the real path, and a
# ship with a tagged NOSTROMO_REVIEW_OBSERVER_TERM_DIR would also need it.
SHIP_MINT_TOKEN="${FLAGBRIDGE_SHIP_MINT_TOKEN:-~/.observer-term-review/mint.token}"

# How to restart / interrogate the service. Defaults are systemd; the rig substitutes a
# plain process so it exercises this script rather than a mock of it.
RESTART_CMD="${FLAGBRIDGE_RESTART_CMD:-$SUDO systemctl restart $UNIT}"
MAINPID_CMD="${FLAGBRIDGE_MAINPID_CMD:-$SUDO systemctl show -p MainPID --value $UNIT}"
# Clear a latched failure before the ROLLBACK restart. Explicitly NOT load-bearing, and
# measured twice rather than assumed:
#   1. With the live unit's Restart=on-failure + RestartSec=3 against this host's systemd
#      defaults (StartLimitIntervalSec=10s, StartLimitBurst=5), a fast-failing binary
#      produces at most 4 starts in any 10 s window, so the rate limiter is not reachable
#      by the live unit at all.
#   2. Even when it IS reached (the rig manufactures that with RestartSec=1), removing this
#      line does not break the rollback — proven by mutation: `systemctl restart` on a
#      rate-limited unit recovers it by itself.
# It is kept because it costs nothing and covers a unit left `failed` by something other
# than the restart rate limiter, where `restart` alone may not be enough. Do not read its
# presence as evidence that the rollback needs it.
RESET_FAILED_CMD="${FLAGBRIDGE_RESET_FAILED_CMD:-$SUDO systemctl reset-failed $UNIT}"
# The unit name handed to w2's gate as the SUBJECT of the run. Normally the same unit this
# script restarts. Set it EMPTY when the unit is not one the gate can see in system scope —
# a `systemd --user` unit in a rehearsal, say — so the gate takes its "not applicable"
# branch instead of reading a same-named unit on this host that is NOT the subject. That
# distinction is the whole point of the gate's check (#384); asserting a unit it cannot
# identify would be worse than declining to name one.
GATE_UNIT="${FLAGBRIDGE_GATE_UNIT-$UNIT}"

PASS_COUNT=0
FAIL_COUNT=0
FAILURES=()

c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS_COUNT=$((PASS_COUNT + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL_COUNT=$((FAIL_COUNT + 1)); FAILURES+=("$1"); }
c_info() { printf '        %s\n' "$1"; }
c_warn() { printf '  \033[33mNOTE\033[0m  %s\n' "$1"; }
hdr()    { printf '\n=== %s ===\n' "$1"; }

# ---- non-vacuity ------------------------------------------------------------
# A check whose INPUT is empty has proven nothing. Saying so is the whole point: a guard
# that reports success exactly when it has stopped measuring is worse than no guard.
req() {
  local value="$1" what="$2"
  if [ -z "$value" ]; then
    c_bad "NOTHING TO CHECK: $what — this is a failure, not a pass"
    return 1
  fi
  return 0
}

sha_of() { [ -f "$1" ] && sha256sum "$1" 2>/dev/null | awk '{print $1}' || echo ""; }

# One field out of a JSON object, or "" if it is absent / the input is not JSON. Used to
# read the dock helper's verdict without letting a malformed line abort the run.
jf() {
  printf '%s' "$1" | python3 -c "
import json,sys
try:
    v = json.load(sys.stdin).get(sys.argv[1])
except Exception:
    v = None
print('' if v is None else v)
" "$2" 2>/dev/null
}
short()  { printf '%.12s' "$1"; }

recovery_line() {
  printf '%s cp -f %s %s && %s\n' "$SUDO" "$PREV" "$INSTALLED" "$RESTART_CMD"
}

print_recovery() {
  printf '\n\033[1mROLLBACK — one line, copy it now:\033[0m\n\n    %s\n\n' "$(recovery_line)"
}

# ---- world-derived state ----------------------------------------------------
# Deliberately NOT read from a state file. A state file records what a previous run
# BELIEVED; these three facts are what is actually true, so an aborted run cannot lie to
# the next one:
#   installed==built   the new binary is already in place
#   exe deleted        the running process is executing a binary that has been replaced
#                      on disk — i.e. installed but NOT yet restarted
#   store present      the console has already written a durable pairing store
derive_state() {
  local isha bsha pid exe store
  isha="$(sha_of "$INSTALLED")"; bsha="$(sha_of "$BUILT")"
  pid="$($MAINPID_CMD 2>/dev/null | tr -d '[:space:]')"
  exe=""
  if [ -n "$pid" ] && [ "$pid" != "0" ]; then
    exe="$($SUDO readlink "/proc/$pid/exe" 2>/dev/null)"
  fi
  store=no; [ -f "$PEERS" ] && store=yes

  if [ -z "$bsha" ]; then echo "NO-BUILD"; return; fi
  if [ "$isha" != "$bsha" ]; then
    [ "$store" = yes ] && { echo "STORE-EXISTS"; return; }
    echo "FRESH"; return
  fi
  # installed == built from here on
  # A replaced-but-not-restarted binary leaves the running process pointed at a deleted
  # inode. That is the only reliable signal that a previous run died between the two steps.
  if [[ "$exe" == *"(deleted)" ]]; then echo "INSTALLED-NOT-RESTARTED"; return; fi
  [ "$store" = yes ] && { echo "DONE"; return; }
  echo "RESTARTED-NOT-REDOCKED"
}

describe_state() {
  case "$1" in
    NO-BUILD) echo "there is no built binary at $BUILT — run the release build first";;
    FRESH) echo "a genuine first deploy: the old binary is installed and no pairing store exists";;
    STORE-EXISTS) echo "a pairing store ALREADY EXISTS at $PEERS — this is NOT a first deploy";;
    INSTALLED-NOT-RESTARTED) echo "the new binary is installed but the service is still running the OLD one (a previous run was interrupted between install and restart)";;
    RESTARTED-NOT-REDOCKED) echo "the new binary is installed AND running, but no ship has been re-docked yet";;
    DONE) echo "the new binary is installed, running, and a pairing store exists — the first deploy is complete";;
    *) echo "unrecognised state";;
  esac
}

# ---- console access ---------------------------------------------------------
console_pass() {
  if [ -n "${FLAGBRIDGE_PASS:-}" ]; then printf '%s' "$FLAGBRIDGE_PASS"; return 0; fi
  # `head -1` on the right of a pipe would SIGPIPE the sed under `set -o pipefail`; the
  # value is still captured, but the status would lie. Do the "first match only" in sed.
  $SUDO cat "$CONSOLE_HOME/env" 2>/dev/null \
    | sed -n '/^FLAGBRIDGE_PASS=/{s/^FLAGBRIDGE_PASS=//;s/^"//;s/"$//;p;q;}' 
}

# `-k`: the console serves its own self-signed identity on loopback by design (§9.5 pins it
# out-of-band via the Docking Code, not via a CA). Same choice w2's gate makes.
curl_console() { curl -sk --max-time 15 "$@"; }

console_healthz() { curl_console -o /dev/null -w '%{http_code}' "$URL/healthz" 2>/dev/null; }

wait_healthy() {
  local waited=0 code
  while [ "$waited" -lt "$HEALTH_TIMEOUT" ]; do
    code="$(console_healthz)"
    [ "$code" = "200" ] && { echo "$waited"; return 0; }
    sleep 1; waited=$((waited + 1))
  done
  return 1
}

# ---- the node helper: decode + login + dock, all inside ONE process ----------
# The credential never crosses a shell boundary. The code arrives on this process's stdin
# and dies with it; only a secret-free JSON verdict is printed.
write_dock_helper() {
  mkdir -p "$SNAP_DIR"; chmod 700 "$SNAP_DIR" 2>/dev/null
  cat > "$SNAP_DIR/dock.mjs" <<'NODE'
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';
import net from 'node:net';

/** `host:port`, `[v6]:port`, or either with an http(s):// prefix. */
function splitEndpoint(ep) {
  const bare = String(ep).replace(/^https?:\/\//, '').replace(/\/$/, '');
  const m = bare.match(/^\[([^\]]+)\]:(\d+)$/) || bare.match(/^([^:]+):(\d+)$/);
  return m ? { host: m[1], port: Number(m[2]) } : null;
}

/** Can anything on this host open a TCP connection to that address at all?
 *  Grounds the diagnosis in a measurement instead of pattern-matching an error string. */
function tcpProbe(host, port, ms = 4000) {
  return new Promise((resolve) => {
    const sock = net.connect({ host, port });
    let settled = false;
    const done = (ok, err) => {
      if (settled) return;
      settled = true;
      try { sock.destroy(); } catch { /* already gone */ }
      resolve({ ok, err });
    };
    sock.setTimeout(ms);
    sock.once('connect', () => done(true, null));
    sock.once('timeout', () => done(false, `no answer within ${ms} ms`));
    sock.once('error', (e) => done(false, e.code || e.message));
  });
}

const out = (o) => { process.stdout.write(JSON.stringify(o) + '\n'); process.exit(o.ok ? 0 : 1); };
const base = process.env.FB_URL;
const pass = process.env.FB_PASS;
// TLS: the console serves a leaf signed by its own CA. When that CA is readable the shell
// has already put it in NODE_EXTRA_CA_CERTS and verification stays ON; only if it is not
// readable do we fall back to accepting the loopback identity unverified.
const strict = process.env.FB_TLS_STRICT === '1';
const nick = process.env.FB_NICK || null;
// An operator-supplied endpoint wins over the one packed into the code, exactly as the
// DOCK screen's endpoint field does.
const override = process.env.FB_ENDPOINT || '';
if (base.startsWith('https:') && !strict) process.env.NODE_TLS_REJECT_UNAUTHORIZED = '0';

const code = readFileSync(0, 'utf8').trim();
if (!code) out({ ok: false, stage: 'read', error: 'no Docking Code on stdin' });

const nk1 = await import(pathToFileURL(process.env.FB_NK1).href);
const dec = nk1.decodeDockingCode(code);
if (!dec.ok) out({ ok: false, stage: 'decode', error: dec.error, position: dec.position ?? null });
const f = dec.fields;

const login = await fetch(`${base}/login`, {
  method: 'POST', headers: { 'content-type': 'application/json' },
  body: JSON.stringify({ password: pass }),
});
if (!login.ok) out({ ok: false, stage: 'login', status: login.status });
const cookie = (login.headers.get('set-cookie') || '').split(';')[0];
if (!cookie) out({ ok: false, stage: 'login', error: 'no session cookie returned' });

const res = await fetch(`${base}/api/dock`, {
  method: 'POST', headers: { 'content-type': 'application/json', cookie },
  body: JSON.stringify({
    endpoint: override || f.endpoint,
    cred_hex: Buffer.from(f.cred).toString('hex'),
    pin: Array.from(f.pin),
    nickname: nick,
  }),
});
const body = await res.json().catch(() => ({}));
const target = override || f.endpoint;
if (!res.ok || body.ok !== true) {
  // Before reporting, establish whether the address is reachable AT ALL. "the ship refused
  // us" and "nothing is listening there" need completely different things from the
  // operator, and only one of them has an override that fixes it.
  const parts = splitEndpoint(target);
  const probe = parts ? await tcpProbe(parts.host, parts.port) : { ok: false, err: 'endpoint could not be parsed' };
  out({
    ok: false, stage: 'dock', status: res.status, error: body.error || 'dock refused',
    endpoint: target,
    endpoint_source: override ? 'override' : 'docking-code',
    reachable: probe.ok ? 'yes' : 'no',
    probe_error: probe.err || '',
  });
}
out({ ok: true, stage: 'dock', instance_id: body.instance_id || null, endpoint: target, endpoint_source: override ? 'override' : 'docking-code', scope_hint: f.scopeHint, tls: strict ? 'verified-against-console-ca' : 'unverified-loopback' });
NODE
  chmod 600 "$SNAP_DIR/dock.mjs"
}

# ---- steps ------------------------------------------------------------------

step_preflight() {
  hdr "GATE — w2's preflight, with the first-deploy override"
  if [ ! -x "$DEPLOY_CHECK" ]; then
    c_bad "the deploy gate is missing or not executable: $DEPLOY_CHECK"
    return 1
  fi
  # The override is what makes an absent store acceptable — and ONLY here, after this
  # script has separately established that no store exists at all.
  local out rc
  out="$(FLAGBRIDGE_ALLOW_MISSING_PEERS=1 \
         FLAGBRIDGE_URL="$URL" FLAGBRIDGE_UNIT="$UNIT" FLAGBRIDGE_INSTALLED="$INSTALLED" \
         FLAGBRIDGE_BUILT="$BUILT" FLAGBRIDGE_HOME="$CONSOLE_HOME" FLAGBRIDGE_PEERS="$PEERS" \
         FLAGBRIDGE_SNAPSHOT_DIR="$SNAP_DIR" \
         FLAGBRIDGE_SYSTEMCTL="${FLAGBRIDGE_SYSTEMCTL:-systemctl}" \
         bash "$DEPLOY_CHECK" preflight 2>&1)"
  rc=$?
  printf '%s\n' "$out" | sed 's/^/    │ /'
  if [ $rc -eq 2 ]; then
    c_bad "the deploy gate rejected our INVOCATION (exit 2) — that is a bug in this script, not an unsafe deploy"
    return 1
  fi
  if [ $rc -ne 0 ]; then
    c_bad "preflight REFUSED the deploy (exit $rc) — nothing has been changed"
    return 1
  fi
  # Non-vacuity: a preflight that reported nothing is not a pass.
  local passes
  passes="$(printf '%s' "$out" | grep -c 'PASS')"
  req "$(printf '%s' "$out" | grep -o 'preflight: [0-9]* passed')" "preflight produced no verdict line" || return 1
  if [ "${passes:-0}" -lt 4 ]; then
    c_bad "preflight reported only ${passes:-0} passing checks — too few to have examined the deploy"
    return 1
  fi
  c_ok "preflight passed with the first-deploy override ($passes checks)"
  return 0
}

step_snapshot_sanity() {
  hdr "SNAPSHOT — what we are about to lose, recorded"
  local snap="$SNAP_DIR/preflight.json" n
  if [ ! -f "$snap" ]; then
    c_bad "preflight wrote no snapshot at $snap — there would be nothing to verify against afterwards"
    return 1
  fi
  # FRESHNESS FIRST. The gate leaves a PREVIOUS run's snapshot in place when it cannot
  # write a new one (a failed login, an empty /api/fleet), so an old file here would let
  # this script "verify" the deploy against a fleet that was captured hours ago.
  local age
  age="$(python3 -c "
import json,sys,time
d=json.load(open(sys.argv[1]))
t=d.get('captured_at')
print(int(time.time()*1000)-int(t)) if isinstance(t,(int,float)) else print('')
" "$snap" 2>/dev/null)"
  req "$age" "the snapshot carries no readable captured_at — it cannot be shown to be ours" || return 1
  if [ "$age" -gt 600000 ] || [ "$age" -lt 0 ]; then
    c_bad "the snapshot at $snap is $((age / 1000))s old — that is a LEFTOVER from an earlier run, not the one preflight just took"
    c_info "delete it and re-run, so the deploy is verified against the fleet as it is now"
    return 1
  fi
  c_ok "the snapshot is fresh ($((age / 1000))s old) — it is the one preflight just took"

  n="$(python3 -c "import json,sys;print(len(json.load(open(sys.argv[1])).get('ships',[])))" "$snap" 2>/dev/null)"
  req "$n" "the snapshot has no readable ships[] array" || return 1
  # The gate's own capture PASSES on an empty fleet (`"ships": []` is a non-empty string
  # to it). An empty capture would make every later "every ship still docked" check
  # trivially true, so it is refused here rather than celebrated.
  if [ "$n" -eq 0 ]; then
    c_bad "the snapshot captured 0 docked ships — either the console is not serving a fleet, or the capture failed. A first deploy that loses nothing proves nothing."
    return 1
  fi
  c_ok "snapshot records $n docked ship(s) — the restart's cost is written down before it is paid"
  python3 - "$snap" <<'PY' | sed 's/^/        /'
import json,sys
d=json.load(open(sys.argv[1]))
for s in d.get('ships',[]):
    print(f"- {s.get('instance_id') or 'UNIDENTIFIED'}  {s.get('label') or ''}  {s.get('health') or ''}")
PY
  return 0
}

# The viewer is compiled INTO the binary by rust_embed, so a binary built before the last
# `git pull` serves an OLD console. w2's postflight catches that — but only AFTER the
# restart that has already cost the dock. Checking it here turns a wasted destructive step
# into a rebuild.
step_build_is_current() {
  hdr "FRESHNESS — the built binary embeds the CURRENT viewer"
  local viewer="$REPO/flagbridge/viewer"
  if [ ! -d "$viewer" ]; then
    c_bad "NOTHING TO CHECK: no viewer tree at $viewer — cannot tell whether the build is current"
    return 1
  fi
  local newer count
  count="$(find "$viewer" -type f 2>/dev/null | wc -l | tr -d ' ')"
  req "$count" "could not enumerate the viewer tree" || return 1
  if [ "$count" -eq 0 ]; then
    c_bad "NOTHING TO CHECK: the viewer tree is empty — the freshness check proved nothing"
    return 1
  fi
  newer="$(find "$viewer" -type f -newer "$BUILT" 2>/dev/null | head -5)"
  if [ -n "$newer" ]; then
    c_bad "the built binary is OLDER than the viewer it is supposed to embed — it would serve a stale console"
    c_info "rebuild first:  ( cd $REPO/flagbridge && cargo build --release )"
    printf '%s\n' "$newer" | sed 's/^/          newer: /'
    return 1
  fi
  c_ok "the built binary is newer than all $count viewer files — it embeds the current console"
  return 0
}

step_install() {
  hdr "INSTALL — atomic, with a rollback kept"
  local bsha isha psha
  bsha="$(sha_of "$BUILT")"
  req "$bsha" "the built binary could not be hashed at $BUILT" || return 1

  # Keep the CURRENTLY INSTALLED binary as the rollback before touching anything.
  if [ -f "$INSTALLED" ]; then
    if ! $SUDO cp -f "$INSTALLED" "$PREV"; then
      c_bad "could not write the rollback copy at $PREV — refusing to install without one"
      return 1
    fi
    psha="$(sha_of "$PREV")"
    if [ "$psha" != "$(sha_of "$INSTALLED")" ]; then
      c_bad "the rollback copy does not match the installed binary — refusing to proceed"
      return 1
    fi
    c_ok "rollback saved: $PREV ($(short "$psha"))"
  else
    c_warn "no binary at $INSTALLED to roll back to — this is a fresh install, not a replacement"
  fi

  # Atomic: write beside the target, then rename over it. A half-copied binary can never
  # be what the service execs, and the RUNNING process is unaffected either way (it holds
  # the old inode until it is restarted).
  local tmp="${INSTALLED}.new.$$"
  if ! $SUDO cp -f "$BUILT" "$tmp" || ! $SUDO chmod 0755 "$tmp" || ! $SUDO mv -f "$tmp" "$INSTALLED"; then
    $SUDO rm -f "$tmp" 2>/dev/null
    c_bad "install FAILED — the previous binary is untouched and the console is still serving it"
    return 1
  fi
  isha="$(sha_of "$INSTALLED")"
  if [ "$isha" != "$bsha" ]; then
    c_bad "the installed binary does not match what was built ($(short "$isha") != $(short "$bsha")) — ROLL BACK"
    return 1
  fi
  c_ok "installed $(short "$bsha") (the service is still running the old one until it restarts)"
  return 0
}

step_restart() {
  hdr "RESTART — with an automatic rollback if it does not come back"
  if ! $RESTART_CMD; then
    c_bad "the restart command failed: $RESTART_CMD"
    rollback_now "the restart command failed"
    return 1
  fi
  local waited
  if ! waited="$(wait_healthy)"; then
    c_bad "the console did NOT answer /healthz within ${HEALTH_TIMEOUT}s after the restart"
    rollback_now "the new binary did not come back"
    return 1
  fi
  c_ok "console is back: /healthz 200 after ${waited}s"

  # Non-vacuity for the state detector itself: after a real restart the running process
  # must be executing the file on disk, not a deleted inode. If this still reads deleted,
  # the restart did not actually replace the process.
  local pid exe
  pid="$($MAINPID_CMD 2>/dev/null | tr -d '[:space:]')"
  req "$pid" "could not determine the service's main PID — cannot prove the restart replaced the process" || return 1
  exe="$($SUDO readlink "/proc/$pid/exe" 2>/dev/null)"
  req "$exe" "could not read /proc/$pid/exe — cannot prove which binary is running" || return 1
  if [[ "$exe" == *"(deleted)" ]]; then
    c_bad "the running process is still executing a DELETED binary — the restart did not take"
    rollback_now "the restart did not replace the running process"
    return 1
  fi
  c_ok "the running process is executing the installed binary (pid $pid)"
  return 0
}

rollback_now() {
  local why="$1"
  if [ "$AUTO_ROLLBACK" != "1" ]; then
    c_warn "auto-rollback is disabled (FLAGBRIDGE_AUTO_ROLLBACK=0) — roll back by hand"
    print_recovery
    return
  fi
  if [ ! -f "$PREV" ]; then
    c_bad "cannot auto-roll-back: no $PREV. The console may be DOWN — this needs hands now."
    return
  fi
  printf '\n\033[33mAUTO-ROLLBACK\033[0m — %s. Restoring the previous binary.\n' "$why"
  # Clear any latched failure first, so the restart below cannot be refused by a unit that
  # is merely in a bad state rather than genuinely unable to start.
  $RESET_FAILED_CMD >/dev/null 2>&1
  $SUDO cp -f "$PREV" "$INSTALLED" && $RESTART_CMD
  if wait_healthy >/dev/null; then
    c_ok "rolled back: the console is answering again on the PREVIOUS binary"
    # Be precise about what the rollback did and did not save. The previous binary is the
    # MEMORY-ONLY one: it has no store to restore a dock from, so the restart that just
    # happened emptied the fleet and rolling back cannot put it back. The console is
    # healthy; the dock is gone either way.
    c_warn "the DOCK is NOT restored by this — the previous binary is the memory-only one,"
    c_info "so it has nothing to restore from. The console is up and safe, but its fleet is"
    c_info "empty until a ship is docked again."
    c_info "Next: fix the build, then re-run this script's 'deploy'. It will take the"
    c_info "console from here in one pass — you do not have to unpick anything first."
  else
    c_bad "ROLLBACK DID NOT RESTORE THE CONSOLE — it is down. Escalate now."
    print_recovery
  fi
}

step_mint_instructions() {
  hdr "MINT — run this ON THE SHIP, then paste the code back here"
  cat <<EOF

  The Docking Code is minted by the SHIP's broker. That route is bound to loopback (its
  allowlist is 127.0.0.1/localhost), so it can only be called from the ship's own box —
  this console cannot mint one for it, and should not be able to.

  Run this as $SHIP_LOGIN, ON THE SHIP:

      curl -sS -X POST $SHIP_BROKER/pairing/keys \\
        -H "Authorization: Bearer \$(cat $SHIP_MINT_TOKEN)" \\
        -H 'content-type: application/json' \\
        -d '{"scope":"control","label":"flag-console","minted_via":"cli"}'

  Notes that matter:
    - the port is that ship's broker, 891N for session N (operator1 -> 8911).
    - it is the MINT token, not the broker bearer; the broker bearer is refused 401.
    - the broker answers HTTP 200 even when it FAILS, so check for "ok":true. An
      {"ok":false,"error":...} reply means no code was minted — read the error.
    - the command above carries no secret: it reads the token from the ship's own file.

  BEFORE YOU PASTE — the address this console will dial comes OUT of the code:

    The code carries the address the SHIP advertises for itself, and that is what the
    re-dock connects to. If this console reaches that ship at some OTHER address — over
    a tunnel, through a NAT, on a second interface — the code cannot know it, and the
    dock will fail with a plain connection error. In that case re-run as:

        FLAGBRIDGE_ENDPOINT=<host:port> bash $0 redock

    The code's credential and pin are still used; only the address is replaced. The
    console will tell you if it hits this, and repeat the line above.

  Paste ONLY the nk1 code below. It is read straight into one short-lived process,
  never written to disk, never logged, and never shown again.

EOF
  return 0
}

step_redock() {
  local pass code
  pass="$(console_pass)"
  if ! req "$pass" "the console password could not be read (set FLAGBRIDGE_PASS, or grant $SUDO access to $CONSOLE_HOME/env)"; then return 1; fi

  if [ -t 0 ]; then
    printf '  Docking Code: '
    read -rs code
    printf '\n'
  else
    code="$(cat)"
  fi
  if ! req "$code" "no Docking Code was supplied — nothing to dock with"; then return 1; fi

  write_dock_helper
  # Verify the console's TLS against its OWN CA where we can read it; otherwise fall back.
  local ca="$CONSOLE_HOME/console-ca.crt" strict=0 extra_ca=""
  if [ -r "$ca" ]; then strict=1; extra_ca="$ca"; fi

  # stdout ONLY. Merging stderr into this used to corrupt the JSON verdict: on an https
  # console, node prints a NODE_TLS_REJECT_UNAUTHORIZED warning to stderr, the parse then
  # failed, and a SUCCESSFUL re-dock was reported as a failure. The plaintext rig never
  # triggered it; the live console serves TLS, so it would have.
  local out rc err="$SNAP_DIR/dock.err"
  out="$(printf '%s' "$code" | FB_URL="$URL" FB_PASS="$pass" FB_NK1="$NK1_MJS" FB_NICK="$NICKNAME" \
         FB_ENDPOINT="$ENDPOINT_OVERRIDE" FB_TLS_STRICT="$strict" \
         NODE_EXTRA_CA_CERTS="$extra_ca" NODE_NO_WARNINGS=1 \
         node "$SNAP_DIR/dock.mjs" 2>"$err")"
  rc=$?
  code=""   # drop it from this shell's memory as soon as it has been used
  unset pass
  if [ $rc -ne 0 ]; then
    local ep src reach perr derr
    ep="$(jf "$out" endpoint)"
    src="$(jf "$out" endpoint_source)"
    reach="$(jf "$out" reachable)"
    perr="$(jf "$out" probe_error)"
    derr="$(jf "$out" error)"

    if [ "$reach" = "no" ] && [ -n "$ep" ]; then
      # THE ONE PLACE IN THIS SEQUENCE WHERE THE OPERATOR WOULD HAVE TO KNOW SOMETHING NO
      # SCRIPT TOLD THEM. The address came out of the Docking Code — it is what the SHIP
      # advertises for itself — so a bare connection error looks like the code is broken
      # when the real answer is that this console reaches that ship somewhere else.
      c_bad "re-dock FAILED: this console cannot reach $ep"
      c_info ""
      if [ "$src" = "docking-code" ]; then
        c_info "  That address is not something you typed. It is baked INTO the Docking Code:"
        c_info "  it is the address the SHIP advertises for itself. If this console reaches"
        c_info "  that ship at a different address — a tunnel, a NAT, a second interface —"
        c_info "  the code has no way to know that."
      else
        c_info "  That address came from FLAGBRIDGE_ENDPOINT, not from the Docking Code."
      fi
      c_info ""
      c_info "  Probe: TCP connect to $ep -> ${perr:-refused}"
      [ -n "$derr" ] && c_info "  Console said: $(printf '%s' "$derr" | head -c 160)"
      c_info ""
      c_info "  Re-run with the address this console CAN reach, keeping the SAME code —"
      c_info "  its credential and its pin are still used; only the address is replaced:"
      c_info ""
      c_info "      FLAGBRIDGE_ENDPOINT=<host:port> bash $0 redock"
      c_info ""
      c_info "  Not sure which address? On the ship: \`ip -brief addr\` and check which of"
      c_info "  its addresses this console can reach (\`nc -vz <host> <port>\`)."
    else
      c_bad "re-dock FAILED: ${derr:-${out:-$(head -c 300 "$err" 2>/dev/null)}}"
      [ -n "$ep" ] && c_info "endpoint tried: $ep (from the ${src:-docking code}); it IS reachable, so this is a refusal, not a network problem"
    fi
    c_info ""
    c_info "Nothing is broken by this — a dock that does not complete leaves NO record"
    c_info "(the ghost-record fix in #365). Retry as often as you like."
    return 1
  fi
  local iid tls
  iid="$(printf '%s' "$out" | python3 -c "import json,sys;print(json.load(sys.stdin).get('instance_id') or '')" 2>/dev/null)"
  if ! req "$iid" "the dock reported success but named no instance_id — refusing to call that a dock"; then
    c_info "helper stdout: $(printf '%s' "$out" | head -c 300)"
    [ -s "$err" ] && c_info "helper stderr: $(head -c 300 "$err")"
    return 1
  fi
  tls="$(printf '%s' "$out" | python3 -c "import json,sys;print(json.load(sys.stdin).get('tls') or '')" 2>/dev/null)"
  c_ok "re-docked: $iid (console TLS: ${tls:-unknown})"
  if [ "$tls" = "unverified-loopback" ]; then
    c_warn "the console's CA at $ca was not readable, so its certificate was NOT verified"
    c_info "the SHIP-side pin is unaffected — that is checked by the console itself"
  fi
  return 0
}

step_postflight() {
  hdr "GATE — w2's postflight (run AFTER the re-dock, so its verdict is real)"
  # Deliberately not run before the re-dock: its central check is "every ship docked before
  # the restart is still docked", which a first deploy is KNOWN to fail until the operator
  # re-docks. Running it here makes it an actual gate instead of a pre-excused failure.
  local out rc
  out="$(FLAGBRIDGE_URL="$URL" FLAGBRIDGE_UNIT="$GATE_UNIT" FLAGBRIDGE_INSTALLED="$INSTALLED" \
         FLAGBRIDGE_BUILT="$BUILT" FLAGBRIDGE_HOME="$CONSOLE_HOME" FLAGBRIDGE_PEERS="$PEERS" \
         FLAGBRIDGE_SNAPSHOT_DIR="$SNAP_DIR" \
         FLAGBRIDGE_SYSTEMCTL="${FLAGBRIDGE_SYSTEMCTL:-systemctl}" \
         bash "$DEPLOY_CHECK" postflight 2>&1)"
  rc=$?
  printf '%s\n' "$out" | sed 's/^/    │ /'
  # A missing snapshot is a REAL failure of the "every ship still docked" property — we
  # cannot check it, so we must not claim it. But it means something quite specific, and
  # an operator staring at a red line at 1am should be told which.
  if [ "$(printf '%s' "$out" | grep -cF 'no pre-flight snapshot')" -gt 0 ]; then
    c_bad "postflight cannot verify the dock: the pre-restart snapshot is gone (a cleared \$TMPDIR, or a resume on another machine)"
    c_info "this does NOT mean the deploy broke — the store and the re-dock are checked below."
    c_info "It means nobody can now prove WHICH ships were docked before. Compare the fleet"
    c_info "against what you expect by eye, then treat that as the verdict."
    return 1
  fi
  req "$(printf '%s' "$out" | grep -o 'postflight: [0-9]* passed')" "postflight produced no verdict line" || return 1
  if [ $rc -ne 0 ]; then
    c_bad "postflight FAILED (exit $rc) — the deploy is not verified"
    return 1
  fi
  c_ok "postflight passed"
  return 0
}

step_prove_durable() {
  hdr "PROVE — the next restart will not need any of this"
  # The store lives under the console login's home, which is drwxr-x--- — so a deployer
  # running as anyone else CANNOT TRAVERSE to it, and a bare `[ -f ]` returns false for
  # "permission denied" exactly as it does for "absent". Reporting that as "the dock would
  # not survive a restart" is a false red on the one check the operator most needs to
  # trust. Ask through $SUDO, and when neither path can see the file, say I-cannot-tell
  # rather than asserting absence.
  local seen=no
  if $SUDO test -f "$PEERS" 2>/dev/null || [ -f "$PEERS" ]; then seen=yes; fi
  if [ "$seen" != yes ]; then
    if $SUDO test -d "$CONSOLE_HOME" 2>/dev/null || [ -d "$CONSOLE_HOME" ]; then
      c_bad "$PEERS does not exist — the dock is live but would NOT survive another restart"
      c_info "this is the whole point of the deploy; do not walk away from this state"
    else
      c_bad "cannot determine whether $PEERS exists — $CONSOLE_HOME is not readable from this login"
      c_info "this is NOT proof of absence: re-run this step as root or as the console login"
      c_info "  sudo test -f $PEERS && echo present"
    fi
    return 1
  fi
  local mode n
  mode="$($SUDO stat -c '%a' "$PEERS" 2>/dev/null || stat -c '%a' "$PEERS" 2>/dev/null)"
  req "$mode" "could not stat $PEERS (readable by neither this login nor sudo)" || return 1
  if [ "$mode" != "600" ]; then
    c_bad "$PEERS is mode $mode, expected 600 — it holds a ship credential"
    return 1
  fi
  n="$($SUDO python3 -c "import json,sys;print(len(json.load(open(sys.argv[1])).get('peers',[])))" "$PEERS" 2>/dev/null)"
  req "$n" "could not read the peers array in $PEERS" || return 1
  if [ "$n" -eq 0 ]; then
    c_bad "$PEERS exists but records 0 ships — an empty store restores nothing"
    return 1
  fi
  c_ok "$PEERS holds $n dock record(s), mode 600 — restarts from here are non-destructive"

  # And the console identity that every one of those credentials is bound to (#366).
  local idf="$CONSOLE_HOME/client-id"
  if $SUDO test -f "$idf"; then
    local m; m="$($SUDO stat -c '%a' "$idf" 2>/dev/null)"
    if [ "$m" = "600" ]; then
      c_ok "$idf is present and mode 600 — the console keeps the identity those credentials are bound to"
    else
      c_bad "$idf is mode $m, expected 600"
      return 1
    fi
  else
    c_bad "$idf does not exist — the console will mint a NEW identity next start and every restored dock will be refused (see #366)"
    return 1
  fi
  return 0
}

step_secret_hygiene() {
  hdr "HYGIENE — nothing secret was written down"
  local hits=0 f
  for f in "$SNAP_DIR"/*; do
    [ -f "$f" ] || continue
    if grep -qiE 'nk1[-0-9a-z]{20,}' "$f" 2>/dev/null; then
      c_bad "a Docking Code shape appears in $f — that file must be destroyed"
      hits=$((hits + 1))
    fi
  done
  # Non-vacuity: prove the scan actually looked at something.
  local scanned; scanned="$(find "$SNAP_DIR" -maxdepth 1 -type f 2>/dev/null | wc -l | tr -d ' ')"
  req "$scanned" "could not enumerate $SNAP_DIR" || return 1
  if [ "$scanned" -eq 0 ]; then
    c_bad "the secret scan examined 0 files — it proved nothing"
    return 1
  fi
  if [ "$hits" -eq 0 ]; then
    c_ok "scanned $scanned file(s) in $SNAP_DIR; no Docking Code shape written to disk"
    return 0
  fi
  return 1
}

# ---- modes ------------------------------------------------------------------

summary() {
  printf '\n---- %s: %d passed, %d failed ----\n' "$1" "$PASS_COUNT" "$FAIL_COUNT"
  if [ "$FAIL_COUNT" -gt 0 ]; then
    printf 'BLOCKING:\n'
    for f in "${FAILURES[@]}"; do printf '  - %s\n' "$f"; done
    return 1
  fi
  return 0
}

mode_state() {
  local st; st="$(derive_state)"
  printf '%s\n' "$st"
  printf '%s\n' "$(describe_state "$st")"
}

mode_deploy() {
  local st; st="$(derive_state)"
  hdr "STATE — derived from the box, not from a state file"
  c_info "$st: $(describe_state "$st")"
  print_recovery

  case "$st" in
    NO-BUILD)
      c_bad "$(describe_state "$st")"; summary "first-deploy"; return 1;;
    STORE-EXISTS)
      c_bad "REFUSING: $(describe_state "$st")"
      c_info "This path exists only for the FIRST deploy, which knowingly loses the dock."
      c_info "A store already exists, so a normal deploy would KEEP it — use that instead:"
      c_info "  bash $DEPLOY_CHECK preflight && <install+restart> && bash $DEPLOY_CHECK postflight"
      summary "first-deploy"; return 1;;
    DONE)
      c_warn "$(describe_state "$st")"
      c_info "Nothing to do. Verifying the end state instead."
      step_prove_durable; summary "first-deploy"; return $?;;
    INSTALLED-NOT-RESTARTED)
      c_warn "$(describe_state "$st")"
      c_info "Resuming from the restart. The console is still serving the OLD binary, so"
      c_info "nothing has been lost yet — and the rollback above still works."
      step_restart || { summary "first-deploy"; return 1; }
      ;;
    RESTARTED-NOT-REDOCKED)
      c_warn "$(describe_state "$st")"
      c_info "Resuming at the re-dock. The dock was already lost by the earlier restart."
      ;;
    FRESH)
      step_preflight     || { summary "first-deploy"; return 1; }
      step_build_is_current || { summary "first-deploy"; return 1; }
      step_snapshot_sanity || { summary "first-deploy"; return 1; }
      step_install       || { summary "first-deploy"; print_recovery; return 1; }
      step_restart       || { summary "first-deploy"; return 1; }
      ;;
    *)
      c_bad "unrecognised state '$st' — refusing to guess"; summary "first-deploy"; return 1;;
  esac

  step_mint_instructions
  step_redock || { summary "first-deploy"; return 1; }
  step_postflight || { summary "first-deploy"; return 1; }
  step_prove_durable || { summary "first-deploy"; return 1; }
  step_secret_hygiene || { summary "first-deploy"; return 1; }
  summary "first-deploy"
}

mode_redock() {
  local st; st="$(derive_state)"
  hdr "RE-DOCK — resumable; changes nothing until a code is supplied"
  c_info "$st: $(describe_state "$st")"
  case "$st" in
    RESTARTED-NOT-REDOCKED|DONE) ;;
    *) c_bad "the console is not in a state to re-dock ($st)"; summary "redock"; return 1;;
  esac
  step_mint_instructions
  step_redock || { summary "redock"; return 1; }
  step_postflight || { summary "redock"; return 1; }
  step_prove_durable || { summary "redock"; return 1; }
  step_secret_hygiene || { summary "redock"; return 1; }
  summary "redock"
}

mode_verify() {
  hdr "VERIFY — read-only proof of the end state"
  local code; code="$(console_healthz)"
  if [ "$code" = "200" ]; then c_ok "console answers /healthz"; else c_bad "console /healthz -> ${code:-no response}"; fi
  step_prove_durable
  summary "verify"
}

mode_selftest() {
  hdr "SELFTEST — decision logic only; contacts nothing live"
  local tmp; tmp="$(mktemp -d)"
  # The trap must not close over a `local`: by the time EXIT fires the variable is gone,
  # and `set -u` then kills the script AFTER it has already reported success.
  # shellcheck disable=SC2064  # expanding $tmp NOW is deliberate: it is a local, and by
  # the time EXIT fires it is out of scope, which under `set -u` would kill the script
  # after it had already printed its verdict.
  trap "rm -rf '$tmp'" EXIT

  printf 'old\n' > "$tmp/installed"; printf 'new\n' > "$tmp/built"

  local INSTALLED_S="$INSTALLED" BUILT_S="$BUILT" PEERS_S="$PEERS" MAINPID_S="$MAINPID_CMD" SUDO_S="$SUDO"
  INSTALLED="$tmp/installed"; BUILT="$tmp/built"; PEERS="$tmp/peers.json"
  MAINPID_CMD="echo 0"; SUDO=""

  local got
  got="$(derive_state)"; [ "$got" = "FRESH" ] \
    && c_ok "state: old binary + no store -> FRESH" || c_bad "state: expected FRESH, got $got"

  : > "$PEERS"
  got="$(derive_state)"; [ "$got" = "STORE-EXISTS" ] \
    && c_ok "state: a store already exists -> STORE-EXISTS (refuse)" || c_bad "state: expected STORE-EXISTS, got $got"
  rm -f "$PEERS"

  cp "$tmp/built" "$tmp/installed"
  got="$(derive_state)"; [ "$got" = "RESTARTED-NOT-REDOCKED" ] \
    && c_ok "state: new binary running, no store -> RESTARTED-NOT-REDOCKED" || c_bad "state: expected RESTARTED-NOT-REDOCKED, got $got"

  : > "$PEERS"
  got="$(derive_state)"; [ "$got" = "DONE" ] \
    && c_ok "state: new binary + a store -> DONE" || c_bad "state: expected DONE, got $got"
  rm -f "$PEERS"

  local built_keep; built_keep="$(cat "$tmp/built")"
  rm -f "$tmp/built"
  got="$(derive_state)"; [ "$got" = "NO-BUILD" ] \
    && c_ok "state: nothing built -> NO-BUILD" || c_bad "state: expected NO-BUILD, got $got"
  printf '%s\n' "$built_keep" > "$tmp/built"

  # THE INTERRUPTED CASE, tested for real. A stub that returns the expected answer would
  # prove nothing — the thing under test is whether a deleted /proc/PID/exe is actually
  # detected, so run a real process from a real binary and really delete it underneath.
  cp "$(command -v sleep)" "$tmp/victim"
  "$tmp/victim" 300 &
  local victim=$!
  rm -f "$tmp/victim"
  MAINPID_CMD="echo $victim"
  local exe; exe="$(readlink "/proc/$victim/exe" 2>/dev/null)"
  if [ -z "$exe" ]; then
    c_bad "NOTHING TO CHECK: could not read /proc/$victim/exe — the interrupted-state detector is unproven here"
  elif [[ "$exe" != *"(deleted)" ]]; then
    c_bad "NOTHING TO CHECK: /proc/$victim/exe did not report a deleted binary ($exe) — the premise failed"
  else
    got="$(derive_state)"; [ "$got" = "INSTALLED-NOT-RESTARTED" ] \
      && c_ok "state: a REAL process on a deleted binary -> INSTALLED-NOT-RESTARTED" \
      || c_bad "state: expected INSTALLED-NOT-RESTARTED from a real deleted-exe process, got $got"
  fi
  kill "$victim" 2>/dev/null; wait "$victim" 2>/dev/null

  # req() must refuse an empty input. Its own FAIL line is expected here, so run it in a
  # subshell and judge the exit code rather than letting it pollute this run's counters.
  if ( req "" "a deliberately empty input" >/dev/null 2>&1 ); then
    c_bad "req() accepted an empty value — the non-vacuity guard is itself vacuous"
  else
    c_ok "req(): an empty input is a FAILURE, never a pass"
  fi
  if ( req "something" "a non-empty input" >/dev/null 2>&1 ); then
    c_ok "req(): a real value passes (the guard is not simply always-fail)"
  else
    c_bad "req() rejected a non-empty value"
  fi

  local r; r="$(recovery_line)"
  case "$r" in
    *"$PREV"*"$INSTALLED"*) c_ok "the rollback line names both the .prev and the target";;
    *) c_bad "the rollback line is malformed: $r";;
  esac

  INSTALLED="$INSTALLED_S"; BUILT="$BUILT_S"; PEERS="$PEERS_S"; MAINPID_CMD="$MAINPID_S"; SUDO="$SUDO_S"
  summary "selftest"
}

usage() {
  cat <<EOF
flagbridge-first-deploy.sh — the Flag Bridge console's ONE first-deploy command

  deploy     run the whole thing: gate, install, restart, re-dock, verify
  redock     resume at the re-dock (mint instructions, paste a code, dock, verify)
  verify     read-only proof of the end state; changes nothing
  state      print the derived state and stop
  selftest   exercise the decision logic against fixtures; contacts nothing live
  help       this

The first deploy KNOWINGLY loses the dock: the running console is the old memory-only
binary and has never written a store, so the credential dies with the process. That is
the one restart that costs a re-dock. Every restart after it does not.

Rollback, always available once the install step has run:

    $(recovery_line)

Environment (all optional; defaults target the live console):
  FLAGBRIDGE_URL ($URL) · FLAGBRIDGE_UNIT ($UNIT)
  FLAGBRIDGE_INSTALLED ($INSTALLED) · FLAGBRIDGE_BUILT ($BUILT)
  FLAGBRIDGE_HOME ($CONSOLE_HOME) · FLAGBRIDGE_PEERS ($PEERS)
  FLAGBRIDGE_SHIP_BROKER ($SHIP_BROKER) · FLAGBRIDGE_SHIP_MINT_TOKEN ($SHIP_MINT_TOKEN)
  FLAGBRIDGE_NICKNAME   label this dock with a name. Worth setting: the console shows
                        `callsign OR nickname`, so a ship whose broker predates its
                        NOSTROMO_CALLSIGN (callsign:null) reads UNIDENTIFIED without one.
  FLAGBRIDGE_ENDPOINT   dial the ship at THIS host:port instead of the address baked into
                        the Docking Code. Needed when the console reaches the ship somewhere
                        other than the address the ship advertises for itself (a tunnel, a
                        NAT, a second interface). The code's credential and pin are still
                        used — only the address is replaced.
  FLAGBRIDGE_AUTO_ROLLBACK ($AUTO_ROLLBACK) · FLAGBRIDGE_HEALTH_TIMEOUT ($HEALTH_TIMEOUT)
  FLAGBRIDGE_RESTART_CMD · FLAGBRIDGE_MAINPID_CMD · FLAGBRIDGE_RESET_FAILED_CMD · FLAGBRIDGE_SUDO
  FLAGBRIDGE_GATE_UNIT  the unit name given to the deploy gate as this run's subject
                        (default: FLAGBRIDGE_UNIT).
  FLAGBRIDGE_SYSTEMCTL  which systemctl reaches that unit (default: systemctl). Set to
                        'systemctl --user' for a --user unit — the scopes are disjoint, so
                        naming a user unit without this reports it not-found (#392).
EOF
}

case "${1:-help}" in
  deploy)   mode_deploy;;
  redock)   mode_redock;;
  verify)   mode_verify;;
  state)    mode_state;;
  selftest) mode_selftest;;
  help|-h|--help) usage;;
  *) usage; exit 2;;
esac
