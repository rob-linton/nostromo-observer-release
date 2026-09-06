#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-first-deploy-rig.sh — prove bin/flagbridge-first-deploy.sh on a PRIVATE rig.
#
# Runs the real deploy script, unmodified, against a complete throwaway world: its own
# temp root, its own port, its own NOSTROMO_REVIEW_FLAGBRIDGE_DIR, its own fake ship, and a plain process
# standing in for the systemd unit. It NEVER touches /home/flag, /usr/local/bin, the live
# console, or any live service — every path the deploy script uses is redirected by the
# same environment knobs an operator could set.
#
# It proves BOTH directions, because a deploy script that only ever succeeds is not a gate:
#
#   A · FIRST DEPLOY   an old MEMORY-ONLY console binary is installed and docked to a ship,
#                      no store exists -> the script must install, restart, re-dock from a
#                      real nk1 Docking Code, pass postflight, and leave a 0600 peers.json
#                      that would carry the dock through the NEXT restart.
#   B · NOT-FIRST      the same rig with a store already present -> the script must REFUSE
#                      and change nothing, because that path knowingly loses a dock.
#
# The "old" binary is a genuine pre-persistence build (no `peers.json` string in it), so A
# is a real upgrade rather than a restart of the same binary. Build one with:
#
#   git worktree add /tmp/w6-oldconsole <commit-before-peers.json>
#   ( cd /tmp/w6-oldconsole/flagbridge && cargo build --release )
#
#   C · INTERRUPTED   the new binary installed but the old process still running (a run
#                      that died between the two steps) -> the script must DETECT that and
#                      resume from the restart, never re-install or re-snapshot.
#
#   D · BAD BINARY    a "new build" that passes the static gate but dies on exec -> the
#                      script must auto-roll-back and leave the console UP and still docked.
#
# Usage:  bash bin/flagbridge-first-deploy-rig.sh [all|first-deploy|refuses|interrupted|rollback]

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

NEW_BIN="${RIG_NEW_BIN:-$REPO/flagbridge/target/release/nostromo-flagbridge}"
OLD_BIN="${RIG_OLD_BIN:-/tmp/w6-oldconsole/flagbridge/target/release/nostromo-flagbridge}"
DEPLOY="${RIG_DEPLOY:-$HERE/flagbridge-first-deploy.sh}"
PASS_PHRASE="rig-console-password"

