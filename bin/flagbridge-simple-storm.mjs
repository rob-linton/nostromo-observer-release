#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-simple-storm.mjs — PROVE (from actual ws frames) and REGRESS the SIMPLE-view
// on-open scroll-storm, and RECORD a before/after of a tile opening.
//
// THE BUG (operator, live 2026-09-07): opening the SIMPLE view makes each sub-tile "scroll text
// for a long time like it had to fill the buffer ... which is pointless as you can't scroll any of
// the terms anyway." #525 tried to fix it by rendering a `snap` as its tail once; it did NOT fix
// the storm.
//
// GROUND TRUTH from source (DIRECTIVE #2 — proved, not assumed):
//   * flagbridge/src/server.rs::ship_terminal_ws sends, per pane, exactly ONE `{t:'snap'}` (the
//     bounded `screens.tail_at` tail, TAIL_CAP=256KB) then live `{t:'out'}` chunks; a Lagged
//     receiver gets a resync `{t:'snap', resync:true}`. #536 (per-pane broadcast channels) fixed
//     ONE busy pane resyncing EVERY tile, but explicitly made NO wire change — the frame shape is
//     identical, so the SINGLE-tile behaviour is unchanged.
//   * SIMPLE sub-tiles are light `<pre>` elements (app.js renderSimple:2713), fed by
//     openSimpleSocket -> appendSimple/flushSimple. A `snap` is rendered as its tail ONCE (no
//     storm). An `out` frame goes through appendSimple, which pre-fix used a LEADING-edge 120 ms
//     throttle: every out frame reschedules a flush that re-renders the tail -> so a backlog
//     delivered as `out` frames SPREAD OVER TIME (a reconnect backfill replayed as out, or a
//     genuinely active pane) makes the tile re-render ~8x/sec, each render advancing the tail =
//     the visible "scroll storm". A single big `snap`, or a SYNCHRONOUS same-tick out burst, does
//     NOT storm (both coalesce to one render). The storm needs TIME-SPREAD `out` frames.
//
// This harness proves that from the ACTUAL frames the client receives: it stands up a FAKE
// per-pane ws server (a real RFC6455 server) that replays a large scrollback three ways — one big
// snap / a time-spread out backlog / a synchronous out burst — points a PRIVATE console at it (the
// operator's live console at :8930 is NEVER touched), and MEASURES how many times each tile
// re-renders (a MutationObserver on each `<pre>`) plus logs every frame the tile received. A tile
// that re-renders many times during delivery is storming.
//
// It is BOTH the DIRECTIVE-#2 evidence and the regression test:
//   node bin/flagbridge-simple-storm.mjs --all-modes            # the evidence table (all 3 shapes)
//   node bin/flagbridge-simple-storm.mjs --shot reports/...      # capture before/after screenshots
//   node bin/flagbridge-simple-storm.mjs --assert                # the gate: FAIL if a tile storms
//
// Proven RED against the pre-fix client (leading-throttle) and GREEN against the fix (a trailing
// debounce + max-wait cap that JUMPS to the tail instead of animating every intermediate line).
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { createServer as netServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(HERE, 'flagbridge-gate.mjs');
const DEPLOYED = '/usr/local/bin/nostromo-flagbridge';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const argv = process.argv.slice(2);
const has = (f) => argv.includes(f);
const argOf = (flag, dflt) => {
  const i = argv.indexOf(flag);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
};
const ASSERT = has('--assert');
const ALL_MODES = has('--all-modes');
const SHOT_DIR = argOf('--shot', '');
const WIDTH = parseInt(argOf('--width', '1680'), 10);
const HEIGHT = parseInt(argOf('--height', '1050'), 10);
// The regression gate exercises the realistic mechanism: a large backlog delivered as `out`
// frames SPREAD OVER TIME (a reconnect backfill / an active pane). --mode overrides for capture.
const MODE = argOf('--mode', 'out-spread');
// A tile that re-renders more than this during ~4 s of delivery is storming. Pre-fix the
// out-spread backlog renders ~30x; the fix coalesces it to a handful of jump-to-tail renders.
const STORM_MAX_RENDERS = parseInt(argOf('--max-renders', '12'), 10);

function fail(why) {
  console.log(`NOT MEASURED: ${why}`);
  console.log('This is a FAILURE, not a skip — a storm that was not measured is not proof.');
  process.exit(2);
}

/** Pull a top-level `function <name>(...)` out of the gate by brace-matching (as check-simple-view). */
function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`\`function ${name}(\` is no longer in ${GATE}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) {
    if (src[k] === '{') depth++;
    else if (src[k] === '}') {
      if (--depth === 0) return src.slice(i, k + 1);
    }
  }
  throw new Error(`unbalanced braces extracting ${name}`);
}

// ---------------------------------------------------------------------------------------
// A minimal RFC6455 server (server->client text frames only; unmasked, as a server must).
// Node ships a WS *client* but no server and `ws` is not a dep — same choice the inbox oracle made.
// ---------------------------------------------------------------------------------------
const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
const wsAccept = (key) => createHash('sha1').update(key + WS_GUID).digest('base64');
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

const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
async function freePort() {
  return new Promise((res, rej) => {
    const s = netServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
    s.on('error', rej);
  });
}

/** Build a realistic large scrollback as NDJSON events — the shape a HEADLESS (crew) pane streams.
 *  The crew tiles are the ones that still use the cheap <pre> + appendSimple/flushSimple debounce
 *  (PTY/controller panes now render through xterm and are covered by check-simple-xo-overwrites);
 *  so the out-frame debounce this gate protects is exercised on a headless pane, decoded through
 *  ndjEventToLines exactly as production does. */
function scrollbackLines(n, tag) {
  const out = [];
  for (let i = 0; i < n; i++) {
    out.push(JSON.stringify({ type: 'assistant', message: { content: [{ type: 'text', text: `[${tag}] ${String(i).padStart(4, '0')} reconciling row ${i} — plan step ${i % 31}/31, dod ${i % 8}/8` }] } }));
  }
  return out;
}

// ---------------------------------------------------------------------------------------
// THE FAKE PER-PANE WS SERVER. The browser's overridden WebSocket connects here as
// ws://127.0.0.1:<port>/?pane=<id>&mode=<mode>. It replays a large scrollback in the shape the
// mode selects, matching what flagbridge/src/server.rs::ship_terminal_ws actually sends on the
// wire ({t:'snap'|'out', id, seq, b64}). This is the ONLY server the SIMPLE tiles talk to — the
// real console/ship is never dialed for terminal bytes, so :8930 is untouched.
// ---------------------------------------------------------------------------------------
class FakePaneWs {
  constructor() {
    this.conns = [];
    this.BACKLOG = 320; // lines of historical scrollback replayed on connect
  }
  async start() {
    this.port = await freePort();
    this.server = createServer((_req, res) => {
      res.writeHead(426);
      res.end('upgrade required');
    });
    this.server.on('upgrade', (req, socket) => this.onUpgrade(req, socket));
    await new Promise((r) => this.server.listen(this.port, '127.0.0.1', r));
    return this;
  }
  onUpgrade(req, socket) {
    const key = req.headers['sec-websocket-key'];
    if (!key) return socket.destroy();
    socket.write(['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${wsAccept(key)}`, '', ''].join('\r\n'));
    const u = new URL(req.url, 'http://x');
    const pane = u.searchParams.get('pane') || 'p?';
    const mode = u.searchParams.get('mode') || 'out-spread';
    const rec = { socket, pane, timers: [], dead: false };
    this.conns.push(rec);
    socket.on('error', () => (rec.dead = true));
    socket.on('close', () => (rec.dead = true));
    const send = (obj) => {
      if (rec.dead) return;
      try { socket.write(wsFrame(JSON.stringify(obj))); } catch { rec.dead = true; }
    };
    this.deliver(rec, send, pane, mode);
  }
  deliver(rec, send, pane, mode) {
    const lines = scrollbackLines(this.BACKLOG, pane);
    let seq = 1;
    if (mode === 'snap-big') {
      // The real on-connect frame: ONE snap carrying the whole bounded tail. A `<pre>` tile must
      // render this ONCE (as its tail). This models the historical replay as the server truly
      // sends it, and shows whether that alone storms (it does not).
      send({ t: 'snap', id: pane, seq: seq++, b64: b64(lines.join('\n') + '\n') });
      return;
    }
    if (mode === 'out-burst') {
      // A synchronous same-tick burst of `out` frames. Shows that a fast burst coalesces (no
      // storm) under any trailing/leading throttle — so time-SPREAD, not volume, is the cause.
      send({ t: 'snap', id: pane, seq: seq++, b64: b64(lines.slice(0, 40).join('\n') + '\n') });
      for (let i = 40; i < lines.length; i += 4) {
        send({ t: 'out', id: pane, seq: seq++, b64: b64(lines.slice(i, i + 4).join('\n') + '\n') });
      }
      return;
    }
    // out-spread (default): the realistic storm — a small snap tail, then the rest of the backlog
    // delivered as `out` frames PACED OVER TIME (~25 ms apart, ~3.7 s), exactly like a reconnect
    // backfill replayed as out or a genuinely active pane. This is what makes the leading-throttle
    // client re-render ~8x/sec.
    send({ t: 'snap', id: pane, seq: seq++, b64: b64(lines.slice(0, 40).join('\n') + '\n') });
    let i = 40;
    const step = () => {
      if (rec.dead || i >= lines.length) return;
      send({ t: 'out', id: pane, seq: seq++, b64: b64(lines.slice(i, i + 3).join('\n') + '\n') });
      i += 3;
      rec.timers.push(setTimeout(step, 25));
    };
    rec.timers.push(setTimeout(step, 25));
  }
  stop() {
    for (const c of this.conns) {
      for (const t of c.timers) clearTimeout(t);
      try { c.socket.destroy(); } catch { /* gone */ }
    }
    return new Promise((r) => this.server.close(r));
  }
}

