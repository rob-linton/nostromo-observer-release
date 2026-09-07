#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-inbox-oracle.mjs — OP-15: the mechanical Fleet-Inbox oracle.
//
// Operator directive (2026-09-06, after a real miss): "make sure the question inbox in the
// flag bridge is bulletproof, we cant miss questions pending in the fleet."
// What happened: a docked ship had a pending question the console never surfaced —
// `/api/questions` read `{"open_badge":0,"questions":[]}` while the ship read
// `health:"online"` with a 36-minute-stale summary. Silence was presented as health.
//
// This proves the seven bulletproof properties END TO END against a REAL console process
// and a faithful fake ship that actually raises questions over the wire. A unit test that
// hand-injects a QuestionEvent proves none of them, so nothing here does that:
//   B1 no silent drop            a raised question is delivered (or visibly queued)
//   B2 backfill on reconnect     a question raised while the LINK IS DOWN still appears
//                                once it returns (the exact case that bit us)
//   B3 restart survival          pending questions survive a real console process restart
//   B4 staleness is visible      a stale ship reads STALE/LINK-LOST, never "online"
//   B5 badge accuracy            open_badge == real pending count; unreachable => UNKNOWN, not 0
//   B6 unreachable-with-pending  the console says loudly when it CANNOT know
//   B7 duplicate-safe + answer   one id listed once; answering delivers, acks and clears
//
// Isolation (embargo): this NEVER touches the operator's live console. It spawns a PRIVATE
// `nostromo-flagbridge` on an ephemeral loopback port with its own NOSTROMO_REVIEW_FLAGBRIDGE_DIR and
// FLAGBRIDGE_TLS=0, and kills it on the way out. No systemctl, no shared state.
//
// Non-vacuity: `checked` counts the properties actually exercised and the runner fails
// LOUDLY if it is 0 — a guard that reports success when its input dried up is the failure
// mode this whole gate exists to prevent. Every scenario also asserts its own PREMISE
// (that the fake ship really did raise the question over the wire, that the link really
// went down, that the process really restarted) before judging the console.

