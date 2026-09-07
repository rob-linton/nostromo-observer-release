#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/check-simple-no-remount.mjs — the SIMPLE-view REMOUNT-storm regression gate (the OTHER storm).
//
// ROOT CAUSE (proved from actual data, DIRECTIVE #2): renderSimpleGrid rebuilds the whole view when
// its signature changes, tearing down + reconnecting every live tile — and each reconnect replays
// the pane's `snap`, re-filling every tile from scratch = the on-open "scroll storm". The sig used
// to be ORDER-DEPENDENT (`instance_id:pane_id~headless,...` in roster order). The roster order is
// non-deterministic — the ship broker's `/api/panes` iterates a DashMap (registry.list_with_role,
// no sort) — and it reorders on any pane reconnect / broker restart. So a pure REORDER (same set of
// panes, different order) flapped the sig and forced a full remount every poll. The appendSimple
// out-frame debounce (#543) cannot touch this: a remount is a fresh mount, not an out burst.
//
// This drives a PRIVATE console (the live console is NEVER touched), enters SIMPLE, and lets the real
// 2 s poll run while the fetch override serves the SAME pane set in a DIFFERENT ORDER each poll. It
// asserts the `.sfleet` grid is NOT rebuilt (a MutationObserver counts `.sfleet` removals). Proven
// RED against the order-dependent sig (a rebuild every reordered poll) and GREEN against the
// order-independent fix (0 rebuilds — only a genuine set change rebuilds).
//
//   node bin/check-simple-no-remount.mjs          # exit 0 pass / 1 fail (remount storm) / 2 not-measured
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(HERE, 'flagbridge-gate.mjs');
const DEPLOYED = '/usr/local/bin/nostromo-flagbridge';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function notMeasured(why) {
  console.log(`NOT MEASURED: ${why}`);
  console.log('This is a FAILURE, not a skip — a remount that was not measured is not proof.');
  process.exit(2);
}
function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`\`function ${name}(\` is no longer in ${GATE}`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) { if (src[k] === '{') depth++; else if (src[k] === '}') { if (--depth === 0) return src.slice(i, k + 1); } }
  throw new Error(`unbalanced braces extracting ${name}`);
}

// In-page: fetch override that ROTATES each ship's pane order per /api/fleet call (same set, new
// order), so the ONLY thing changing across polls is order. WebSocket is stubbed (this measures the
// DOM rebuild, not the stream). A MutationObserver on #simpleview counts `.sfleet` removals = rebuilds.
function pageInit(payloads) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  let fleetCalls = 0;
  window.__ordersSeen = {}; // instance_id -> Set of order-strings served
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) => Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) {
      fleetCalls++;
      // deep-ish clone + rotate each ship's crew_tiles.panes by the call count
      const ships = (P.fleet.ships || []).map((s) => {
        const ns = { ...s };
        if (s.crew_tiles && Array.isArray(s.crew_tiles.panes)) {
          const panes = s.crew_tiles.panes.slice();
          const k = fleetCalls % Math.max(1, panes.length);
          const rotated = panes.slice(k).concat(panes.slice(0, k));
          ns.crew_tiles = { ...s.crew_tiles, panes: rotated };
          const ord = rotated.map((p) => p.id).join(',');
          (window.__ordersSeen[s.instance_id] = window.__ordersSeen[s.instance_id] || {})[ord] = 1;
        }
        return ns;
      });
      return json({ ...P.fleet, ships });
    }
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (u.startsWith('/api/usage')) return json({});
    return realFetch(url, opts);
  };
  // Stub WebSocket: this test is about the DOM rebuild, not stream content. A no-op socket keeps
  // mountSimpleStreams from dialing the real (empty) console and muddying the measurement.
  window.WebSocket = class { constructor() { this.readyState = 0; } send() {} close() {} addEventListener() {} removeEventListener() {} };

  window.__rebuilds = 0;
  window.__installRebuildCounter = () => {
    const host = document.getElementById('simpleview');
    if (!host || host.__obs) return false;
    host.__obs = true;
    new MutationObserver((muts) => {
      for (const m of muts) for (const n of m.removedNodes) {
        if (n.nodeType === 1 && n.classList && n.classList.contains('sfleet')) window.__rebuilds++;
      }
    }).observe(host, { childList: true });
    const f = host.querySelector('.sfleet');
    if (f) f.dataset.probe = 'KEEP';
    return true;
  };
}

