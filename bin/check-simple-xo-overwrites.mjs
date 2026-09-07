#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/check-simple-xo-overwrites.mjs — THE root-cause storm regression gate.
//
// ROOT CAUSE (byte-grounded, cso-w6 capture 2026-09-07 — DIRECTIVE #2): the XO/controller pane is a
// fullscreen-TUI pty whose spinner + status region redraw IN PLACE via cursor-up (\x1b[NA) +
// carriage-return. A cursor-blind `<pre>` (stripAnsi/ansiRenderTail) DROPS the cursor moves and
// APPENDS every reprinted line, so the tile floods with the status region over and over = the
// on-open "scroll storm". An xterm INTERPRETS the cursor moves and OVERWRITES the region in place,
// so the tile shows a stable spinner. The fix renders PTY panes through xterm.
//
// This drives a PRIVATE console (the live console is NEVER touched), points the XO pane's ws at a
// fake server that replays a realistic SPINNER-REDRAW stream (cursor-up + reprint, each frame's
// status line tagged with a UNIQUE "frame N"), and measures how many DISTINCT "frame N" values are
// present in the XO tile's rendered content at the end:
//   * xterm (the fix)  -> the redraws OVERWRITE in place, so only the latest frame is on screen  -> ~1.
//   * <pre> (pre-fix)  -> every reprint is APPENDED, so the visible tail is full of distinct frames -> many.
// Proven RED against the <pre> path and GREEN against the xterm path.
//
//   node bin/check-simple-xo-overwrites.mjs      # exit 0 pass / 1 fail (flood) / 2 not-measured
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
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
const FRAMES = 140;                 // spinner redraws sent as time-spread out frames
const MAX_DISTINCT_FRAMES = 4;      // xterm overwrites -> ~1 on screen; a flood shows dozens

function notMeasured(why) { console.log(`NOT MEASURED: ${why}`); console.log('A storm that was not measured is not proof.'); process.exit(2); }
function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`\`function ${name}(\` is no longer in ${GATE}`);
  let depth = 0; const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) { if (src[k] === '{') depth++; else if (src[k] === '}') { if (--depth === 0) return src.slice(i, k + 1); } }
  throw new Error(`unbalanced braces extracting ${name}`);
}

// ---- minimal RFC6455 server (server->client text frames) ----
const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
const wsAccept = (key) => createHash('sha1').update(key + WS_GUID).digest('base64');
function wsFrame(text) {
  const p = Buffer.from(text, 'utf8'); const len = p.length; let h;
  if (len < 126) h = Buffer.from([0x81, len]);
  else if (len < 65536) { h = Buffer.alloc(4); h[0] = 0x81; h[1] = 126; h.writeUInt16BE(len, 2); }
  else { h = Buffer.alloc(10); h[0] = 0x81; h[1] = 127; h.writeBigUInt64BE(BigInt(len), 2); }
  return Buffer.concat([h, p]);
}
const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
async function freePort() { return new Promise((res, rej) => { const s = netServer(); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); }); s.on('error', rej); }); }

const E = '\x1b';
// A faithful reproduction of the captured behaviour: a 2-line status region redrawn IN PLACE via
// cursor-up, each redraw's spinner line tagged with a unique frame counter.
const STATUS_ROWS = 2;
function snapBytes() {
  const staticLines = ['building the flag bridge…', `${E}[36m● Bash${E}[0m(cargo build -p flagbridge)`, '  compiling flagbridge v0.1.0'];
  return staticLines.join('\r\n') + `\r\n${E}[33m⠋ Thinking…${E}[0m frame 0\r\n${E}[2m(esc to interrupt)${E}[0m\r\n`;
}
function redrawFrame(i) {
  // up 2 lines, then reprint the 2 status lines (erase-to-EOL each), leaving the cursor below.
  return `${E}[${STATUS_ROWS}A\r${E}[K${E}[33m⠋ Thinking…${E}[0m frame ${i}\r\n${E}[K${E}[2m(esc to interrupt)${E}[0m\r\n`;
}
function ndjsonLines(n) {
  const evs = [
    JSON.stringify({ type: 'assistant', message: { content: [{ type: 'text', text: 'committed 4 files' }, { type: 'tool_use', name: 'Bash' }] } }),
    JSON.stringify({ type: 'result', is_error: false, total_cost_usd: 0.002, result: 'green' }),
  ];
  const out = []; for (let i = 0; i < n; i++) out.push(evs[i % evs.length]); return out;
}
const isCtl = (pane) => /(?:^|[-_])ctl$/.test(pane);

