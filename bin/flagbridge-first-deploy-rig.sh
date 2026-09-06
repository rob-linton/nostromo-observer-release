#!/usr/bin/env bash
if [ "${NOSTROMO_LIVE_OPT_IN:-}" != "1" ]; then
  printf "%s\n" 'This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.' >&2
  return 78 2>/dev/null || exit 78
fi

# flagbridge-first-deploy-rig.sh — prove bin/flagbridge-first-deploy.sh on a PRIVATE rig.
#
# Runs the real deploy script, unmodified, against a complete throwaway world of its own.
# It NEVER touches /home/flag, /usr/local/bin, the live console, or any system-scope unit —
# every path the deploy script uses is redirected through the same environment knobs an
# operator could set.
#
# FIDELITY (raised 2026-09-07). The first version stood a plain background process in for
# systemd and spoke plaintext HTTP throughout. Both were limits that had to be declared
# rather than closed, and both were closable here:
#
#   * a REAL `systemd --user` unit, modelled directive-for-directive on the live system
#     unit as far as user scope allows — so the restart, MainPID, the /proc/<pid>/exe
#     interrupted-state detection and the auto-rollback all run through actual systemd,
#     including its Restart=on-failure retry and its start-rate limiter;
#   * REAL TLS on BOTH sides — the console serves its own generated identity over https,
#     and the fake ship serves a self-signed P-256 cert whose sha256(SPKI)[..12] IS the pin
#     carried in the Docking Code. The console upgrades to `https://`/`wss://` whenever a
#     pin is present, and the same rustls config feeds BOTH reqwest and the websocket
#     connector, so that pinned path — previously bypassed with an endpoint override — is
#     now exercised end to end.
#
# What a user unit still CANNOT reproduce is measured from the running unit and printed by
# `report_unit_fidelity`, so what remains unproven is named rather than quietly dropped.
#
# Five directions, because a deploy script that only ever succeeds is not a gate:
#
#   A · FIRST DEPLOY   an old MEMORY-ONLY console binary, docked, no store -> install,
#                      restart, re-dock from a real nk1 code, postflight, and a durable
#                      0600 peers.json that carries the dock through the NEXT restart.
#   B · NOT-FIRST      a store already present -> REFUSE, and change nothing.
#   C · INTERRUPTED    new binary installed, old process still on the deleted inode ->
#                      DETECT and resume from the restart; never re-install or re-snapshot.
#   D · BAD BINARY     a build that passes the static gate but dies on exec -> auto-roll-back
#                      and leave the console UP (the dock is gone either way — asserted).
#   E · WRONG PIN      a Docking Code whose pin does not match the ship's cert -> the dock
#                      must be REFUSED. Without this, A's success would not distinguish
#                      "the pin was verified" from "TLS happened to work".
#   F · RATE-LIMITED   a unit systemd has given up on -> the rollback must still recover it.
#                      (It does — and by mutation, WITHOUT the script's reset-failed too;
#                      that line is belt-and-braces, and this direction does not prove it.)
#                      Uses RestartSec=1 (live uses 3) ON PURPOSE: at systemd's defaults
#                      here, 3 s yields 4 starts per 10 s window against a burst of 5, so
#                      the live unit's limiter is not reachable and this case has to be
#                      manufactured to be tested at all.
#
# The "old" binary is a genuine pre-persistence build (no `peers.json` string in it), so A
# is a real upgrade rather than a restart of the same binary. Build one with:
#
#   git worktree add /tmp/w6-oldconsole <commit-before-peers.json>
#   ( cd /tmp/w6-oldconsole/flagbridge && cargo build --release )
#
# Usage:  bash bin/flagbridge-first-deploy-rig.sh
#           [all|first-deploy|refuses|interrupted|rollback|wrong-pin|rate-limited]

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/.." && pwd)"

NEW_BIN="${RIG_NEW_BIN:-$REPO/flagbridge/target/release/nostromo-flagbridge}"
OLD_BIN="${RIG_OLD_BIN:-/tmp/w6-oldconsole/flagbridge/target/release/nostromo-flagbridge}"
DEPLOY="${RIG_DEPLOY:-$HERE/flagbridge-first-deploy.sh}"
PASS_PHRASE="rig-console-password"
USER_UNIT_DIR="$HOME/.config/systemd/user"

PASS_COUNT=0
FAIL_COUNT=0
FAILURES=()
c_ok()   { printf '  \033[32mPASS\033[0m  %s\n' "$1"; PASS_COUNT=$((PASS_COUNT + 1)); }
c_bad()  { printf '  \033[31mFAIL\033[0m  %s\n' "$1"; FAIL_COUNT=$((FAIL_COUNT + 1)); FAILURES+=("$1"); }
c_info() { printf '        %s\n' "$1"; }
hdr()    { printf '\n\033[1m=== %s ===\033[0m\n' "$1"; }

ROOT=""
UNIT=""
SHIP_PID=""
SHIP_PORT=""
CONSOLE_PORT=""
SHIP_PIN_HEX=""
DEAD_PORT=""
BROKER_PORT=""

cleanup() {
  if [ -n "$UNIT" ]; then
    systemctl --user stop "$UNIT" >/dev/null 2>&1
    systemctl --user reset-failed "$UNIT" >/dev/null 2>&1
    rm -f "$USER_UNIT_DIR/$UNIT.service"
    systemctl --user daemon-reload >/dev/null 2>&1
  fi
  [ -n "$SHIP_PID" ] && kill "$SHIP_PID" 2>/dev/null
  wait 2>/dev/null
  [ -n "$ROOT" ] && rm -rf "$ROOT"
}
trap cleanup EXIT

reset_between_directions() {
  cleanup
  ROOT=""; UNIT=""; SHIP_PID=""
}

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