PASS_COUNT=0
FAIL_COUNT=0
FAILURES=()
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS_COUNT=$((PASS_COUNT + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL_COUNT=$((FAIL_COUNT + 1)); FAILURES+=("$1"); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

ROOT=""
SHIP_PID=""
CONSOLE_PID=""

cleanup() {
  [ -n "$CONSOLE_PID" ] && kill "$CONSOLE_PID" 2>/dev/null
  [ -n "$SHIP_PID" ] && kill "$SHIP_PID" 2>/dev/null
  wait 2>/dev/null
  [ -n "$ROOT" ] && rm -rf "$ROOT"
}
trap cleanup EXIT

# Never hand back a broker-family port: the nk1 codec REFUSES 8910-8919 on decode, so a
# rig that happened to draw one would fail with a confusing "broker-port" error.
free_port() {
  python3 -c "
import socket
while True:
    s=socket.socket(); s.bind(('127.0.0.1',0)); p=s.getsockname()[1]; s.close()
    if not (8910 <= p <= 8919):
        print(p); break
"
}

# ---- the fake ship ----------------------------------------------------------
# HTTP for /pair + /api/identity, and a raw-framed WebSocket that sends a roster so the
# console reaches `online` rather than merely `docked`. Also mints REAL nk1 Docking Codes
# with the shipped codec, so the deploy script's decode path is the production one.
write_ship() {
  cat > "$ROOT/ship.mjs" <<'NODE'
import { createServer } from 'node:http';
import { createHash, randomBytes } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { writeFileSync } from 'node:fs';

const NK1 = process.env.RIG_NK1;
const IID = 'iid-RIG-0001';
const nk1 = await import(pathToFileURL(NK1).href);

// Binding is PER CREDENTIAL, exactly as the broker does it (`Code.bound_client`, one per
// minted code) — not per ship. A rig that bound per ship would refuse a freshly minted
// code and look like a console bug.
const state = { pairs: 0, boundTo: new Map(), minted: [] };
const PIN = Array.from(randomBytes(12));

const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
const wsAccept = (k) => createHash('sha1').update(k + WS_GUID).digest('base64');
function wsFrame(text) {
  const p = Buffer.from(text, 'utf8');
  let h;
  if (p.length < 126) h = Buffer.from([0x81, p.length]);
  else { h = Buffer.alloc(4); h[0] = 0x81; h[1] = 126; h.writeUInt16BE(p.length, 2); }
  return Buffer.concat([h, p]);
}

const identity = () => ({
  schema: 'nostromo.identity/1', instance_id: IID, login: 'rig', hostname: 'rig-host', callsign: 'RIGSHIP',
});
const roster = () => JSON.stringify({
  t: 'roster', broker: 'online', identity: identity(),
  summary: { generated_at: new Date().toISOString(), plan: { loaded: true, name: 'Rig', state: 'IN_FLIGHT' } },
  panes: [{ id: 'p-xo', label: 'xo', role: 'controller', ready: true, connected: true }],
});

const srv = createServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  const json = (code, obj) => {
    const b = Buffer.from(JSON.stringify(obj));
    res.writeHead(code, { 'content-type': 'application/json', 'content-length': b.length });
    res.end(b);
  };
  if (url.pathname === '/healthz') return res.end('ok');
  if (url.pathname === '/api/identity') return json(200, identity());
  if (url.pathname === '/api/summary') return json(200, { schema: 'nostromo.harness-summary/1', generated_at: new Date().toISOString(), instance_id: IID, plan: { loaded: true, name: 'Rig', state: 'IN_FLIGHT' }, workers: [], attention: {}, recent: {} });
  if (url.pathname === '/api/panes') return json(200, { panes: [] });
  if (url.pathname === '/api/pairing/clients/active') return json(200, { clients: [] });
  if (url.pathname === '/pair' && req.method === 'POST') {
    let body = '';
    req.on('data', (d) => (body += d));
    return req.on('end', () => {
      let p = {}; try { p = JSON.parse(body || '{}'); } catch { /* keep {} */ }
      state.pairs++;
      // First use of a credential binds it; the same client_id re-presenting is an
      // idempotent re-pair; any OTHER client_id is refused. (broker/src/pairing.rs)
      const cred = String(p.cred || '');
      const bound = state.boundTo.get(cred);
      if (bound && bound !== p.client_id) {
        return json(403, { ok: false, error: 'cred-bound-elsewhere' });
      }
      state.boundTo.set(cred, p.client_id);
      json(200, { ok: true, client_id: p.client_id, scope: 'control', first_bind: true, identity: identity(), expires_at: Date.now() + 86400000 });
    });
  }
  json(404, { ok: false, error: 'not found' });
});

srv.on('upgrade', (req, socket) => {
  const key = req.headers['sec-websocket-key'];
  if (!key) return socket.destroy();
  socket.write(['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${wsAccept(key)}`, '', ''].join('\r\n'));
  const send = () => { try { socket.write(wsFrame(roster())); } catch { /* gone */ } };
  send();
  const t = setInterval(send, 500);
  socket.on('close', () => clearInterval(t));
  socket.on('error', () => clearInterval(t));
  socket.resume();
});

srv.listen(Number(process.env.RIG_SHIP_PORT), '127.0.0.1', () => {
  // Mint a Docking Code for this ship, using the SHIPPED codec — the deploy script then
  // decodes it with the same module, so the rig exercises the production path.
  const mint = () => {
    const cred = Array.from(randomBytes(16));
    return nk1.encodeDockingCode({
      v6: false, addr4: [127, 0, 0, 1], port: Number(process.env.RIG_SHIP_PORT),
      scopeHint: 'control', pin: PIN, cred,
    });
  };
  writeFileSync(process.env.RIG_CODE_A, mint(), { mode: 0o600 });
  writeFileSync(process.env.RIG_CODE_B, mint(), { mode: 0o600 });
  process.stdout.write('ship-ready\n');
});
NODE
}

# ---- the fake "service" -----------------------------------------------------
start_console() {
  FLAGBRIDGE_TLS=0 \
  FLAGBRIDGE_BIND="127.0.0.1:$CONSOLE_PORT" \
  NOSTROMO_REVIEW_FLAGBRIDGE_DIR="$ROOT/home" \
  FLAGBRIDGE_PASS="$PASS_PHRASE" \
  FLAGBRIDGE_MCP_TOKEN="rig-mcp-token" \
  FLAGBRIDGE_FLAGXO=0 \
  FLAGBRIDGE_POLL_MS=800 \
    "$ROOT/install/nostromo-flagbridge" > "$ROOT/console.log" 2>&1 &
  CONSOLE_PID=$!
  echo "$CONSOLE_PID" > "$ROOT/console.pid"
}

write_svc() {
  cat > "$ROOT/svc.sh" <<SVC
#!/usr/bin/env bash
# The rig's stand-in for 'systemctl restart nostromo-flagbridge'.
set -uo pipefail
ROOT="$ROOT"
PORT="$CONSOLE_PORT"
PASS="$PASS_PHRASE"
case "\${1:-}" in
  restart)
    if [ -f "\$ROOT/console.pid" ]; then
      kill "\$(cat "\$ROOT/console.pid")" 2>/dev/null
      for _ in \$(seq 1 50); do kill -0 "\$(cat "\$ROOT/console.pid")" 2>/dev/null || break; sleep 0.1; done
    fi
    FLAGBRIDGE_TLS=0 FLAGBRIDGE_BIND="127.0.0.1:\$PORT" NOSTROMO_REVIEW_FLAGBRIDGE_DIR="\$ROOT/home" \\
    FLAGBRIDGE_PASS="\$PASS" FLAGBRIDGE_MCP_TOKEN="rig-mcp-token" FLAGBRIDGE_FLAGXO=0 \\
    FLAGBRIDGE_POLL_MS=800 \\
      "\$ROOT/install/nostromo-flagbridge" >> "\$ROOT/console.log" 2>&1 &
    echo \$! > "\$ROOT/console.pid"
    ;;
  mainpid) cat "\$ROOT/console.pid" 2>/dev/null || echo 0;;
esac
SVC
  chmod +x "$ROOT/svc.sh"
}