async function main() {
  if (!existsSync(GATE)) notMeasured(`${GATE} is absent`);
  let syntheticFleet;
  try { syntheticFleet = eval('(' + extractFn(readFileSync(GATE, 'utf8'), 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')'); }
  catch (e) { notMeasured(`could not lift syntheticFleet: ${e.message}`); }
  const payloads = syntheticFleet('populated');
  // Need ships with ≥2 panes for a rotation to change anything.
  const multi = (payloads.fleet.ships || []).filter((s) => ((s.crew_tiles && s.crew_tiles.panes) || []).length >= 2).length;
  if (multi < 1) notMeasured('the fixture has no ship with ≥2 panes — a reorder cannot be exercised');

  const targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(join(REPO, 'flagbridge/target/debug/nostromo-flagbridge')) ? join(REPO, 'flagbridge/target/debug/nostromo-flagbridge') : (existsSync(DEPLOYED) ? DEPLOYED : ''));
  if (!targetBin || !existsSync(targetBin)) notMeasured('no console binary (build flagbridge/target/debug/nostromo-flagbridge or set FLAGBRIDGE_BIN)');
  let con;
  try { con = await spawnTreeConsole(targetBin); } catch (e) { notMeasured(`could not spawn a private console: ${e.message}`); }

  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'simple-remount-chrome-'));
  const port = 9400 + (process.pid % 500);
  const chrome = spawn(chromeBin, ['--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors', '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1680,1050', 'about:blank'], { stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeErr = '';
  chrome.stderr.on('data', (d) => (chromeErr += d.toString()));
  const cleanup = () => { try { chrome.kill('SIGKILL'); } catch { /* gone */ } try { rmSync(udd, { recursive: true, force: true }); } catch { /* best */ } if (con) con.stop(); };
  process.on('exit', cleanup);

  let wsUrl = null;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) { try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch { /* not up */ } if (!wsUrl) await sleep(150); }
  if (!wsUrl) notMeasured(`${chromeBin} did not expose DevTools on ${port}: ${chromeErr.slice(-300)}`);
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('devtools ws refused')); }).catch((e) => notMeasured(e.message));
  let msgId = 0;
  const pending = new Map();
  ws.onmessage = (ev) => { const m = JSON.parse(ev.data); if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const id = ++msgId; pending.set(id, { res, rej }); ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId);
  await send('Runtime.enable', {}, sessionId);
  const evaluate = async (expression, awaitPromise = false) => { const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise }, sessionId); if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception'); return r.result.value; };
  const navigate = async (url) => { await send('Page.navigate', { url }, sessionId); for (let i = 0; i < 80; i++) { try { if (await evaluate('document.readyState === "complete"')) return; } catch { /* mid-nav */ } await sleep(150); } throw new Error(`${url} never reached complete`); };

  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${pageInit.toString()})(${JSON.stringify(payloads)})` }, sessionId);
  await navigate(`${con.base}/login`);
  const ok = await evaluate(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(con.password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) notMeasured('the console refused the password');
  await navigate(`${con.base}/`);
  let ships = 0;
  for (let i = 0; i < 60; i++) { ships = await evaluate("document.querySelectorAll('#wall [data-simple-ship], #wall .ship').length"); if (ships >= 1) break; await sleep(200); }
  if (ships < 1) notMeasured('the wall never rendered a ship');
  const entered = await evaluate(`(() => { const b = document.getElementById('railsimple'); if (!b) return false; b.click(); return true; })()`);
  if (!entered) notMeasured('no #railsimple entry to enter SIMPLE');
  // install the rebuild counter as soon as the first .sfleet exists
  let installed = false;
  for (let i = 0; i < 40 && !installed; i++) { installed = await evaluate('window.__installRebuildCounter ? window.__installRebuildCounter() : false'); if (!installed) await sleep(100); }
  if (!installed) notMeasured('no #simpleview .sfleet to attach the rebuild counter to');

  // Let the real 2 s poll run through several reordered polls (~8 s).
  await sleep(8500);

  const rebuilds = await evaluate('window.__rebuilds || 0');
  const probeSurvived = await evaluate(`(() => { const f = document.querySelector('#simpleview .sfleet'); return !!(f && f.dataset.probe === 'KEEP'); })()`);
  const distinctOrders = await evaluate('JSON.stringify(Object.fromEntries(Object.entries(window.__ordersSeen||{}).map(([k,v])=>[k,Object.keys(v).length])))');
  cleanup();

  const orders = JSON.parse(distinctOrders);
  const maxDistinct = Math.max(0, ...Object.values(orders));
  console.log(`polls served the pane set in up to ${maxDistinct} distinct orders per ship: ${distinctOrders}`);
  console.log(`.sfleet rebuilds during reordered polls: ${rebuilds}   grid-node survived: ${probeSurvived}`);

  // NON-VACUITY: the reorder must actually have happened, or a 0-rebuild is meaningless.
  if (maxDistinct < 2) notMeasured(`the fetch override served only ${maxDistinct} distinct pane order(s) — the reorder that triggers the remount was not exercised (vacuous)`);

  if (rebuilds > 0 || !probeSurvived) {
    console.log(`\nREMOUNT STORM: the SIMPLE grid rebuilt ${rebuilds}x on pure REORDERS of the same pane set (grid-node survived=${probeSurvived}). A reorder must not tear down + reconnect every tile — the signature is order-dependent.`);
    process.exit(1);
  }
  console.log(`\nNO REMOUNT: ${rebuilds} rebuilds across reordered polls; the grid node survived. A pure roster reorder is a no-op — only a genuine ship/pane SET change rebuilds. The on-reorder remount storm is closed.`);
  process.exit(0);
}

main().catch((e) => notMeasured(e.message));