# ---- the fake ship (TLS) ----------------------------------------------------
write_ship() {
  cat > "$ROOT/ship.mjs" <<'NODE'
import { createServer } from 'node:https';
import { createServer as createHttpServer } from 'node:http';
import { createHash, randomBytes } from 'node:crypto';
import { pathToFileURL } from 'node:url';
import { writeFileSync, readFileSync } from 'node:fs';

const IID = 'iid-RIG-0001';
const nk1 = await import(pathToFileURL(process.env.RIG_NK1).href);

// The pin this ship's certificate actually commits to: sha256(SPKI DER)[..12].
const PIN = Array.from(Buffer.from(process.env.RIG_PIN_HEX, 'hex'));
// A pin that is deliberately WRONG, for the negative direction.
const BAD_PIN = PIN.map((b, i) => (i === 0 ? b ^ 0xff : b));

// Binding is PER CREDENTIAL, exactly as the broker does it (`Code.bound_client`, one per
// minted code) — not per ship. A rig that bound per ship would refuse a freshly minted
// code and look like a console bug.
const state = { pairs: 0, boundTo: new Map() };

const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
const wsAccept = (k) => createHash('sha1').update(k + WS_GUID).digest('base64');
function wsFrame(text) {
  const p = Buffer.from(text, 'utf8');
  let h;
  if (p.length < 126) h = Buffer.from([0x81, p.length]);
  else { h = Buffer.alloc(4); h[0] = 0x81; h[1] = 126; h.writeUInt16BE(p.length, 2); }
  return Buffer.concat([h, p]);
}

// A ship whose broker started BEFORE any NOSTROMO_CALLSIGN existed reports callsign:null
// — `broker/src/identity.rs::callsign()` reads the env at process start, so a .env written
// later is invisible to it. RIG_CALLSIGN='' reproduces that ship.
const CALLSIGN = process.env.RIG_CALLSIGN === '' ? null : (process.env.RIG_CALLSIGN || 'RIGSHIP');
// How old the Mission summary claims to be. The console's staleness rule is
// `fleet::derive_health`: older than three /tick cadences (30 min) is not `online`.
const SUMMARY_AGE_MS = Number(process.env.RIG_SUMMARY_AGE_MS || 0);

const identity = () => ({
  schema: 'nostromo.identity/1', instance_id: IID, login: 'rig', hostname: 'rig-host', callsign: CALLSIGN,
});
const roster = () => JSON.stringify({
  t: 'roster', broker: 'online', identity: identity(),
  summary: {
    generated_at: new Date(Date.now() - SUMMARY_AGE_MS).toISOString(),
    plan: { loaded: true, name: 'Rig', state: 'IN_FLIGHT' },
  },
  panes: [{ id: 'p-xo', label: 'xo', role: 'controller', ready: true, connected: true }],
});

const srv = createServer(
  { key: readFileSync(process.env.RIG_SHIP_KEY), cert: readFileSync(process.env.RIG_SHIP_CRT) },
  (req, res) => {
    const url = new URL(req.url, 'https://x');
    const json = (code, obj) => {
      const b = Buffer.from(JSON.stringify(obj));
      res.writeHead(code, { 'content-type': 'application/json', 'content-length': b.length });
      res.end(b);
    };
    if (url.pathname === '/healthz') return res.end('ok');
    if (url.pathname === '/api/identity') return json(200, identity());
    if (url.pathname === '/api/summary') return json(200, { schema: 'nostromo.harness-summary/1', generated_at: new Date(Date.now() - SUMMARY_AGE_MS).toISOString(), instance_id: IID, plan: { loaded: true, name: 'Rig', state: 'IN_FLIGHT' }, workers: [], attention: {}, recent: {} });
    if (url.pathname === '/api/panes') return json(200, { panes: [] });
    if (url.pathname === '/api/pairing/clients/active') return json(200, { clients: [] });
    if (url.pathname === '/pair' && req.method === 'POST') {
      let body = '';
      req.on('data', (d) => (body += d));
      return req.on('end', () => {
        let p = {}; try { p = JSON.parse(body || '{}'); } catch { /* keep {} */ }
        state.pairs++;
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
  },
);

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

// The ship's BROKER, on a separate PLAINTEXT loopback listener — measured: the real broker
// answers http on 127.0.0.1:891N and nothing on https, while the bridge is the TLS half.
// Serving the mint over TLS here would have made the printed curl fail for a reason the
// operator will never see. Only `/pairing/keys` is modelled (broker/src/routes.rs
// `pairing_mint`): bearer is the MINT token, body {scope,label,minted_via}, and it answers
// HTTP 200 even on failure with {ok:false}.
const broker = createHttpServer((req, res) => {
  const url = new URL(req.url, 'http://x');
  const json = (code, obj) => {
    const b = Buffer.from(JSON.stringify(obj));
    res.writeHead(code, { 'content-type': 'application/json', 'content-length': b.length });
    res.end(b);
  };
  if (url.pathname === '/healthz') return res.end('ok');
  if (url.pathname === '/pairing/keys' && req.method === 'POST') {
    const auth = String(req.headers.authorization || '');
    const want = `Bearer ${readFileSync(process.env.RIG_MINT_TOKEN, 'utf8').trim()}`;
    if (auth !== want) return json(401, { ok: false, error: 'unauthorized' });
    let body = '';
    req.on('data', (d) => (body += d));
    return req.on('end', () => {
      let p = {}; try { p = JSON.parse(body || '{}'); } catch { /* keep {} */ }
      if (!p.scope) return json(200, { ok: false, error: 'scope required' });
      const code = nk1.encodeDockingCode({
        v6: false, addr4: [127, 0, 0, 1], port: Number(process.env.RIG_SHIP_PORT),
        scopeHint: p.scope, pin: PIN, cred: Array.from(randomBytes(16)),
      });
      json(200, {
        ok: true, code, kid: `k_${randomBytes(8).toString('hex')}`,
        scope: p.scope, minted_via: p.minted_via === 'cli' ? 'cli' : 'term',
        fingerprint_phrase: 'rig rig rig rig rig',
      });
    });
  }
  json(404, { ok: false, error: 'not found' });
});
broker.listen(Number(process.env.RIG_BROKER_PORT), '127.0.0.1');

srv.listen(Number(process.env.RIG_SHIP_PORT), '127.0.0.1', () => {
  const mint = (pin) => nk1.encodeDockingCode({
    v6: false, addr4: [127, 0, 0, 1], port: Number(process.env.RIG_SHIP_PORT),
    scopeHint: 'control', pin, cred: Array.from(randomBytes(16)),
  });
  writeFileSync(process.env.RIG_CODE_A, mint(PIN), { mode: 0o600 });
  writeFileSync(process.env.RIG_CODE_B, mint(PIN), { mode: 0o600 });
  writeFileSync(process.env.RIG_CODE_C, mint(PIN), { mode: 0o600 });
  writeFileSync(process.env.RIG_CODE_BAD, mint(BAD_PIN), { mode: 0o600 });
  // A code whose EMBEDDED ENDPOINT points at a port nothing is listening on, but whose pin
  // is the ship's real one — the operator's "the ship advertises an address this console
  // cannot reach" case. The override must be able to rescue it.
  writeFileSync(
    process.env.RIG_CODE_UNREACHABLE,
    nk1.encodeDockingCode({
      v6: false, addr4: [127, 0, 0, 1], port: Number(process.env.RIG_DEAD_PORT),
      scopeHint: 'control', pin: PIN, cred: Array.from(randomBytes(16)),
    }),
    { mode: 0o600 },
  );
  process.stdout.write('ship-ready\n');
});
NODE
}

# ---- the systemd --user unit ------------------------------------------------
# Modelled on /etc/systemd/system/nostromo-flagbridge.service. Directives user scope cannot
# express are omitted and REPORTED, never silently skipped.
write_unit() {
  mkdir -p "$USER_UNIT_DIR"
  cat > "$USER_UNIT_DIR/$UNIT.service" <<UNITFILE
[Unit]
Description=NOSTROMO Flag Bridge console (RIG — throwaway, user scope)

[Service]
Type=simple
WorkingDirectory=$ROOT
EnvironmentFile=-$ROOT/home/env
ExecStart=$ROOT/install/nostromo-flagbridge
Restart=on-failure
RestartSec=3
MemoryMax=256M
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$ROOT/home
PrivateTmp=yes
UNITFILE
  systemctl --user daemon-reload
}

# Rewrite the rig unit with a DELIBERATELY harsher restart cadence than the live unit, so
# systemd's start-rate limiter is actually reachable (interval 10s / burst 5 means
# RestartSec=1 trips it; the live RestartSec=3 cannot). Direction F only.
harshen_unit_restart_sec() {
  sed -i 's/^RestartSec=3$/RestartSec=1/' "$USER_UNIT_DIR/$UNIT.service"
  systemctl --user daemon-reload
}

unit_mainpid() { systemctl --user show -p MainPID --value "$UNIT" 2>/dev/null | tr -d '[:space:]'; }
start_console() { systemctl --user start "$UNIT" >/dev/null 2>&1; }

# Compare the rig's user unit against the LIVE system unit, property by property, reading
# both from systemd. Hardcoding expected values was wrong twice over: it encoded my guess
# rather than the live shape (`RestartSec` reports empty for BOTH units — the exposed
# property is `RestartUSec`), and it could drift silently if the live unit ever changed.
# Read-only on the live unit; nothing here starts, stops or reconfigures it.
LIVE_UNIT="${RIG_LIVE_UNIT:-nostromo-flagbridge}"

report_unit_fidelity() {
  hdr "UNIT FIDELITY — the rig unit vs the LIVE unit, both read from systemd"
  local live_type
  live_type="$(systemctl show -p Type --value "$LIVE_UNIT" 2>/dev/null)"
  if [ -z "$live_type" ]; then
    c_bad "NOTHING TO CHECK: could not read the live unit '$LIVE_UNIT' — the comparison proved nothing"
    return 1
  fi

  # The behavioural directives the deploy path actually depends on.
  local key live rig mismatches=0
  for key in Type Restart RestartUSec NoNewPrivileges ProtectSystem ProtectHome \
             PrivateTmp MemoryMax ReadWritePaths; do
    live="$(systemctl show -p "$key" --value "$LIVE_UNIT" 2>/dev/null)"
    rig="$(systemctl --user show -p "$key" --value "$UNIT" 2>/dev/null)"
    case "$key" in
      # Paths differ by construction (the rig has its own dir); only presence is comparable.
      ReadWritePaths)
        if [ -n "$live" ] && [ -n "$rig" ]; then
          c_ok "$key: both units carve out a writable dir (live '$live' / rig '$rig')"
        else
          c_bad "$key: live '$live' vs rig '$rig' — the writable-path carve-out is not reproduced"
          mismatches=$((mismatches + 1))
        fi
        ;;
      *)
        if [ "$live" = "$rig" ]; then
          c_ok "$key=${rig:-<unset>} — identical to the live unit"
        else
          c_bad "$key: live '${live:-<unset>}' vs rig '${rig:-<unset>}' — NOT reproduced"
          mismatches=$((mismatches + 1))
        fi
        ;;
    esac
  done

  # Known-unreproducible in user scope. Named, with what each one leaves unproven.
  c_info "NOT reproducible in user scope, and therefore NOT proven by this rig:"
  c_info "  - User=$(systemctl show -p User --value "$LIVE_UNIT" 2>/dev/null) / Group= : a user unit always runs as the"
  c_info "    invoking user, so the console's separate-login isolation from flagxo, and any"
  c_info "    permission behaviour that depends on being uid 'flag', are untested here."
  c_info "  - After/Wants=network-online.target, WantedBy=multi-user.target : system-scope"
  c_info "    targets. Boot ordering and enable-on-boot are untested here."
  c_info "  (The gate's unit-identity check is NO LONGER on this list: since #392 the scope"
  c_info "   travels with the unit, so the rig names its own user unit and the gate asserts"
  c_info "   it directly.)"
  c_info "  - The live unit's WorkingDirectory=/home/reviewer and EnvironmentFile under"
  c_info "    /home/reviewer/.nostromo-flag-review are mirrored in shape but not in path or ownership."
  [ "$mismatches" -eq 0 ] && return 0
  return 1
}

wait_console() {
  for _ in $(seq 1 150); do
    [ "$(curl -sk -o /dev/null -w '%{http_code}' --max-time 2 "https://127.0.0.1:$CONSOLE_PORT/healthz" 2>/dev/null)" = "200" ] && return 0
    sleep 0.2
  done
  return 1
}

# NOTE: FB_ENDPOINT is deliberately EMPTY. The endpoint packed into the code is used, so
# the console prepends `https://` (it does that whenever a pin is present) and the pinned
# TLS path runs. The first version of this rig overrode it to plain http and never
# exercised that path at all.
dock_with_code() {
  local code_file="$1" ca="$ROOT/home/console-ca.crt" strict=0 extra_ca=""
  [ -r "$ca" ] && { strict=1; extra_ca="$ca"; }
  # stdout only — the deploy script had a real bug here (a node stderr warning corrupted
  # its JSON verdict); the rig must not paper over the same class in its own helper.
  FB_URL="https://127.0.0.1:$CONSOLE_PORT" FB_PASS="$PASS_PHRASE" \
  FB_NK1="$REPO/flagbridge/viewer/assets/nk1.mjs" FB_NICK="${RIG_NICKNAME_OVERRIDE-RIGSHIP}" FB_ENDPOINT="" \
  FB_TLS_STRICT="$strict" NODE_EXTRA_CA_CERTS="$extra_ca" NODE_NO_WARNINGS=1 \
    node "$ROOT/dock.mjs" < "$code_file" 2>/dev/null
}

# Reuse the deploy script's OWN dock helper, so the rig docks exactly the way it does.
write_dock_helper_for_rig() {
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
  # Under $HOME, NOT /tmp: the unit sets PrivateTmp=yes (a /tmp root would be invisible to
  # it) and ProtectHome=read-only + ReadWritePaths, which is only a faithful test of the
  # live shape if the console's dir really is under a protected home.
  ROOT="$(mktemp -d "$HOME/.cache/fbrig-XXXXXX")"
  UNIT="fbrig-$(basename "$ROOT")"
  mkdir -p "$ROOT/install" "$ROOT/built" "$ROOT/home" "$ROOT/snap"
  chmod 700 "$ROOT/home"
  cp "$OLD_BIN" "$ROOT/install/nostromo-flagbridge"
  cp "$NEW_BIN" "$ROOT/built/nostromo-flagbridge"
  chmod 755 "$ROOT/install/nostromo-flagbridge" "$ROOT/built/nostromo-flagbridge"

  SHIP_PORT="$(free_port)"
  CONSOLE_PORT="$(free_port)"
  # Allocated and then deliberately NOT listened on — the unreachable address.
  DEAD_PORT="$(free_port)"
  # The ship's broker: plaintext loopback, as the real one is.
  BROKER_PORT="$(free_port)"

  # Read by the unit's EnvironmentFile, as the live one does. TLS is deliberately ON: the
  # console serves its own generated identity over https.
  cat > "$ROOT/home/env" <<ENVFILE
FLAGBRIDGE_BIND=127.0.0.1:$CONSOLE_PORT
NOSTROMO_REVIEW_FLAGBRIDGE_DIR=$ROOT/home
FLAGBRIDGE_PASS=$PASS_PHRASE
FLAGBRIDGE_MCP_TOKEN=rig-mcp-token
FLAGBRIDGE_FLAGXO=0
FLAGBRIDGE_POLL_MS=800
ENVFILE
  chmod 600 "$ROOT/home/env"

  if ! openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
        -keyout "$ROOT/ship.key" -out "$ROOT/ship.crt" -days 2 \
        -subj "/CN=rig-ship" -addext "subjectAltName=IP:127.0.0.1" >/dev/null 2>&1; then
    c_bad "NOTHING TO CHECK: could not generate the rig ship's certificate"
    return 1
  fi
  SHIP_PIN_HEX="$(openssl x509 -in "$ROOT/ship.crt" -noout -pubkey \
    | openssl pkey -pubin -outform DER | sha256sum | awk '{print substr($1,1,24)}')"
  if [ "${#SHIP_PIN_HEX}" -ne 24 ]; then
    c_bad "NOTHING TO CHECK: could not derive the ship pin (got '${SHIP_PIN_HEX}')"
    return 1
  fi

  # The rig's own mint token — never the real ~/.observer-term-review/mint.token.
  printf 'rig-mint-token-%s\n' "$(basename "$ROOT")" > "$ROOT/mint.token"
  chmod 600 "$ROOT/mint.token"

  write_ship
  write_unit
  write_dock_helper_for_rig

  RIG_NK1="$REPO/flagbridge/viewer/assets/nk1.mjs" \
  RIG_SHIP_PORT="$SHIP_PORT" RIG_PIN_HEX="$SHIP_PIN_HEX" \
  RIG_SHIP_KEY="$ROOT/ship.key" RIG_SHIP_CRT="$ROOT/ship.crt" \
  RIG_CODE_A="$ROOT/code-a.txt" RIG_CODE_B="$ROOT/code-b.txt" RIG_CODE_BAD="$ROOT/code-bad.txt" \
  RIG_CODE_UNREACHABLE="$ROOT/code-unreachable.txt" RIG_DEAD_PORT="$DEAD_PORT" \
  RIG_CODE_C="$ROOT/code-c.txt" RIG_MINT_TOKEN="$ROOT/mint.token" \
  RIG_BROKER_PORT="$BROKER_PORT" \
  RIG_CALLSIGN="${RIG_CALLSIGN-RIGSHIP}" RIG_SUMMARY_AGE_MS="${RIG_SUMMARY_AGE_MS:-0}" \
    node "$ROOT/ship.mjs" > "$ROOT/ship.log" 2>&1 &
  SHIP_PID=$!
  for _ in $(seq 1 100); do grep -q ship-ready "$ROOT/ship.log" 2>/dev/null && break; sleep 0.1; done
  if [ "$(grep -c ship-ready "$ROOT/ship.log" 2>/dev/null)" -eq 0 ]; then
    c_bad "the rig's fake ship did not start: $(head -5 "$ROOT/ship.log" 2>/dev/null)"
    return 1
  fi
  return 0
}

deploy_env() {
  FLAGBRIDGE_URL="https://127.0.0.1:$CONSOLE_PORT" \
  FLAGBRIDGE_UNIT="$UNIT" \
  FLAGBRIDGE_INSTALLED="$ROOT/install/nostromo-flagbridge" \
  FLAGBRIDGE_BUILT="$ROOT/built/nostromo-flagbridge" \
  FLAGBRIDGE_PREV="$ROOT/install/nostromo-flagbridge.prev" \
  FLAGBRIDGE_HOME="$ROOT/home" \
  FLAGBRIDGE_PEERS="$ROOT/home/peers.json" \
  FLAGBRIDGE_PASS="$PASS_PHRASE" \
  FLAGBRIDGE_SNAPSHOT_DIR="$ROOT/snap" \
  FLAGBRIDGE_SUDO="" \
  FLAGBRIDGE_RESTART_CMD="systemctl --user restart $UNIT" \
  FLAGBRIDGE_MAINPID_CMD="systemctl --user show -p MainPID --value $UNIT" \
  FLAGBRIDGE_RESET_FAILED_CMD="systemctl --user reset-failed $UNIT" \
  FLAGBRIDGE_HEALTH_TIMEOUT=30 \
  FLAGBRIDGE_SHIP_BROKER="http://127.0.0.1:$BROKER_PORT" \
  FLAGBRIDGE_SHIP_MINT_TOKEN="$ROOT/mint.token" \
  FLAGBRIDGE_NICKNAME="${RIG_NICKNAME_OVERRIDE-RIGSHIP}" \
  FLAGBRIDGE_ENDPOINT="${RIG_ENDPOINT_OVERRIDE:-}" \
  FLAGBRIDGE_GATE_UNIT="$UNIT" \
  FLAGBRIDGE_SYSTEMCTL="systemctl --user" \
  "$@"
}

# One field off the first ship's card, or "" if unreadable. Python prints True/False for
# booleans and None for null, which the callers match on.
card_field() {
  local jar="$ROOT/jarcf"; rm -f "$jar"
  curl -sk -c "$jar" -X POST "https://127.0.0.1:$CONSOLE_PORT/login" \
    -H 'content-type: application/json' -d "{\"password\":\"$PASS_PHRASE\"}" >/dev/null 2>&1
  curl -sk -b "$jar" "https://127.0.0.1:$CONSOLE_PORT/api/fleet" 2>/dev/null \
    | python3 -c "
import json,sys
try:
    ships = json.load(sys.stdin).get('ships') or []
except Exception:
    ships = []
print('' if not ships else ('' if ships[0].get(sys.argv[1]) is None else ships[0][sys.argv[1]]))
" "$1" 2>/dev/null
}

# A real `redock` is only ever reached after a `deploy` that ran preflight, so the snapshot
# exists. Seed one the same way, or postflight will (correctly) refuse to verify a dock it
# has nothing to compare against — and the direction would be measuring that instead of what
# it exists to test. Preflight's own exit is ignored; only its snapshot matters here.
seed_preflight_snapshot() {
  FLAGBRIDGE_ALLOW_MISSING_PEERS=1 \
  FLAGBRIDGE_URL="https://127.0.0.1:$CONSOLE_PORT" FLAGBRIDGE_UNIT="$UNIT" \
  FLAGBRIDGE_SYSTEMCTL="systemctl --user" \
  FLAGBRIDGE_INSTALLED="$ROOT/install/nostromo-flagbridge" \
  FLAGBRIDGE_BUILT="$ROOT/built/nostromo-flagbridge" \
  FLAGBRIDGE_HOME="$ROOT/home" FLAGBRIDGE_PEERS="$ROOT/home/peers.json" \
  FLAGBRIDGE_PASS="$PASS_PHRASE" FLAGBRIDGE_SNAPSHOT_DIR="$ROOT/snap" \
    bash "$HERE/flagbridge-deploy-check.sh" preflight > "$ROOT/pre.log" 2>&1
  if [ ! -f "$ROOT/snap/preflight.json" ]; then
    c_bad "NOTHING TO CHECK: could not seed a preflight snapshot: $(tail -3 "$ROOT/pre.log")"
    return 1
  fi
  c_ok "premise: a preflight snapshot exists, as it would after a real deploy"
  return 0
}

fleet_count() {
  local jar="$ROOT/jarfc"; rm -f "$jar"
  curl -sk -c "$jar" -X POST "https://127.0.0.1:$CONSOLE_PORT/login" \
    -H 'content-type: application/json' -d "{\"password\":\"$PASS_PHRASE\"}" >/dev/null 2>&1
  curl -sk -b "$jar" "https://127.0.0.1:$CONSOLE_PORT/api/fleet" 2>/dev/null \
    | python3 -c "import json,sys;print(len(json.load(sys.stdin).get('ships',[])))" 2>/dev/null
}

assert_fixture_binaries() {
  # NB `grep -c`, never `grep -q`, on the right of a pipe: under `set -o pipefail` a
  # `grep -q` that MATCHES exits immediately, SIGPIPEs `strings`, and the pipeline reports
  # 141 — so a successful match reads as a failure. Same defect w2 fixed in #364.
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
  return 0
}

# Prove the console is genuinely under systemd, and genuinely on TLS. Without these the
# raised fidelity would be a claim rather than a measurement.
assert_raised_fidelity() {
  local pid plain tls
  pid="$(unit_mainpid)"
  if [ -z "$pid" ] || [ "$pid" = "0" ]; then
    c_bad "NOTHING TO CHECK: systemd reports no MainPID for $UNIT"
    return 1
  fi
  if [ "$(grep -cF "$UNIT.service" "/proc/$pid/cgroup" 2>/dev/null)" -ge 1 ]; then
    c_ok "the console runs INSIDE the systemd unit (pid $pid is in the $UNIT.service cgroup)"
  else
    c_bad "pid $pid is not in the unit's cgroup — this is not really running under systemd"
  fi
  plain="$(curl -s -o /dev/null -w '%{http_code}' --max-time 3 "http://127.0.0.1:$CONSOLE_PORT/healthz" 2>/dev/null)"
  tls="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 3 "https://127.0.0.1:$CONSOLE_PORT/healthz" 2>/dev/null)"
  if [ "$tls" = "200" ] && [ "$plain" != "200" ]; then
    c_ok "the console serves TLS (https 200, plain http '$plain') — not a plaintext stand-in"
  else
    c_bad "the console's TLS is not what it should be (https '$tls', plain http '$plain')"
  fi
  return 0
}

# ---- direction A ------------------------------------------------------------
rig_first_deploy() {
  hdr "A · FIRST DEPLOY — old memory-only binary, docked over pinned TLS, no store"
  setup_rig || return 1
  assert_fixture_binaries || return 1

  start_console
  if ! wait_console; then
    c_bad "the OLD console did not start under systemd: $(systemctl --user status "$UNIT" --no-pager 2>&1 | tail -5)"
    return 1
  fi
  c_ok "OLD console is up under systemd on https://127.0.0.1:$CONSOLE_PORT"
  assert_raised_fidelity || return 1

  local out
  out="$(dock_with_code "$ROOT/code-a.txt")"
  if [ "$(printf '%s' "$out" | grep -cF '"ok":true')" -eq 0 ]; then
    c_bad "could not dock the OLD console to the rig ship: $out"
    return 1
  fi
  c_ok "OLD console docked over PINNED TLS (https + wss, pin checked against the ship cert)"
  if [ "$(printf '%s' "$out" | grep -cF 'verified-against-console-ca')" -ge 1 ]; then
    c_ok "and the console's OWN certificate was verified against its CA, not merely accepted"
  else
    c_bad "the console's certificate was accepted UNVERIFIED — the strict TLS path did not run"
  fi
  sleep 2

  if [ -f "$ROOT/home/peers.json" ]; then
    c_bad "the OLD binary wrote a store — the fixture is wrong"
    return 1
  fi
  c_ok "no store on disk — exactly the state the live console is in"

  local rc
  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/deploy.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/deploy.log"

  if [ $rc -ne 0 ]; then
    c_bad "the deploy script FAILED (exit $rc)"
    return 1
  fi
  c_ok "deploy completed (exit 0)"
  # The gate's unit-identity check (#384) is scoped to SYSTEM units, and this rig's unit is
  # user-scope — so the rig hands it no unit name and the gate correctly declines to read a
  # same-named system unit that is NOT the subject. Assert that the skip happened FOR THAT
  # REASON, then cover the property the gate would have covered, directly.
  # Since #392 the gate can be told WHICH systemctl reaches the subject, so the rig now
  # names its own user unit instead of passing an empty name to make the check stand down.
  # That closes a limit this rig previously had to declare: the gate's unit-identity check
  # is now exercised here rather than running for the first time on the operator's box.
  [ "$(grep -c "unit '$UNIT' is active under 'systemctl --user'" "$ROOT/deploy.log")" -ge 1 ] \
    && c_ok "the GATE identified and asserted the rig's own unit (user scope, via #392)" \
    || c_bad "the gate did not assert the rig's unit — check FLAGBRIDGE_SYSTEMCTL plumbing"
  [ "$(grep -c 'unit check NOT APPLICABLE' "$ROOT/deploy.log")" -eq 0 ] \
    && c_ok "and it did NOT fall back to skipping the check" \
    || c_bad "the gate skipped the unit check even though a unit and scope were named"

  local isha bsha mode n
  isha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  bsha="$(sha256sum "$ROOT/built/nostromo-flagbridge" | awk '{print $1}')"
  [ "$isha" = "$bsha" ] && c_ok "the NEW binary is installed" || c_bad "installed binary != built binary"
  [ -f "$ROOT/install/nostromo-flagbridge.prev" ] \
    && c_ok "the rollback copy exists" || c_bad "no rollback copy was kept"

  if [ ! -f "$ROOT/home/peers.json" ]; then
    c_bad "no peers.json — the dock would NOT survive the next restart"
    return 1
  fi
  mode="$(stat -c '%a' "$ROOT/home/peers.json")"
  [ "$mode" = "600" ] && c_ok "peers.json is 0600" || c_bad "peers.json is mode $mode"
  n="$(python3 -c "import json,sys;print(len(json.load(open(sys.argv[1]))['peers']))" "$ROOT/home/peers.json")"
  [ "${n:-0}" -ge 1 ] && c_ok "peers.json records $n dock(s)" || c_bad "peers.json records no docks"

  # OP-11 (#389): the store now refuses records with no instance_id on the way IN and on
  # the way OUT. A first deploy is precisely when a record is created, so if that guard
  # ever fired against a legitimate mid-dock state this is where it would show. Two checks,
  # because a right-looking count would not prove the guard stayed quiet.
  local bound_ids pruned console_lines
  bound_ids="$(python3 -c "
import json,sys
peers = json.load(open(sys.argv[1]))['peers']
print(sum(1 for p in peers if str(p.get('instance_id','')).strip()))
" "$ROOT/home/peers.json" 2>/dev/null)"
  [ "${bound_ids:-0}" = "${n:-0}" ] \
    && c_ok "every persisted record carries a real instance_id — the ghost guard has nothing to prune" \
    || c_bad "OP-11: $((n - bound_ids)) persisted record(s) have NO instance_id — a ghost reached the store"
  # NON-VACUITY FIRST. "zero prunes" is only meaningful if the console's log is actually
  # reaching this journal — otherwise the grep finds nothing because there is nothing to
  # find, and the check passes by being blind. The binary's default filter is
  # `flagbridge=info`, so a started console always logs this line.
  local console_lines
  console_lines="$(journalctl --user -u "$UNIT" --no-pager 2>/dev/null | grep -c 'docked-ship records loaded')"
  if [ "${console_lines:-0}" -eq 0 ]; then
    c_bad "NOTHING TO CHECK: the console's log is not in this unit's journal, so 'no ghost was pruned' would prove nothing"
  else
    pruned="$(journalctl --user -u "$UNIT" --no-pager 2>/dev/null | grep -c 'pruned ghost dock record')"
    if [ "${pruned:-0}" -eq 0 ]; then
      c_ok "the store never pruned a record during the deploy — the OP-11 guard did not fire on a legitimate dock (journal has $console_lines console start line(s), so this is a real zero)"
    else
      c_bad "OP-11: the store pruned ${pruned} record(s) DURING a normal first deploy — the guard is firing against a legitimate mid-dock state"
    fi
  fi
  [ -f "$ROOT/home/client-id" ] \
    && c_ok "the console's durable identity was written" || c_bad "no client-id file — restores would be refused (#366)"

  # The point of the whole exercise: ANOTHER systemd restart must now keep the dock.
  systemctl --user restart "$UNIT"
  if ! wait_console; then
    c_bad "the console did not come back from the proving restart"
    return 1
  fi
  sleep 3
  local after; after="$(fleet_count)"
  if [ -z "$after" ]; then
    c_bad "NOTHING TO CHECK: could not read /api/fleet after the proving restart"
    return 1
  fi
  if [ "$after" -ge 1 ]; then
    c_ok "PROVING RESTART (systemctl --user restart): the ship is STILL docked ($after ship)"
  else
    c_bad "PROVING RESTART: the fleet is empty again — the dock did not survive"
  fi
  report_unit_fidelity
  return 0
}

# ---- direction B ------------------------------------------------------------
rig_refuses() {
  hdr "B · NOT A FIRST DEPLOY — a store already exists, so it must refuse"
  setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1

  printf '{"schema":1,"peers":[]}\n' > "$ROOT/home/peers.json"
  chmod 600 "$ROOT/home/peers.json"
  local before_sha after_sha rc
  before_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"

  deploy_env bash "$DEPLOY" deploy < /dev/null > "$ROOT/refuse.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/refuse.log"

  [ $rc -ne 0 ] && c_ok "the script refused (exit $rc)" || c_bad "the script RAN — it must refuse when a store exists"
  [ "$(grep -c "STORE-EXISTS" "$ROOT/refuse.log")" -ge 1 ] \
    && c_ok "it named the reason: STORE-EXISTS" || c_bad "it did not name STORE-EXISTS as the reason"

  after_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  [ "$before_sha" = "$after_sha" ] \
    && c_ok "the installed binary is untouched" || c_bad "the refusing run REPLACED the installed binary"
  [ ! -f "$ROOT/install/nostromo-flagbridge.prev" ] \
    && c_ok "no rollback copy was made — nothing was attempted" || c_bad "it began installing before refusing"
  return 0
}

# ---- direction C ------------------------------------------------------------
rig_interrupted() {
  hdr "C · INTERRUPTED — a previous run died between install and restart"
  setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2

  # A real run reaches this state only by getting through preflight first, so the snapshot
  # exists — skipping that would make postflight fail for a reason the real sequence never
  # produces.
  FLAGBRIDGE_ALLOW_MISSING_PEERS=1 \
  FLAGBRIDGE_URL="https://127.0.0.1:$CONSOLE_PORT" FLAGBRIDGE_UNIT="$UNIT" \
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

  # Write-beside-then-rename, NOT `cp` over the target: copying onto a RUNNING executable
  # fails with ETXTBSY. That is exactly why the deploy script installs this way — the
  # atomicity is not only crash-safety, it is the only form that can succeed at all.
  cp "$ROOT/install/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.prev"
  cp "$ROOT/built/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.new"
  chmod 755 "$ROOT/install/nostromo-flagbridge.new"
  mv -f "$ROOT/install/nostromo-flagbridge.new" "$ROOT/install/nostromo-flagbridge"

  local pid exe st rc
  pid="$(unit_mainpid)"
  exe="$(readlink "/proc/$pid/exe" 2>/dev/null)"
  if [ -z "$exe" ]; then
    c_bad "NOTHING TO CHECK: could not read the unit's /proc exe — the premise is unproven"
    return 1
  fi
  case "$exe" in
    *"(deleted)") c_ok "premise: the systemd-managed console is on a REPLACED (deleted) binary";;
    *) c_bad "NOTHING TO CHECK: /proc exe is '$exe', not deleted — the abort was not reproduced"; return 1;;
  esac

  st="$(deploy_env bash "$DEPLOY" state 2>&1 | head -1)"
  [ "$st" = "INSTALLED-NOT-RESTARTED" ] \
    && c_ok "the script detects the interrupted state instead of compounding it" \
    || c_bad "expected INSTALLED-NOT-RESTARTED, got '$st'"

  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/resume.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/resume.log" | tail -25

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

# ---- direction D ------------------------------------------------------------
rig_rollback() {
  hdr "D · BAD BINARY — the new console does not come back, so it must roll back"
  setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2
  local before_fleet after_fleet old_sha now_sha rc
  before_fleet="$(fleet_count)"
  [ "${before_fleet:-0}" -ge 1 ] && c_ok "premise: the OLD console is up and docked ($before_fleet ship)" \
    || { c_bad "NOTHING TO CHECK: the console was not docked before the bad deploy"; return 1; }

  # A "new build" that passes the gate's static check but dies on exec. It must still carry
  # the peers.json marker, or preflight would refuse it for the wrong reason and the
  # rollback path would never be reached.
  printf '#!/bin/sh\n# peers.json — this build is deliberately broken for the rig\nexit 1\n' \
    > "$ROOT/built/nostromo-flagbridge"
  chmod 755 "$ROOT/built/nostromo-flagbridge"
  touch "$ROOT/built/nostromo-flagbridge"

  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/rollback.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/rollback.log" | tail -26

  [ $rc -ne 0 ] && c_ok "the deploy reported failure (exit $rc) rather than claiming success" \
                || c_bad "the deploy reported SUCCESS with a binary that cannot start"
  [ "$(grep -c 'AUTO-ROLLBACK' "$ROOT/rollback.log")" -ge 1 ] \
    && c_ok "it rolled back automatically" || c_bad "no auto-rollback was attempted"

  if ! wait_console; then
    c_bad "the console is DOWN after the rollback — the worst possible outcome"
    c_info "unit: $(systemctl --user is-active "$UNIT" 2>&1) / result=$(systemctl --user show -p Result --value "$UNIT" 2>&1)"
    c_info "$(systemctl --user status "$UNIT" --no-pager 2>&1 | tail -6)"
    return 1
  fi
  c_ok "the console is answering again after the rollback"

  old_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge.prev" | awk '{print $1}')"
  now_sha="$(sha256sum "$ROOT/install/nostromo-flagbridge" | awk '{print $1}')"
  [ "$old_sha" = "$now_sha" ] && c_ok "the PREVIOUS binary is installed again" \
                             || c_bad "the broken binary is still installed"

  after_fleet="$(fleet_count)"
  if [ -z "$after_fleet" ]; then
    c_bad "NOTHING TO CHECK: could not read the fleet after the rollback"
    return 1
  fi
  # The dock is GONE, and that is correct rather than a defect: the restart already
  # destroyed it, and the binary we rolled back TO is the memory-only one with no store to
  # restore from. Asserting the comfortable outcome would ship a script that tells the
  # operator at 1am that nothing was lost, when their fleet is empty.
  [ "$after_fleet" -eq 0 ] \
    && c_ok "the fleet is empty after the rollback — expected: the old binary cannot restore a dock" \
    || c_bad "unexpected: the fleet has $after_fleet ship(s) after rolling back to a memory-only binary"
  [ "$(grep -c 'DOCK is NOT restored' "$ROOT/rollback.log")" -ge 1 ] \
    && c_ok "and the script SAYS so, instead of implying the rollback saved the dock" \
    || c_bad "the script did not warn that the dock is gone despite the rollback"
  return 0
}

# ---- direction E ------------------------------------------------------------
rig_wrong_pin() {
  hdr "E · WRONG PIN — a code whose pin does not match the ship's cert must be refused"
  setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }

  # Positive control FIRST: without it, a refusal below could just mean the rig's TLS is
  # broken for everyone, and the check would prove nothing.
  local good bad
  good="$(dock_with_code "$ROOT/code-a.txt")"
  if [ "$(printf '%s' "$good" | grep -cF '"ok":true')" -eq 0 ]; then
    c_bad "NOTHING TO CHECK: even the CORRECT pin failed to dock — the rig's TLS is broken: $good"
    return 1
  fi
  c_ok "positive control: the code carrying the ship's real pin docks"

  bad="$(dock_with_code "$ROOT/code-bad.txt")"
  if [ "$(printf '%s' "$bad" | grep -cF '"ok":true')" -ge 1 ]; then
    c_bad "a code with a WRONG pin was ACCEPTED — the pin is not being verified"
    return 1
  fi
  c_ok "a code with a wrong pin is REFUSED — the pinned-TLS check really runs"
  c_info "console said: $(printf '%s' "$bad" | head -c 220)"
  return 0
}