wait_console() {
  for _ in $(seq 1 100); do
    [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "http://127.0.0.1:$CONSOLE_PORT/healthz" 2>/dev/null)" = "200" ] && return 0
    sleep 0.2
  done
  return 1
}

dock_with_code() {
  local code_file="$1"
  FB_URL="http://127.0.0.1:$CONSOLE_PORT" FB_PASS="$PASS_PHRASE" \
  FB_NK1="$REPO/flagbridge/viewer/assets/nk1.mjs" FB_NICK="RIGSHIP" \
  FB_ENDPOINT="http://127.0.0.1:$SHIP_PORT" \
    node "$ROOT/dock.mjs" < "$code_file" 2>&1
}

# Reuse the deploy script's own dock helper, so the rig docks exactly the way it does.
write_dock_helper_for_rig() {
  FLAGBRIDGE_SNAPSHOT_DIR="$ROOT" bash -c "
    source '$DEPLOY' >/dev/null 2>&1 || true
  " 2>/dev/null
  # `source` would execute the dispatcher; extract the helper instead.
  python3 - "$DEPLOY" "$ROOT/dock.mjs" <<'PY'
import sys, re
src = open(sys.argv[1]).read()
m = re.search(r"cat > \"\$SNAP_DIR/dock\.mjs\" <<'NODE'\n(.*?)\nNODE\n", src, re.S)
if not m:
    sys.exit("could not extract the dock helper from the deploy script")
open(sys.argv[2], 'w').write(m.group(1) + "\n")
PY
  chmod 600 "$ROOT/dock.mjs"
}

