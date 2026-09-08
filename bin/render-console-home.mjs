#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// render-console-home.mjs — DIRECTIVE #4 served render of the NEW console home (PR-A): the zoomed
// single XO term as the console's DEFAULT landing view (realizes proposed-home-mockup.html). Spawns
// the debug console (which serves viewer/ from DISK, so it reflects the working-tree edits with no
// rebuild), injects a synthetic populated fleet, and — because there is no live ship broker here —
// shims the ship /ws to feed one `snap` frame of sample ANSI so the xterm paints realistic content.
// Captures: (1) the console-home landing, (2) the belayed GLANCE (▤) it reaches, proving the 3-mode
// grid is still reachable. Read-only; changes nothing in the repo.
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
const OUT = resolve(process.argv[2] || '/home/reviewer/src/nostromo-observer/reports/orchestrator/renders/simple-view-2026-09-08');
const WIDTH = 1680, HEIGHT = 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function extractFn(src, name) { const i = src.indexOf(`function ${name}(`); let d = 0; const j = src.indexOf('{', i); for (let k = j; k < src.length; k++) { if (src[k] === '{') d++; else if (src[k] === '}' && --d === 0) return src.slice(i, k + 1); } throw new Error('brace'); }
function freePort() { return new Promise((res, rej) => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); }); s.on('error', rej); }); }
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) { const ws = new WebSocket(url); await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(String(e.message || e))); }); const c = new CDP(ws); ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && c.pending.has(m.id)) { const { resolve: rs, reject: rj } = c.pending.get(m.id); c.pending.delete(m.id); m.error ? rj(new Error(m.error.message)) : rs(m.result); } }; return c; }
  send(method, params = {}, sid) { const id = ++this.id; return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify(sid ? { id, method, params, sessionId: sid } : { id, method, params })); }); }
}
// Sample ANSI, resembling a real XO /tick session, so the xterm shows content in the render.
const E = '\x1b';
const SAMPLE = [
  `${E}[38;5;39m❯${E}[0m /tick — reactive pass over the fleet`,
  `${E}[2;3m✻ thinking with xhigh effort…${E}[0m`,
  '  Reading ORCHESTRATOR_STATUS.md + each pane via the broker MCP.',
  '  crew: w1 IN_FLIGHT (console home landing), w2 bridge TLS, w3 DOCKING panel.',
  `${E}[36m⚙ Bash${E}[0m cargo test --quiet`,
  `${E}[32m   ⎿ 215 passed; 2 pre-existing baseline fails${E}[0m`,
  `${E}[38;5;252m→ PR-A: the console home (zoomed XO term) is the DEFAULT landing view${E}[0m`,
  `${E}[33m⚑ 2 pending · XO idle 0s${E}[0m`,
  `${E}[38;5;39m❯ ${E}[0m${E}[7m ${E}[0m`,
].join('\r\n');
const SNAP_B64 = Buffer.from(SAMPLE, 'utf8').toString('base64');