class FakePaneWs {
  constructor() { this.conns = []; }
  async start() {
    this.port = await freePort();
    this.server = createServer((_r, res) => { res.writeHead(426); res.end('upgrade required'); });
    this.server.on('upgrade', (req, socket) => this.onUpgrade(req, socket));
    await new Promise((r) => this.server.listen(this.port, '127.0.0.1', r));
    return this;
  }
  onUpgrade(req, socket) {
    const key = req.headers['sec-websocket-key']; if (!key) return socket.destroy();
    socket.write(['HTTP/1.1 101 Switching Protocols', 'Upgrade: websocket', 'Connection: Upgrade', `Sec-WebSocket-Accept: ${wsAccept(key)}`, '', ''].join('\r\n'));
    const u = new URL(req.url, 'http://x'); const pane = u.searchParams.get('pane') || 'p?';
    const rec = { socket, timers: [], dead: false };
    this.conns.push(rec);
    socket.on('error', () => (rec.dead = true));
    socket.on('close', () => (rec.dead = true));
    const send = (o) => { if (rec.dead) return; try { socket.write(wsFrame(JSON.stringify(o))); } catch { rec.dead = true; } };
    let seq = 1;
    if (!isCtl(pane)) { send({ t: 'snap', id: pane, seq: seq++, b64: b64(ndjsonLines(12).join('\n') + '\n') }); return; }
    // the XO/controller: a static snap with the status region, then the spinner redraws over time.
    send({ t: 'snap', id: pane, seq: seq++, b64: b64(snapBytes()) });
    let i = 1;
    const step = () => {
      if (rec.dead || i > FRAMES) return;
      send({ t: 'out', id: pane, seq: seq++, b64: b64(redrawFrame(i)) });
      i += 1;
      rec.timers.push(setTimeout(step, 30));
    };
    rec.timers.push(setTimeout(step, 30));
  }
  stop() { for (const c of this.conns) { for (const t of c.timers) clearTimeout(t); try { c.socket.destroy(); } catch { /* gone */ } } return new Promise((r) => this.server.close(r)); }
}

function pageInit(payloads, fakePort) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (o) => Promise.resolve(new Response(JSON.stringify(o), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (u.startsWith('/api/usage')) return json({});
    const m = u.match(/^\/api\/ships\/([^/?]+)$/);
    if (m) return json({ instance_id: decodeURIComponent(m[1]), scope: 'view', crew_panes: [] });
    return realFetch(url, opts);
  };
  const RealWS = window.WebSocket;
  window.WebSocket = class extends RealWS {
    constructor(url, protocols) {
      let u = String(url);
      const m = u.match(/\/api\/ships\/[^/]+\/ws\?pane=([^&]+)/);
      if (m) u = `ws://127.0.0.1:${fakePort}/?pane=${encodeURIComponent(decodeURIComponent(m[1]))}`;
      super(u, protocols);
    }
  };
}