setup_rig() {
  ROOT="$(mktemp -d "${TMPDIR:-/tmp}/fbrig-XXXXXX")"
  mkdir -p "$ROOT/install" "$ROOT/built" "$ROOT/home" "$ROOT/snap"
  chmod 700 "$ROOT/home"
  cp "$OLD_BIN" "$ROOT/install/nostromo-flagbridge"
  cp "$NEW_BIN" "$ROOT/built/nostromo-flagbridge"
  chmod 755 "$ROOT/install/nostromo-flagbridge" "$ROOT/built/nostromo-flagbridge"
  printf 'FLAGBRIDGE_PASS=%s\n' "$PASS_PHRASE" > "$ROOT/home/env"
  chmod 600 "$ROOT/home/env"

  SHIP_PORT="$(free_port)"
  CONSOLE_PORT="$(free_port)"
  write_ship
  write_svc
  write_dock_helper_for_rig

  RIG_NK1="$REPO/flagbridge/viewer/assets/nk1.mjs" \
  RIG_SHIP_PORT="$SHIP_PORT" \
  RIG_CODE_A="$ROOT/code-a.txt" RIG_CODE_B="$ROOT/code-b.txt" \
    node "$ROOT/ship.mjs" > "$ROOT/ship.log" 2>&1 &
  SHIP_PID=$!
  for _ in $(seq 1 100); do grep -q ship-ready "$ROOT/ship.log" 2>/dev/null && break; sleep 0.1; done
  if ! grep -q ship-ready "$ROOT/ship.log" 2>/dev/null; then
    c_bad "the rig's fake ship did not start: $(head -5 "$ROOT/ship.log" 2>/dev/null)"
    return 1
  fi
  return 0
}

deploy_env() {
  # Every path the deploy script touches, redirected into the rig.
  FLAGBRIDGE_URL="http://127.0.0.1:$CONSOLE_PORT" \
  FLAGBRIDGE_UNIT="rig" \
  FLAGBRIDGE_INSTALLED="$ROOT/install/nostromo-flagbridge" \
  FLAGBRIDGE_BUILT="$ROOT/built/nostromo-flagbridge" \
  FLAGBRIDGE_PREV="$ROOT/install/nostromo-flagbridge.prev" \
  FLAGBRIDGE_HOME="$ROOT/home" \
  FLAGBRIDGE_PEERS="$ROOT/home/peers.json" \
  FLAGBRIDGE_PASS="$PASS_PHRASE" \
  FLAGBRIDGE_SNAPSHOT_DIR="$ROOT/snap" \
  FLAGBRIDGE_SUDO="" \
  FLAGBRIDGE_RESTART_CMD="$ROOT/svc.sh restart" \
  FLAGBRIDGE_MAINPID_CMD="$ROOT/svc.sh mainpid" \
  FLAGBRIDGE_HEALTH_TIMEOUT=30 \
  FLAGBRIDGE_SHIP_BROKER="http://127.0.0.1:$SHIP_PORT" \
  FLAGBRIDGE_NICKNAME="RIGSHIP" \
  FLAGBRIDGE_ENDPOINT="http://127.0.0.1:$SHIP_PORT" \
  "$@"
}

