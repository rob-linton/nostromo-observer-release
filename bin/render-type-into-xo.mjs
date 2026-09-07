#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// render-type-into-xo.mjs — DIRECTIVE #4 render of the ARMED "type into the selected XO tile" state
// (S2.13), in the operator's ACTUAL condition: the SIMPLE tile view, the XO tile zoomed, the ZOOM
// arm active, and the one-time XO confirm having been given (so keystrokes flow to the XO).
//
// No live fleet: spawns the DEBUG console (serves THIS tree's viewer/ from disk), installs a
// fetch-override that returns a DALLAS ship with an XO (controller) pane + scope:control, navigates
// to SIMPLE, zooms the XO, arms, auto-accepts the confirm, and types a keystroke — then screenshots
// the tile with its live TYPING · XO cue + the armed control bar. The per-pane WS won't stream
// (there is no real ship), so the term is empty; the point of the shot is the armed CONTROL state.
//
//   node bin/render-type-into-xo.mjs [outdir] [--theme lcars|crt]
import { spawn } from 'node:child_process';
import { mkdirSync, writeFileSync, readFileSync, existsSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(REPO, 'bin/flagbridge-gate.mjs');
const PASS = 'inbox-oracle-test-pass';
const DEBUG_BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const args = process.argv.slice(2);
const themeArg = (() => { const i = args.indexOf('--theme'); return i >= 0 ? args[i + 1] : 'lcars'; })();
const OUT = resolve(args.find((a) => !a.startsWith('--') && a !== themeArg) || join(REPO, 'reports/orchestrator/renders/type-into-xo'));
const DIR = join(tmpdir(), 'type-into-xo-dir');
const WIDTH = Number(process.env.RENDER_W) || 1680, HEIGHT = Number(process.env.RENDER_H) || 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`function ${name}( not in ${GATE}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) {
    if (src[k] === '{') depth++;
    else if (src[k] === '}' && --depth === 0) return src.slice(i, k + 1);
  }
  throw new Error(`unbalanced braces extracting ${name}`);
}
function freePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); });
    s.on('error', rej);
  });
}
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(`ws: ${e.message || e}`)); });
    const c = new CDP(ws);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && c.pending.has(m.id)) { const { resolve: rs, reject: rj } = c.pending.get(m.id); c.pending.delete(m.id); m.error ? rj(new Error(m.error.message)) : rs(m.result); }
    };
    return c;
  }
  send(method, params = {}, sid) {
    const id = ++this.id;
    return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify(sid ? { id, method, params, sessionId: sid } : { id, method, params })); });
  }
}
// The fetch-override: fleet + ship detail from the fixture, and STUB the control POSTs (/input,
// /control) so the armed send succeeds cleanly for the render (no live ship to answer them). Also
// auto-accept window.confirm so the one-time XO confirm resolves to "confirmed".
function initScript(payloads) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (/\/usage\/(swap|autoswap)$/.test(u)) return json({ ok: true });
    if (/\/(input|control)$/.test(u)) return json({ ok: true });
    if (P.ship && /^\/api\/ships\/[^/?]+$/.test(u)) return json(P.ship);
    return realFetch(url, opts);
  };
  window.confirm = () => true; // auto-accept the one-time XO confirm
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  mkdirSync(DIR, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN} — build it: (cd flagbridge && cargo build)`);
  const theme = themeArg === 'crt' ? 'crt' : 'lcars';

  const gateSrc = readFileSync(GATE, 'utf8');
  // eslint-disable-next-line no-eval
  const syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  const payloads = syntheticFleet('populated');

  const cons = new PrivateConsole(DIR, DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base} · theme=${theme}`);

  const port = await freePort();
  const udd = join(tmpdir(), `tix-chrome-${process.pid}`);
  const chrome = spawn('google-chrome', ['--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', `--window-size=${WIDTH},${HEIGHT}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore'] });
  let wsUrl = null; const dl = Date.now() + 20000;
  while (Date.now() < dl && !wsUrl) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* */ } if (!wsUrl) await sleep(150); }
  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sid);
  await cdp.send('Runtime.enable', {}, sid);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sid);

  const ev = async (x, ap = false) => {
    const r = await cdp.send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: ap }, sid);
    if (r.exceptionDetails) throw new Error(`in-page: ${r.exceptionDetails.text}`);
    return r.result.value;
  };
  const goto = async (u) => { await cdp.send('Page.navigate', { url: u }, sid); for (let i = 0; i < 60; i++) { if (await ev('document.readyState==="complete"')) break; await sleep(150); } await sleep(400); };
  const shot = async (file, clipSel) => {
    let params = { format: 'png', captureBeyondViewport: true };
    if (clipSel) {
      const rect = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(clipSel)});if(!e)return null;const r=e.getBoundingClientRect();return {x:Math.max(0,r.x-4),y:Math.max(0,r.y-4),width:Math.min(${WIDTH},r.width+8),height:r.height+8};})()`);
      if (rect) params.clip = { ...rect, scale: 1 };
    }
    const { data } = await cdp.send('Page.captureScreenshot', params, sid);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    return file;
  };

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  await ev(`try{const s=JSON.parse(localStorage.getItem('nostromo.console')||'{}');s.theme=${JSON.stringify(theme)};localStorage.setItem('nostromo.console',JSON.stringify(s));}catch(e){}; true`);
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, sid);
  await goto(`${cons.base}/`);
  await ev(`document.documentElement.setAttribute('data-theme',${JSON.stringify(theme)}); true`);

  // enter SIMPLE view
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.getElementById('railsimple')`)) break; await sleep(150); }
  await ev(`document.getElementById('railsimple').click(); true`);
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.querySelector('#simpleview .sagt[data-xo="1"]')`)) break; await sleep(150); }
  await sleep(400);
  // zoom the XO sub-tile
  await ev(`document.querySelector('#simpleview .sagt[data-xo="1"]').click(); true`);
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.getElementById('szarm')`)) break; await sleep(150); }
  await sleep(500); // buildZoomControl fetch settles
  // ARM control, then type a key into the tile to fire the one-time confirm → confirmed + live cue
  await ev(`document.getElementById('szarm').click(); true`);
  await sleep(700); // refreshArm (500 ms) toggles the .typing cue on
  await ev(`(()=>{const t=document.querySelector('.szoom-term'); if(t){t.focus(); t.dispatchEvent(new KeyboardEvent('keydown',{key:'l',bubbles:true}));} return true;})()`);
  await sleep(500);

  const probe = await ev(`(()=>{
    const t=document.querySelector('.szoom-term');
    const arm=document.getElementById('szarm');
    return {
      theme:document.documentElement.getAttribute('data-theme'),
      zoomTitle:(document.querySelector('.szoom-title')||{}).textContent,
      armLabel:(arm||{}).textContent, armClass:(arm||{}).className,
      typingCue:!!(t&&t.classList.contains('typing')),
      note:(document.getElementById('sznote')||{}).textContent,
      keyButtons:[...document.querySelectorAll('.szkey')].map(b=>b.textContent+(b.disabled?'(off)':'(on)')),
    };
  })()`);
  console.log('TYPE-INTO-XO PROBE:', JSON.stringify(probe, null, 2));
  writeFileSync(join(OUT, `type-into-xo-${theme}-probe.json`), JSON.stringify(probe, null, 2));

  await shot(`type-into-xo-${theme}.png`, '#simpleview');
  await shot(`type-into-xo-${theme}-zoom.png`, '.szoom');

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`\nrenders + probe in ${OUT}`);
}

main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