import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync } from 'node:fs';
import { createServer } from 'node:net';
import { createServer as httpServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

// WHICH BINARY THIS GROUP TESTS. The rest of the gate drives a console over HTTP
// (FLAGBRIDGE_GATE_URL); this group spawns its OWN console, so the two can silently
// describe DIFFERENT builds. Defaulting to the INSTALLED binary made that the normal
// case: a run "against current main" reported the inbox behaviour of whatever was last
// deployed, which on 2026-09-06 was ~2h stale and inverted the verdict on three checks.
// So: prefer this repo's own build, fall back to the installed one, and record the
// provenance in the verdict either way (see binaryProvenance).
const REPO_ROOT = join(import.meta.dirname, '..');
const REPO_BUILDS = [join(REPO_ROOT, 'flagbridge/target/debug/nostromo-flagbridge'), join(REPO_ROOT, 'flagbridge/target/release/nostromo-flagbridge')];
const CONSOLE_BIN = process.env.FLAGBRIDGE_BIN || REPO_BUILDS.find((p) => existsSync(p)) || '/usr/local/bin/nostromo-flagbridge';

/** ONE provenance mechanism for every artifact the gate can point at.
 *
 *  Two kinds, same verdict shape ({kind, stale, detail}) so the verdict records them
 *  identically and a caller can emit one loud check for either:
 *
 *    {kind:'binary', path}          — a spawned console: is the binary at least as new as
 *                                     the newest flagbridge/src file?
 *    {kind:'served', base, observed} — a console reached over HTTP: do the bytes it SERVES
 *                                     match this tree's flagbridge/viewer? `observed` is
 *                                     [{path, sha256, bytes}] gathered from the running
 *                                     target (the gate collects it in-page, where the
 *                                     session cookie and TLS exception already exist).
 *
 *  The served kind exists because a URL target is the same defect one layer up: pointing at
 *  a deployed console and reporting the verdict as "current main". Bytes are the only
 *  honest test there — an mtime says nothing about what a remote process has embedded.
 */
export function artifactProvenance(target) {
  return target.kind === 'served' ? servedProvenance(target) : binaryProvenance(target.path);
}

/** Compare what the target SERVES against what this tree HOLDS, file by file. */
function servedProvenance({ base, observed }) {
  const viewer = join(REPO_ROOT, 'flagbridge/viewer');
  const mismatches = [], missing = [];
  let checked = 0;
  for (const o of observed || []) {
    const rel = String(o.path).replace(/^\//, '');
    const treeFile = join(viewer, rel);
    // Skip anything that is not a regular file in the tree: a served-only route (an API
    // path) or a subdirectory, neither of which the console serves as a static asset.
    if (!existsSync(treeFile) || !statSync(treeFile).isFile()) continue;
    checked++;
    if (o.error) { missing.push(`${o.path} (${o.error})`); continue; }
    const treeSha = createHash('sha256').update(readFileSync(treeFile)).digest('hex');
    if (treeSha !== o.sha256) mismatches.push(`${o.path} served=${o.bytes}B tree=${statSync(treeFile).size}B`);
  }
  // A provenance check that compared NOTHING must never pass — that is the exact shape of
  // a guard reporting success once its own input has dried up.
  const stale = checked === 0 || mismatches.length > 0 || missing.length > 0;
  return {
    kind: 'served', base, checked, mismatches, missing, stale,
    detail: checked === 0 ? `NO ASSETS COMPARED against ${base} — this proves nothing about what it serves`
      : stale ? `STALE: ${base} serves ${mismatches.length} asset(s) that differ from this tree${missing.length ? ` and ${missing.length} unreadable` : ''} — the verdict below describes a DIFFERENT build than flagbridge/viewer (${[...mismatches, ...missing].slice(0, 3).join('; ')})`
        : `${base} serves all ${checked} viewer asset(s) byte-identical to this tree`,
  };
}

/** Is the binary under test at least as new as the newest console source it claims to be?
 *  A binary older than the newest flagbridge/src file is testing superseded code, so the
 *  group's verdict describes a build that no longer exists. Reported, never guessed at. */
export function binaryProvenance(binPath) {
  const bin = binPath || CONSOLE_BIN;
  let binMtime = 0;
  try {
    binMtime = statSync(bin).mtimeMs;
  } catch {
    return { path: bin, exists: false, stale: true, detail: 'binary not found' };
  }
  let newest = 0, newestFile = '';
  const walk = (d) => {
    let ents = [];
    try {
      ents = readdirSync(d, { withFileTypes: true });
    } catch {
      return;
    }
    for (const e of ents) {
      const p = join(d, e.name);
      if (e.isDirectory()) walk(p);
      else if (e.name.endsWith('.rs')) {
        const m = statSync(p).mtimeMs;
        if (m > newest) { newest = m; newestFile = p.replace(REPO_ROOT + '/', ''); }
      }
    }
  };
  walk(join(REPO_ROOT, 'flagbridge/src'));
  const stale = newest > 0 && binMtime < newest;
  return {
    path: bin.replace(REPO_ROOT + '/', ''), exists: true, stale, newest_source: newestFile,
    detail: newest === 0 ? `binary ${bin} (no flagbridge/src found to compare against)`
      : stale ? `STALE: ${bin} predates ${newestFile} — this group is describing a build that is no longer the tree`
        : `${bin} is newer than the newest console source (${newestFile})`,
  };
}
const PASS = 'inbox-oracle-test-pass';
const MCP_TOKEN = 'inbox-oracle-mcp-token';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function freePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
    s.on('error', rej);
  });
}

// ---------------------------------------------------------------------------------------
// A minimal RFC6455 server (Node ships a WebSocket CLIENT but no server, and `ws` is not
// installed — no new deps for a gate). Text frames only, which is all flag-wire needs.
// ---------------------------------------------------------------------------------------
const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
function wsAccept(key) {
  return createHash('sha1').update(key + WS_GUID).digest('base64');
}
function wsFrame(text) {
  const payload = Buffer.from(text, 'utf8');
  const len = payload.length;
  let header;
  if (len < 126) header = Buffer.from([0x81, len]);
  else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}
/** Consume client->server frames just enough to keep the socket healthy (and notice close). */
function wsReader(socket, onClose) {
  let buf = Buffer.alloc(0);
  socket.on('data', (d) => {
    buf = Buffer.concat([buf, d]);
    while (buf.length >= 2) {
      const opcode = buf[0] & 0x0f;
      const masked = (buf[1] & 0x80) !== 0;
      let len = buf[1] & 0x7f;
      let off = 2;
      if (len === 126) {
        if (buf.length < off + 2) return;
        len = buf.readUInt16BE(off);
        off += 2;
      } else if (len === 127) {
        if (buf.length < off + 8) return;
        len = Number(buf.readBigUInt64BE(off));
        off += 8;
      }
      if (masked) off += 4;
      if (buf.length < off + len) return;
      buf = buf.subarray(off + len);
      if (opcode === 0x8) {
        onClose();
        return;
      }
    }
  });
}

