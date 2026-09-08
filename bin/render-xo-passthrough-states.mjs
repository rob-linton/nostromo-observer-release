#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// render-xo-passthrough-states.mjs — DIRECTIVE #4 render of the console-HOME XO passthrough bar
// (#chomectl) in its THREE states, for the XO-typing-refused fix:
//   1. PRE-CONFIRM   — state-accurate hint "click the term (or ⌁) to enable XO typing" + the
//                      inline recovery (⌁ enable XO typing · reload), NOT a static "keystrokes go
//                      straight" that lies about the current state.
//   2. POST-CONFIRM  — after arming: "▸ typing → XO".
//   3. REFUSED       — a refusal presents the VISIBLE inline recovery (⌁ enable / reload), not a
//                      bare corner "refused" the operator can't act on.
//
// Spawns the DEBUG console (serves viewer/ from DISK — reflects the working tree, no rebuild),
// injects the synthetic populated fleet (a control-scope ship with an XO pane so the passthrough
// builds), forces `settings.console.xoConfirm=true` so the pre-confirm state is exercised, and for
// state 3 toggles a fetch shim that refuses /input. Read-only; changes nothing in the repo.
//   node bin/render-xo-passthrough-states.mjs [outdir]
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
const OUT = resolve(process.argv[2] || join(REPO, 'reports/orchestrator/renders/xo-passthrough'));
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
const SAMPLE = [`${E}[38;5;39m❯${E}[0m /tick — reactive pass`, '  XO idle · console home', `${E}[38;5;39m❯ ${E}[0m${E}[7m ${E}[0m`].join('\r\n');
const SNAP_B64 = Buffer.from(SAMPLE, 'utf8').toString('base64');

async function main() {
  mkdirSync(OUT, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN}`);
  const payloads = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')')('populated');

  const cons = new PrivateConsole(join(tmpdir(), 'xo-passthrough-dir'), DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base}`);
  const port = await freePort();
  const udd = join(tmpdir(), `xo-passthrough-chrome-${process.pid}`);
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
  const shot = async (file, sel) => { let p = { format: 'png', captureBeyondViewport: true }; if (sel) { const r = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});if(!e)return null;const b=e.getBoundingClientRect();return {x:Math.max(0,b.x-6),y:Math.max(0,b.y-6),width:Math.min(${WIDTH},b.width+12),height:b.height+12};})()`); if (r) p.clip = { ...r, scale: 1 }; } const { data } = await cdp.send('Page.captureScreenshot', p, sid); writeFileSync(join(OUT, file), Buffer.from(data, 'base64')); return file; };

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', {
    source: `(function(P,SNAP){
      // Force the second-arm confirm ON so the PRE-CONFIRM state is exercised (set before the
      // app module reads settings).
      try{localStorage.setItem('nostromo-flag-settings', JSON.stringify({console:{xoConfirm:true}}));}catch(e){}
      window.__forceRefuse=false;
      const rf=window.fetch.bind(window);
      window.fetch=(u,o)=>{const s=String(u);const j=(x,st)=>Promise.resolve(new Response(JSON.stringify(x),{status:st||200,headers:{'content-type':'application/json'}}));
        // State 3: refuse the console→ship write so onRefused() shows the inline recovery.
        if(window.__forceRefuse && /\\/api\\/ships\\/[^/]+\\/(input|control)$/.test(s))return j({ok:false,error:'xo-confirm-required',status:400},400);
        if(s.startsWith('/api/fleet'))return j(P.fleet);
        if(s.startsWith('/api/questions')&&!/\\/answer/.test(s))return j(P.questions);
        if(P.ship&&/^\\/api\\/ships\\/[^/?]+$/.test(s))return j(P.ship);
        return rf(u,o);};
      const RealWS=window.WebSocket;
      function FakeWS(url){this.url=String(url);this.readyState=1;this.onopen=this.onmessage=this.onclose=this.onerror=null;
        const isShip=/\\/api\\/ships\\/[^/]+\\/ws/.test(this.url);
        if(!isShip){return new RealWS(url);}
        setTimeout(()=>{try{this.onopen&&this.onopen({});}catch(e){}
          try{this.onmessage&&this.onmessage({data:JSON.stringify({t:'snap',b64:SNAP,seq:1})});}catch(e){}},60);}
      FakeWS.prototype.send=function(){};FakeWS.prototype.close=function(){this.readyState=3;try{this.onclose&&this.onclose({});}catch(e){}};
      window.WebSocket=FakeWS;
    })(${JSON.stringify(payloads)}, ${JSON.stringify(SNAP_B64)})`,
  }, sid);
  await goto(`${cons.base}/`);
  await ev(`document.documentElement.setAttribute('data-theme','lcars'); true`);
  for (let i = 0; i < 60; i++) { if (await ev(`document.body.dataset.view==='console' && !!document.querySelector('#consolehome #chomectl #chomehint')`)) break; await sleep(150); }
  await sleep(700);

  const state = async () => ev(`(()=>{const c=document.querySelector('#chomectl');if(!c)return null;
    return {hint:(c.querySelector('#chomehint')||{}).textContent, note:(c.querySelector('#chomenote')||{}).textContent,
      recoverShown:!(c.querySelector('#chomerecover')||{hidden:true}).hidden,
      armBtn:!!c.querySelector('#chomearm'), reloadBtn:!!c.querySelector('#chomereload')};})()`);

  // 1) PRE-CONFIRM
  console.log('state 1 (pre-confirm):', JSON.stringify(await state()));
  await shot('chomectl-1-preconfirm.png', '#chomectl');

  // 2) POST-CONFIRM — click the inline "⌁ enable XO typing" (non-modal arm).
  await ev(`(()=>{const b=document.getElementById('chomearm'); if(b) b.click(); return !!b;})()`);
  await sleep(400);
  console.log('state 2 (post-confirm):', JSON.stringify(await state()));
  await shot('chomectl-2-postconfirm.png', '#chomectl');

  // 3) REFUSED → recovery — type a line and SEND with the refuse-shim on.
  await ev(`window.__forceRefuse=true;`);
  await ev(`(()=>{const t=document.getElementById('chometext'); if(t){t.value='hello XO';} const b=document.getElementById('chomesend'); if(b) b.click(); return !!b;})()`, true);
  await sleep(500);
  console.log('state 3 (refused):', JSON.stringify(await state()));
  await shot('chomectl-3-refused.png', '#chomectl');

  // A wider shot showing the bar in context.
  await shot('chomectl-3-refused-context.png', '#consolehome .chome-ctl, #consolehome');

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`renders in ${OUT}`);
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
