#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-drill-fidelity-render.mjs — render the DRILL-IN populated with the gate's
// syntheticFleet fixture, so the drill's D1-D6 regions can be diffed region-by-region against
// PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html (DIRECTIVE #4).
//
//   D1 LIVE FEED well (gold ◤ tab, bordered)   D2 crew chips (topic + MODEL badge)
//   D3 ROSTER · N NODES (RDY/STALE/LOST pills)  D4 segmented BUS THROUGHPUT bar
//   D5 header sha · DoD · steps · fresh          D6 TRAFFIC compact labelled list
//
// It lifts syntheticFleet from bin/flagbridge-gate.mjs (single source of truth — the same
// fixture the gate asserts against), augments the drilled ship with bus events so the
// throughput bar + traffic log are non-empty, spawns a private console from THIS tree (debug →
// serves viewer/ from disk), installs the fetch-override, selects DALLAS, and screenshots the
// drill-in. Renders -> arg[0] (a dir).
//
// Usage: node bin/flagbridge-drill-fidelity-render.mjs [outDir]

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
const OUT = resolve(process.argv[2] || join(REPO, 'reports/orchestrator/renders'));
const DIR = join(tmpdir(), 'drill-fidelity-dir');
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

// The fetch-override installed in the page (mirrors flagbridge-gate.mjs initScript, minus the
// setInterval freeze — we WANT one poll so renderCascade runs off the live fleet too).
function initScript(payloads) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (P.ship && /^\/api\/ships\/[^/?]+$/.test(u)) return json(P.ship);
    return realFetch(url, opts);
  };
  window.__drillFidelityInstalled = true;
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  mkdirSync(DIR, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN}`);

  // ---- lift the fixture + add bus events -----------------------------------------------
  const gateSrc = readFileSync(GATE, 'utf8');
  // eslint-disable-next-line no-eval
  const syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  const payloads = syntheticFleet('populated');
  const now = Date.now();
  // D4/D6: a handful of bus events within the last hour so the throughput bar fills and the
  // traffic log lists real kinds (the fixture ships bus:[] — the throughput/traffic regions
  // are only visible with traffic).
  payloads.ship.bus = [
    { id: 1, kind: 'git_push', from: 'w1', to: 'broadcast', payload: { note: 'main ← #6930' }, ts_ms: now - 3 * 60000 },
    { id: 2, kind: 'milestone', from: 'xo', payload: { note: 'stage-3 floor PASS' }, ts_ms: now - 9 * 60000 },
    { id: 3, kind: 'heads_up', from: 'xo', to: 'w2', payload: { note: 'memory-promote' }, ts_ms: now - 15 * 60000 },
    { id: 4, kind: 'git_pull', from: 'w2', payload: { note: 'rebased onto main' }, ts_ms: now - 21 * 60000 },
    { id: 5, kind: 'claimed', from: 'w3', payload: { note: 'lane 3 shared-file' }, ts_ms: now - 33 * 60000 },
    { id: 6, kind: 'merged', from: 'w1', payload: { note: '#239 pairing routes' }, ts_ms: now - 47 * 60000 },
  ];

  // ---- console -------------------------------------------------------------------------
  const cons = new PrivateConsole(DIR, DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base} (debug, serves this tree's viewer/)`);

  // ---- browser -------------------------------------------------------------------------
  const port = await freePort();
  const udd = join(tmpdir(), `drill-chrome-${process.pid}`);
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
    let params = { format: 'png' };
    if (clipSel) {
      const rect = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(clipSel)});if(!e)return null;const r=e.getBoundingClientRect();return {x:Math.max(0,r.x-6),y:Math.max(0,r.y-6),width:Math.min(${WIDTH},r.width+12),height:r.height+12};})()`);
      if (rect) params.clip = { ...rect, scale: 1 };
    }
    const { data } = await cdp.send('Page.captureScreenshot', params, sid);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    return file;
  };

  // login (POST inside the page so the HttpOnly cookie is stored)
  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  // install the fetch-override for the NEXT document, then load the console
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, sid);
  await goto(`${cons.base}/`);
  for (let i = 0; i < 40; i++) { if (await ev(`document.querySelectorAll('#wall .ship').length>=6`)) break; await sleep(200); }
  // select DALLAS (first ship) → drill renders
  await ev(`(()=>{const b=document.querySelector('#wall .ship'); if(b) b.click(); return !!b;})()`);
  for (let i = 0; i < 40; i++) { if (await ev(`(document.getElementById('drilltitle')||{}).textContent.trim()!=='SHIP · NONE SELECTED' && !!document.getElementById('drillcascade')`)) break; await sleep(200); }
  await sleep(1200); // let the cascade + crew + wells paint

  const probe = await ev(`(()=>{
    const q=s=>document.querySelector(s);
    return {
      title:(q('#drilltitle')||{}).textContent,
      metricsRow:(q('#drillsub')||{}).textContent,
      crewChips:document.querySelectorAll('#drillcrew .crew').length,
      crewHasModel:!!q('#drillcrew .crew .cm'),
      wells:document.querySelectorAll('#drillview .well.tile').length,
      wtabGold:!!q('#drillview .well .wtab'),
      rosterHeader:[...document.querySelectorAll('#drillcascade .casc-h')].map(e=>e.textContent),
      rosterRows:document.querySelectorAll('#drillcascade .crow').length,
      chips:[...document.querySelectorAll('#drillcascade .crow .chip')].map(c=>c.textContent+':'+c.className),
      busSegsOn:document.querySelectorAll('#drillcascade .barmeter .bg i.on').length,
      busLabel:(q('#drillcascade .barmeter .lb')||{}).textContent,
      trafficRows:((q('#drillcascade .tlog')||{}).innerHTML||'').split('<br>').length,
      // MIN-FONT (mirrors flagbridge-gate.mjs min_font: smallest computed font-size of VISIBLE
      // text in <main>, ≥12 is the floor the gate enforces at width<=700). Reports the min + its
      // element + #ctlundock's own size, so the 11.5px->12px floor fix is checkable per width.
      minFont:(()=>{const root=document.querySelector('main')||document.body;let min=Infinity,el='';
        for(const e of root.querySelectorAll('*')){const cs=getComputedStyle(e);
          if(cs.display==='none'||cs.visibility==='hidden')continue;
          const hasText=[...e.childNodes].some(n=>n.nodeType===3&&n.textContent.trim());
          if(!hasText)continue;const r=e.getBoundingClientRect();if(r.width<1||r.height<1)continue;
          const fs=parseFloat(cs.fontSize);if(fs&&fs<min){min=fs;el=e.id?'#'+e.id:('.'+String(e.className||'').split(' ')[0]);}}
        return {px:isFinite(min)?Math.round(min*100)/100:null,el};})(),
      undockFontPx:(()=>{const b=q('#ctlundock');return b?Math.round(parseFloat(getComputedStyle(b).fontSize)*100)/100:null;})(),
      viewportW:window.innerWidth,
    };
  })()`);
  console.log('DRILL PROBE:', JSON.stringify(probe, null, 2));
  writeFileSync(join(OUT, 'drill-fidelity-probe.json'), JSON.stringify(probe, null, 2));

  await shot('drill-fidelity-full.png');
  await shot('drill-fidelity-drillview.png', '#drillview');
  await shot('drill-fidelity-crew.png', '#drillcrew');
  await shot('drill-fidelity-cascade.png', '#drillcascade');

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`\nrenders + probe in ${OUT}`);
}

main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
