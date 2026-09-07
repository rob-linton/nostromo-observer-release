#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// render-accounts-panel.mjs — DIRECTIVE #4 render of the per-ship ACCOUNTS/USAGE panel (PR1).
//
// Operator 2026-09-07: bring the term's NOSTROMO-LINK ACCOUNTS panel to the remote console, per
// ship. The panel lives in the drill-in DATA CASCADE and reads the ship's /api/usage. There is no
// live fleet here, so this spawns the DEBUG console (which serves THIS tree's viewer/ from disk),
// installs a fetch-override that returns a DALLAS ship detail carrying a realistic
// `usage:{autoswap,accounts:[…]}` (the exact shape the ship's bridge derive_usage serves — derived
// numbers only), selects the ship, and screenshots the ACCOUNTS panel so the XO can eye-compare it
// to the term screenshot. Renders LCARS (default) + CRT.
//
//   node bin/render-accounts-panel.mjs [outdir] [--theme lcars|crt]
//
// Writes accounts-<theme>.png (tight panel clip), cascade-<theme>.png (panel in context),
// drill-<theme>.png (whole drill), and accounts-<theme>-probe.json (proof the panel rendered).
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
const OUT = resolve(args.find((a) => !a.startsWith('--') && a !== themeArg) || join(REPO, 'reports/orchestrator/renders/accounts-panel'));
const DIR = join(tmpdir(), 'accounts-panel-dir');
// Desktop WIDTH (1680 → desktop mode; deviceMode reads innerWidth, not height). Height is
// deliberately tall so the drill's overflow:auto cascade paints the ACCOUNTS panel in full for the
// tight clip; override with RENDER_H if a realistic-viewport shot is wanted.
const WIDTH = Number(process.env.RENDER_W) || 1680, HEIGHT = Number(process.env.RENDER_H) || 2200;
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
// One poll allowed (renderCascade must run); the ship detail carries usage.accounts.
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
  const now = Date.now();
  // The per-account usage the ship's bridge /api/usage serves (derived numbers only). Chosen to
  // exercise EVERY visual state the panel can show: active/inactive marker, ENABLED/DISABLED,
  // fresh/stale/needs_login chips, and low/mid/high (ok/warn/crit) utilization bars.
  payloads.ship.usage = {
    autoswap: false,
    accounts: [
      { label: 'weyland-primary', five_hour: { utilization: 41, resets_at_ms: now + 2 * 3600e3 + 5 * 60e3 }, seven_day: { utilization: 63, resets_at_ms: now + 3 * 86400e3 }, subscription_type: 'max_20x', is_active: true, auto_enabled: true, updated_at_ms: now - 30e3, state: 'fresh' },
      { label: 'weyland-backup', five_hour: { utilization: 12, resets_at_ms: now + 55 * 60e3 }, seven_day: { utilization: 34, resets_at_ms: now + 4 * 86400e3 }, subscription_type: 'max_5x', is_active: false, auto_enabled: true, updated_at_ms: now - 45e3, state: 'fresh' },
      { label: 'yutani-surge', five_hour: { utilization: 78, resets_at_ms: now + 40 * 60e3 }, seven_day: { utilization: 94, resets_at_ms: now + 20 * 3600e3 }, subscription_type: 'max_20x', is_active: false, auto_enabled: false, updated_at_ms: now - 6 * 60e3, state: 'stale' },
      { label: 'special-order-937', five_hour: { utilization: 0, resets_at_ms: null }, seven_day: { utilization: 0, resets_at_ms: null }, subscription_type: 'max_5x', is_active: false, auto_enabled: false, updated_at_ms: now - 30 * 60e3, state: 'needs_login' },
    ],
  };
  // bus events so the cascade above the panel is fully populated (matches the drill-fidelity render)
  payloads.ship.bus = [
    { id: 1, kind: 'git_push', from: 'w1', to: 'broadcast', payload: { note: 'main ← #563' }, ts_ms: now - 3 * 60000 },
    { id: 2, kind: 'milestone', from: 'xo', payload: { note: 'accounts panel PR1' }, ts_ms: now - 9 * 60000 },
    { id: 3, kind: 'heads_up', from: 'xo', to: 'w2', payload: { note: 'usage wired' }, ts_ms: now - 15 * 60000 },
  ];

  const cons = new PrivateConsole(DIR, DEBUG_BIN);
  await cons.start();
  console.log(`• console up at ${cons.base} (debug, serves this tree's viewer/) · theme=${theme}`);

  const port = await freePort();
  const udd = join(tmpdir(), `accounts-chrome-${process.pid}`);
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
  // captureBeyondViewport:true so a clip whose element is below the fold (the drill cascade is
  // tall) captures the real content there, not off-screen black. getBoundingClientRect coords are
  // page-relative while the page is unscrolled, which is the coordinate space that flag wants.
  const shotSel = async (file, clipSel) => {
    let params = { format: 'png', captureBeyondViewport: true };
    if (clipSel) {
      const rect = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(clipSel)});if(!e)return null;const r=e.getBoundingClientRect();return {x:Math.max(0,r.x-6),y:Math.max(0,r.y-6),width:Math.min(${WIDTH},r.width+12),height:r.height+12};})()`);
      if (rect) params.clip = { ...rect, scale: 1 };
    }
    const { data } = await cdp.send('Page.captureScreenshot', params, sid);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    return file;
  };
  // tight clip spanning the ACCOUNTS panel: the acct-head down to the last acct-bar
  const shotPanel = async (file) => {
    const rect = await ev(`(()=>{const h=document.querySelector('#drillcascade .acct-head');const bars=document.querySelectorAll('#drillcascade .acct-bar');if(!h||!bars.length)return null;const a=h.getBoundingClientRect();const b=bars[bars.length-1].getBoundingClientRect();const casc=document.querySelector('#drillcascade').getBoundingClientRect();return {x:Math.max(0,casc.x-6),y:Math.max(0,a.y-8),width:Math.min(${WIDTH},casc.width+12),height:(b.bottom-a.y)+16};})()`);
    if (!rect) throw new Error('ACCOUNTS panel not found on screen — did usage.accounts render?');
    const { data } = await cdp.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true, clip: { ...rect, scale: 1 } }, sid);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    return file;
  };

  await goto(`${cons.base}/login`);
  await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  // set the theme BEFORE the app boots so applySettings paints it
  await ev(`try{const s=JSON.parse(localStorage.getItem('nostromo.console')||'{}');s.theme=${JSON.stringify(theme)};localStorage.setItem('nostromo.console',JSON.stringify(s));}catch(e){}; localStorage.setItem('theme',${JSON.stringify(theme)}); true`);
  await cdp.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, sid);
  await goto(`${cons.base}/`);
  // belt-and-braces: force the attribute too (display-only; the poll never resets it)
  await ev(`document.documentElement.setAttribute('data-theme',${JSON.stringify(theme)}); true`);
  for (let i = 0; i < 40; i++) { if (await ev(`document.querySelectorAll('#wall .ship').length>=1`)) break; await sleep(200); }
  await ev(`(()=>{const b=document.querySelector('#wall .ship'); if(b) b.click(); return !!b;})()`);
  for (let i = 0; i < 40; i++) { if (await ev(`!!document.querySelector('#drillcascade .acct-head')`)) break; await sleep(200); }
  await sleep(1000);
  // The drill cascade scrolls INSIDE #drillview .panel-b (overflow:auto). With a tall viewport the
  // panel-b gets enough height that the whole cascade paints; then scrolling the ACCOUNTS header to
  // the TOP of that container leaves maximum room below for all four account rows. block:'start'
  // scrolls the nearest scrollable ancestor. (A clip of an off-screen element captures black.)
  await ev(`(()=>{const h=document.querySelector('#drillcascade .acct-head'); if(h) h.scrollIntoView({block:'start',behavior:'instant'}); return !!h;})()`);
  await sleep(500);

  const probe = await ev(`(()=>{
    const q=s=>document.querySelector(s);
    const rows=[...document.querySelectorAll('#drillcascade .acct-row')].map(r=>({
      label:(r.querySelector('.acct-label')||{}).textContent,
      active:r.classList.contains('active'),
      marker:(r.querySelector('.acct-mark')||{}).textContent,
      badge:(r.querySelector('.acct-badge')||{}).textContent,
      chip:(r.querySelector('.acct-chip')||{}).textContent||'',
      bars:[...r.querySelectorAll('.acct-bar')].map(b=>({tag:(b.querySelector('.acct-tag')||{}).textContent,pct:(b.querySelector('.acct-pct')||{}).textContent,reset:(b.querySelector('.acct-reset')||{}).textContent,tier:(b.className.match(/t-(ok|warn|crit)/)||[])[1],fillPct:(b.querySelector('.acct-track i')||{}).style?.width})),
    }));
    return {
      theme:document.documentElement.getAttribute('data-theme'),
      mode:(q('#drillcascade .acct-mode')||{}).textContent,
      modeClass:(q('#drillcascade .acct-mode')||{}).className,
      accountCount:rows.length,
      rows,
    };
  })()`);
  console.log('ACCOUNTS PROBE:', JSON.stringify(probe, null, 2));
  writeFileSync(join(OUT, `accounts-${theme}-probe.json`), JSON.stringify(probe, null, 2));

  await shotSel(`drill-${theme}.png`, '#drillview');
  await shotSel(`cascade-${theme}.png`, '#drillcascade');
  // PR2: the controls render UNARMED here (scope=control, but the CONTROL arm is down), so ACTIVATE
  // + AUTO/MANUAL show disabled — the "you must arm first" state.
  await shotPanel(`accounts-${theme}-unarmed.png`);

  // ARM the control (the account buttons share the CONTROL panel's ⌁ Arm interlock), then capture
  // the ACTIONABLE state: ACTIVATE + AUTO/MANUAL enabled.
  await ev(`(()=>{const b=document.getElementById('ctlarm'); if(b) b.click(); return !!b;})()`);
  await sleep(700); // let refreshArm (500 ms) enable the .acct-ctl buttons
  await ev(`(()=>{const h=document.querySelector('#drillcascade .acct-head'); if(h) h.scrollIntoView({block:'start',behavior:'instant'}); return true;})()`);
  await sleep(300);
  const armedProbe = await ev(`(()=>{
    const btns=[...document.querySelectorAll('#drillcascade .acct-ctl')].map(b=>({txt:b.textContent,disabled:b.disabled,attr:b.dataset.usageActivate?('activate:'+b.dataset.usageActivate):('autoswap:'+b.dataset.usageAutoswap)}));
    return { armButton:(document.getElementById('ctlarm')||{}).textContent, controlButtons:btns };
  })()`);
  console.log('ARMED PROBE:', JSON.stringify(armedProbe, null, 2));
  await shotPanel(`accounts-${theme}-armed.png`);

  // The CONFIRM: ACTIVATE/AUTO fire a native window.confirm (same interlock as remote undock),
  // which headless Chrome does not paint — so capture its exact TEXT as the proof of the warning
  // (cost/effect/caveat) the operator sees. Override confirm to record + decline (no POST fires).
  await ev(`(()=>{ window.__confirms=[]; window.confirm=(m)=>{ window.__confirms.push(m); return false; }; return true; })()`);
  await ev(`(()=>{const b=document.querySelector('#drillcascade .acct-activate:not([disabled])'); if(b) b.click(); return !!b;})()`);
  await sleep(200);
  await ev(`(()=>{const b=document.querySelector('#drillcascade [data-usage-autoswap]:not([disabled])'); if(b) b.click(); return !!b;})()`);
  await sleep(200);
  const confirms = await ev(`window.__confirms || []`);
  console.log('CONFIRM TEXTS:', JSON.stringify(confirms, null, 2));
  writeFileSync(
    join(OUT, `accounts-${theme}-controls.json`),
    JSON.stringify({ theme, armed: armedProbe, confirmDialogs: confirms }, null, 2),
  );

  try { chrome.kill('SIGKILL'); } catch { /* */ }
  await cons.stop();
  console.log(`\nrenders + probe in ${OUT}`);
}

main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