# ---- direction F: rollback out of a LATCHED systemd failure --------------------
rig_rate_limited_rollback() {
  hdr "F · RATE-LIMITED UNIT — the rollback must recover a unit systemd has given up on"
  setup_rig || return 1
  # The live unit's RestartSec=3 yields 4 starts per 10s window against a burst of 5, so
  # its limiter is NOT reachable. This direction deliberately diverges from live to prove
  # the rollback's reset-failed covers the case anyway.
  harshen_unit_restart_sec
  c_info "this unit uses RestartSec=1 (live uses 3) purely to make the limiter reachable"

  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2

  printf '#!/bin/sh\n# peers.json — deliberately broken\nexit 1\n' > "$ROOT/built/nostromo-flagbridge"
  chmod 755 "$ROOT/built/nostromo-flagbridge"
  touch "$ROOT/built/nostromo-flagbridge"

  local rc
  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/ratelimit.log" 2>&1
  rc=$?

  # PREMISE, from the JOURNAL rather than from the unit's CURRENT state: by the time the
  # run returns, the rollback has already cleared the failure, so `show -p Result` reads
  # 'success' and would silently turn this into a duplicate of direction D. The journal
  # still holds what systemd actually did.
  local latched
  latched="$(journalctl --user -u "$UNIT" --no-pager 2>/dev/null \
             | grep -ciE 'start request repeated too quickly|Start request repeated|start-limit-hit')"
  if [ "${latched:-0}" -eq 0 ]; then
    c_bad "NOTHING TO CHECK: systemd never rate-limited the unit, so this direction proves nothing beyond D"
    c_info "journal tail: $(journalctl --user -u "$UNIT" --no-pager -n 4 2>/dev/null | tail -3 | tr '\n' ' ')"
    return 1
  fi
  c_ok "premise: systemd DID give up on the unit ($latched rate-limit entries in its journal)"
  c_info "NOTE: this direction proves the ROLLBACK recovers a rate-limited unit. It does NOT"
  c_info "prove the deploy script's reset-failed is required — removing that line by mutation"
  c_info "leaves this direction GREEN, because systemctl restart clears the limit by itself."

  [ $rc -ne 0 ] && c_ok "the deploy reported failure rather than claiming success" \
                || c_bad "the deploy claimed success with a binary that cannot start"
  [ "$(grep -c 'AUTO-ROLLBACK' "$ROOT/ratelimit.log")" -ge 1 ] \
    && c_ok "it attempted the auto-rollback" || c_bad "no auto-rollback was attempted"

  if ! wait_console; then
    c_bad "the console is DOWN — the rollback did not recover a unit systemd had given up on"
    c_info "unit: $(systemctl --user is-active "$UNIT" 2>&1) result=$(systemctl --user show -p Result --value "$UNIT" 2>&1)"
    return 1
  fi
  c_ok "the console is answering again — the rollback recovered the unit"
  [ "$(grep -c 'rolled back: the console is answering again' "$ROOT/ratelimit.log")" -ge 1 ] \
    && c_ok "and the script reported the rollback as successful" \
    || c_bad "the script did not report a successful rollback"
  return 0
}