# ---- direction A: a genuine first deploy ------------------------------------
rig_first_deploy() {
  hdr "A · FIRST DEPLOY — old memory-only binary, docked, no store"
  setup_rig || return 1

  # Non-vacuity on the fixture itself: the "old" binary must genuinely lack persistence,
  # or this proves an upgrade that is not an upgrade.
  # NB `grep -c`, never `grep -q`, on the right of a pipe: under `set -o pipefail` a
  # `grep -q` that MATCHES exits immediately, SIGPIPEs `strings`, and the pipeline reports
  # 141 — so a successful match reads as a failure. That is the same defect w2 fixed in
  # #364, hit independently here. `-c` consumes all input, so the status is honest.
  local old_hits new_hits
  old_hits="$(strings -a "$ROOT/install/nostromo-flagbridge" | grep -cF 'peers.json')"
  new_hits="$(strings -a "$ROOT/built/nostromo-flagbridge" | grep -cF 'peers.json')"
  if [ "${old_hits:-0}" -ne 0 ]; then
    c_bad "the rig's OLD binary already has peers.json persistence — it is not a pre-fix build"
    return 1
  fi
  if [ "${new_hits:-0}" -eq 0 ]; then
    c_bad "the rig's NEW binary has no peers.json persistence — nothing would be delivered"
    return 1
  fi
  c_ok "fixture: OLD binary is memory-only, NEW binary persists — a real upgrade"

  start_console
  if ! wait_console; then
    c_bad "the OLD console did not start: $(tail -5 "$ROOT/console.log")"
    return 1
  fi
  c_ok "OLD console is up on 127.0.0.1:$CONSOLE_PORT"

  local out
  out="$(dock_with_code "$ROOT/code-a.txt")"
  if [ "$(printf '%s' "$out" | grep -cF '"ok":true')" -eq 0 ]; then
    c_bad "could not dock the OLD console to the rig ship: $out"
    return 1
  fi
  c_ok "OLD console is docked to the rig ship"
  sleep 2

  if [ -f "$ROOT/home/peers.json" ]; then
    c_bad "the OLD binary wrote a store — the fixture is wrong"
    return 1
  fi
  c_ok "no store on disk — exactly the state the live console is in"

  # THE RUN. stdin carries the Docking Code, as it would from the operator's paste.
  local rc
  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/deploy.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/deploy.log"

  if [ $rc -ne 0 ]; then
    c_bad "the deploy script FAILED (exit $rc)"
    return 1
  fi
  c_ok "deploy completed (exit 0)"

  # Independent verification — not the script's own say-so.
  local isha bsha
  isha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  bsha="$(sha256sum "$ROOT/built/nostromo-flagbridge" | awk '{print $1}')"
  [ "$isha" = "$bsha" ] && c_ok "the NEW binary is installed" || c_bad "installed binary != built binary"
  [ -f "$ROOT/install/nostromo-flagbridge.prev" ] \
    && c_ok "the rollback copy exists" || c_bad "no rollback copy was kept"

  if [ ! -f "$ROOT/home/peers.json" ]; then
    c_bad "no peers.json — the dock would NOT survive the next restart"
    return 1
  fi
  local mode n
  mode="$(stat -c '%a' "$ROOT/home/peers.json")"
  [ "$mode" = "600" ] && c_ok "peers.json is 0600" || c_bad "peers.json is mode $mode"
  n="$(python3 -c "import json,sys;print(len(json.load(open(sys.argv[1]))['peers']))" "$ROOT/home/peers.json")"
  [ "${n:-0}" -ge 1 ] && c_ok "peers.json records $n dock(s)" || c_bad "peers.json records no docks"
  [ -f "$ROOT/home/client-id" ] \
    && c_ok "the console's durable identity was written" || c_bad "no client-id file — restores would be refused (#366)"

  # The point of the whole exercise: ANOTHER restart must now keep the dock.
  local after
  "$ROOT/svc.sh" restart
  if ! wait_console; then
    c_bad "the console did not come back from the proving restart"
    return 1
  fi
  sleep 3
  local jar="$ROOT/jar2"; rm -f "$jar"
  curl -s -c "$jar" -X POST "http://127.0.0.1:$CONSOLE_PORT/login" \
    -H 'content-type: application/json' -d "{\"password\":\"$PASS_PHRASE\"}" >/dev/null
  after="$(curl -s -b "$jar" "http://127.0.0.1:$CONSOLE_PORT/api/fleet" \
    | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('ships',[])))" 2>/dev/null)"
  if [ -z "$after" ]; then
    c_bad "NOTHING TO CHECK: could not read /api/fleet after the proving restart"
    return 1
  fi
  if [ "$after" -ge 1 ]; then
    c_ok "PROVING RESTART: the ship is STILL docked afterwards ($after ship) — this is what the deploy buys"
  else
    c_bad "PROVING RESTART: the fleet is empty again — the dock did not survive"
  fi
  c_info "(before this change that count would have been 0 on every restart, for ever)"
  return 0
}

# ---- direction B: it must refuse when a store already exists ----------------
rig_refuses() {
  hdr "B · NOT A FIRST DEPLOY — a store already exists, so it must refuse"
  setup_rig || return 1

  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1

  # Plant a store, as a console that had already been through a first deploy would have.
  printf '{"schema":1,"peers":[]}\n' > "$ROOT/home/peers.json"
  chmod 600 "$ROOT/home/peers.json"
  local before_sha; before_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"

  local rc
  deploy_env bash "$DEPLOY" deploy < /dev/null > "$ROOT/refuse.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/refuse.log"

  [ $rc -ne 0 ] && c_ok "the script refused (exit $rc)" || c_bad "the script RAN — it must refuse when a store exists"
  grep -q "STORE-EXISTS" "$ROOT/refuse.log" \
    && c_ok "it named the reason: STORE-EXISTS" || c_bad "it did not name STORE-EXISTS as the reason"

  # And it must have changed NOTHING.
  local after_sha; after_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  [ "$before_sha" = "$after_sha" ] \
    && c_ok "the installed binary is untouched" || c_bad "the refusing run REPLACED the installed binary"
  [ ! -f "$ROOT/install/nostromo-flagbridge.prev" ] \
    && c_ok "no rollback copy was made — nothing was attempted" || c_bad "it began installing before refusing"
  return 0
}