// ---------------------------------------------------------------------------------------
// The fake ship: the bridge surface the console's BridgeAdapter dials, plus the flag-wire
// `question` push. Paths verified against flagbridge/src/bridge_adapter.rs.
// ---------------------------------------------------------------------------------------
export class FakeShip {
  constructor(iid, callsign) {
    this.iid = iid;
    this.callsign = callsign;
    this.sockets = new Set();
    this.linkUp = true; // false = refuse WS upgrades and drop live sockets (link down)
    this.dark = false; // true = authed reads fail (ship unreachable)
    this.summaryAgeMs = 0;
    this.raised = []; // every question this ship actually put ON THE WIRE
    this.answers = []; // every answer the console delivered back
    this.pairs = 0;
  }
  async start() {
    this.port = await freePort();
    this.server = httpServer((req, res) => this.onHttp(req, res));
    this.server.on('upgrade', (req, socket) => this.onUpgrade(req, socket));
    await new Promise((r) => this.server.listen(this.port, '127.0.0.1', r));
    return this;
  }
  get endpoint() {
    return `127.0.0.1:${this.port}`;
  }
  json(res, code, obj) {
    const b = Buffer.from(JSON.stringify(obj));
    res.writeHead(code, { 'content-type': 'application/json', 'content-length': b.length });
    res.end(b);
  }
  onHttp(req, res) {
    const url = new URL(req.url, 'http://x');
    const p = url.pathname;
    // A DARK ship fails its AUTHED reads while /healthz would still answer — the exact
    // shape of the incident (unauthenticated health masking failing authed reads).
    if (this.dark && p !== '/healthz') {
      res.writeHead(503);
      return res.end('unreachable');
    }
    if (p === '/healthz') return res.end('ok');
    if (p === '/pair' && req.method === 'POST') {
      this.pairs++;
      return this.json(res, 200, {
        ok: true,
        client_id: 'cid-oracle',
        scope: 'control',
        first_bind: true,
        expires_at: Date.now() + 86400000,
        identity: this.identity(),
      });
    }
    if (p === '/api/identity') return this.json(res, 200, this.identity());
    if (p === '/api/summary') return this.json(res, 200, this.summary());
    if (p === '/api/panes') return this.json(res, 200, { panes: this.panes() });
    if (p === '/api/usage') return this.json(res, 200, {});
    if (p === '/api/slots') return this.json(res, 200, { slots: [] });
    if (p === '/api/pairing/clients/active') return this.json(res, 200, { clients: [] });
    const ans = p.match(/^\/api\/questions\/([^/]+)\/answer$/);
    if (ans && req.method === 'POST') {
      let body = '';
      req.on('data', (d) => (body += d));
      return req.on('end', () => {
        let parsed = {};
        try {
          parsed = JSON.parse(body || '{}');
        } catch {
          /* keep {} */
        }
        this.answers.push({ id: decodeURIComponent(ans[1]), body: parsed, at: Date.now() });
        // The ship acks by pushing the answered/acked transition back over the wire.
        const q = this.raised.find((x) => x.id === decodeURIComponent(ans[1]));
        if (q) {
          this.push({ t: 'question', event: 'answered', question: { ...q, status: 'answered', answer: { text: parsed.text || '', by: 'console:oracle', at: Date.now() } } });
          this.push({ t: 'question', event: 'acked', question: { ...q, status: 'acked', ack_at: Date.now() } });
          // Reach a terminal state on the STORED record too, so the reconnect replay
          // below re-announces only what is genuinely still pending.
          q.status = 'acked';
        }
        this.json(res, 200, { ok: true });
      });
    }
    res.writeHead(404);
    res.end('nope');
  }
  identity() {
    return { schema: 'nostromo.identity/1', instance_id: this.iid, login: 'operator2', hostname: 'reviewnode', callsign: this.callsign };
  }
  panes() {
    return [{ id: 'p-ctl', pane_id: 'p-ctl', label: 'ctl', role: 'controller', ready: true, paused: false, user_active: false, connected: true, idle_for_secs: 3, topic: 'orchestrating', model: 'Opus 4.8', visible: true, last_bus_ack_id: 0, bus_queue_len: 0 }];
  }
  summary() {
    const gen = new Date(Date.now() - this.summaryAgeMs).toISOString();
    return {
      schema: 'nostromo.harness-summary/1', generated_at: gen, generator: 'tick', instance_id: this.iid,
      plan: { loaded: true, dialect: 'v2', name: 'Oracle Program', state: 'IN_FLIGHT', master_plan_sha: 'deadbeef', goal: 'prove the inbox', dod: { total: 8, done: 3 }, steps: { total: 31, shipped: 12 }, operator_gates: [], live_status_delta: '', summary: '' },
      workers: [], attention: { operator_items: [], open_questions: [], escalations_1h: 0, intent_violated: 0, directives_open: 0, usage: {} }, recent: { merged_this_block: [] },
    };
  }
  onUpgrade(req, socket) {
    if (!this.linkUp) {
      socket.destroy();
      return;
    }
    const key = req.headers['sec-websocket-key'];
    if (!key) return socket.destroy();
    socket.write(['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${wsAccept(key)}`, '', ''].join('\r\n'));
    this.sockets.add(socket);
    const drop = () => {
      this.sockets.delete(socket);
      try {
        socket.destroy();
      } catch {
        /* ignore */
      }
    };
    socket.on('error', drop);
    socket.on('close', () => this.sockets.delete(socket));
    wsReader(socket, drop);
    // Opening frames the console expects on a fresh subscription.
    this.send(socket, { t: 'whoami', client_id: 'cid-oracle' });
    this.send(socket, { t: 'roster', panes: this.panes(), identity: this.identity(), summary: this.summary() });
    // THE PENDING-QUESTION REPLAY. A real ship pushes its whole open set to every
    // freshly-connected console — bridge/src/fanout.rs:681 calls send_initial(), which
    // dials `/questions?since=0` and emits one question_envelope per pending question
    // (fanout.rs:817-824), status `open` mapping to event `opened` (:246-251). The
    // console never DIALS for this; the ship volunteers it. Omitting it here made the
    // fixture model a ship that cannot exist, and turned B2 into a false RED against a
    // console that recovers correctly. Modelled from the SERVER's emit path, because a
    // fixture built only from the client's dial list is structurally blind to any frame
    // the client never requests.
    for (const q of this.pendingQuestions()) this.send(socket, { t: 'question', event: 'opened', question: q });
  }
  /** The still-open set — what a real ship would replay on reconnect. */
  pendingQuestions() {
    return this.raised.filter((q) => q.status === 'open');
  }
  send(socket, obj) {
    try {
      socket.write(wsFrame(JSON.stringify(obj)));
    } catch {
      /* a dead socket is dropped by its own handler */
    }
  }
  push(obj) {
    for (const s of this.sockets) this.send(s, obj);
    return this.sockets.size;
  }
  /** Raise a question ON THE WIRE, exactly as a ship's XO would. Records it so every
   *  scenario can assert its own premise (the question really was raised). */
  // `options` is a parameter because a question's options must be present on the FIRST
  // announce: the console keeps what it first saw, so attaching them afterwards and
  // re-announcing leaves `hasOptions` false and the card renders no radios. Defaults to []
  // so every existing caller is unchanged.
  raiseQuestion(id, question, severity = 'routine', options = []) {
    const q = {
      schema: 'nostromo.question/1', id, instance_id: this.iid, callsign: this.callsign,
      severity, question, context: 'raised by the inbox oracle over the wire',
      options, asked_at: Date.now(), seq: this.raised.length + 1, status: 'open', flag_candidates: [],
    };
    this.raised.push(q);
    const delivered = this.push({ t: 'question', event: 'opened', question: q });
    return { q, delivered_to_sockets: delivered };
  }
  dropLink() {
    this.linkUp = false;
    for (const s of [...this.sockets]) {
      try {
        s.destroy();
      } catch {
        /* ignore */
      }
    }
    this.sockets.clear();
  }
  restoreLink() {
    this.linkUp = true;
  }
  async stop() {
    this.dropLink();
    await new Promise((r) => this.server.close(r));
  }
}

// ---------------------------------------------------------------------------------------
// A private console process + an authenticated client for its browser API.
// ---------------------------------------------------------------------------------------
export class PrivateConsole {
  constructor(dir, bin) {
    this.dir = dir;
    this.bin = bin || CONSOLE_BIN;
  }
  async start() {
    this.port = await freePort();
    this.base = `http://127.0.0.1:${this.port}`;
    this.proc = spawn(this.bin, [], {
      stdio: ['ignore', 'pipe', 'pipe'],
      env: { ...process.env, FLAGBRIDGE_TLS: '0', FLAGBRIDGE_BIND: `127.0.0.1:${this.port}`, NOSTROMO_REVIEW_FLAGBRIDGE_DIR: this.dir, FLAGBRIDGE_PASS: PASS, FLAGBRIDGE_MCP_TOKEN: MCP_TOKEN, FLAGBRIDGE_POLL_MS: '800', FLAGBRIDGE_FLAGXO: '0' },
    });
    this.log = '';
    this.proc.stdout.on('data', (d) => (this.log += d));
    this.proc.stderr.on('data', (d) => (this.log += d));
    const deadline = Date.now() + 20000;
    while (Date.now() < deadline) {
      if (this.proc.exitCode !== null) throw new Error(`console exited early (${this.proc.exitCode})\n${this.log.slice(-500)}`);
      try {
        const r = await fetch(`${this.base}/healthz`);
        if (r.ok) break;
      } catch {
        /* not up yet */
      }
      await sleep(150);
    }
    await this.login();
    return this;
  }
  async login() {
    const r = await fetch(`${this.base}/login`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ password: PASS }) });
    if (!r.ok) throw new Error(`private console login failed (${r.status})`);
    const set = r.headers.getSetCookie ? r.headers.getSetCookie() : [r.headers.get('set-cookie')].filter(Boolean);
    this.cookie = set.map((c) => String(c).split(';')[0]).join('; ');
    if (!this.cookie) throw new Error('private console returned no session cookie');
  }
  async api(path, opts = {}) {
    const r = await fetch(`${this.base}${path}`, { ...opts, headers: { cookie: this.cookie, 'content-type': 'application/json', ...(opts.headers || {}) } });
    const text = await r.text();
    let json = null;
    try {
      json = JSON.parse(text);
    } catch {
      /* non-JSON */
    }
    return { status: r.status, json, text };
  }
  questions() {
    return this.api('/api/questions');
  }
  fleet() {
    return this.api('/api/fleet');
  }
  dock(ship) {
    return this.api('/api/dock', { method: 'POST', body: JSON.stringify({ endpoint: ship.endpoint, cred_hex: 'oracle-cred', nickname: ship.callsign, client_label: 'inbox-oracle' }) });
  }
  async stop() {
    if (!this.proc || this.proc.exitCode !== null) return;
    const exited = new Promise((r) => this.proc.once('exit', r));
    this.proc.kill('SIGTERM');
    await Promise.race([exited, sleep(4000)]);
    if (this.proc.exitCode === null) this.proc.kill('SIGKILL');
  }
}