# ---- direction G: the code names an address this console cannot reach -----------
rig_unreachable_endpoint() {
  hdr "G · UNREACHABLE ENDPOINT — the code's address is not reachable from this console"
  setup_rig || return 1

  # Put the console in the state a re-dock is valid from: NEW binary installed and running,
  # no store yet (RESTARTED-NOT-REDOCKED).
  cp "$ROOT/built/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.new"
  chmod 755 "$ROOT/install/nostromo-flagbridge.new"
  mv -f "$ROOT/install/nostromo-flagbridge.new" "$ROOT/install/nostromo-flagbridge"
  start_console
  wait_console || { c_bad "console did not start"; return 1; }

  seed_preflight_snapshot || return 1

  local st; st="$(deploy_env bash "$DEPLOY" state 2>&1 | head -1)"
  [ "$st" = "RESTARTED-NOT-REDOCKED" ] \
    && c_ok "premise: the console is in the state a re-dock runs from ($st)" \
    || { c_bad "NOTHING TO CHECK: expected RESTARTED-NOT-REDOCKED, got '$st'"; return 1; }

  # PREMISE: nothing is actually listening on the address baked into this code.
  if timeout 2 bash -c "cat < /dev/null > /dev/tcp/127.0.0.1/$DEAD_PORT" 2>/dev/null; then
    c_bad "NOTHING TO CHECK: something IS listening on 127.0.0.1:$DEAD_PORT — the address is not unreachable"
    return 1
  fi
  c_ok "premise: nothing is listening on 127.0.0.1:$DEAD_PORT (the address inside the code)"

  local rc
  deploy_env bash "$DEPLOY" redock < "$ROOT/code-unreachable.txt" > "$ROOT/unreach.log" 2>&1
  rc=$?
  sed 's/^/    │ /' "$ROOT/unreach.log" | tail -30

  [ $rc -ne 0 ] && c_ok "the re-dock failed rather than hanging or claiming success" \
                || c_bad "the re-dock reported SUCCESS against an address nothing answers"

  # The whole point: the failure has to EXPLAIN ITSELF. Four things the operator needs.
  [ "$(grep -c "cannot reach 127.0.0.1:$DEAD_PORT" "$ROOT/unreach.log")" -ge 1 ] \
    && c_ok "it names the address it tried" || c_bad "it does not name the address it tried"
  [ "$(grep -c 'baked INTO the Docking Code' "$ROOT/unreach.log")" -ge 1 ] \
    && c_ok "it says the address came from the Docking Code, not from the operator" \
    || c_bad "it does not explain where the address came from"
  [ "$(grep -c 'FLAGBRIDGE_ENDPOINT=' "$ROOT/unreach.log")" -ge 1 ] \
    && c_ok "it names the override, with a runnable line" || c_bad "it does not name the override"
  [ "$(grep -c 'Probe: TCP connect' "$ROOT/unreach.log")" -ge 1 ] \
    && c_ok "it reports an actual probe of the address, not just the console's error string" \
    || c_bad "it does not report a probe result"

  # AND THE OVERRIDE MUST ACTUALLY WORK. Naming a fix that does not fix it would be worse
  # than saying nothing.
  RIG_ENDPOINT_OVERRIDE="127.0.0.1:$SHIP_PORT" \
    deploy_env bash "$DEPLOY" redock < "$ROOT/code-unreachable.txt" > "$ROOT/override.log" 2>&1
  rc=$?
  if [ $rc -ne 0 ]; then
    c_bad "the override the message recommends does NOT work (exit $rc)"
    c_info "$(grep -E '^  .?\[?[0-9;]*m?FAIL' "$ROOT/override.log" | sed 's/\x1b\[[0-9;]*m//g' | head -3)"
    c_info "$(sed 's/\x1b\[[0-9;]*m//g' "$ROOT/override.log" | tail -6)"
    return 1
  fi
  c_ok "the recommended override works: the SAME code docks once the address is corrected"
  [ "$(grep -c 're-docked:' "$ROOT/override.log")" -ge 1 ] \
    && c_ok "and the ship is docked (the code's credential and pin were still used)" \
    || c_bad "the override run reported no dock"
  [ -f "$ROOT/home/peers.json" ] \
    && c_ok "the dock is durable — peers.json written" || c_bad "no store after the override dock"
  return 0
}