# ---- direction C: aborted between install and restart ------------------------
rig_interrupted() {
  hdr "C · INTERRUPTED — a previous run died between install and restart"
  setup_rig || return 1

  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2

  # Simulate the abort FAITHFULLY. A real run reaches this state only by getting through
  # preflight first, so the snapshot exists — skipping that step would make postflight fail
  # for a reason the real sequence never produces.
  FLAGBRIDGE_ALLOW_MISSING_PEERS=1 \
  FLAGBRIDGE_URL="http://127.0.0.1:$CONSOLE_PORT" FLAGBRIDGE_UNIT="rig" \
  FLAGBRIDGE_INSTALLED="$ROOT/install/nostromo-flagbridge" \
  FLAGBRIDGE_BUILT="$ROOT/built/nostromo-flagbridge" \
  FLAGBRIDGE_HOME="$ROOT/home" FLAGBRIDGE_PEERS="$ROOT/home/peers.json" \
  FLAGBRIDGE_PASS="$PASS_PHRASE" FLAGBRIDGE_SNAPSHOT_DIR="$ROOT/snap" \
    bash "$HERE/flagbridge-deploy-check.sh" preflight > "$ROOT/pre.log" 2>&1
  if [ ! -f "$ROOT/snap/preflight.json" ]; then
    c_bad "NOTHING TO CHECK: the rig could not produce a pre-abort snapshot: $(tail -3 "$ROOT/pre.log")"
    return 1
  fi
  c_ok "premise: a pre-abort snapshot exists, as a real interrupted run would have left"

  # …then the new binary is on disk, the old process is still running from the replaced
  # inode, and no store exists.
  # Write-beside-then-rename, NOT `cp` over the target: copying onto a RUNNING executable
  # fails with ETXTBSY ("Text file busy"). That is exactly why the deploy script installs
  # this way — the atomicity is not only crash-safety, it is the only way the install can
  # succeed at all while the old console is still up.
  cp "$ROOT/install/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.prev"
  cp "$ROOT/built/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.new"
  chmod 755 "$ROOT/install/nostromo-flagbridge.new"
  mv -f "$ROOT/install/nostromo-flagbridge.new" "$ROOT/install/nostromo-flagbridge"

  local exe; exe="$(readlink "/proc/$(cat "$ROOT/console.pid")/exe" 2>/dev/null)"
  if [ -z "$exe" ]; then
    c_bad "NOTHING TO CHECK: could not read the console's /proc exe — the premise is unproven"
    return 1
  fi
  case "$exe" in
    *"(deleted)") c_ok "premise: the running console is on a REPLACED (deleted) binary";;
    *) c_bad "NOTHING TO CHECK: /proc exe is '$exe', not deleted — the abort was not reproduced"; return 1;;
  esac

  local st
  st="$(deploy_env bash "$DEPLOY" state 2>&1 | head -1)"
  [ "$st" = "INSTALLED-NOT-RESTARTED" ] \
    && c_ok "the script detects the interrupted state instead of compounding it" \
    || c_bad "expected INSTALLED-NOT-RESTARTED, got '$st'"

  # It must RESUME from the restart, not re-run the install or re-run preflight.
  local rc
  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/resume.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/resume.log" | tail -30

  [ $rc -eq 0 ] && c_ok "the interrupted run resumed and completed (exit 0)" \
                || c_bad "the resume FAILED (exit $rc)"
  [ "$(grep -c 'Resuming from the restart' "$ROOT/resume.log")" -ge 1 ] \
    && c_ok "it said what it was resuming from" || c_bad "it did not announce the resume"
  [ "$(grep -c 'PRE-FLIGHT' "$ROOT/resume.log")" -eq 0 ] \
    && c_ok "it did NOT re-run preflight — the snapshot of a fleet already lost would be meaningless" \
    || c_bad "it re-ran preflight on a resume"
  [ -f "$ROOT/home/peers.json" ] \
    && c_ok "the resumed run still produced a durable store" || c_bad "no store after the resume"
  return 0
}