/** Wait until `fn()` returns truthy, or give up. Returns the value or null (never throws) —
 *  a scenario decides for itself whether "never arrived" is a pass or a fail. */
async function until(fn, timeoutMs = 6000, everyMs = 200) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const v = await fn();
    if (v) return v;
    await sleep(everyMs);
  }
  return null;
}
const listed = (qres, id) => ((qres.json && qres.json.questions) || []).filter((q) => String(q.id) === id);
const badge = (qres) => (qres.json ? qres.json.open_badge : undefined);

/** Spawn a console FROM THIS TREE for the rest of the gate to drive.
 *
 *  The gate's URL-driven groups (login, console layout, overflow, fidelity, superset) all
 *  judge OUR console against tree-side sources of truth — the UX spec, the LCARS mockup,
 *  bridge/viewer. None of them wants the deployed build, so defaulting the target to the
 *  live console meant a forgotten env var silently turned every one of those verdicts into
 *  a statement about production. This is the safe default; the live URL is opt-in.
 *
 *  TLS is off (plain http on an ephemeral port), which also spares Chrome a self-signed
 *  cert exception, and the password is ours, so no sudo read of the production env file. */
export async function spawnTreeConsole(bin) {
  const use = bin || CONSOLE_BIN;
  if (!existsSync(use)) {
    throw new Error(`no console binary to spawn at ${use} — build one first (cd ${REPO_ROOT}/flagbridge && cargo build --bin nostromo-flagbridge), or set FLAGBRIDGE_GATE_URL to drive an existing console`);
  }
  const dir = mkdtempSync(join(tmpdir(), 'gate-console-'));
  const c = new PrivateConsole(dir, use);
  await c.start();
  return {
    base: c.base, password: PASS, dir, bin: use,
    stop() {
      try {
        c.proc.kill();
      } catch {
        /* already gone */
      }
      try {
        rmSync(dir, { recursive: true, force: true });
      } catch {
        /* best effort */
      }
    },
  };
}

