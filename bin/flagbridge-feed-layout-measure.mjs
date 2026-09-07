#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-feed-layout-measure.mjs — MEASURE (DIRECTIVE #2) the two operator-raised
// Live-feed defects, and render them:
//   FIX A: a single expanded term (COLS 1 x ROWS 1) leaves dead space below the stage.
//   FIX B: the Live-feed toolbar buttons are janky (mixed heights/padding/radius/border/font).
//
// Renders the drill populated with the gate's syntheticFleet (DALLAS, 4 crew panes), spawns a
// debug console from this tree, and for each of {single, 2x2}: sets COLS/ROWS, measures the stage
// vs the viewport (documentElement.scrollHeight vs innerHeight — the served fit oracle) + every
// tile's height, and dumps every toolbar control's box metrics. Saves PNGs to arg[0].
//
// Usage: node bin/flagbridge-feed-layout-measure.mjs [outDir]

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
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const OUT = resolve(process.argv[2] || join(REPO, 'reports/orchestrator/renders/feed-layout'));
const DIR = join(tmpdir(), 'feed-layout-dir');
const W = Number(process.env.RENDER_W) || 1680, H = Number(process.env.RENDER_H) || 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`); if (i < 0) throw new Error(`no ${name}`);
  let d = 0; const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) { if (src[k] === '{') d++; else if (src[k] === '}' && --d === 0) return src.slice(i, k + 1); }
  throw new Error('unbalanced');
}
function freePort() { return new Promise((res, rej) => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); }); s.on('error', rej); }); }
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.p = new Map(); }
  static async connect(u) { const ws = new WebSocket(u); await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(e.message || e)); }); const c = new CDP(ws); ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && c.p.has(m.id)) { const { resolve: rs, reject: rj } = c.p.get(m.id); c.p.delete(m.id); m.error ? rj(new Error(m.error.message)) : rs(m.result); } }; return c; }
  send(method, params = {}, sid) { const id = ++this.id; return new Promise((res, rej) => { this.p.set(id, { resolve: res, reject: rej }); this.ws.send(JSON.stringify(sid ? { id, method, params, sessionId: sid } : { id, method, params })); }); }
}
function initScript(payloads) {
  const P = payloads; const rf = window.fetch.bind(window);
  window.fetch = (url, opts) => { const u = String(url); const j = (o) => Promise.resolve(new Response(JSON.stringify(o), { status: 200, headers: { 'content-type': 'application/json' } })); if (u.startsWith('/api/fleet')) return j(P.fleet); if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return j(P.questions); if (P.ship && /^\/api\/ships\/[^/?]+$/.test(u)) return j(P.ship); return rf(url, opts); };
}

async function main() {
  mkdirSync(OUT, { recursive: true }); mkdirSync(DIR, { recursive: true });
  if (!existsSync(BIN)) throw new Error(`no debug console at ${BIN}`);
  const syntheticFleet = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  const payloads = syntheticFleet('populated');
  if (process.env.SINGLE_PANE === '1') payloads.ship.crew_panes = payloads.ship.crew_panes.slice(0,1);
  const cons = new PrivateConsole(DIR, BIN); await cons.start();

  const port = await freePort(); const udd = join(tmpdir(), `feed-chrome-${process.pid}`);
  const chrome = spawn('google-chrome', ['--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', `--window-size=${W},${H}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore'] });
  let ws = null; const dl = Date.now() + 20000;
  while (Date.now() < dl && !ws) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) ws = (await r.json()).webSocketDebuggerUrl; } catch {} if (!ws) await sleep(150); }
  const cdp = await CDP.connect(ws);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: sid } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sid); await cdp.send('Runtime.enable', {}, sid);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false }, sid);
  const ev = async (x, ap = false) => { const r = await cdp.send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: ap }, sid); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text); return r.result.value; };
  const goto = async (u) => { await cdp.send('Page.navigate', { url: u }, sid); for (let i = 0; i < 60; i++) { if (await ev('document.readyState==="complete"')) break; await sleep(150); } await sleep(400); };
  const shot = async (f, sel) => { let p = { format: 'png' }; if (sel) { const r = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(sel)});if(!e)return null;const b=e.getBoundingClientRect();return {x:Math.max(0,b.x-6),y:Math.max(0,b.y-6),width:Math.min(${W},b.width+12),height:b.height+12};})()`); if (r) p.clip = { ...r, scale: 1 }; } const { data } = await cdp.send('Page.captureScreenshot', p, sid); writeFileSync(join(OUT, f), Buffer.from(data, 'base64')); };

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, sid);
  await goto(`${cons.base}/`);
  for (let i = 0; i < 40; i++) { if (await ev(`document.querySelectorAll('#wall .ship').length>=6`)) break; await sleep(200); }
  await ev(`(()=>{const b=document.querySelector('#wall .ship');if(b)b.click();return !!b;})()`);
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.getElementById('shiptiles') && document.querySelectorAll('#shiptiles .tile').length>=4`)) break; await sleep(200); }
  await sleep(800);
  const TAG = process.env.TAG || 'run';
  const EXPAND = process.env.EXPAND === '1';
  if (EXPAND) { await ev(`(()=>{const b=document.getElementById('drillexpand'); if(b) b.click(); return !!b;})()`); await sleep(700); }

  // FIX B — toolbar control metrics (measure, don't guess)
  const toolbar = await ev(`(()=>{
    const bar = document.querySelector('.shipbar'); if(!bar) return null;
    const ctrls = [...bar.querySelectorAll('button, select')];
    const m = ctrls.map(e=>{const c=getComputedStyle(e);const r=e.getBoundingClientRect();
      return {tag:e.tagName.toLowerCase(), id:e.id||('.'+String(e.className).split(' ')[0]), h:Math.round(r.height*10)/10,
        padY:c.paddingTop+'/'+c.paddingBottom, padX:c.paddingLeft+'/'+c.paddingRight, radius:c.borderTopLeftRadius,
        border:c.borderTopWidth+' '+c.borderTopStyle, font:c.fontSize+' '+c.fontFamily.split(',')[0], bg:c.backgroundColor};});
    // distinct heights / radii / borders across the row = the jank signature
    return {count:ctrls.length, distinctHeights:[...new Set(m.map(x=>x.h))], distinctRadii:[...new Set(m.map(x=>x.radius))],
            distinctBorders:[...new Set(m.map(x=>x.border))], distinctFonts:[...new Set(m.map(x=>x.font))], controls:m};
  })()`);

  const setGrid = async (cols, rows) => {
    await ev(`(()=>{const cb=document.querySelector('#colsctl button[data-cols="${cols}"]');if(cb)cb.click();const rb=document.querySelector('#rowsctl button[data-rows="${rows}"]');if(rb)rb.click();})()`);
    await sleep(600);
  };
  const stageMetrics = async (label) => {
    return await ev(`(()=>{
      const g=document.getElementById('shiptiles'); const gr=g.getBoundingClientRect();
      const tiles=[...g.querySelectorAll('.tile')].map(t=>Math.round(t.getBoundingClientRect().height));
      const fit = {scrollH: document.documentElement.scrollHeight, innerH: window.innerHeight};
      // dead band: gap between the bottom of the LAST visible drill content and the panel bottom
      const panelB = document.querySelector('#drillview .panel-b'); const pr = panelB?panelB.getBoundingClientRect():null;
      const feeds = document.getElementById('drillfeeds'); const fr = feeds?feeds.getBoundingClientRect():null;
      const ctl = document.getElementById('drillcontrol'); const cr = ctl?ctl.getBoundingClientRect():null;
      return {label:${JSON.stringify(label)}, stageH:Math.round(gr.height), stageTop:Math.round(gr.y), stageBottom:Math.round(gr.bottom),
        tileHeights:tiles, viewportH:window.innerHeight,
        sendBarTop: cr?Math.round(cr.y):null, stageToSendBarGap: cr?Math.round(cr.y - gr.bottom):null,
        panelBBottom: pr?Math.round(pr.bottom):null, feedsBottom: fr?Math.round(fr.bottom):null,
        deadBandBelowContent: (pr&&fr)?Math.round(pr.bottom - fr.bottom):null,
        overflow: Math.max(0, fit.scrollH - fit.innerH)};
    })()`);
  };

  await setGrid(1, 1);
  const single = await stageMetrics('single COLS1xROWS1');
  await shot(`${TAG}-single-full.png`);
  await shot(`${TAG}-single-stage.png`, '#drillview');

  await setGrid(2, 2);
  const grid2 = await stageMetrics('grid COLS2xROWS2');
  await shot(`${TAG}-2x2-full.png`);
  await shot(`${TAG}-2x2-stage.png`, '#drillview');
  await shot(`${TAG}-toolbar.png`, '.shipbar');

  const report = { toolbar, single, grid2 };
  writeFileSync(join(OUT, `feed-layout-${TAG}.json`), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report, null, 2));

  try { chrome.kill('SIGKILL'); } catch {}
  await cons.stop();
}
main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
