#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/check-simple-modes.mjs — OP-5.12: the SIMPLE view has THREE modes and a visible TOGGLE.
//
// Operator 2026-09-07: the SIMPLE view must offer three modes, switched from the title bar —
//   (1) ALL   — the current grid, every term of every ship, the XO tile given a DISTINCT border;
//   (2) ZOOM  — one term filling the content area: an XO term is INTERACTIVE (send commands via the
//               console's arm-control path); a crew term is read-only but SCROLLABLE;
//   (3) XOs   — one tile per ship, just its XO.
// Toggle ALL<->XOs in the title bar; ENTER ZOOM by clicking a term; a BACK control returns to the
// prior grid. This drives a PRIVATE console (the operator's live console is NEVER touched), points
// every per-pane ws at a fake server replaying ANSI-COLOURED output (so the same renders also
// evidence OP-5.13 colour), and asserts the modes + the toggle STRUCTURE and BINDING, capturing one
// screenshot per mode for the controller to open (DIRECTIVE #4).
//
//   node bin/check-simple-modes.mjs --assert                    # the gate: exit 0 pass / 1 fail / 2 not-measured
//   node bin/check-simple-modes.mjs --shot reports/renders       # ALSO write simple-{all,xos,zoom-xo,zoom-crew}.png
//
// Proven RED against origin/main (no toggle, no zoom, no XOs mode) and GREEN against this branch.
// Use FLAGBRIDGE_BIN=<debug binary> to render THIS tree's viewer (the deployed release embeds the
// old viewer); the default already prefers flagbridge/target/debug (rust-embed serves it from disk).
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
const SHOT_DIR = argOf('--shot', '');
const WIDTH = parseInt(argOf('--width', '1680'), 10);
const HEIGHT = parseInt(argOf('--height', '1050'), 10);

function notMeasured(why) {
  console.log(`NOT MEASURED: ${why}`);
  console.log('This is a FAILURE, not a skip — a mode set that was not measured is not proof.');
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
    else if (src[k] === '}') { if (--depth === 0) return src.slice(i, k + 1); }
  }
  throw new Error(`unbalanced braces extracting ${name}`);
}

// ---- a minimal RFC6455 server (server->client text frames only) — same as flagbridge-simple-storm ----
const WS_GUID = '11c29d0f-7f99-45c2-aaa8-239089e0592c';
const wsAccept = (key) => createHash('sha1').update(key + WS_GUID).digest('base64');
function wsFrame(text) {
  const payload = Buffer.from(text, 'utf8');
  const len = payload.length;
  let header;
  if (len < 126) header = Buffer.from([0x81, len]);
  else if (len < 65536) { header = Buffer.alloc(4); header[0] = 0x81; header[1] = 126; header.writeUInt16BE(len, 2); }
  else { header = Buffer.alloc(10); header[0] = 0x81; header[1] = 127; header.writeBigUInt64BE(BigInt(len), 2); }
  return Buffer.concat([header, payload]);
}
const b64 = (s) => Buffer.from(s, 'utf8').toString('base64');
async function freePort() {
  return new Promise((res, rej) => {
    const s = netServer();
    s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); });
    s.on('error', rej);
  });
}

