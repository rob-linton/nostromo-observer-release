#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// q3 INBOX FORCE-OPEN GUARD (operator: "we cant miss questions pending in the fleet").
//   - PENDING (open count > 0, or an unknown/unreadable inbox) => the panel is FORCED OPEN,
//     overriding any fold, and a persisted collapse is scrubbed so a reload cannot restore a fold
//     that hides pending questions.
//   - EMPTY (0 open, known) => the thin treatment stays (inbox-empty), foldable as before.
// This check fails at BOTH ends: a pending inbox that stays collapsed is RED; an empty inbox that
// is forced tall/open is RED.
// Private console on an ephemeral port; the operator's :8930 is never touched; password posted
// in-page via fetch(), never typed.
// EXIT 0 both ends hold · 1 an end failed · 2 CHECK_BROKEN.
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

  const RICH = { open_badge: 2, open_badge_known: true, unknown: false, questions: [
    { id: 'DALLAS-q1', callsign: 'DALLAS', severity: 'high', status: 'open', question: 'A pending question that must not stay hidden?', context: 'context', asked_at: Date.now()-60000, options: [ { key:1, label:'Do it', effect:'x', recommended:true }, { key:2, label:'Do not', effect:'y' } ] },
    { id: 'DALLAS-q2', callsign: 'DALLAS', severity: 'routine', status: 'open', question: 'A second pending question?', context: '', asked_at: Date.now()-120000, options: [] },
  ] };
  const EMPTY = { open_badge: 0, open_badge_known: true, unknown: false, questions: [] };
  const setFixture = async (Q) => { await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    (() => { const F = ${JSON.stringify(fixturePayload().fleet)}, Q = ${JSON.stringify(Q)};
      const real = window.fetch.bind(window);
      window.fetch = (u,o)=>{ const s=String((u&&u.url)||u);
        if (s.includes('/api/questions')) return Promise.resolve(new Response(JSON.stringify(Q),{status:200,headers:{'Content-Type':'application/json'}}));
        if (s.includes('/api/fleet')) return Promise.resolve(new Response(JSON.stringify(F),{status:200,headers:{'Content-Type':'application/json'}}));
        return real(u,o); };
    })();` }, S); };

  await BR.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1000, deviceScaleFactor: 1, mobile: false }, S);
  const inboxState = async () => ev(`(() => {
    const qv = document.getElementById('questionsview');
    const body = document.getElementById('questionsbody');
    const collapsed = document.body.classList.contains('inbox-collapsed');
    const empty = document.body.classList.contains('inbox-empty');
    const cardsVisible = [...document.querySelectorAll('.qcard')].filter((c) => c.getBoundingClientRect().height > 4).length;
    const bodyHidden = body ? getComputedStyle(body).display === 'none' : null;
    const persisted = (() => { try { return JSON.parse(localStorage.getItem('flagbridge.collapsed.v1')||'{}'); } catch(_) { return {}; } })();
    const box = qv ? Math.round(qv.getBoundingClientRect().height) : -1;
    return { collapsed, empty, cardsVisible, bodyHidden, persistedInbox: !!persisted.inbox, box };
  })()`);

  // ---- END A1: a LIVE collapse of a PENDING inbox is re-opened by the next POLL. No reload, so
  //      only the force-open block in renderQuestions can re-open it (isolates it from the
  //      boot-restore skip, which needs a reload to matter).
  await setFixture(RICH);
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(700);
  await ev(`(() => { const h = document.querySelector('.hcollapse[data-collapse="inbox"]'); if (h) h.click(); })()`);
  await sleep(150);
  const afterClick = await ev(`document.body.classList.contains('inbox-collapsed')`);
  await sleep(2600);                     // one poll cycle (POLL_MS=2000) — renderQuestions re-runs
  const a1 = await inboxState();
  console.log(`\n[A1] live-collapse a PENDING inbox, wait one poll: after click=${afterClick} -> ${JSON.stringify(a1)}`);
  check(afterClick === true, `A1: the manual collapse took effect (${afterClick})`);
  check(!a1.collapsed, `A1: the next POLL force-opened the pending inbox in-session (no reload)`);
  check(a1.cardsVisible >= 2, `A1: the pending cards are visible again (${a1.cardsVisible})`);

  // ---- END A2: a stale PERSISTED collapse cannot hide pending across a RELOAD (boot-skip + scrub)
  await setFixture(RICH);
  await goto(`${BASE}/`);
  await ev(`localStorage.setItem('flagbridge.collapsed.v1', JSON.stringify({inbox:true}))`);
  await goto(`${BASE}/`);
  await sleep(700);
  const a2 = await inboxState();
  console.log(`[A2] reload with persisted {inbox:true} + pending: ${JSON.stringify(a2)}`);
  check(!a2.collapsed, `A2: a persisted collapse does not hide a pending inbox after reload`);
  check(a2.cardsVisible >= 2, `A2: the pending cards render after reload (${a2.cardsVisible})`);
  check(a2.persistedInbox === false, `A2: the persisted collapse is SCRUBBED (cannot hide pending on the next reload either)`);

  // ---- END B: EMPTY keeps its thin treatment, AND the guard does NOT fire when empty. B1/B2 are
  //      the #521 thin treatment (no regression); B3 is the mutation-owned end — an empty inbox is
  //      NOT pending, so a persisted collapse is LEFT ALONE. A guard that fired on empty too fails B3.
  await setFixture(EMPTY);
  await goto(`${BASE}/`);
  await ev(`localStorage.setItem('flagbridge.collapsed.v1', JSON.stringify({inbox:true}))`);
  await goto(`${BASE}/`);
  await sleep(700);
  const b = await inboxState();
  console.log(`\n[B] EMPTY + persisted {inbox:true}: ${JSON.stringify(b)}`);
  check(b.empty === true, `B1: an empty inbox carries inbox-empty (the thin treatment is unchanged)`);
  check(b.bodyHidden === true, `B2: the empty inbox body is thin, not forced open`);
  check(b.persistedInbox === true, `B3: an EMPTY inbox does NOT scrub the persisted collapse — the guard fires only on pending (empty->collapse stays)`);

  const shotDir = process.env.INBOXGUARD_SHOT || '/tmp';
  await setFixture(RICH); await goto(`${BASE}/`); await ev(`localStorage.setItem('flagbridge.collapsed.v1', JSON.stringify({inbox:true}))`); await goto(`${BASE}/`); await sleep(700);
  const s1 = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (s1.result?.data) { const f = join(shotDir, 'inbox-guard-PENDING-forced-open.png'); writeFileSync(f, Buffer.from(s1.result.data,'base64')); console.log(`   render (pending, forced open): ${f}`); }
  await setFixture(EMPTY); await goto(`${BASE}/`); await ev(`localStorage.clear()`); await goto(`${BASE}/`); await sleep(700);
  const s2 = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (s2.result?.data) { const f = join(shotDir, 'inbox-guard-EMPTY-collapsed.png'); writeFileSync(f, Buffer.from(s2.result.data,'base64')); console.log(`   render (empty, thin):        ${f}`); }

  console.log(`\n---- inbox force-open guard: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