/** CODIFIES A MANUAL CATCH: a viewer file present in the tree but ABSENT from the release
 *  binary. Found by hand on 2026-09-07 — an ADDED viewer file did not trigger a rebuild, so
 *  an incremental release build produced a binary that 404'd the asset while reporting a
 *  fresh sha (fixed by flagbridge/build.rs). An un-codified manual catch is a guaranteed
 *  re-regression, so it is a check now.
 *
 *  Why this is separate from `target_serves_current_tree`: the gate's default target is a
 *  DEBUG console, and rust-embed serves from disk under cfg(debug_assertions), so comparing
 *  its served bytes to the tree compares the tree with itself. Measured: with a new asset in
 *  the tree and absent from the release binary, the debug-target run reported 535/535 GREEN
 *  while the release-target run went RED. Only a RELEASE binary can prove embed parity, so
 *  this check always exercises one, whatever the main target is.
 *
 *  `FLAGBRIDGE_GATE_SKIP_EMBED=1` opts out EXPLICITLY (recorded in the verdict). A silent
 *  skip would be the vacuity this whole check exists to prevent. */
export async function releaseEmbedParity(assetPaths) {
  const relBin = join(REPO_ROOT, 'flagbridge/target/release/nostromo-flagbridge');
  if (process.env.FLAGBRIDGE_GATE_SKIP_EMBED === '1') {
    return { skipped: true, stale: false, checked: 0, detail: 'SKIPPED via FLAGBRIDGE_GATE_SKIP_EMBED=1 — this run does NOT prove what a deploy would embed' };
  }
  if (!existsSync(relBin)) {
    return {
      skipped: false, stale: true, checked: 0,
      detail: `no release binary at ${relBin} — this run cannot prove what a deploy would embed (cd ${REPO_ROOT}/flagbridge && cargo build --release --bin nostromo-flagbridge, or set FLAGBRIDGE_GATE_SKIP_EMBED=1 to opt out explicitly)`,
    };
  }
  let con = null;
  try {
    con = await spawnTreeConsole(relBin);
    const observed = [];
    for (const p of assetPaths) {
      try {
        const r = await fetch(`${con.base}${p}`); // static assets are served unauthenticated
        if (!r.ok) {
          observed.push({ path: p, error: `HTTP ${r.status}` });
          continue;
        }
        const buf = Buffer.from(await r.arrayBuffer());
        observed.push({ path: p, bytes: buf.length, sha256: createHash('sha256').update(buf).digest('hex') });
      } catch (e) {
        observed.push({ path: p, error: String((e && e.message) || e).slice(0, 80) });
      }
    }
    const prov = artifactProvenance({ kind: 'served', base: `release binary ${relBin.replace(REPO_ROOT + '/', '')}`, observed });
    return { skipped: false, stale: prov.stale, checked: prov.checked, mismatches: prov.mismatches, missing: prov.missing, detail: prov.detail };
  } catch (e) {
    return { skipped: false, stale: true, checked: 0, detail: `could not exercise the release binary: ${String((e && e.message) || e).slice(0, 160)}` };
  } finally {
    if (con) con.stop();
  }
}

