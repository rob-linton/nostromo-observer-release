#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// render-console-defects.mjs — DIRECTIVE #4 verification of the two console-home defects.
// It reproduces the operator's EXACT condition: the live ws sends an EMPTY snap-on-connect (an idle
// XO whose server-side tail is empty) and NO `out`. On origin/main this leaves the xterm SOLID BLACK
// (RED); on the fix branch the scrollback-prefetch paints the XO's recent screen (GREEN), and the
// card strip switches XO on click. Serves per-XO scrollback over the mocked REST so the prefetch has
// content. Read-only. Shots: defect1-painted.png (term painted + card strip) + defect2-switched.png.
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
const OUT = resolve(process.argv[2] || '/home/reviewer/src/cso-w1/reports/orchestrator/renders/console-home-defects-2026-09-08');
const TAG = process.env.TAG || 'fixed'; // 'red' when run against origin/main (pre-fix) for the black repro
const WIDTH = 1680, HEIGHT = 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function extractFn(src, name) { const i = src.indexOf(`function ${name}(`); let d = 0; const j = src.indexOf('{', i); for (let k = j; k < src.length; k++) { if (src[k] === '{') d++; else if (src[k] === '}' && --d === 0) return src.slice(i, k + 1); } throw new Error('brace'); }
function freePort() { return new Promise((res, rej) => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); }); s.on('error', rej); }); }
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); }
  static async connect(url) { const ws = new WebSocket(url); await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(String(e.message || e))); }); const c = new CDP(ws); ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && c.pending.has(m.id)) { const { resolve: rs, reject: rj } = c.pending.get(m.id); c.pending.delete(m.id); m.error ? rj(new Error(m.error.message)) : rs(m.result); } }; return c; }
  send(method, params = {}, sid) { const id = ++this.id; return new Promise((res, rej) => { this.pending.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify(sid ? { id, method, params, sessionId: sid } : { id, method, params })); }); }
}
const E = '\x1b';
// Per-XO scrollback text (what /api/ships/:id/scrollback returns) — the prefetch paints this.
function scrollbackFor(callsign) {
  const c = callsign.toUpperCase();
  return [
    `${E}[38;5;39m❯${E}[0m /tick — reactive pass over the fleet  ${E}[2m(${c})${E}[0m`,
    `${E}[2;3m✻ thinking with xhigh effort…${E}[0m`,
    '  Reading ORCHESTRATOR_STATUS.md + each pane via the broker MCP.',
    `${E}[36m⚙ Bash${E}[0m cargo test --quiet`,
    `${E}[32m   ⎿ 27 passed; 0 failed${E}[0m`,
    `${E}[38;5;252m→ scrollback prefetch: the XO's recent screen paints on mount (not black)${E}[0m`,
    `${E}[33m⚑ 2 pending · XO idle 0s${E}[0m`,
    `${E}[38;5;39m❯ ${E}[0m`,
  ].join('\n');
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN}`);
  const payloads = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')')('populated');
  const nowMs = Date.now();
  const usage = { autoswap: false, accounts: [{ label: 'memberdde478d@example.invalid', is_active: true, auto_enabled: true, state: 'fresh', subscription_type: 'max', updated_at_ms: nowMs, five_hour: { utilization: 41, resets_at_ms: nowMs + 2 * 3600e3 }, seven_day: { utilization: 63, resets_at_ms: nowMs + 3 * 86400e3 } }] };
  for (const s of payloads.fleet.ships) s.usage = usage;
  if (payloads.ship) payloads.ship.usage = usage;
  // scrollback keyed by pane id (p-<callsign>-ctl), derived from the fleet's XO panes
  const sbByPane = {};
  for (const s of payloads.fleet.ships) {
    const ct = s.crew_tiles || {}; const xo = (ct.panes || []).find((p) => p.id === ct.xo_pane_id);
    if (xo) sbByPane[xo.id] = scrollbackFor(s.callsign || s.instance_id);
  }

  const cons = new PrivateConsole(join(tmpdir(), 'console-defects-dir'), DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base} (TAG=${TAG})`);
  const port = await freePort();
  const udd = join(tmpdir(), `console-defects-chrome-${process.pid}`);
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
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
    source: `(function(P,SB){
      const rf=window.fetch.bind(window);
      window.fetch=(u,o)=>{const s=String(u);const j=(x)=>Promise.resolve(new Response(JSON.stringify(x),{status:200,headers:{'content-type':'application/json'}}));
        if(s.startsWith('/api/fleet'))return j(P.fleet);
        if(s.startsWith('/api/questions')&&!/\\/answer/.test(s))return j(P.questions);
        const sb=s.match(/^\\/api\\/ships\\/[^/]+\\/scrollback\\?pane=([^&]+)/);
        if(sb){const pane=decodeURIComponent(sb[1]);return j({ok:true,text:SB[pane]||''});}
        if(P.ship&&/^\\/api\\/ships\\/[^/?]+$/.test(s))return j(P.ship);
        return rf(u,o);};
      // The BUG CONDITION: an EMPTY snap-on-connect (idle XO, empty server tail) + no 'out' frame.
      const RealWS=window.WebSocket;
      function FakeWS(url){this.url=String(url);this.readyState=1;this.onopen=this.onmessage=this.onclose=this.onerror=null;
        const m=this.url.match(/\\/api\\/ships\\/[^/]+\\/ws\\?pane=([^&]+)/);
        if(!m){return new RealWS(url);}
        setTimeout(()=>{try{this.onopen&&this.onopen({});}catch(e){}
          try{this.onmessage&&this.onmessage({data:JSON.stringify({t:'snap',id:decodeURIComponent(m[1]),seq:0,b64:''})});}catch(e){}},50);}
      FakeWS.prototype.send=function(){};FakeWS.prototype.close=function(){this.readyState=3;try{this.onclose&&this.onclose({});}catch(e){}};
      window.WebSocket=FakeWS;
    })(${JSON.stringify(payloads)}, ${JSON.stringify(sbByPane)})`,
  }, sid);
  await goto(`${cons.base}/`);
  await ev(`document.documentElement.setAttribute('data-theme','lcars'); true`);
  for (let i = 0; i < 60; i++) { if (await ev(`document.body.dataset.view==='console' && !!document.querySelector('#consolehome .szoom-xterm .xterm-rows')`)) break; await sleep(150); }
  await sleep(1200); // let the empty snap land + the scrollback prefetch paint
  const first = await ev(`(()=>{const b=document.querySelector('.chome-cards .chome-card.active b.cn');return b?b.textContent:'';})()`);
  await shot(`defect1-${TAG}-painted.png`, '#consolehome');
  console.log(`captured defect1 (${TAG}) active=${first} → defect1-${TAG}-painted.png`);

  // DEFECT-2: click a DIFFERENT ship's card → the term switches to that XO (painted).
  const clicked = await ev(`(()=>{const cs=[...document.querySelectorAll('.chome-cards .chome-card')];const other=cs.find(c=>!c.classList.contains('active'));if(other){const n=other.querySelector('b.cn').textContent;other.click();return n;}return '';})()`);
  await sleep(1200);
  await shot(`defect2-${TAG}-switched.png`, '#consolehome');
  const nowActive = await ev(`(()=>{const b=document.querySelector('.chome-cards .chome-card.active b.cn');return b?b.textContent:'';})()`);
  console.log(`captured defect2 (${TAG}) switched ${first} → ${clicked} (active now ${nowActive}) → defect2-${TAG}-switched.png`);

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`renders in ${OUT}`);
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