// A realistic ANSI-COLOURED Claude-Code-style transcript — this is what the renders SHOW, so OP-5.13
// (colour, not monochrome) is visible in the same screenshots that evidence OP-5.12. SGR foreground
// colours + bold, exactly what ansiRenderTail renders; a mix so the palette is exercised.
// A headless (crew) pane's stream is NDJSON events; the console projects them through
// ndjEventToLines() (which emits ANSI colour) into the cheap coloured <pre>. Feed valid events so
// the crew tiles render exactly as production does.
function ndjsonLines(n, tag) {
  const evs = [
    JSON.stringify({ type: 'system', subtype: 'init', session_id: `${tag}sess`, model: 'Sonnet 5' }),
    JSON.stringify({ type: 'assistant', message: { content: [{ type: 'text', text: `committed 4 files (${tag})` }, { type: 'tool_use', name: 'Bash' }] } }),
    JSON.stringify({ type: 'user' }),
    JSON.stringify({ type: 'result', is_error: false, total_cost_usd: 0.0021, result: 'green' }),
    JSON.stringify({ type: 'assistant', message: { content: [{ type: 'tool_use', name: 'Read' }] } }),
  ];
  const out = [];
  for (let i = 0; i < n; i++) out.push(evs[i % evs.length]);
  return out;
}
const isCtl = (pane) => /(?:^|[-_])ctl$/.test(pane); // the controller/XO pane id in the fixture ends -ctl
const E = '\x1b';
function colouredLines(n, tag) {
  const palette = [
    `${E}[1m${E}[36m● Bash${E}[0m${E}[2m(git -C ~/src/${tag} status --porcelain)${E}[0m`,
    `${E}[32m  ✔${E}[0m committed ${E}[1m4 files${E}[0m to ${E}[34mw1/simple-color-xo-border${E}[0m`,
    `${E}[33m  ⚠${E}[0m 2 rustfmt hunks pending — ${E}[2mhand-fix only your own lines${E}[0m`,
    `${E}[31m  ✗${E}[0m 1 check RED: ${E}[1m${E}[31mcheck-simple-modes${E}[0m (expected until this lands)`,
    `${E}[35m● Read${E}[0m ${E}[2mflagbridge/viewer/assets/app.js${E}[0m ${E}[90m(2600-2900)${E}[0m`,
    `${E}[36m  → renderSimple dispatch: ALL / XOs / ZOOM${E}[0m`,
    `${E}[38;5;208m  tool_use${E}[0m ${E}[38;2;120;200;255mansiRenderTail${E}[0m emitted ${E}[1m37${E}[0m spans`,
    `${E}[2m${E}[37m  · reconciling roster row ${tag} — plan step %/31, dod %/8${E}[0m`,
  ];
  const out = [];
  for (let i = 0; i < n; i++) out.push(palette[i % palette.length].replace('%/31', `${i % 31}/31`).replace('%/8', `${i % 8}/8`));
  return out;
}

class FakePaneWs {
  constructor() { this.conns = []; this.BACKLOG = 180; }
  async start() {
    this.port = await freePort();
    this.server = createServer((_req, res) => { res.writeHead(426); res.end('upgrade required'); });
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
    const rec = { socket, pane, timers: [], dead: false };
    this.conns.push(rec);
    socket.on('error', () => (rec.dead = true));
    socket.on('close', () => (rec.dead = true));
    const send = (obj) => { if (rec.dead) return; try { socket.write(wsFrame(JSON.stringify(obj))); } catch { rec.dead = true; } };
    // A snap tail (the historical buffer) then a few live out frames — the real ship_terminal_ws
    // shape. The controller (XO) is a PTY -> raw ANSI (renders through xterm); a crew pane is
    // headless -> NDJSON events (render through the coloured <pre>).
    const ctl = isCtl(pane);
    const lines = ctl ? colouredLines(this.BACKLOG, pane) : ndjsonLines(this.BACKLOG, pane);
    let seq = 1;
    send({ t: 'snap', id: pane, seq: seq++, b64: b64(lines.join('\n') + '\n') });
    let i = 0;
    const step = () => {
      if (rec.dead || i >= 24) return;
      const more = ctl ? colouredLines(2, `${pane}+${i}`) : ndjsonLines(2, `${pane}+${i}`);
      send({ t: 'out', id: pane, seq: seq++, b64: b64(more.join('\n') + '\n') });
      i += 1;
      rec.timers.push(setTimeout(step, 120));
    };
    rec.timers.push(setTimeout(step, 120));
  }
  stop() {
    for (const c of this.conns) { for (const t of c.timers) clearTimeout(t); try { c.socket.destroy(); } catch { /* gone */ } }
    return new Promise((r) => this.server.close(r));
  }
}