async function main() {
  if (!existsSync(GATE)) notMeasured(`${GATE} is absent`);
  let syntheticFleet;
  try { syntheticFleet = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')'); }
  catch (e) { notMeasured(`could not lift syntheticFleet: ${e.message}`); }
  const payloads = syntheticFleet('populated');
  // keep the fixture's headless flags (controller headless:false -> xterm; crew headless:true -> <pre>)
  const hasCtl = (payloads.fleet.ships || []).some((s) => ((s.crew_tiles && s.crew_tiles.panes) || []).some((p) => p.role === 'controller' && p.headless === false));
  if (!hasCtl) notMeasured('the fixture has no non-headless controller pane — the PTY xterm path cannot be exercised');

  const fake = await new FakePaneWs().start();
  const targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(join(REPO, 'flagbridge/target/debug/nostromo-flagbridge')) ? join(REPO, 'flagbridge/target/debug/nostromo-flagbridge') : (existsSync(DEPLOYED) ? DEPLOYED : ''));
  if (!targetBin || !existsSync(targetBin)) notMeasured('no console binary (build flagbridge/target/debug/nostromo-flagbridge or set FLAGBRIDGE_BIN)');
  let con;
  try { con = await spawnTreeConsole(targetBin); } catch (e) { notMeasured(`could not spawn a private console: ${e.message}`); }

  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'simple-overwrite-chrome-'));
  const port = 9500 + (process.pid % 400);
  const chrome = spawn(chromeBin, ['--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1680,1050', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeErr = ''; chrome.stderr.on('data', (d) => (chromeErr += d.toString()));
  const cleanup = () => { try { chrome.kill('SIGKILL'); } catch { /* gone */ } try { rmSync(udd, { recursive: true, force: true }); } catch { /* best */ } try { fake.stop(); } catch { /* gone */ } if (con) con.stop(); };
  process.on('exit', cleanup);

  let wsUrl = null; const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* not up */ } if (!wsUrl) await sleep(150); }
  if (!wsUrl) notMeasured(`${chromeBin} did not expose DevTools on ${port}: ${chromeErr.slice(-300)}`);
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('devtools ws refused')); }).catch((e) => notMeasured(e.message));
  let msgId = 0; const pending = new Map();
  ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const id = ++msgId; pending.set(id, { res, rej }); ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId);
  await send('Runtime.enable', {}, sessionId);
  const evaluate = async (expression, awaitPromise = false) => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise }, sessionId); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception'); return r.result.value; };
  const navigate = async (url) => { await send('Page.navigate', { url }, sessionId); for (let i = 0; i < 80; i++) { try { if (await evaluate('document.readyState === "complete"')) return; } catch { /* mid-nav */ } await sleep(150); } throw new Error(`${url} never reached complete`); };

  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${pageInit.toString()})(${JSON.stringify(payloads)}, ${fake.port})` }, sessionId);
  await navigate(`${con.base}/login`);
  const ok = await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(con.password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) notMeasured('the console refused the password');
  await navigate(`${con.base}/`);
  let ships = 0;
  for (let i = 0; i < 60; i++) { ships = await evaluate("document.querySelectorAll('#wall [data-simple-ship], #wall .ship').length"); if (ships >= 1) break; await sleep(200); }
  if (ships < 1) notMeasured('the wall never rendered a ship');
  const entered = await evaluate(`(() => { const b = document.getElementById('railsimple'); if (!b) return false; b.click(); return true; })()`);
  if (!entered) notMeasured('no #railsimple entry to enter SIMPLE');

  // let the whole redraw stream play out (FRAMES * 30ms ~= 4.2s) + settle
  await sleep(FRAMES * 30 + 1500);

  const r = await evaluate(`(() => {
    const xo = document.querySelector('#simpleview .sagt.xo[data-pane]');
    if (!xo) return { err: 'no XO tile' };
    const term = xo.querySelector('.sagt-term');
    const txt = (term ? term.textContent : '') || '';
    const frames = (txt.match(/frame \\d+/g) || []);
    const distinct = new Set(frames);
    const nums = [...distinct].map((s) => parseInt(s.replace('frame ', ''), 10)).filter((x) => !isNaN(x));
    return {
      isXterm: !!xo.querySelector('.xterm'),
      isPre: !!xo.querySelector('pre.sagt-term'),
      distinctFrames: distinct.size,
      maxFrame: nums.length ? Math.max(...nums) : 0,
      totalFrameTokens: frames.length,
      sample: [...distinct].slice(0, 6),
    };
  })()`);
  cleanup();

  if (r.err) notMeasured(r.err);
  console.log(`XO tile: ${r.isXterm ? 'xterm' : r.isPre ? '<pre>' : 'unknown'} · distinct "frame N" on screen = ${r.distinctFrames} (tokens ${r.totalFrameTokens}, latest frame ${r.maxFrame}) · sample ${JSON.stringify(r.sample)}`);

  // NON-VACUITY: the stream must actually have advanced well past MAX_DISTINCT_FRAMES, or a small
  // count is meaningless (nothing was sent). The latest frame proves the tile is live, not frozen.
  if (r.maxFrame < 60) notMeasured(`the XO tile only reached frame ${r.maxFrame} (<60) — the redraw stream did not play out, so bounded-ness is not proven`);

  if (!r.isXterm || r.distinctFrames > MAX_DISTINCT_FRAMES) {
    console.log(`\nSTORM: the XO tile shows ${r.distinctFrames} distinct spinner frames at once (> ${MAX_DISTINCT_FRAMES})` + (r.isXterm ? '' : ' and is NOT an xterm') + ` — the cursor-redraws were APPENDED (flood), not overwritten in place.`);
    process.exit(1);
  }
  console.log(`\nNO STORM: the XO renders through xterm and shows ${r.distinctFrames} spinner frame(s) at once after ${r.maxFrame} redraws — the spinner OVERWRITES in place, it does not flood. Root-cause storm closed.`);
  process.exit(0);
}

main().catch((e) => notMeasured(e.message));