# ---- direction D: the new binary will not start ------------------------------
rig_rollback() {
  hdr "D · BAD BINARY — the new console does not come back, so it must roll back"
  setup_rig || return 1

  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2
  local before_fleet
  before_fleet="$(fleet_count)"
  [ "${before_fleet:-0}" -ge 1 ] && c_ok "premise: the OLD console is up and docked ($before_fleet ship)" \
    || { c_bad "NOTHING TO CHECK: the console was not docked before the bad deploy"; return 1; }

  # A "new build" that passes the gate's static check but dies on exec. It must still
  # contain the peers.json marker, or preflight would refuse it for the wrong reason and
  # the rollback path would never be reached.
  printf '#!/bin/sh\n# peers.json — this build is deliberately broken for the rig\nexit 1\n' \
    > "$ROOT/built/nostromo-flagbridge"
  chmod 755 "$ROOT/built/nostromo-flagbridge"

  local rc
  FLAGBRIDGE_HEALTH_TIMEOUT=8 deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/rollback.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/rollback.log" | tail -22

  [ $rc -ne 0 ] && c_ok "the deploy reported failure (exit $rc) rather than claiming success" \
                || c_bad "the deploy reported SUCCESS with a binary that cannot start"
  [ "$(grep -c 'AUTO-ROLLBACK' "$ROOT/rollback.log")" -ge 1 ] \
    && c_ok "it rolled back automatically" || c_bad "no auto-rollback was attempted"

  # The console must be ANSWERING again, on the OLD binary, with the dock intact.
  if ! wait_console; then
    c_bad "the console is DOWN after the rollback — the worst possible outcome"
    return 1
  fi
  c_ok "the console is answering again after the rollback"

  local old_sha now_sha
  old_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge.prev" | awk '{print $1}')"
  now_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  [ "$old_sha" = "$now_sha" ] && c_ok "the PREVIOUS binary is installed again" \
                             || c_bad "the broken binary is still installed"

  local after_fleet; after_fleet="$(fleet_count)"
  if [ -z "$after_fleet" ]; then
    c_bad "NOTHING TO CHECK: could not read the fleet after the rollback"
    return 1
  fi
  # The dock is GONE, and that is correct rather than a defect: the restart already
  # destroyed it, and the binary we rolled back TO is the memory-only one, which has no
  # store to restore from. Asserting the comfortable outcome here would have shipped a
  # script that tells the operator at 1am that nothing was lost, when their fleet is empty.
  [ "$after_fleet" -eq 0 ] \
    && c_ok "the fleet is empty after the rollback — expected: the old binary cannot restore a dock" \
    || c_bad "unexpected: the fleet has $after_fleet ship(s) after rolling back to a memory-only binary"
  [ "$(grep -c 'DOCK is NOT restored' "$ROOT/rollback.log")" -ge 1 ] \
    && c_ok "and the script SAYS so, instead of implying the rollback saved the dock" \
    || c_bad "the script did not warn that the dock is gone despite the rollback"
  return 0
}

fleet_count() {
  local jar="$ROOT/jarfc"; rm -f "$jar"
  curl -s -c "$jar" -X POST "http://127.0.0.1:$CONSOLE_PORT/login" \
    -H 'content-type: application/json' -d "{\"password\":\"$PASS_PHRASE\"}" >/dev/null 2>&1
  curl -s -b "$jar" "http://127.0.0.1:$CONSOLE_PORT/api/fleet" 2>/dev/null \
    | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('ships',[])))" 2>/dev/null
}

case "${1:-both}" in
  first-deploy) rig_first_deploy;;
  refuses)      rig_refuses;;
  interrupted)  rig_interrupted;;
  rollback)     rig_rollback;;
  all|both)
    rig_first_deploy; cleanup; ROOT=""; SHIP_PID=""; CONSOLE_PID=""
    rig_refuses;     cleanup; ROOT=""; SHIP_PID=""; CONSOLE_PID=""
    rig_interrupted; cleanup; ROOT=""; SHIP_PID=""; CONSOLE_PID=""
    rig_rollback;;
  *) echo "usage: $0 [all|first-deploy|refuses|interrupted|rollback]"; exit 2;;
esac

printf '\n---- rig: %d passed, %d failed ----\n' "$PASS_COUNT" "$FAIL_COUNT"
if [ "$FAIL_COUNT" -gt 0 ]; then
  printf 'FAILURES:\n'
  for f in "${FAILURES[@]}"; do printf '  - %s\n' "$f"; done
  exit 1
fi
exit 0
