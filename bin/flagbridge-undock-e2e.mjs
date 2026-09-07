#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-undock-e2e.mjs — PROOF of the console UNDOCK control (ux-spec §9.4 item 4).
//
// Drives a PRIVATE console spawned from this tree (debug → serves viewer/ from disk, so it
// reflects the edited app.js/index.html without a release build) with a control-scope FakeShip
// docked, over raw Chrome DevTools Protocol. It renders the drill-in showing the ⏏ UNDOCK
// control, then exercises the WHOLE cycle and captures it:
//   1. dock a control-scope ship            -> render: drill-in, UNDOCK present but DISARMED
//   2. arm control                          -> render: UNDOCK enabled (armed)
//   3. click UNDOCK, accept the confirm     -> DELETE /api/ships/:id
//   4. ship gone from the Fleet Wall        -> render: wall after undock
//   5. RESTART the console (same DIR)        -> ship STILL gone (peers.json persistence)
//
// No model in the loop; a few deliberate screenshots for the eye. Renders -> arg[0] (a dir).
//
// Usage: node bin/flagbridge-undock-e2e.mjs [outDir]

import { spawn } from 'node:child_process';
import { mkdirSync, rmSync, writeFileSync, readFileSync, existsSync, readdirSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { FakeShip, PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const PASS = 'inbox-oracle-test-pass'; // the PrivateConsole test password (not a real secret)
const DEBUG_BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const OUT = resolve(process.argv[2] || join(REPO, 'reports/orchestrator/renders'));
const DIR = join(tmpdir(), 'undock-proof-dir'); // PERSISTENT across the restart (peers.json)
const WIDTH = 1680, HEIGHT = 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function freePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => { const { port } = s.address(); s.close(() => res(port)); });
    s.on('error', rej);
  });
}

/** Minimal CDP client with event handlers (for the confirm dialog). */
class CDP {
  constructor(ws) { this.ws = ws; this.id = 0; this.pending = new Map(); this.handlers = new Map(); }
  static async connect(url) {
    const ws = new WebSocket(url);
    await new Promise((res, rej) => { ws.onopen = res; ws.onerror = (e) => rej(new Error(`ws: ${e.message || e}`)); });
    const c = new CDP(ws);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.id && c.pending.has(m.id)) {
        const { resolve: rs, reject: rj } = c.pending.get(m.id);
        c.pending.delete(m.id);
        m.error ? rj(new Error(`${m.error.message} (${m.method || ''})`)) : rs(m.result);
      } else if (m.method) {
        for (const fn of c.handlers.get(m.method) || []) fn(m.params);
      }
    };
    return c;
  }
  on(method, fn) { const a = this.handlers.get(method) || []; a.push(fn); this.handlers.set(method, a); }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    return new Promise((res, rej) => {
      this.pending.set(id, { resolve: res, reject: rej });
      this.ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
    });
  }
  close() { try { this.ws.close(); } catch { /* ignore */ } }
}