# ---- direction H: what the deploy fixes about IDENTITY, and what it does not -----
# The operator is about to be told what their wall will look like afterwards. That
# expectation should come from a test, not from prose — it has already been asserted wrongly
# twice. `identified = label.is_some() && (roster||summary)` and `label = callsign || nickname`
# (server.rs), while a ship's callsign is read from NOSTROMO_CALLSIGN at BROKER START
# (broker/src/identity.rs::callsign) — so a broker that started before its .env gained a
# callsign reports callsign:null, and no console deploy can change that.
rig_identity_after_deploy() {
  hdr "H · IDENTITY — a ship with no callsign still reads UNIDENTIFIED after the deploy"
  RIG_CALLSIGN='' setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }

  # Dock with NO nickname, exactly as the operator's ship is docked today.
  RIG_NICKNAME_OVERRIDE='' dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 2
  local before_ident before_label
  before_ident="$(card_field identified)"; before_label="$(card_field label)"
  [ "$before_ident" = "False" ] \
    && c_ok "premise (pre-deploy): the ship reads identified=false, label=${before_label:-null}" \
    || { c_bad "NOTHING TO CHECK: the ship was already identified before the deploy (identified=$before_ident) — this is not the operator's case"; return 1; }

  local rc
  RIG_NICKNAME_OVERRIDE='' deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/ident.log" 2>&1
  rc=$?
  [ $rc -eq 0 ] && c_ok "the deploy completed" || { c_bad "the deploy FAILED (exit $rc)"; sed 's/^/    │ /' "$ROOT/ident.log" | tail -12; return 1; }

  # THE POINT. A real restart happened; the ship is still unlabelled.
  local after_ident after_label
  after_ident="$(card_field identified)"; after_label="$(card_field label)"
  [ "$after_ident" = "False" ] \
    && c_ok "AFTER the deploy it STILL reads identified=false — the restart does not fix this" \
    || c_bad "expected identified=false after the deploy, got '$after_ident' (label='$after_label')"
  [ -z "$after_label" ] || [ "$after_label" = "None" ] \
    && c_ok "and its label is still empty — the wall will show UNIDENTIFIED" \
    || c_bad "unexpected label after the deploy: '$after_label'"

  # AND THE WORKAROUND, so the operator is told something they can act on: the console
  # shows `callsign OR nickname`, so docking WITH a nickname labels it console-side even
  # though the ship still reports callsign:null.
  RIG_NICKNAME_OVERRIDE='RIPLEY' deploy_env bash "$DEPLOY" redock < "$ROOT/code-c.txt" > "$ROOT/nick.log" 2>&1
  rc=$?
  [ $rc -eq 0 ] || { c_bad "the nickname re-dock FAILED (exit $rc)"; sed 's/^/    │ /' "$ROOT/nick.log" | tail -12; return 1; }
  sleep 2
  local nick_ident nick_label
  nick_ident="$(card_field identified)"; nick_label="$(card_field label)"
  { [ "$nick_ident" = "True" ] && [ "$nick_label" = "RIPLEY" ]; } \
    && c_ok "docking WITH a nickname labels it console-side: identified=true, label=RIPLEY" \
    || c_bad "the nickname workaround did not take (identified=$nick_ident label=$nick_label)"

  # …and be precise about what the nickname does NOT do. The Fleet Inbox is refused
  # SHIP-side (broker/src/questions.rs: an empty callsign returns `callsign-required`), so
  # no console-side label can make questions flow. Only restarting the ship's broker with
  # NOSTROMO_CALLSIGN set does that.
  local ship_callsign; ship_callsign="$(card_field callsign)"
  { [ -z "$ship_callsign" ] || [ "$ship_callsign" = "None" ]; } \
    && c_ok "the SHIP still reports callsign:null — the nickname is console-side only, so ask_operator stays refused" \
    || c_bad "expected the ship's callsign to still be null, got '$ship_callsign'"
  return 0
}