async function main() {
  mkdirSync(OUT, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN}`);
  const payloads = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')')('populated');
  // Inject synthetic per-ship USAGE (the fixture omits it) so the minimal 5h/wk bar + the ACCOUNTS
  // drawer show content. Shape mirrors the bridge's derive_usage AccountUsageView (label + windows +
  // state + auto_enabled; NO token material — tokens never cross the wire, /account-usage invariant).
  const nowMs = Date.now();
  const acct = (label, active, five, week, state, enabled) => ({
    label, is_active: active, auto_enabled: enabled, state, subscription_type: 'max', updated_at_ms: nowMs,
    five_hour: { utilization: five, resets_at_ms: nowMs + 2 * 3600e3 },
    seven_day: { utilization: week, resets_at_ms: nowMs + 3 * 86400e3 },
  });
  const usage = { autoswap: false, accounts: [
    acct('memberdde478d@example.invalid', true, 41, 63, 'fresh', true),
    acct('memberc3c6b66@example.invalid', false, 12, 28, 'fresh', true),
    acct('member8ddb394@example.invalid', false, 0, 0, 'fresh', false),
  ] };
  for (const s of payloads.fleet.ships) s.usage = usage;
  if (payloads.ship) payloads.ship.usage = usage;

  const cons = new PrivateConsole(join(tmpdir(), 'console-home-dir'), DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base}`);
  const port = await freePort();
  const udd = join(tmpdir(), `console-home-chrome-${process.pid}`);
  const chrome = spawn('google-chrome', ['--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', `--user-data-dir=${udd}`, '--disable-gpu', '--hide-scrollbars', `--window-size=${WIDTH},${HEIGHT}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore'] });
  let wsUrl = null; const dl = Date.now() + 20000;
  while (Date.now() < dl && !wsUrl) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* */ } if (!wsUrl) await sleep(150); }
  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sid); await cdp.send('Runtime.enable', {}, sid);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sid);
  const ev = async (x, ap = false) => { const r = await cdp.send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: ap }, sid); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text); return r.result.value; };
  const goto = async (u) => { await cdp.send('Page.navigate', { url: u }, sid); for (let i = 0; i < 60; i++) { if (await ev('document.readyState==="complete"')) break; await sleep(150); } await sleep(400); };
  const shot = async (file, sel) => { let p = { format: 'png', captureBeyondViewport: true }; if (sel) { const r = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});if(!e)return null;const b=e.getBoundingClientRect();return {x:Math.max(0,b.x),y:Math.max(0,b.y),width:Math.min(${WIDTH},b.width),height:b.height};})()`); if (r) p.clip = { ...r, scale: 1 }; } const { data } = await cdp.send('Page.captureScreenshot', p, sid); writeFileSync(join(OUT, file), Buffer.from(data, 'base64')); return file; };

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  // Page-init: (a) synthetic fleet via fetch override; (b) a fake WebSocket that feeds a `snap` of
  // sample ANSI to the ship /ws (there is no live ship broker here), so the xterm paints content.
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
    source: `(function(P,SNAP){
      const rf=window.fetch.bind(window);
      window.fetch=(u,o)=>{const s=String(u);const j=(x)=>Promise.resolve(new Response(JSON.stringify(x),{status:200,headers:{'content-type':'application/json'}}));
        if(s.startsWith('/api/fleet'))return j(P.fleet);
        if(s.startsWith('/api/questions')&&!/\\/answer/.test(s))return j(P.questions);
        if(P.ship&&/^\\/api\\/ships\\/[^/?]+$/.test(s))return j(P.ship);
        return rf(u,o);};
      const RealWS=window.WebSocket;
      function FakeWS(url){this.url=String(url);this.readyState=1;this.onopen=this.onmessage=this.onclose=this.onerror=null;
        const isShip=/\\/api\\/ships\\/[^/]+\\/ws/.test(this.url);
        if(!isShip){return new RealWS(url);} // only the ship term stream is shimmed
        setTimeout(()=>{try{this.onopen&&this.onopen({});}catch(e){}
          try{this.onmessage&&this.onmessage({data:JSON.stringify({t:'snap',b64:SNAP,seq:1})});}catch(e){}},60);}
      FakeWS.prototype.send=function(){};FakeWS.prototype.close=function(){this.readyState=3;try{this.onclose&&this.onclose({});}catch(e){}};
      window.WebSocket=FakeWS;
    })(${JSON.stringify(payloads)}, ${JSON.stringify(SNAP_B64)})`,
  }, sid);
  await goto(`${cons.base}/`);
  await ev(`document.documentElement.setAttribute('data-theme','lcars'); true`);
  // Landing IS the console home now. Wait for the term + the snap paint.
  for (let i = 0; i < 60; i++) { if (await ev(`document.body.dataset.view==='console' && !!document.querySelector('#consolehome .szoom-xterm .xterm-rows')`)) break; await sleep(150); }
  await sleep(900);
  await shot('proposed-home-LIVE.png', '#consolehome');
  console.log('captured console-home landing → proposed-home-LIVE.png');

  // Open the ACCOUNTS drawer (per-account 5h/wk + ACTIVATE swap + AUTO/MANUAL) and capture it.
  await ev(`(()=>{const b=document.getElementById('chomeaccts'); if(b) b.click(); return !!b;})()`);
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.querySelector('#chomeacctdrawer:not([hidden]) .acct-row')`)) break; await sleep(150); }
  await sleep(400);
  await shot('proposed-home-ACCOUNTS.png', '#consolehome');
  console.log('captured ACCOUNTS drawer → proposed-home-ACCOUNTS.png');
  await ev(`(()=>{const b=document.getElementById('chomeaccts'); if(b) b.click(); return true;})()`); // close

  // Prove the belayed GLANCE (3-mode grid) is still reachable from the home.
  await ev(`(()=>{const b=document.getElementById('chomeglance'); if(b) b.click(); return !!b;})()`);
  for (let i = 0; i < 40; i++) { if (await ev(`document.body.dataset.view==='simple'`)) break; await sleep(150); }
  await sleep(600);
  await shot('proposed-home-GLANCE.png', '#simpleview');
  console.log('captured reachable GLANCE → proposed-home-GLANCE.png');

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`renders in ${OUT}`);
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
