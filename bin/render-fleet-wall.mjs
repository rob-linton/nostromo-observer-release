#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/render-fleet-wall.mjs — capture the LIVE console FLEET WALL and the design mockup side by
// side (same width/theme), so the controller can diff the wall region by region (DIRECTIVE #4).
// Populates the console via the gate's synthetic-fleet fetch-override; loads the mockup from disk.
//   node bin/render-fleet-wall.mjs --out reports/orchestrator/renders/wall   # writes live-wall.png + mock-wall.png
import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(HERE, 'flagbridge-gate.mjs');
const MOCKUP = join(REPO, 'PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html');
const DEPLOYED = '/usr/local/bin/nostromo-flagbridge';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const argv = process.argv.slice(2);
const argOf = (f, d) => { const i = argv.indexOf(f); return i >= 0 && argv[i + 1] ? argv[i + 1] : d; };
const OUT = argOf('--out', join(REPO, 'reports/orchestrator/renders/wall'));
const WIDTH = parseInt(argOf('--width', '1680'), 10);
const HEIGHT = parseInt(argOf('--height', '1200'), 10);
const THEME = argOf('--theme', 'lcars');

function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`function ${name}( not in gate`);
  let depth = 0; const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) { if (src[k] === '{') depth++; else if (src[k] === '}') { if (--depth === 0) return src.slice(i, k + 1); } }
  throw new Error('unbalanced');
}
function die(m) { console.log('render-fleet-wall: ' + m); process.exit(2); }

async function main() {
  const gateSrc = readFileSync(GATE, 'utf8');
  const syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
  const initScriptSrc = extractFn(gateSrc, 'initScript');
  const payloads = syntheticFleet('populated');
  const targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(join(REPO, 'flagbridge/target/debug/nostromo-flagbridge')) ? join(REPO, 'flagbridge/target/debug/nostromo-flagbridge') : (existsSync(DEPLOYED) ? DEPLOYED : ''));
  if (!targetBin || !existsSync(targetBin)) die('no console binary');
  const con = await spawnTreeConsole(targetBin);
  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'wall-chrome-'));
  const port = 9600 + (process.pid % 300);
  const chrome = spawn(chromeBin, ['--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors', '--allow-file-access-from-files', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', `--window-size=${WIDTH},${HEIGHT}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  let cerr = ''; chrome.stderr.on('data', (d) => (cerr += d.toString()));
  const cleanup = () => { try { chrome.kill('SIGKILL'); } catch { /* */ } try { rmSync(udd, { recursive: true, force: true }); } catch { /* */ } con.stop(); };
  process.on('exit', cleanup);
  let wsUrl = null; const dl = Date.now() + 20000;
  while (Date.now() < dl && !wsUrl) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* */ } if (!wsUrl) await sleep(150); }
  if (!wsUrl) die(`no devtools: ${cerr.slice(-200)}`);
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('ws refused')); });
  let id = 0; const pend = new Map();
  ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && pend.has(m.id)) { const { res, rej } = pend.get(m.id); pend.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
  const send = (method, params = {}, sid) => new Promise((res, rej) => { const i = ++id; pend.set(i, { res, rej }); ws.send(JSON.stringify(sid ? { id: i, method, params, sessionId: sid } : { id: i, method, params })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId);
  await send('Runtime.enable', {}, sessionId);
  await send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);
  const evaluate = async (e, aw = false) => { const r = await send('Runtime.evaluate', { expression: e, returnByValue: true, awaitPromise: aw }, sessionId); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page ex'); return r.result.value; };
  const navigate = async (u) => { await send('Page.navigate', { url: u }, sessionId); for (let i = 0; i < 80; i++) { try { if (await evaluate('document.readyState === "complete"')) return; } catch { /* */ } await sleep(150); } throw new Error(`${u} never completed`); };
  const shoot = async (name) => { const { data } = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true }, sessionId); writeFileSync(join(OUT, `${name}.png`), Buffer.from(data, 'base64')); console.log(`  wrote ${OUT}/${name}.png`); };
  mkdirSync(OUT, { recursive: true });

  // ---- LIVE console wall ----
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScriptSrc})(${JSON.stringify(payloads)})` }, sessionId);
  await navigate(`${con.base}/login`);
  const ok = await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(con.password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) die('login refused');
  await evaluate(`try{localStorage.setItem('flagbridge.settings.v1', JSON.stringify({console:{theme:${JSON.stringify(THEME)}}}))}catch(e){}`);
  await navigate(`${con.base}/`);
  await evaluate(`document.documentElement.setAttribute('data-theme', ${JSON.stringify(THEME)})`);
  let ships = 0; for (let i = 0; i < 60; i++) { ships = await evaluate("document.querySelectorAll('#wall .ship').length"); if (ships >= 1) break; await sleep(200); }
  if (ships < 1) die(`console wall rendered ${ships} ships`);
  await sleep(600);
  await shoot('live-wall');
  // just the fleet-wall region, tightly cropped
  const box = await evaluate(`(() => { const el = document.getElementById('fleetview'); if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.max(0, r.left - 4), y: Math.max(0, r.top - 4), width: Math.min(${WIDTH}, r.width + 8), height: r.height + 8 }; })()`);
  if (box) { const { data } = await send('Page.captureScreenshot', { format: 'png', clip: { ...box, scale: 1 }, captureBeyondViewport: true }, sessionId); writeFileSync(join(OUT, 'live-wall-region.png'), Buffer.from(data, 'base64')); console.log(`  wrote ${OUT}/live-wall-region.png`); }

  // ---- mockup wall ----
  await navigate(`file://${MOCKUP}`);
  await sleep(500);
  await shoot('mock-wall');
  const mbox = await evaluate(`(() => { const el = document.getElementById('fleetview'); if (!el) return null; const r = el.getBoundingClientRect(); return { x: Math.max(0, r.left - 4), y: Math.max(0, r.top - 4), width: Math.min(${WIDTH}, r.width + 8), height: r.height + 8 }; })()`);
  if (mbox) { const { data } = await send('Page.captureScreenshot', { format: 'png', clip: { ...mbox, scale: 1 }, captureBeyondViewport: true }, sessionId); writeFileSync(join(OUT, 'mock-wall-region.png'), Buffer.from(data, 'base64')); console.log(`  wrote ${OUT}/mock-wall-region.png`); }

  cleanup();
  console.log('done.');
  process.exit(0);
}
main().catch((e) => die(e.message));