// In-page: fetch override (fleet/questions/usage + ship-detail scope=control so ZOOM-XO renders the
// input row) + WebSocket override → the fake per-pane server. The 2 s poll is frozen for determinism.
function pageInit(payloads, fakePort) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (u.startsWith('/api/usage')) return json({});
    // Ship DETAIL — control scope so the ZOOM-on-XO interactive input row renders (the operator's
    // "DALLAS qualifies" case). crew_panes echoed from the fleet card so the shape is faithful.
    const md = u.match(/^\/api\/ships\/([^/?]+)\/scrollback/);
    if (md) return json({ text: 'earlier scrollback…\n(deeper history on demand)\n' });
    const m = u.match(/^\/api\/ships\/([^/?]+)$/);
    if (m) {
      const iid = decodeURIComponent(m[1]);
      const ship = (P.fleet.ships || []).find((s) => s.instance_id === iid) || {};
      return json({ instance_id: iid, scope: 'control', crew_panes: (ship.crew_tiles && ship.crew_tiles.panes) || [], summary: null });
    }
    return realFetch(url, opts);
  };
  window.setInterval = () => 0; // freeze the 2 s poll so the DOM is deterministic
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
  if (!existsSync(GATE)) notMeasured(`${GATE} is absent — nothing to pin the fixture to`);
  let syntheticFleet;
  try {
    syntheticFleet = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  } catch (e) { notMeasured(`could not lift syntheticFleet from the gate: ${e.message}`); }
  const payloads = syntheticFleet('populated');
  // Keep the fixture's headless flags AS-IS: the controller (XO) is headless:false (PTY -> xterm),
  // crew are headless:true (-> <pre>). This is the discriminator the fix keys on.
  const wantShips = (payloads.fleet.ships || []).length;
  const wantSubs = payloads.fleet.ships.reduce((a, s) => a + ((s.crew_tiles && s.crew_tiles.panes) || []).length, 0);
  if (wantShips < 2) notMeasured(`the fixture yielded ${wantShips} ships — need ≥2 to tell ALL from XOs`);

  const fake = await new FakePaneWs().start();
  const targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(join(REPO, 'flagbridge/target/debug/nostromo-flagbridge')) ? join(REPO, 'flagbridge/target/debug/nostromo-flagbridge') : (existsSync(DEPLOYED) ? DEPLOYED : ''));
  if (!targetBin || !existsSync(targetBin)) notMeasured('no console binary (build flagbridge/target/debug/nostromo-flagbridge, or set FLAGBRIDGE_BIN)');
  let con;
  try { con = await spawnTreeConsole(targetBin); } catch (e) { notMeasured(`could not spawn a private console from ${targetBin}: ${e.message}`); }

  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'simple-modes-chrome-'));
  const port = 9300 + (process.pid % 600);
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
    try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) notMeasured(`${chromeBin} did not expose DevTools on ${port}: ${chromeErr.slice(-300)}`);

  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('devtools websocket refused')); }).catch((e) => notMeasured(e.message));
  let msgId = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); }
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const id = ++msgId; pending.set(id, { res, rej }); ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params })); });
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
    for (let i = 0; i < 80; i++) { try { if (await evaluate('document.readyState === "complete"')) return; } catch { /* mid-nav */ } await sleep(150); }
    throw new Error(`${url} never reached readyState=complete`);
  };
  const shoot = async (name) => {
    if (!SHOT_DIR) return;
    const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
    writeFileSync(join(SHOT_DIR, `${name}.png`), Buffer.from(data, 'base64'));
  };
  if (SHOT_DIR) mkdirSync(SHOT_DIR, { recursive: true });

  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${pageInit.toString()})(${JSON.stringify(payloads)}, ${fake.port})` }, sessionId);
  await navigate(`${con.base}/login`);
  const ok = await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(con.password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) notMeasured('the console refused the password');
  await navigate(`${con.base}/`);
  let ships = 0;
  for (let i = 0; i < 60; i++) { ships = await evaluate("document.querySelectorAll('#wall [data-simple-ship], #wall .ship').length"); if (ships >= wantShips) break; await sleep(200); }
  if (ships < wantShips) notMeasured(`the wall rendered ${ships}/${wantShips} ships — an empty console cannot evidence the modes`);
  const entered = await evaluate(`(() => { const b = document.getElementById('railsimple'); if (!b) return false; b.click(); return true; })()`);
  if (!entered) notMeasured('no #railsimple entry to enter the SIMPLE view');
  await sleep(1500); // let the xterm emulators mount + paint the snap

  const fails = [];
  const F = (c, m) => { if (!c) fails.push(m); return c; };
  // xterm renders palette colours as `.xterm-fg-N` classes and 256/truecolor as inline `color:`
  // styles — count both so "the emulator rendered ANSI colour" is measured for either.
  const XTC = `span[style*="color"], [class*="xterm-fg"]`;

  // ---- MODE 1 · ALL — XO tiles render through xterm; crew tiles keep the cheap <pre> -----------
  const all = await evaluate(`(() => {
    const toggle = [...document.querySelectorAll('#simpleview .sbanner [data-smode]')].map((b) => ({ m: b.dataset.smode, on: b.classList.contains('on') }));
    const subs = [...document.querySelectorAll('#simpleview .sagt[data-pane]')];
    const xo = subs.filter((a) => a.dataset.xo === '1');
    const crew = subs.filter((a) => a.dataset.xo !== '1');
    return {
      mode: document.body.dataset.view,
      toggle,
      ships: document.querySelectorAll('#simpleview .sship').length,
      subs: subs.length,
      xoTiles: xo.length,
      xoXterm: xo.filter((a) => a.querySelector('.xterm')).length,
      xoColour: xo.reduce((n, a) => n + a.querySelectorAll('.xterm ${XTC}').length, 0),
      crewTiles: crew.length,
      crewPre: crew.filter((a) => a.querySelector('pre.sagt-term') && !a.querySelector('.xterm')).length,
      crewColour: document.querySelectorAll('#simpleview .sagt:not(.xo) pre.sagt-term span[style*="color"]').length,
      xoDistinct: xo.length ? getComputedStyle(xo[0]).borderTopColor : null,
      crewBorder: crew.length ? getComputedStyle(crew[0]).borderTopColor : null,
      bound: subs.filter((a) => a.getAttribute('data-ws-open') === '1' && a.dataset.ship && a.dataset.pane).length,
    };
  })()`);
  F(all.mode === 'simple', `ALL: entering SIMPLE left body[data-view]=${JSON.stringify(all.mode)}`);
  F(all.toggle.length === 2 && all.toggle.some((t) => t.m === 'all') && all.toggle.some((t) => t.m === 'xos'), `ALL: the banner has no ALL|XOs toggle (found ${JSON.stringify(all.toggle)})`);
  F(all.toggle.find((t) => t.m === 'all')?.on === true, 'ALL: the ALL segment is not marked active on entry');
  F(all.ships >= wantShips, `ALL: ${all.ships}/${wantShips} ship tiles`);
  F(all.subs >= wantSubs, `ALL: ${all.subs}/${wantSubs} agent sub-tiles — ALL shows every term`);
  F(all.xoTiles >= wantShips, `ALL: ${all.xoTiles} XO tiles — expected ≥ one per ship (${wantShips})`);
  F(all.xoXterm === all.xoTiles, `ALL: only ${all.xoXterm}/${all.xoTiles} XO (PTY) tiles render through xterm — a PTY pane must use the emulator (overwrites the spinner in place), not a cursor-blind <pre>`);
  F(all.xoColour > 0, 'ALL: the XO xterm rendered no ANSI colour');
  F(all.crewPre >= all.crewTiles && all.crewTiles > 0, `ALL: ${all.crewPre}/${all.crewTiles} crew tiles use the cheap <pre> — headless crew must keep <pre>, not an emulator`);
  F(all.crewColour > 0, 'ALL: the crew <pre> rendered no colour (OP-5.13)');
  F(all.xoDistinct !== all.crewBorder, `ALL: the XO tile border (${all.xoDistinct}) is not distinct from the crew border (${all.crewBorder})`);
  F(all.bound >= wantSubs, `ALL: ${all.bound}/${wantSubs} sub-tiles bound to a live ws stream`);
  await shoot('simple-all');

  // ---- MODE 3 · XOs — one XO (xterm) tile per ship ---------------------------------------------
  const xosBtn = await evaluate(`(() => { const b = document.querySelector('#simpleview [data-smode="xos"]'); if (!b) return false; b.click(); return true; })()`);
  F(xosBtn, 'XOs: no [data-smode="xos"] toggle button to click');
  await sleep(1000);
  const xos = await evaluate(`(() => {
    const subs = [...document.querySelectorAll('#simpleview .sagt[data-pane]')];
    return {
      onSeg: (document.querySelector('#simpleview [data-smode="xos"]')||{}).classList?.contains('on') || false,
      ships: document.querySelectorAll('#simpleview .sship').length,
      subs: subs.length,
      allXo: subs.length > 0 && subs.every((a) => a.dataset.xo === '1'),
      xterm: subs.filter((a) => a.querySelector('.xterm')).length,
      bound: subs.filter((a) => a.getAttribute('data-ws-open') === '1').length,
    };
  })()`);
  F(xos.onSeg, 'XOs: the XOs segment did not become active after clicking it');
  F(xos.subs === xos.ships, `XOs: ${xos.subs} sub-tiles for ${xos.ships} ships — XOs must show exactly one (the XO) per ship`);
  F(xos.subs < wantSubs, `XOs: ${xos.subs} sub-tiles is not fewer than ALL's ${wantSubs} — XOs did not filter to the XO`);
  F(xos.allXo, 'XOs: a sub-tile that is not an XO is showing — XOs must show ONLY the XO of each ship');
  F(xos.xterm === xos.subs, `XOs: ${xos.xterm}/${xos.subs} XO tiles render through xterm`);
  F(xos.bound >= xos.subs, `XOs: ${xos.bound}/${xos.subs} XO tiles bound to a live stream`);
  await shoot('simple-xos');

  // ---- MODE 2 · ZOOM on a CREW term (headless -> read-only, scrollable <pre>) ------------------
  await evaluate(`(() => { const b = document.querySelector('#simpleview [data-smode="all"]'); if (b) b.click(); })()`);
  await sleep(700);
  const crewClicked = await evaluate(`(() => { const c = [...document.querySelectorAll('#simpleview .sagt[data-pane]')].find((a) => a.dataset.xo !== '1'); if (!c) return null; c.click(); return c.dataset.pane; })()`);
  F(!!crewClicked, 'ZOOM-crew: found no crew tile to click');
  await sleep(1000);
  const zc = await evaluate(`(() => {
    const z = document.querySelector('#simpleview .szoom');
    const term = document.querySelector('#simpleview pre.szoom-term');
    return {
      hasZoom: !!z,
      isXo: z ? z.hasAttribute('data-xo') : null,
      isPre: !!term,
      hasXterm: !!document.querySelector('#simpleview .szoom .xterm'),
      readonlyNote: !!document.querySelector('#simpleview .szoom-ro'),
      hasCtl: !!document.querySelector('#simpleview .szoom-ctl'),
      hasBack: !!document.getElementById('simplezback'),
      overflowY: term ? getComputedStyle(term).overflowY : null,
      scrollable: term ? term.scrollHeight > term.clientHeight + 4 : false,
      colourSpans: document.querySelectorAll('#simpleview pre.szoom-term span[style*="color"]').length,
    };
  })()`);
  F(zc.hasZoom, 'ZOOM-crew: clicking a crew term did not enter ZOOM (.szoom absent)');
  F(zc.isXo === false, 'ZOOM-crew: a crew term rendered the XO (data-xo) treatment');
  F(zc.isPre && !zc.hasXterm, 'ZOOM-crew: a headless crew term must render as a <pre>, not an xterm');
  F(zc.readonlyNote && !zc.hasCtl, 'ZOOM-crew: a crew term must be read-only (the lock note, NOT the interactive input row)');
  F(zc.hasBack, 'ZOOM-crew: no ◂ BACK control to return to the grid');
  F(/(auto|scroll)/.test(zc.overflowY || ''), `ZOOM-crew: the term is not scrollable (overflow-y=${zc.overflowY})`);
  F(zc.scrollable, 'ZOOM-crew: the term content does not overflow — a read-back window that cannot scroll');
  F(zc.colourSpans > 0, 'ZOOM-crew: 0 colour spans — the zoomed term is monochrome');
  await shoot('simple-zoom-crew');

  // ---- MODE 2 · ZOOM on the XO term (PTY -> xterm, interactive) --------------------------------
  await evaluate(`(() => { const b = document.getElementById('simplezback'); if (b) b.click(); })()`);
  await sleep(700);
  const gridBack = await evaluate("!!document.querySelector('#simpleview .sfleet') && !document.querySelector('#simpleview .szoom')");
  F(gridBack, 'BACK: ◂ BACK did not return ZOOM to the grid');
  const xoClicked = await evaluate(`(() => { const c = [...document.querySelectorAll('#simpleview .sagt[data-pane]')].find((a) => a.dataset.xo === '1'); if (!c) return null; c.click(); return c.dataset.pane; })()`);
  F(!!xoClicked, 'ZOOM-xo: found no XO tile to click');
  await sleep(1400); // buildZoomControl awaits /api/ships/:id for scope; xterm mounts + paints
  const zx = await evaluate(`(() => {
    const z = document.querySelector('#simpleview .szoom');
    return {
      hasZoom: !!z,
      isXo: z ? z.hasAttribute('data-xo') : null,
      hasXterm: !!document.querySelector('#simpleview .szoom .xterm'),
      hasCtl: !!document.querySelector('#simpleview .szoom-ctl'),
      hasInput: !!document.getElementById('sztext'),
      hasArm: !!document.getElementById('szarm'),
      hasKeys: document.querySelectorAll('#simpleview .szoom-ctl .szkey').length,
      readonlyNote: !!document.querySelector('#simpleview .szoom-ro'),
      xtermColour: document.querySelectorAll('#simpleview .szoom .xterm ${XTC}').length,
    };
  })()`);
  F(zx.hasZoom && zx.isXo === true, 'ZOOM-xo: clicking the XO did not enter the XO-distinct ZOOM (.szoom[data-xo])');
  F(zx.hasXterm, 'ZOOM-xo: the XO term did not render through xterm (a PTY must use the emulator)');
  F(zx.hasCtl && zx.hasInput && zx.hasArm, 'ZOOM-xo: the XO term is not interactive (missing the arm/input row) under control scope');
  F(zx.hasKeys >= 1, 'ZOOM-xo: the interactive row has no control keys (⏎/esc/C-c)');
  F(!zx.readonlyNote, 'ZOOM-xo: the XO term is showing the read-only note instead of the input row');
  F(zx.xtermColour > 0, 'ZOOM-xo: 0 colour in the zoomed XO xterm');
  await shoot('simple-zoom-xo');

  cleanup();

  console.log(`ALL: ${all.subs} sub-tiles — ${all.xoXterm}/${all.xoTiles} XO tiles are xterm (colour ${all.xoColour}), ${all.crewPre}/${all.crewTiles} crew are <pre> (colour ${all.crewColour}); border XO ${all.xoDistinct} vs crew ${all.crewBorder}; ${all.bound} bound`);
  console.log(`XOs: ${xos.subs} XO tiles for ${xos.ships} ships (all XO=${xos.allXo}, xterm ${xos.xterm})`);
  console.log(`ZOOM-crew: <pre>=${zc.isPre} xterm=${zc.hasXterm} readonly=${zc.readonlyNote} scrollable=${zc.scrollable} spans=${zc.colourSpans}`);
  console.log(`ZOOM-xo: xterm=${zx.hasXterm} interactive input=${zx.hasInput} arm=${zx.hasArm} keys=${zx.hasKeys} colour=${zx.xtermColour}`);
  if (SHOT_DIR) console.log(`screenshots -> ${SHOT_DIR}/simple-{all,xos,zoom-crew,zoom-xo}.png`);
  if (fails.length) {
    console.log(`\nSIMPLE MODES NOT AS ASKED: ${fails.length} finding(s)`);
    for (const f of fails) console.log(`  ✗ ${f}`);
    process.exit(1);
  }
  console.log(`\nSIMPLE MODES: ALL + XOs + ZOOM + the ALL|XOs toggle + ◂ BACK all present; PTY (XO) tiles render through xterm, headless crew through the coloured <pre>, both bound and colour-rendered.`);
  process.exit(0);
}

main().catch((e) => notMeasured(e.message));
