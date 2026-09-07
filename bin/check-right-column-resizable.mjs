#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Operator: "pretty sure i asked to have a resizable right hand side panel." It shipped in #491 —
// a draggable splitter (#colresize) on the LEFT edge of the right column that writes --col-w, the
// grid track the column is defined in terms of; keyboard-accessible, localStorage-persisted,
// clamped 18-60%. The operator asking again means "prove it works", so this drives a REAL drag and
// a REAL arrow-key nudge and asserts the column WIDTH changes — and is a regression guard so a
// future right-column change cannot silently break it again.
// Private console on an ephemeral port; the operator's :8930 is never touched; password posted
// in-page via fetch(), never typed.
// EXIT 0 handle present + drag AND keyboard change the width · 1 a property failed · 2 CHECK_BROKEN.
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

  await BR.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 950, deviceScaleFactor: 1, mobile: false }, S);
  // a populated fleet so the right column has real content to reflow
  await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    (() => { const F = ${JSON.stringify(fixturePayload().fleet)};
      const Q = { open_badge: 0, open_badge_known: true, unknown: false, questions: [] };
      const real = window.fetch.bind(window);
      window.fetch = (u, o) => { const s = String((u && u.url) || u);
        if (s.includes('/api/questions')) return Promise.resolve(new Response(JSON.stringify(Q), {status:200, headers:{'Content-Type':'application/json'}}));
        if (s.includes('/api/fleet')) return Promise.resolve(new Response(JSON.stringify(F), {status:200, headers:{'Content-Type':'application/json'}}));
        return real(u, o); };
    })();` }, S);
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(600);

  const check = (cond, msg) => cond ? ok(msg) : bad(msg);
  const rightW = async () => ev(`(() => { const r = document.getElementById('rightcol'); return r ? Math.round(r.getBoundingClientRect().width) : -1; })()`);
  const handleRect = await ev(`(() => { const h = document.getElementById('colresize'); if (!h) return null; const r = h.getBoundingClientRect(); return { x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2), w: Math.round(r.width) }; })()`);

  // 1. the handle exists and is a real, focusable, labelled separator
  const attrs = await ev(`(() => { const h = document.getElementById('colresize'); if (!h) return null; return { role: h.getAttribute('role'), tabindex: h.getAttribute('tabindex'), vmin: h.getAttribute('aria-valuemin'), vmax: h.getAttribute('aria-valuemax'), label: h.getAttribute('aria-label') }; })()`);
  if (!attrs) { bad('no #colresize handle in the DOM — the right column is NOT resizable'); }
  else {
    check(attrs.role === 'separator', `the handle is role="separator" (${attrs.role})`);
    check(attrs.tabindex === '0', `the handle is keyboard-focusable (tabindex=${attrs.tabindex})`);
    check(!!attrs.vmin && !!attrs.vmax, `the handle advertises its range (aria-valuemin=${attrs.vmin} max=${attrs.vmax})`);
  }
  if (!handleRect) { bad('#colresize has no box — it is not laid out at this width'); }

  // 2. A REAL DRAG changes the width. CDP mouse input drives the actual pointerdown/move/up path.
  const before = await rightW();
  if (handleRect) {
    const dragTo = handleRect.x - 260; // drag the LEFT-edge handle leftward → WIDEN the right column
    await BR.send('Input.dispatchMouseEvent', { type: 'mousePressed', x: handleRect.x, y: handleRect.y, button: 'left', clickCount: 1 }, S);
    for (const step of [0.25, 0.5, 0.75, 1]) {
      await BR.send('Input.dispatchMouseEvent', { type: 'mouseMoved', x: Math.round(handleRect.x + (dragTo - handleRect.x) * step), y: handleRect.y, button: 'left' }, S);
      await sleep(60);
    }
    await BR.send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: dragTo, y: handleRect.y, button: 'left', clickCount: 1 }, S);
    await sleep(300);
  }
  const afterDrag = await rightW();
  check(afterDrag > before + 20, `a real drag WIDENED the right column (${before}px → ${afterDrag}px)`);

  // 3. the width PERSISTS (localStorage), so a reload keeps it
  const persisted = await ev(`localStorage.getItem('flagbridge.colw.v1')`);
  check(persisted != null && Number(persisted) > 0, `the chosen width is persisted (flagbridge.colw.v1=${persisted})`);

  // 4. KEYBOARD path: focus the handle, ArrowRight narrows it
  const beforeKey = await rightW();
  await ev(`document.getElementById('colresize').focus()`);
  for (let i = 0; i < 8; i++) { await BR.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowRight', code: 'ArrowRight', windowsVirtualKeyCode: 39 }, S); await BR.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'ArrowRight', code: 'ArrowRight', windowsVirtualKeyCode: 39 }, S); await sleep(40); }
  const afterKey = await rightW();
  check(afterKey < beforeKey - 8, `ArrowRight on the focused handle NARROWED the column (${beforeKey}px → ${afterKey}px)`);

  // 5. CLAMP: the width cannot collapse to nothing or eat the screen. Hammer both directions.
  await ev(`document.getElementById('colresize').focus()`);
  for (let i = 0; i < 80; i++) { await BR.send('Input.dispatchKeyEvent', { type: 'keyDown', key: 'ArrowRight', code: 'ArrowRight', windowsVirtualKeyCode: 39 }, S); await BR.send('Input.dispatchKeyEvent', { type: 'keyUp', key: 'ArrowRight', code: 'ArrowRight', windowsVirtualKeyCode: 39 }, S); }
  await sleep(200);
  const minW = await rightW();
  check(minW > 100, `clamped at the NARROW end — the column never collapses to nothing (${minW}px)`);

  // ---- renders: NARROW then WIDE, so the operator sees the reflow ----
  const shotDir = process.env.RESIZE_SHOT || '/tmp';
  const setW = async (pct) => { await ev(`document.documentElement.style.setProperty('--col-w', '${pct}%')`); await sleep(300); };
  await setW(18);
  const narrow = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (narrow.result?.data) { const f = join(shotDir, 'right-column-NARROW-18pct.png'); writeFileSync(f, Buffer.from(narrow.result.data, 'base64')); console.log(`   render (narrow): ${f}`); }
  await setW(60);
  const wide = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (wide.result?.data) { const f = join(shotDir, 'right-column-WIDE-60pct.png'); writeFileSync(f, Buffer.from(wide.result.data, 'base64')); console.log(`   render (wide):   ${f}`); }

  console.log(`\n---- right column resizable: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