# ---- direction I: the staleness fix, proven ACROSS the restart -------------------
rig_staleness_across_restart() {
  hdr "I · STALENESS — a 254-minute-old summary: online BEFORE, degraded AFTER"
  # 254 minutes is the operator's own number, not a round one chosen to pass.
  RIG_SUMMARY_AGE_MS=$((254 * 60 * 1000)) setup_rig || return 1
  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  dock_with_code "$ROOT/code-a.txt" >/dev/null 2>&1
  sleep 3

  # BEFORE: the installed (pre-#365) binary latches `online` at dock and nothing contradicts
  # it, so a ship silent for four hours still reads healthy. That IS the reported symptom.
  local before_health before_age
  before_health="$(card_field health)"; before_age="$(card_field summary_age_ms)"
  [ "$before_health" = "online" ] \
    && c_ok "premise (old binary): a ${before_age}ms-stale ship reads '$before_health' — the reported symptom, reproduced" \
    || { c_bad "NOTHING TO CHECK: the old binary already reads '$before_health', so there is no transition to prove"; return 1; }
  [ "${before_age:-0}" -gt $((240 * 60 * 1000)) ] \
    && c_ok "and the summary really is over four hours old (${before_age}ms)" \
    || c_bad "NOTHING TO CHECK: summary_age_ms is ${before_age:-unset} — the ship is not actually stale"

  local rc
  deploy_env bash "$DEPLOY" deploy < "$ROOT/code-b.txt" > "$ROOT/stale.log" 2>&1
  rc=$?
  [ $rc -eq 0 ] && c_ok "the deploy completed" || { c_bad "the deploy FAILED (exit $rc)"; sed 's/^/    │ /' "$ROOT/stale.log" | tail -12; return 1; }
  sleep 3

  # AFTER: derived from evidence, so silence can no longer be presented as health.
  local after_health after_stale after_reason
  after_health="$(card_field health)"; after_stale="$(card_field stale)"; after_reason="$(card_field link_reason)"
  [ "$after_health" = "degraded" ] \
    && c_ok "AFTER the deploy the SAME ship reads 'degraded' — the transition the deploy buys" \
    || c_bad "expected 'degraded' after the deploy, got '$after_health'"
  [ "$after_stale" = "True" ] && c_ok "and it is flagged stale" || c_bad "stale=$after_stale after the deploy"
  case "$after_reason" in
    *"has not reported"*) c_ok "with a plain-English reason: $(printf '%s' "$after_reason" | head -c 90)";;
    *) c_bad "the reason does not explain the staleness: '$after_reason'";;
  esac
  return 0
}