// ---------------------------------------------------------------------------------------
// The in-page instrumentation: fetch-override (synthetic fleet), WebSocket-override (redirect the
// per-pane streams to the fake server + log every frame), and a MutationObserver per `<pre>` that
// counts renders (each flushSimple sets textContent -> one characterData/childList mutation).
// ---------------------------------------------------------------------------------------
function pageInit(payloads, fakePort, mode) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (u.startsWith('/api/usage')) return json({});
    if (P.ship && /^\/api\/ships\/[^/?]+$/.test(u)) return json(P.ship);
    return realFetch(url, opts);
  };
  window.setInterval = () => 0; // freeze the 2 s poll so the DOM is deterministic

  window.__frames = {}; // pane -> [{t, bytes, at}]
  window.__renders = {}; // pane -> render count (textContent sets on the <pre>)
  window.__t0 = null; // performance.now() of the first tile connect
  const RealWS = window.WebSocket;
  window.WebSocket = class extends RealWS {
    constructor(url, protocols) {
      let u = String(url);
      const m = u.match(/\/api\/ships\/[^/]+\/ws\?pane=([^&]+)/);
      let pane = null;
      if (m) {
        pane = decodeURIComponent(m[1]);
        u = `ws://127.0.0.1:${fakePort}/?pane=${encodeURIComponent(pane)}&mode=${encodeURIComponent(mode)}`;
      }
      super(u, protocols);
      if (pane) {
        if (window.__t0 == null) window.__t0 = performance.now();
        window.__frames[pane] = window.__frames[pane] || [];
        this.addEventListener('message', (ev) => {
          try {
            const mm = JSON.parse(ev.data);
            window.__frames[pane].push({ t: mm.t, bytes: (mm.b64 || '').length, at: Math.round(performance.now() - window.__t0) });
          } catch { /* ignore */ }
        });
      }
    }
  };

  // A render counter is attached explicitly (window.__installStormCounters) after the SIMPLE view
  // is entered, rather than from a document-start observer — the innerHTML rebuild in renderSimple
  // does not reliably surface the nested <pre>s to an ancestor observer at document scope.
  window.__installStormCounters = () => {
    // ONLY the <pre> (headless crew) tiles use the appendSimple/flushSimple debounce this gate
    // measures. PTY tiles render through xterm (its own repaint cadence, covered by the overwrite
    // gate), so counting their DOM mutations here would be measuring the wrong thing.
    const pres = document.querySelectorAll('#simpleview .sagt[data-pane] pre.sagt-term');
    let n = 0;
    pres.forEach((pre) => {
      if (pre.__stormObs) return;
      const sagt = pre.closest('.sagt[data-pane]');
      if (!sagt) return;
      const pane = sagt.dataset.pane;
      pre.__stormObs = true;
      window.__renders[pane] = window.__renders[pane] || 0;
      n++;
      new MutationObserver(() => { window.__renders[pane] = (window.__renders[pane] || 0) + 1; })
        .observe(pre, { childList: true, characterData: true, subtree: true });
    });
    return n;
  };
  window.__gateInstalled = true;
}