async function launchChrome() {
  const port = await freePort();
  const udd = join(tmpdir(), `undock-chrome-${process.pid}`);
  const chrome = spawn('google-chrome', [
    '--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check',
    `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars',
    `--window-size=${WIDTH},${HEIGHT}`, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  chrome.stderr.on('data', (d) => (stderr += d.toString()));
  let wsUrl = null;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) {
    try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) throw new Error(`chrome did not expose DevTools\n${stderr.slice(-500)}`);
  return { chrome, wsUrl, udd };
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  rmSync(DIR, { recursive: true, force: true });
  mkdirSync(DIR, { recursive: true });
  if (!existsSync(DEBUG_BIN)) throw new Error(`no debug console at ${DEBUG_BIN} — cargo build --bin nostromo-flagbridge`);

  const record = { generated_at: new Date().toISOString(), console_bin: DEBUG_BIN, dir: DIR, images: [], steps: [] };
  const note = (s) => { record.steps.push(s); console.log(`• ${s}`); };

  // ---- console + fake ship -------------------------------------------------------------
  const ship = await new FakeShip('iid-undock-1', 'RIPLEY').start();
  let cons = new PrivateConsole(DIR, DEBUG_BIN);
  await cons.start();
  note(`console up at ${cons.base}, control-scope ship RIPLEY at ${ship.endpoint}`);
  const docked = await cons.dock(ship);
  if (!(docked.json && docked.json.ok)) throw new Error(`dock failed: ${docked.status} ${docked.text.slice(0, 160)}`);
  // wait for the console to open the ship WS + the fleet to list it
  for (let i = 0; i < 40 && ship.sockets.size === 0; i++) await sleep(200);
  let fleet = await cons.fleet();
  const shipId = (fleet.json && fleet.json.ships && fleet.json.ships[0] && fleet.json.ships[0].instance_id) || 'iid-undock-1';
  note(`docked; fleet lists ${((fleet.json || {}).ships || []).length} ship(s), id=${shipId}`);

  // ---- browser -------------------------------------------------------------------------
  const { chrome, wsUrl, udd } = await launchChrome();
  const cdp = await CDP.connect(wsUrl);
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true });
  await cdp.send('Page.enable', {}, sessionId);
  await cdp.send('Runtime.enable', {}, sessionId);
  await cdp.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);
  // auto-ACCEPT the high-consequence undock confirm when it opens
  let dialogSeen = null;
  cdp.on('Page.javascriptDialogOpening', (p) => {
    dialogSeen = p.message;
    cdp.send('Page.handleJavaScriptDialog', { accept: true }, sessionId).catch(() => {});
  });

  const evaluate = async (expr, awaitPromise = false) => {
    const r = await cdp.send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise }, sessionId);
    if (r.exceptionDetails) throw new Error(`in-page: ${r.exceptionDetails.text} :: ${expr.slice(0, 80)}`);
    return r.result.value;
  };
  const goto = async (url) => {
    await cdp.send('Page.navigate', { url }, sessionId);
    for (let i = 0; i < 60; i++) { if (await evaluate('document.readyState === "complete"')) break; await sleep(150); }
    await sleep(500);
  };
  const shot = async (file, clipSel) => {
    let params = { format: 'png' };
    if (clipSel) {
      const rect = await evaluate(`(() => { const e = document.querySelector(${JSON.stringify(clipSel)}); if (!e) return null; const r = e.getBoundingClientRect(); return { x: Math.max(0,r.x-8), y: Math.max(0,r.y-8), width: Math.min(${WIDTH}, r.width+16), height: r.height+16 }; })()`);
      if (rect) params.clip = { ...rect, scale: 1 };
    }
    const { data } = await cdp.send('Page.captureScreenshot', params, sessionId);
    writeFileSync(join(OUT, file), Buffer.from(data, 'base64'));
    record.images.push({ file, clip: clipSel || 'full-page' });
    return file;
  };

  // login: POST inside the page so the HttpOnly cookie is stored by the browser
  await goto(`${cons.base}/login`);
  await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  await goto(`${cons.base}/`);
  // let the poll auto-select the ship + build the drill/control panel
  for (let i = 0; i < 40; i++) { if (await evaluate(`!!document.querySelector('#ctlundock')`)) break; await sleep(250); }

  const undockPresent = await evaluate(`!!document.querySelector('#ctlundock')`);
  const undockDisarmed = await evaluate(`(() => { const b = document.querySelector('#ctlundock'); return b ? b.disabled : null; })()`);
  note(`UNDOCK control present=${undockPresent}, disabled-before-arm=${undockDisarmed}`);
  await shot('undock-1-drill-disarmed-full.png');
  await shot('undock-1-drill-disarmed-control.png', '#drillcontrol');

  // ARM control, then screenshot the enabled UNDOCK
  await evaluate(`document.querySelector('#ctlarm').click()`);
  await sleep(400);
  const undockArmed = await evaluate(`(() => { const b = document.querySelector('#ctlundock'); return b ? b.disabled : null; })()`);
  note(`after arm: UNDOCK disabled=${undockArmed} (false = enabled)`);
  await shot('undock-2-armed-control.png', '#drillcontrol');
  await shot('undock-2-armed-full.png');

  // CLICK UNDOCK — the confirm auto-accepts, DELETE fires
  await evaluate(`document.querySelector('#ctlundock').click()`);
  // wait for the DELETE + the fleet drop (client removes tile immediately; server drops on poll)
  let goneClient = false;
  for (let i = 0; i < 40; i++) { if (await evaluate(`!document.querySelector('#wall .ship') && !document.querySelector('#ctlundock')`)) { goneClient = true; break; } await sleep(200); }
  note(`confirm shown="${(dialogSeen || '').slice(0, 60)}…"; wall cleared client-side=${goneClient}`);
  await sleep(600);
  await shot('undock-3-wall-after-undock.png');

  // server-side truth: fleet no longer lists it + peers.json on disk dropped it
  fleet = await cons.fleet();
  const stillListed = ((fleet.json || {}).ships || []).some((s) => s.instance_id === shipId);
  const peersPath = join(DIR, 'peers.json');
  const peersBefore = existsSync(peersPath) ? readFileSync(peersPath, 'utf8') : '';
  note(`after undock: fleet lists ship=${stillListed} (expect false); peers.json mentions id=${peersBefore.includes(shipId)}`);
  record.after_undock = { fleet_lists_ship: stillListed, peers_json_has_ship: peersBefore.includes(shipId), confirm_message: dialogSeen };

  // ---- RESTART persistence -------------------------------------------------------------
  await cons.stop();
  await sleep(500);
  cons = new PrivateConsole(DIR, DEBUG_BIN); // SAME DIR
  await cons.start();
  const fleet2 = await cons.fleet();
  const afterRestartListed = ((fleet2.json || {}).ships || []).some((s) => s.instance_id === shipId);
  note(`RESTART (same DIR): fleet lists ship=${afterRestartListed} (expect false — peers.json persisted the undock)`);
  record.after_restart = { fleet_lists_ship: afterRestartListed, ship_count: ((fleet2.json || {}).ships || []).length };

  // fresh-console render (browser still holds a valid cookie against the same port? no — new port)
  await goto(`${cons.base}/login`);
  await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(PASS)}})}).then(r=>r.ok)`, true);
  await goto(`${cons.base}/`);
  await sleep(1500);
  await shot('undock-4-after-restart-empty.png');

  writeFileSync(join(OUT, 'undock-e2e.json'), JSON.stringify(record, null, 2));
  console.log('\n=== RESULT ===');
  console.log(JSON.stringify({
    undock_present: undockPresent,
    disarmed_before_arm: undockDisarmed === true,
    enabled_after_arm: undockArmed === false,
    confirm_shown: !!dialogSeen,
    gone_from_wall_client: goneClient,
    gone_from_fleet_server: stillListed === false,
    peers_json_dropped_ship: peersBefore.includes(shipId) === false,
    still_gone_after_restart: afterRestartListed === false,
    renders: readdirSync(OUT).filter((f) => f.startsWith('undock-') && f.endsWith('.png')),
  }, null, 2));

  cdp.close();
  try { chrome.kill('SIGKILL'); } catch { /* ignore */ }
  try { rmSync(udd, { recursive: true, force: true }); } catch { /* ignore */ }
  await ship.stop();
  await cons.stop();
}

main().catch((e) => { console.error(`FAILED: ${e.stack || e.message}`); process.exit(1); });
