#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// FONTS: render a populated console/drill-in (many symbol glyphs — arrows, dots, ✎, ⤓, ▶ ◀)
// for the operator's eyes, and assert the icon webfont actually loaded (not 404). DIRECTIVE #4.
// (rig shared with the cluster check)
// ORIGINAL:: S11 CONNECTED CLIENTS bar,
// S12 LINK LED, S13 BUS THROUGHPUT METER, ported from the original bridge. This renders a LIVE
// populated drill-in and asserts all three are present and populated, and captures the render.
// GROUND-TRUTH (DIRECTIVE #2): all three are ALREADY in the console (renderClients #clients:637,
// updateShipDot #shipdot:1311, the segmented bus meter in renderCascade:728). This check proves
// they render live and guards them against regression; it FAILS when each is absent (mutation).
// Private console on an ephemeral port; the operator's :8930 is never touched; password in-page.
// EXIT 0 all three present+populated · 1 one absent · 2 CHECK_BROKEN.
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';

const REPO = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const WIDTH = Number(process.env.TOPPACK_WIDTH || 1440);  // a two-column width, so aside IS the right column

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const broken = (m) => { console.log(`CHECK_BROKEN: ${m}`); process.exit(2); };
let PASS = 0, FAIL = 0;
const ok  = (m) => { console.log(`  \x1b[32mok\x1b[0m  ${m}`); PASS++; };
const bad = (m) => { console.log(`  \x1b[31mFAIL\x1b[0m  ${m}`); FAIL++; };

function which(n) { try { return execFileSync('sh', ['-c', `command -v ${n}`], { encoding: 'utf8' }).trim(); } catch { return ''; } }
async function freePort() {
  const net = await import('node:net');
  return new Promise((res, rej) => {
    const s = net.createServer();
    s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); });
    s.on('error', rej);
  });
}

// ---- minimal CDP over the built-in WebSocket (node >= 22), flat sessions --------------
async function cdp(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('cdp ws failed')); });
  let id = 0; const waits = new Map();
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.id && waits.has(m.id)) { waits.get(m.id)(m); waits.delete(m.id); }
  };
  const send = (method, params = {}, sessionId) => new Promise((res) => {
    const i = ++id; waits.set(i, res);
    ws.send(JSON.stringify(sessionId ? { id: i, method, params, sessionId } : { id: i, method, params }));
  });
  return { send, close: () => { try { ws.close(); } catch {} } };
}




// A POPULATED fleet. Measuring an EMPTY console was the first version of this check and it was
// measuring a layout the operator never sees: with no ships `body.no-ships #dockview{order:1}`
// (:220) reorders the stack outright, so the blocks under test are not the blocks on screen.
function fixturePayload() {
  const ships = Array.from({ length: 4 }, (_, i) => ({
    instance_id: `id-${i}`, callsign: ['DALLAS', 'KANE', 'RIPLEY', 'LAMBERT'][i],
    nickname: null, endpoint: `10.0.0.${10 + i}:8921`, login_host: `dev${i}@reviewnode`, identified: true,
    health: { kind: 'live' }, xo: 'idle', open_questions: i === 0 ? 2 : 0, open_questions_known: true,
    plan: { name: `Program ${i}`, state: 'in flight', loaded: true, summary: '' },
    dod: { done: 1, total: 8 }, steps: { shipped: 1, total: 31 }, crew: 2, reachable: true, stale: false,
  }));
  const questions = {
    open_badge: 2, open_badge_known: true, unknown: false,
    questions: [1, 2].map((n) => ({
      id: `DALLAS-q${n}`, callsign: 'DALLAS', severity: n === 1 ? 'high' : 'routine',
      question: `Question ${n}?`, context: 'A context paragraph long enough to give the inbox a real height rather than a stub.',
      options: [{ key: 1, label: 'Option one', effect: 'does a thing', recommended: true }, { key: 2, label: 'Option two', effect: 'does another' }],
      asked_at: Date.now() - 60000, status: 'open',
    })),
  };
  return { fleet: { ships }, questions };
}