# ---- direction J: the mint command the script PRINTS, executed verbatim ----------
rig_printed_mint_runs() {
  hdr "J · MINT — the curl this script prints is run verbatim against a broker-shaped route"
  setup_rig || return 1
  # `redock` only runs from a post-restart state, so put the console there (new binary
  # installed and running, no store) — the point the operator reaches the mint step from.
  cp "$ROOT/built/nostromo-flagbridge" "$ROOT/install/nostromo-flagbridge.new"
  chmod 755 "$ROOT/install/nostromo-flagbridge.new"
  mv -f "$ROOT/install/nostromo-flagbridge.new" "$ROOT/install/nostromo-flagbridge"
  start_console
  wait_console || { c_bad "console did not start"; return 1; }
  local st; st="$(deploy_env bash "$DEPLOY" state 2>&1 | head -1)"
  [ "$st" = "RESTARTED-NOT-REDOCKED" ] \
    && c_ok "premise: the console is at the point the operator mints a code from ($st)" \
    || { c_bad "NOTHING TO CHECK: expected RESTARTED-NOT-REDOCKED, got '$st'"; return 1; }
  seed_preflight_snapshot || return 1

  # Take the command out of the script's OWN output, so a typo in the printed instruction
  # is caught rather than a hand-written equivalent passing in its place.
  local block cmd
  block="$(deploy_env bash "$DEPLOY" redock < /dev/null 2>&1 | sed 's/\x1b\[[0-9;]*m//g')"
  # Anchor on the curl itself and follow its line continuations, NOT on a specific flag.
  # Anchoring on "-X POST" made a changed flag read as "command not found in the output"
  # instead of as the printed command failing — caught, but for the wrong reason, and a
  # legitimate reformat would have produced the same misleading result.
  cmd="$(printf '%s\n' "$block" | awk '/^[[:space:]]*curl[[:space:]]/{f=1} f{sub(/^[[:space:]]+/,""); print; if ($0 !~ /\\$/) exit}')"
  if [ -z "$cmd" ]; then
    c_bad "NOTHING TO CHECK: could not find the mint command in the script's output"
    return 1
  fi
  c_ok "extracted the printed mint command from the script's own output"
  printf '%s\n' "$cmd" | sed 's/^/        │ /'

  local out
  out="$(eval "$cmd" 2>&1)"
  if [ "$(printf '%s' "$out" | grep -cF '"ok":true')" -eq 0 ]; then
    c_bad "the printed command did NOT mint a code: $(printf '%s' "$out" | head -c 220)"
    return 1
  fi
  c_ok "the printed command ran verbatim and minted a code"

  local code
  code="$(printf '%s' "$out" | python3 -c "import json,sys;print(json.load(sys.stdin).get('code',''))" 2>/dev/null)"
  if [ -z "$code" ]; then
    c_bad "NOTHING TO CHECK: the mint reply carried no 'code' field"
    return 1
  fi
  case "$code" in nk1*) c_ok "the minted code has the nk1 shape";; *) c_bad "the code is not nk1-shaped: ${code:0:12}";; esac

  # And it must be a code the console will actually take.
  printf '%s' "$code" | deploy_env bash "$DEPLOY" redock > "$ROOT/mintdock.log" 2>&1
  local rc=$?
  [ $rc -eq 0 ] \
    && c_ok "and the console docked with the code that command produced" \
    || { c_bad "the console refused the minted code (exit $rc)"; sed 's/^/    │ /' "$ROOT/mintdock.log" | tail -10; return 1; }
  # ---- the printed NOTES are guidance the operator acts on; test them too ----------
  # The command itself now runs. The three claims printed beside it did not, and an
  # operator following a wrong note at 1am has no way to check it.

  # (1) "it is the MINT token, not the broker bearer; the broker bearer is refused 401"
  local url tok wrong_code
  url="$(printf '%s' "$cmd" | grep -oE 'https?://[^ ]+/pairing/keys' | head -1)"
  if [ -z "$url" ]; then
    c_bad "NOTHING TO CHECK: could not recover the mint URL from the printed command"
    return 1
  fi
  wrong_code="$(curl -sS -o /dev/null -w '%{http_code}' -X POST "$url" \
      -H "Authorization: invalid" \
      -H 'content-type: application/json' \
      -d '{"scope":"control","label":"flag-console","minted_via":"cli"}' 2>/dev/null)"
  [ "$wrong_code" = "401" ] \
    && c_ok "printed note holds: a bearer that is not the mint token is refused 401" \
    || c_bad "printed note is WRONG: a non-mint bearer returned '$wrong_code', not 401"

  # (2) "the broker answers HTTP 200 even when it FAILS, so check for ok:true"
  local fail_body fail_code
  fail_code="$(curl -sS -o "$ROOT/mintfail.json" -w '%{http_code}' -X POST "$url" \
      -H "Authorization: Bearer $(cat "$ROOT/mint.token")" \
      -H 'content-type: application/json' -d '{}' 2>/dev/null)"
  fail_body="$(cat "$ROOT/mintfail.json" 2>/dev/null)"
  if [ "$fail_code" = "200" ] && [ "$(printf '%s' "$fail_body" | grep -cF '"ok":false')" -ge 1 ]; then
    c_ok "printed note holds: a FAILED mint still answers HTTP 200 with ok:false — so 'check for ok:true' is the right advice"
  else
    c_bad "printed note is WRONG: a failed mint returned HTTP '$fail_code' body '$(printf '%s' "$fail_body" | head -c 80)'"
  fi

  # (3) "the command above carries no secret" — it must reference the token FILE, never
  #     inline a value. A printed command that embedded the token would leak it into
  #     scrollback, shell history and any paste.
  if [ "$(printf '%s' "$cmd" | grep -cE '\$\(cat [^)]*mint[^)]*\)')" -ge 1 ]; then
    c_ok "printed note holds: the command reads the token from a file, never inlines it"
  else
    c_bad "printed note is WRONG: the command does not read the token from a file"
  fi
  tok="$(cat "$ROOT/mint.token")"
  [ "$(printf '%s' "$cmd" | grep -cF "$tok")" -eq 0 ] \
    && c_ok "and the token VALUE does not appear in the printed command" \
    || c_bad "the printed command contains the token value — it would leak into scrollback"

  c_info "LIMIT: this proves the printed command and its notes against a route MODELLED on"
  c_info "broker/src/routes.rs::pairing_mint (mint-token bearer, {scope,label,minted_via},"
  c_info "HTTP 200 with ok:false on failure). It is broker-SHAPED, not a broker — only the"
  c_info "operator's own ship can prove it against the real one."
  return 0
}