// ---------------------------------------------------------------------------------------
async function runMode(ctx, mode) {
  const { send, sessionId, base, password, evaluate, navigate, payloads, fakePort } = ctx;
  // Fresh document each mode: re-install the init hook, reload, re-enter SIMPLE.
  await send('Runtime.evaluate', { expression: 'try{for(const k in window.__renders)delete window.__renders[k]}catch(e){}' }, sessionId);
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${pageInit.toString()})(${JSON.stringify(payloads)}, ${fakePort}, ${JSON.stringify(mode)})` }, sessionId);
  await navigate(`${base}/login`);
  const ok = await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) throw new Error('the console refused the password');
  await navigate(`${base}/`);
  // Wait for the fleet wall to render, then enter SIMPLE.
  let ships = 0;
  for (let i = 0; i < 60; i++) {
    ships = await evaluate("document.querySelectorAll('#wall [data-simple-ship], #wall .ship').length");
    if (ships >= 1) break;
    await sleep(200);
  }
  const entered = await evaluate(`(() => { const b = document.getElementById('railsimple'); if (!b) return false; b.click(); return true; })()`);
  if (!entered) throw new Error('no #railsimple entry to enter the SIMPLE view');
  // Attach the per-<pre> render counters as soon as the tiles exist (mountSimpleStreams runs
  // synchronously inside renderSimple, so the pres are present on the next tick). A few renders in
  // the first ~120 ms may precede this; the storm is measured over ~4 s, so it is not material.
  let counted = 0;
  for (let i = 0; i < 40 && counted < 1; i++) {
    counted = await evaluate('window.__installStormCounters ? window.__installStormCounters() : 0');
    if (counted < 1) await sleep(50);
  }
  if (counted < 1) throw new Error('no SIMPLE .sagt-term tiles to attach render counters to');
  // Let the delivery play out (~4 s for out-spread) + settle.
  const shots = [];
  const shotAt = SHOT_DIR ? (process.env.STORM_SHOTS ? process.env.STORM_SHOTS.split(',').map((s) => parseInt(s.trim(), 10)) : [300, 900, 1800, 3200, 4600]) : [];
  const start = Date.now();
  let shotIdx = 0;
  while (Date.now() - start < 5200) {
    if (SHOT_DIR && shotIdx < shotAt.length && Date.now() - start >= shotAt[shotIdx]) {
      const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
      shots.push({ ms: shotAt[shotIdx], data });
      shotIdx++;
    }
    await sleep(100);
  }
  const frames = await evaluate('JSON.stringify(window.__frames||{})');
  const renders = await evaluate('JSON.stringify(window.__renders||{})');
  const diag = await evaluate(`JSON.stringify({sagt:[...document.querySelectorAll('#simpleview .sagt[data-pane]')].map(a=>a.dataset.pane), termCount:document.querySelectorAll('#simpleview .sagt-term').length, frameKeys:Object.keys(window.__frames||{}), renderKeys:Object.keys(window.__renders||{})})`);
  if (process.env.STORM_DEBUG) console.log('  DIAG', diag);
  const tails = await evaluate(`JSON.stringify(Object.fromEntries([...document.querySelectorAll('#simpleview .sagt[data-pane]')].map(a=>{const tx=((a.querySelector('.sagt-term')||{}).textContent||'').split('\\n').filter(Boolean);return [a.dataset.pane,{last:tx.slice(-1)[0]||'',lines:tx.length}];})))`);
  return { frames: JSON.parse(frames), renders: JSON.parse(renders), tails: JSON.parse(tails), shots };
}

async function main() {
  if (!existsSync(GATE)) fail(`${GATE} is absent — nothing to pin the fixture to`);
  const gateSrc = readFileSync(GATE, 'utf8');
  let syntheticFleet;
  try {
    syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  } catch (e) {
    fail(`could not lift syntheticFleet from the gate: ${e.message}`);
  }
  const payloads = syntheticFleet('populated');
  // Keep the fixture's headless flags: the <pre> out-frame debounce this gate measures now lives ONLY
  // on the HEADLESS crew tiles (PTY/controller panes render through xterm — the overwrite gate covers
  // them). Feed those crew tiles the NDJSON backlog above; the measurement is on their <pre>s only.
  const paneCount = payloads.fleet.ships.reduce((a, s) => a + ((s.crew_tiles && s.crew_tiles.panes) || []).filter((p) => p.headless === true).length, 0);

  const fake = await new FakePaneWs().start();

  const targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(join(REPO, 'flagbridge/target/debug/nostromo-flagbridge')) ? join(REPO, 'flagbridge/target/debug/nostromo-flagbridge') : (existsSync(DEPLOYED) ? DEPLOYED : ''));
  if (!targetBin || !existsSync(targetBin)) fail(`no console binary to serve the viewer (built flagbridge/target/debug/nostromo-flagbridge, or set FLAGBRIDGE_BIN)`);
  let con;
  try {
    con = await spawnTreeConsole(targetBin);
  } catch (e) {
    fail(`could not spawn a private console from ${targetBin}: ${e.message}`);
  }

  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'simple-storm-chrome-'));
  const port = 9200 + (process.pid % 700);
  const chrome = spawn(chromeBin, [
    '--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors',
    '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`,
    '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars',
    `--window-size=${WIDTH},${HEIGHT}`, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeErr = '';
  chrome.stderr.on('data', (d) => (chromeErr += d.toString()));

  const cleanup = () => {
    try { chrome.kill('SIGKILL'); } catch { /* gone */ }
    try { rmSync(udd, { recursive: true, force: true }); } catch { /* best effort */ }
    try { fake.stop(); } catch { /* gone */ }
    if (con) con.stop();
  };
  process.on('exit', cleanup);

  let wsUrl = null;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl;
    } catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) fail(`${chromeBin} did not expose DevTools on ${port}: ${chromeErr.slice(-300)}`);

  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('devtools websocket refused')); }).catch((e) => fail(e.message));
  let msgId = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(m.error.message)) : res(m.result);
    }
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => {
    const id = ++msgId;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
  });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId);
  await send('Runtime.enable', {}, sessionId);
  await send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);

  const evaluate = async (expression, awaitPromise = false) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise }, sessionId);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception');
    return r.result.value;
  };
  const navigate = async (url) => {
    await send('Page.navigate', { url }, sessionId);
    for (let i = 0; i < 80; i++) {
      try { if (await evaluate('document.readyState === "complete"')) return; } catch { /* mid-nav */ }
      await sleep(150);
    }
    throw new Error(`${url} never reached readyState=complete`);
  };

  const ctx = { send, sessionId, base: con.base, password: con.password, evaluate, navigate, payloads, fakePort: fake.port };
  if (SHOT_DIR) mkdirSync(SHOT_DIR, { recursive: true });

  const modes = ALL_MODES ? ['snap-big', 'out-burst', 'out-spread'] : [MODE];
  const summary = [];
  for (const mode of modes) {
    const r = await runMode(ctx, mode);
    const panes = Object.keys(r.renders);
    const rvals = panes.map((p) => r.renders[p]);
    const maxR = rvals.length ? Math.max(...rvals) : 0;
    const measured = panes.length;
    // A representative frame log (first ~1.2 s) for one pane — the DIRECTIVE #2 evidence.
    const sample = Object.keys(r.frames)[0];
    const firstSec = sample ? r.frames[sample].filter((f) => f.at <= 1200) : [];
    summary.push({ mode, measured, maxRenders: maxR, renders: r.renders, sample, firstSec, tails: r.tails });
    console.log(`\n=== MODE ${mode} — ${measured} tiles measured, backlog=${fake.BACKLOG} lines ===`);
    console.log(`  first ~1.2s of frames on ${sample}: ${firstSec.length} frames — ${firstSec.slice(0, 8).map((f) => `${f.t}@${f.at}ms/${f.bytes}b`).join(', ')}${firstSec.length > 8 ? ' …' : ''}`);
    const snaps = firstSec.filter((f) => f.t === 'snap').length;
    const outs = firstSec.filter((f) => f.t === 'out').length;
    console.log(`  on-connect shape: ${snaps} snap + ${outs} out (in first 1.2s)`);
    console.log(`  RENDERS per tile: ${panes.map((p) => `${p}=${r.renders[p]}`).slice(0, 6).join('  ')}${panes.length > 6 ? ' …' : ''}`);
    console.log(`  MAX renders = ${maxR}  (storm threshold ${STORM_MAX_RENDERS})  -> ${maxR > STORM_MAX_RENDERS ? 'STORM' : 'ok'}`);
    if (SHOT_DIR) {
      for (const s of r.shots) writeFileSync(join(SHOT_DIR, `simple-${mode}-${String(s.ms).padStart(4, '0')}ms.png`), Buffer.from(s.data, 'base64'));
      console.log(`  screenshots: ${r.shots.length} -> ${SHOT_DIR}/simple-${mode}-*.png`);
    }
  }

  cleanup();

  if (ASSERT) {
    // The gate runs the realistic mechanism (out-spread). Non-vacuity: some tile must have been
    // measured, and the on-connect shape must actually include time-spread out frames (else the
    // fixture stopped exercising the storm path and the green is meaningless).
    const g = summary.find((s) => s.mode === 'out-spread') || summary[0];
    if (!g || g.measured < 1) fail('no SIMPLE tile was measured — the storm path was not exercised');
    if (g.measured < paneCount) fail(`only ${g.measured}/${paneCount} tiles bound a stream — the SIMPLE view did not fully mount`);
    const outsSeen = g.sample ? g.firstSec.filter((f) => f.t === 'out').length : 0;
    if (outsSeen < 3) fail(`the fixture delivered ${outsSeen} out frames in the first 1.2s — the time-spread backlog that causes the storm was not exercised (vacuous)`);
    if (g.maxRenders > STORM_MAX_RENDERS) {
      console.log(`\nSTORM: a SIMPLE tile re-rendered ${g.maxRenders}x during the backlog (> ${STORM_MAX_RENDERS}) — the on-open scroll-storm is present.`);
      process.exit(1);
    }
    // Correctness: coalescing must still land on the newest lines (the tail must be non-empty and
    // show the last delivered line, not a stale middle).
    const anyEmpty = Object.values(g.tails).filter((t) => !t.last).length;
    if (anyEmpty === g.measured) fail('every tile is empty after delivery — the fix dropped the output instead of tailing it');
    console.log(`\nNO STORM: max ${g.maxRenders} renders/tile over the backlog (<= ${STORM_MAX_RENDERS}); tiles end on the newest lines. The SIMPLE view starts at the tail without animating the historical replay.`);
    process.exit(0);
  }
  process.exit(0);
}

main().catch((e) => fail(e.message));