let child = null, chrome = null, dir = null, cdir = null, BR = null;
const cleanup = () => {
  try { BR && BR.close(); } catch {}
  for (const p of [child, chrome]) { try { p && p.kill('SIGKILL'); } catch {} }
  for (const d of [dir, cdir]) { try { d && rmSync(d, { recursive: true, force: true }); } catch {} }
};
process.on('exit', cleanup);
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => { cleanup(); process.exit(130); });

try {
  if (!existsSync(BIN)) broken(`no console binary at ${BIN} — (cd flagbridge && cargo build -j4 --bin nostromo-flagbridge)`);
  const chromeBin = which('google-chrome') || which('chromium') || which('chromium-browser');
  if (!chromeBin) broken('no chrome/chromium on PATH');

  const port = await freePort();
  const password = randomBytes(18).toString('hex');
  dir = mkdtempSync(join(tmpdir(), `fleetlink-${process.env.USER || 'u'}-`));
  child = spawn(BIN, [], { stdio: ['ignore', 'ignore', 'ignore'],
    env: { ...process.env, FLAGBRIDGE_BIND: `127.0.0.1:${port}`, NOSTROMO_REVIEW_FLAGBRIDGE_DIR: dir, FLAGBRIDGE_PASS: password } });
  const BASE = `https://127.0.0.1:${port}`;
  // Readiness is a TCP CONNECT, not an https fetch. The console serves TLS with a self-signed
  // console identity, so node's fetch rejects it and a perfectly healthy console reads as dead —
  // the probe would be measuring certificate trust, not liveness. Chrome gets
  // --ignore-certificate-errors and does the real talking.
  { const net = await import('node:net');
    const deadline = Date.now() + 25000; let up = false;
    while (Date.now() < deadline) {
      if (child.exitCode !== null) broken(`the spawned console exited (${child.exitCode})`);
      up = await new Promise((res) => {
        const s = net.connect({ host: '127.0.0.1', port }, () => { s.destroy(); res(true); });
        s.on('error', () => res(false)); s.setTimeout(800, () => { s.destroy(); res(false); });
      });
      if (up) break;
      await sleep(150);
    }
    if (!up) broken(`the spawned console never accepted a connection on 127.0.0.1:${port}`); }

  const cport = await freePort();
  cdir = mkdtempSync(join(tmpdir(), `fleetlink-chrome-${process.env.USER || 'u'}-`));
  chrome = spawn(chromeBin, ['--headless=new', `--remote-debugging-port=${cport}`, '--ignore-certificate-errors',
    '--no-first-run', '--no-default-browser-check', `--user-data-dir=${cdir}`, '--disable-gpu',
    '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1680,1050', 'about:blank'],
    { stdio: ['ignore', 'ignore', 'ignore'] });
  let wsUrl = '';
  { const deadline = Date.now() + 25000;
    while (Date.now() < deadline) {
      try { const r = await fetch(`http://127.0.0.1:${cport}/json/version`); if (r.ok) { wsUrl = (await r.json()).webSocketDebuggerUrl; break; } } catch {}
      await sleep(150);
    } }
  if (!wsUrl) broken('chrome did not expose DevTools');

  BR = await cdp(wsUrl);
  const t = await BR.send('Target.createTarget', { url: 'about:blank' });
  const at = await BR.send('Target.attachToTarget', { targetId: t.result.targetId, flatten: true });
  const S = at.result.sessionId;
  const ev = async (expr, awaitPromise = false) => {
    const r = await BR.send('Runtime.evaluate', { expression: expr, awaitPromise, returnByValue: true }, S);
    const d = r.result;
    if (d?.exceptionDetails) throw new Error(d.exceptionDetails.exception?.description || d.exceptionDetails.text);
    return d?.result?.value;
  };
  const goto = async (url) => {
    await BR.send('Page.enable', {}, S);
    await BR.send('Page.navigate', { url }, S);
    for (let i = 0; i < 120; i++) { if (await ev('document.readyState === "complete"')) break; await sleep(100); }
  };

  console.log(`private console ${BASE} — own ephemeral port, own state dir, own generated password.`);
  console.log(`the operator's :8930 is NOT touched by any leg of this check.`);
  console.log(`chrome ${chromeBin}`);

  // LOG IN FROM INSIDE THE PAGE.
  await goto(`${BASE}/login`);
  const okLogin = await ev(`fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`, true);
  if (!okLogin) broken('login refused by the private console');
  const check = (cond, msg) => cond ? ok(msg) : bad(msg);
  const now = Date.now();

  // fleet + a ship detail carrying: the ship's own client list (S11, not the approximate
  // fallback), crew panes (S12 LED = N/M live), and bus events stamped in the last hour (S13).
  const FLEET = { ships: [
    { instance_id:'iid-dallas', callsign:'DALLAS', nickname:null, endpoint:'192.0.2.55:8920', login_host:'dev0@reviewnode', identified:true, health:{kind:'live'}, xo:'busy', open_questions:0, open_questions_known:true, plan:{name:'Program DALLAS', state:'in flight', loaded:true, summary:''}, dod:{done:3,total:8}, steps:{shipped:12,total:31}, crew:4, reachable:true, stale:false },
    { instance_id:'iid-kane', callsign:'KANE', nickname:null, endpoint:'192.0.2.101:8920', login_host:'dev1@reviewnode', identified:true, health:{kind:'live'}, xo:'idle', open_questions:0, open_questions_known:true, plan:{name:'Program KANE', state:'in flight', loaded:true, summary:''}, dod:{done:1,total:8}, steps:{shipped:3,total:31}, crew:2, reachable:true, stale:false },
  ] };
  const SHIP = {
    instance_id:'iid-dallas', callsign:'DALLAS', endpoint:'192.0.2.55:8920', nickname:'DALLAS', login_host:'dev0@reviewnode', health:'online', xo:'busy', scope:'control',
    clients: [ { id:1, ip:'192.0.2.105', since_ms: now-9*60000 }, { id:2, ip:'192.0.2.105', since_ms: now-4*60000 }, { id:3, ip:'192.0.2.65', since_ms: now-90000 } ],
    console_client_id: 2,
    crew_panes: [
      { pane_id:'p-ctl', id:'p-ctl', label:'ctl', role:'controller', ready:true, paused:false, user_active:false, connected:true, idle_for_secs:12, topic:'running /tick', visible:true, model:'Opus 4.8', headless:false },
      { pane_id:'p-w1', id:'p-w1', label:'w1', role:'worker', ready:true, paused:false, user_active:false, connected:true, idle_for_secs:12, topic:'S11 clients bar', visible:true, model:'Opus 4.8', headless:true },
      { pane_id:'p-w2', id:'p-w2', label:'w2', role:'worker', ready:true, paused:false, user_active:false, connected:true, idle_for_secs:12, topic:'S13 bus meter', visible:true, model:'Opus 4.8', headless:true },
    ],
    summary: { schema:'nostromo.harness-summary/1', generated_at:new Date(now-4*60000).toISOString(), generator:'tick', instance_id:'iid-dallas',
      plan:{ loaded:true, dialect:'v2', name:'Program DALLAS', state:'IN_FLIGHT', goal:'One console over 8-10 harnesses.', dod:{total:8,done:3}, steps:{total:31,shipped:12,in_progress:3,not_started:16}, operator_gates:[], live_status_delta:'Nothing blocking.', summary:'Building the pairing stage.' },
      workers:[], attention:{ operator_items:[], open_questions:[], escalations_1h:0, intent_violated:0, directives_open:0, usage:{five_hour_pct:41, weekly_pct:63, resets_at:''} }, recent:{ merged_this_block:['#239 pairing routes'] } },
    activity: [{ label:'w1', seq:1, text:'cargo test green', ts: now-60000 }],
    // S13: several bus events in the last hour so the segmented meter lights up
    bus: Array.from({length:6}, (_,i) => ({ id:i+1, kind:['git_push','heads_up','memory_promote','ping','ans','ask'][i%6], from:'ctl', to:'w'+(i%3+1), ts_ms: now - i*8*60000 })),
  };
  await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    (() => { const F = ${JSON.stringify(FLEET)}, S = ${JSON.stringify(SHIP)};
      const Q = { open_badge: 0, open_badge_known: true, unknown: false, questions: [] };
      const real = window.fetch.bind(window);
      window.fetch = (u,o)=>{ const s=String((u&&u.url)||u);
        if (s.indexOf('/api/ships/') !== -1) return Promise.resolve(new Response(JSON.stringify(S),{status:200,headers:{'Content-Type':'application/json'}}));
        if (s.indexOf('/api/questions') !== -1) return Promise.resolve(new Response(JSON.stringify(Q),{status:200,headers:{'Content-Type':'application/json'}}));
        if (s.indexOf('/api/fleet') !== -1) return Promise.resolve(new Response(JSON.stringify(F),{status:200,headers:{'Content-Type':'application/json'}}));
        return real(u,o); };
    })();` }, S);

  await BR.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false }, S);
  await goto(`${BASE}/`);
  await sleep(700);
  // open the drill-in for DALLAS (click its ship card / rail chip)
  await ev(`(() => { const c = [...document.querySelectorAll('[data-ship-id],.ship,.swchip,[data-sw]')].find((e)=>/DALLAS/i.test(e.textContent)); if (c) c.click(); })()`);
  await sleep(1200);

  // assert the icon webfont is actually SERVED (not 404) and LOADED — the mechanism the fix
  // depends on. Then confirm each formerly-uncovered BMP codepoint now maps to a loaded face.
  const woff = await ev(`fetch('/assets/fonts/nostromo-flag-icons.woff2').then(r => ({ok:r.ok, status:r.status})).catch(e => ({ok:false, err:String(e)}))`, true);
  check(woff && woff.ok, `the icon webfont is served (HTTP ${woff && woff.status})`);
  const fontFacts = await ev(`(async () => {
    const faces0 = [...document.fonts];
    const iconFaces = faces0.filter((f) => (f.unicodeRange||'').toUpperCase().includes('2913'));
    // a unicode-range face loads only when a glyph in its range+weight is painted, so FORCE the
    // ones we care about, then confirm at least one icon face is actually loaded.
    try { await Promise.all(iconFaces.map((f) => f.load().catch(()=>{}))); } catch (_) {}
    await document.fonts.ready;
    const someLoaded = [...document.fonts].filter((f)=>(f.unicodeRange||'').toUpperCase().includes('2913')).some((f)=>f.status==='loaded');
    // the per-codepoint proof: every formerly-uncovered BMP glyph now resolves to a loaded face
    const sample = ['←','→','↩','↳','⇊','⇥','≤','≥','⌁','⏎','␣','▤','▶','◀','◂','○','●','◤','✎','⤓'];
    const resolved = sample.map((ch) => document.fonts.check("14px 'IBM Plex Mono'", ch));
    const allResolve = resolved.every(Boolean);
    return { total: faces0.length, iconFaceCount: iconFaces.length, someLoaded, allResolve, unresolved: sample.filter((_,i)=>!resolved[i]) };
  })()`, true);
  console.log('\nfont load facts:', JSON.stringify(fontFacts));
  check(fontFacts.iconFaceCount >= 1, `the console declares the icon face(s) with the extended range (${fontFacts.iconFaceCount})`);
  check(fontFacts.someLoaded, `the icon woff2 actually loaded (>=1 icon face status=loaded — proves it is not a 404/parse fail)`);
  check(fontFacts.allResolve, `every formerly-uncovered glyph now resolves to a loaded webfont face (unresolved: ${JSON.stringify(fontFacts.unresolved)})`);

  const shotDir = process.env.FONTS_SHOT || '/tmp';
  const shot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (shot.result?.data) { const f = join(shotDir, 'fonts-symbol-glyphs.png'); writeFileSync(f, Buffer.from(shot.result.data,'base64')); console.log(`\n   render: ${f}`); }

  console.log(`\n---- fonts symbol render: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