case "${1:-all}" in
  first-deploy) rig_first_deploy;;
  refuses)      rig_refuses;;
  interrupted)  rig_interrupted;;
  rollback)     rig_rollback;;
  wrong-pin)    rig_wrong_pin;;
  rate-limited) rig_rate_limited_rollback;;
  unreachable)  rig_unreachable_endpoint;;
  identity)     rig_identity_after_deploy;;
  staleness)    rig_staleness_across_restart;;
  printed-mint) rig_printed_mint_runs;;
  all)
    rig_first_deploy; reset_between_directions
    rig_refuses;      reset_between_directions
    rig_interrupted;  reset_between_directions
    rig_rollback;     reset_between_directions
    rig_wrong_pin;    reset_between_directions
    rig_rate_limited_rollback; reset_between_directions
    rig_unreachable_endpoint;  reset_between_directions
    rig_identity_after_deploy; reset_between_directions
    rig_staleness_across_restart; reset_between_directions
    rig_printed_mint_runs;;
  *) echo "usage: $0 [all|first-deploy|refuses|interrupted|rollback|wrong-pin|rate-limited|unreachable|identity|staleness|printed-mint]"; exit 2;;
esac

printf '\n---- rig: %d passed, %d failed ----\n' "$PASS_COUNT" "$FAIL_COUNT"
if [ "$FAIL_COUNT" -gt 0 ]; then
  printf 'FAILURES:\n'
  for f in "${FAILURES[@]}"; do printf '  - %s\n' "$f"; done
  exit 1
fi
exit 0