// ---------------------------------------------------------------------------------------
// The seven scenarios.
// ---------------------------------------------------------------------------------------
export async function runInboxOracle() {
  if (!existsSync(CONSOLE_BIN)) return { checked: 0, error: `console binary not found at ${CONSOLE_BIN}`, passing: [], failing: [], results: [] };
  const dir = mkdtempSync(join(tmpdir(), 'inbox-oracle-'));
  const results = [];
  // A check whose PREMISE failed is never a pass: it would be green for the wrong reason,
  // which is the exact failure mode these oracles exist to prevent. Report it as failing
  // with the premise as the reason, so it reads as "could not be proven", not "fine".
  const add = (id, title, pass, detail, premise = 'ok') =>
    results.push({ id, title, pass: premise === 'ok' && !!pass, detail: String(detail), premise, premise_ok: premise === 'ok' });
  // Provenance FIRST, so every verdict below is read against a named build rather than
  // an assumed one. A stale binary does not invalidate the checks — it changes what they
  // are about — so this is a loud failing row, not a thrown error.
  const prov = binaryProvenance();
  add('binary_under_test_is_current', 'the inbox group tests THIS tree, not a superseded build', !prov.stale, prov.detail);
  let ship = null;
  let cons = null;
  try {
    ship = await new FakeShip('iid-oracle-1', 'ORACLE').start();
    cons = await new PrivateConsole(dir).start();
    const docked = await cons.dock(ship);
    if (!(docked.json && docked.json.ok)) throw new Error(`fake ship did not dock: ${docked.status} ${docked.text.slice(0, 160)}`);
    await until(async () => ship.sockets.size > 0, 8000);
    if (!ship.sockets.size) throw new Error('console never opened the ship WS — nothing downstream would be meaningful');

    // ---- B1 NO SILENT DROP -------------------------------------------------------------
    {
      const { delivered_to_sockets } = ship.raiseQuestion('ORACLE-q1', 'B1: does a raised question reach the console?', 'high');
      const premise = delivered_to_sockets > 0 ? 'ok' : 'PREMISE FAILED: the ship pushed to 0 sockets';
      const seen = await until(async () => (listed(await cons.questions(), 'ORACLE-q1').length ? true : null), 8000);
      add('B1_no_silent_drop', 'a raised question is delivered, never lost', seen === true && delivered_to_sockets > 0,
        seen ? 'ORACLE-q1 surfaced on /api/questions' : `ORACLE-q1 was raised on the wire (${delivered_to_sockets} socket(s)) but never appeared in the console inbox`, premise);
    }

    // ---- B7 DUPLICATE-SAFE + ANSWER ROUND-TRIP ----------------------------------------
    {
      ship.push({ t: 'question', event: 'opened', question: ship.raised[0] }); // same id again
      await sleep(600);
      const dupes = listed(await cons.questions(), 'ORACLE-q1').length;
      const before = ship.answers.length;
      const ans = await cons.api('/api/questions/ORACLE-q1/answer', { method: 'POST', body: JSON.stringify({ text: 'answered by the oracle' }) });
      const delivered = await until(async () => (ship.answers.length > before ? true : null), 6000);
      const cleared = await until(async () => {
        const q = listed(await cons.questions(), 'ORACLE-q1')[0];
        return !q || q.status === 'acked' || q.status === 'answered' ? true : null;
      }, 6000);
      add('B7_duplicate_safe_and_answer_roundtrip', 'one id listed once; answering delivers, acks and clears',
        dupes === 1 && !!delivered && !!cleared,
        `listed ${dupes}× after a duplicate push; answer POST ${ans.status}; delivered-to-ship=${!!delivered}; cleared/acked=${!!cleared}`);
    }

    // ---- B2 BACKFILL ON RECONNECT ------------------------------------------------------
    {
      ship.dropLink();
      const down = await until(async () => (ship.sockets.size === 0 ? true : null), 5000);
      await sleep(1200); // let the console notice the drop
      const { q } = ship.raiseQuestion('ORACLE-q2', 'B2: raised while the link was DOWN', 'high');
      const pushedToNobody = ship.sockets.size === 0;
      ship.restoreLink();
      const back = await until(async () => (ship.sockets.size > 0 ? true : null), 15000);
      const seen = await until(async () => (listed(await cons.questions(), 'ORACLE-q2').length ? true : null), 12000);
      add('B2_backfill_on_reconnect', 'a question raised while the link was down appears once it returns',
        !!seen,
        seen ? 'ORACLE-q2 appeared after the link returned' : `ORACLE-q2 (raised at ${new Date(q.asked_at).toISOString()} with the link down) NEVER appeared after reconnect — the console only takes live WS pushes and never backfills`,
        down && pushedToNobody && back ? 'ok' : `PREMISE FAILED: down=${!!down} pushed-to-nobody=${pushedToNobody} reconnected=${!!back}`);
    }

    // ---- B4 STALENESS IS VISIBLE + B5/B6 UNREACHABLE ----------------------------------
    {
      const healthNow = async () => {
        const f = await cons.fleet();
        const s = ((f.json && f.json.ships) || [])[0] || {};
        return { health: String(s.health || ''), fleet: f };
      };
      // The baseline must be a HEALTHY ship, or "not online" later proves nothing (it would
      // just be B2's dropped link still showing). Re-establish and wait for `online`.
      ship.restoreLink();
      const wsBack = await until(async () => (ship.sockets.size > 0 ? true : null), 15000);
      const baseline = await until(async () => ((await healthNow()).health === 'online' ? 'online' : null), 20000);
      // (a) THE EXACT INCIDENT SHAPE: WS up, /healthz fine, authed reads fine — only the
      //     summary is 40 minutes stale. Tonight this read "online" while the console had
      //     in fact lost the ship half an hour earlier.
      ship.summaryAgeMs = 40 * 60 * 1000;
      await sleep(3000); // several health-probe cycles at FLAGBRIDGE_POLL_MS=800
      const staleOnly = (await healthNow()).health;
      const staleOk = staleOnly !== '' && staleOnly !== 'online';
      // (b) unauthenticated /healthz must not MASK failing authed reads.
      ship.dark = true;
      await sleep(3000);
      const { health, fleet } = await healthNow();
      const darkOk = health !== '' && health !== 'online';
      add('B4_staleness_visible', 'a stale/unreachable ship never reads "online"',
        staleOk && darkOk,
        `baseline health="${baseline || 'never reached online'}"; stale-summary-only (40 min, link + authed reads healthy): health="${staleOnly}"${staleOk ? '' : ' <-- READS ONLINE WHILE 40 MINUTES STALE (the reported incident: silence presented as health)'}; failing-authed-reads: health="${health}"${darkOk ? '' : ' <-- masked by unauthenticated healthz'}`,
        wsBack && baseline ? 'ok' : `PREMISE FAILED: ws-reconnected=${!!wsBack} healthy-baseline=${baseline || 'never online'} — "not online" below cannot be attributed to staleness`);

      const q = await cons.questions();
      const b = badge(q);
      const unknown = b === null || b === 'unknown' || (q.json && q.json.unknown === true) || (q.json && q.json.unreachable);
      add('B5_badge_accuracy_unknown_when_unreachable', 'open_badge is the real count; unreachable reports UNKNOWN, not 0',
        !(b === 0 && !unknown),
        b === 0 && !unknown ? 'open_badge=0 while the ship is UNREACHABLE — "cannot see" is being displayed as "none pending", the exact incident' : `open_badge=${JSON.stringify(b)} unknown-signal=${!!unknown}`);

      const body = JSON.stringify(q.json || {}) + JSON.stringify(fleet.json || {});
      const loud = /unreachable|link[_ -]?lost|unknown|stale|cannot|degraded|dark/i.test(body);
      add('B6_unreachable_alerts', 'the console says loudly when it cannot poll a ship',
        loud, loud ? 'an unreachable/stale signal is present in the console API payloads' : 'neither /api/questions nor /api/fleet carries any unreachable/stale/unknown signal while the ship is dark');
      ship.dark = false;
      ship.summaryAgeMs = 0;
    }

    // ---- B3 RESTART SURVIVAL -----------------------------------------------------------
    {
      ship.restoreLink();
      await until(async () => (ship.sockets.size > 0 ? true : null), 10000);
      ship.raiseQuestion('ORACLE-q3', 'B3: pending across a console restart', 'high');
      const pending = await until(async () => (listed(await cons.questions(), 'ORACLE-q3').length ? true : null), 8000);
      const pidBefore = cons.proc.pid;
      await cons.stop();
      ship.dropLink();
      ship.restoreLink();
      cons = await new PrivateConsole(dir).start(); // same NOSTROMO_REVIEW_FLAGBRIDGE_DIR
      const restarted = cons.proc.pid !== pidBefore && cons.proc.exitCode === null;
      await sleep(2500);
      const after = listed(await cons.questions(), 'ORACLE-q3');
      add('B3_restart_survival', 'pending questions survive a console restart',
        after.length > 0,
        after.length ? 'ORACLE-q3 still pending after the restart' : `ORACLE-q3 was pending before the restart but is GONE after it (fleet=${((await cons.fleet()).json || {}).ships?.length ?? 0} ship(s) re-docked) — the inbox and the pairing store are in-memory only`,
        pending && restarted ? 'ok' : `PREMISE FAILED: pending-before=${!!pending} process-restarted=${restarted}`);
    }
  } catch (e) {
    add('oracle_harness', 'the oracle harness itself ran', false, `harness error: ${String(e.message).slice(0, 300)}`, 'PREMISE FAILED');
  } finally {
    try {
      if (cons) await cons.stop();
    } catch {
      /* ignore */
    }
    try {
      if (ship) await ship.stop();
    } catch {
      /* ignore */
    }
    try {
      rmSync(dir, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  }
  const failing = results.filter((r) => !r.pass).map((r) => r.id);
  return {
    checked: results.length,
    passing: results.filter((r) => r.pass).map((r) => r.id),
    failing,
    results,
    binary: prov,
    isolation: 'private nostromo-flagbridge instance (own NOSTROMO_REVIEW_FLAGBRIDGE_DIR + ephemeral port, FLAGBRIDGE_TLS=0); the operator dock is untouched',
  };
}

// Standalone: `node bin/flagbridge-inbox-oracle.mjs`
if (import.meta.url === `file://${process.argv[1]}`) {
  const r = await runInboxOracle();
  for (const x of r.results) console.log(`  ${x.pass ? 'PASS' : 'FAIL'} ${x.id.padEnd(42)} ${x.detail}${x.premise === 'ok' ? '' : `   [${x.premise}]`}`);
  console.log(`\ninbox: checked=${r.checked} failing=[${r.failing.join(', ')}]`);
  if (r.error) console.log(`error: ${r.error}`);
  process.exit(r.checked === 0 || r.failing.length ? 1 : 0);
}
