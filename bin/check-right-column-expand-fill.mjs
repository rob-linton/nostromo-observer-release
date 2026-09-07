#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Operator 2026-09-07, screenshot of FLEET LINK small over a big void: "Obviously the text with
// the scrollbar should expand to fill the dead space." This is the UNIFIED model that reconciles
// the two directives that looked contradictory ("dont let collapsed panels expand to fill" vs
// "the scrollable text should fill the dead space") — the truth was between the extremes, and
// #517 ("nothing grows") was the far end of the swing that produced this void.
//
// THE MODEL:
//   * a COLLAPSED panel (inbox 0-open, dock — just its header) is FIXED thin, flex:0 0 auto.
//     It never stretches. (That is the "dont expand to fill" — it was about COLLAPSED panels.)
//   * an EXPANDED panel with SCROLLABLE content (Fleet Link = roster + traffic; the inbox when it
//     has question cards) GROWS to fill the remaining space, flex:1 1 auto + min-height:0, its
//     content region overflow:auto. The scrollbar-ed text expands into the dead space.
//   * a FORM panel (the dock) has no scrollable content, so it stays natural height even expanded.
//   * multiple growable panels expanded -> they SHARE the space. The dead space is ALWAYS absorbed
//     by whatever is expanded; NEVER a void at the bottom, and a collapsed header NEVER stretches.
//
// TWO ENDS, because this is the extreme-to-extreme trap (everything-grows -> nothing-grows -> the
// middle). The check proves BOTH: a collapsed panel == its header height (does not stretch) AND,
// with a growable panel expanded, the panels sum to the column (no void) with the overflow in the
// content region. Proven RED on the current build (Fleet Link void) and on a hypothetical where a
// collapsed panel is allowed to stretch.
//
// Private console on an ephemeral port, own state dir, own generated password; the operator's
// :8930 is never touched. Password posted from inside the page with fetch(), never typed.
//
// EXIT 0 pass · 1 a measured property failed · 2 CHECK_BROKEN (rig could not run)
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

  // The three right-column panels, plus the column itself. contentH is the sum of the panel's
  // OWN visible children (header + body), which is what the panel must be no taller than.
  const PROBE = `(() => {
    const aside = document.getElementById('rightcol');
    if (!aside) return { err: 'no #rightcol' };
    const ar = aside.getBoundingClientRect();
    const panel = (id) => {
      const el = document.getElementById(id);
      if (!el) return null;
      const cs = getComputedStyle(el);
      if (cs.display === 'none') return { id, shown: false };
      const b = el.getBoundingClientRect();
      const kids = [...el.children].filter((k) => getComputedStyle(k).display !== 'none');
      const contentTop = kids.length ? Math.min(...kids.map((k) => k.getBoundingClientRect().top)) : b.top;
      const contentBot = kids.length ? Math.max(...kids.map((k) => k.getBoundingClientRect().bottom)) : b.top;
      const scrollRegion = [...el.querySelectorAll('*')].some((d) => { const dc = getComputedStyle(d); return (dc.overflowY === 'auto' || dc.overflowY === 'scroll') && getComputedStyle(d).display !== 'none'; });
      return { id, shown: true, top: Math.round(b.top), bottom: Math.round(b.bottom), h: Math.round(b.height), contentH: Math.round(contentBot - contentTop), order: Number(cs.order) || 0, scrollRegion };
    };
    return {
      asideTop: Math.round(ar.top), asideBottom: Math.round(ar.bottom), asideH: Math.round(ar.height),
      asideScrollH: Math.round(aside.scrollHeight), asideClientH: Math.round(aside.clientHeight),
      asideScrolls: aside.scrollHeight > aside.clientHeight + 1,
      hasQuestions: document.body.classList.contains('has-questions'),
      inboxCollapsed: document.body.classList.contains('inbox-collapsed'),
      answerAllShown: (() => { const a = document.getElementById('answerall'); return a ? getComputedStyle(a).display !== 'none' : null; })(),
      panels: ['questionsview', 'dockview', 'rosterview'].map(panel).filter(Boolean),
    };
  })()`;

  const setFixture = async (payload) => {
    await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
      (() => { const P = ${JSON.stringify(payload)};
        const real = window.fetch.bind(window);
        window.fetch = (u, o) => {
          const s = String((u && u.url) || u);
          if (s.includes('/api/fleet')) return Promise.resolve(new Response(JSON.stringify(P.fleet), {status:200, headers:{'Content-Type':'application/json'}}));
          if (s.includes('/api/questions')) return Promise.resolve(new Response(JSON.stringify(P.questions), {status:200, headers:{'Content-Type':'application/json'}}));
          return real(u, o);
        };
      })();` }, S);
  };

  const emptyQuestions = { open_badge: 0, open_badge_known: true, unknown: false, questions: [] };

  await BR.send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: 900, deviceScaleFactor: 1, mobile: false }, S);

  const H_TOL = 8;
  const GAP_TOL = 22;   // flex column-gap is 18px
  const byId = (m) => Object.fromEntries(m.panels.filter((p) => p.shown).map((p) => [p.id, p]));

  // A panel "reads as collapsed" if body.<x>-collapsed is set OR (for the inbox) it is empty.
  function assertCollapsedIsThin(label, m, id, headerMax) {
    const p = byId(m)[id];
    if (!p) { bad(`${label}: ${id} not shown`); return; }
    if (p.h <= headerMax) ok(`${label}: ${id} is thin (${p.h}px ≤ header ${headerMax}px) — a collapsed panel does not stretch`);
    else bad(`${label}: ${id} is ${p.h}px, taller than a header (${headerMax}px) — a COLLAPSED panel stretched, which is forbidden`);
  }

  // With a growable panel expanded, the stack must fill the column (no void) and the expanded
  // panel must be the one that grew, carrying its overflow in a scrollable content region.
  function assertFillsColumn(label, m, grownId) {
    const shown = m.panels.filter((p) => p.shown).sort((a, b) => a.order - b.order || a.top - b.top);
    if (!shown.length) { bad(`${label}: no panels shown`); return; }
    console.log(`   ${label}: ${shown.map((p) => `${p.id.replace('view','')} ${p.h}px`).join('  ')}  aside ${m.asideH}px  scrolls=${m.asideScrolls}`);
    // no void BETWEEN panels
    for (let i = 1; i < shown.length; i++) {
      const gap = shown[i].top - shown[i - 1].bottom;
      if (gap > GAP_TOL) bad(`${label}: ${gap}px void between ${shown[i-1].id} and ${shown[i].id}`);
    }
    // the stack reaches the bottom of the column — NO dead space left over
    const last = shown[shown.length - 1];
    const slack = m.asideBottom - last.bottom;
    if (Math.abs(slack) <= H_TOL) ok(`${label}: the stack fills the column to the bottom (${slack}px slack) — no dead space`);
    else if (slack > H_TOL) bad(`${label}: ${slack}px of DEAD SPACE below ${last.id} — the expanded panel did not absorb it (this is the void the operator photographed)`);
    else if (m.asideScrolls) ok(`${label}: the stack exceeds the column and the aside scrolls (nothing clipped)`);
    else bad(`${label}: the last panel overflows by ${-slack}px and nothing scrolls — clipped`);
    // the growable panel is the one that took the space, and it carries a scroll region
    const g = byId(m)[grownId];
    if (g) {
      if (g.scrollRegion) ok(`${label}: ${grownId} carries a scrollable content region (overflow:auto)`);
      else bad(`${label}: ${grownId} has no overflow:auto content region — its text cannot scroll within the grown box`);
    }
  }

  // ---- STATE 1 — the operator's screenshot: inbox + dock COLLAPSED, Fleet Link EXPANDED --------
  await setFixture(fixturePayload());
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(600);
  // collapse inbox and dock
  for (const key of ['inbox', 'dock']) {
    await ev(`(document.querySelector('.hcollapse[data-collapse="${key}"]')||{click(){}}).click()`);
    await sleep(250);
  }
  let m1 = await ev(PROBE);
  if (m1.err) broken(m1.err);
  const headerMax = 56; // a panel header band is ~38-48px; allow margin
  console.log(`\n[1] inbox+dock COLLAPSED, Fleet Link EXPANDED (the operator's screenshot)`);
  assertCollapsedIsThin('1', m1, 'questionsview', headerMax);
  assertCollapsedIsThin('1', m1, 'dockview', headerMax);
  assertFillsColumn('1', m1, 'rosterview');

  // ---- STATE 2 — inbox EXPANDED with questions + Fleet Link EXPANDED: they SHARE ---------------
  // clear the collapse persisted by state 1, or the inbox stays folded and this measures nothing
  await setFixture(fixturePayload());
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(600);
  const m2 = await ev(PROBE);
  console.log(`\n[2] inbox (with cards) + Fleet Link both EXPANDED — they share the column`);
  assertFillsColumn('2', m2, 'rosterview');
  {
    const q = byId(m2)['questionsview'], r = byId(m2)['rosterview'];
    if (q && r) {
      if (q.h > headerMax && r.h > headerMax) ok(`2: both growable panels took real height (inbox ${q.h}px, link ${r.h}px) — shared, not one starved`);
      else bad(`2: a growable panel is header-thin while expanded (inbox ${q.h}px, link ${r.h}px)`);
    }
  }

  // ---- STATE 3 — EMPTY inbox must not sit expanded as a tall void; Fleet Link fills -----------
  await setFixture({ fleet: fixturePayload().fleet, questions: emptyQuestions });
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(600);
  const m3 = await ev(PROBE);
  console.log(`\n[3] inbox EMPTY (0 open), Fleet Link EXPANDED`);
  assertCollapsedIsThin('3', m3, 'questionsview', headerMax);
  assertFillsColumn('3', m3, 'rosterview');

  if (process.env.EXPANDFILL_SHOT) {
    // capture the operator's screenshot state (state 1) freshly
    await setFixture(fixturePayload());
    await goto(`${BASE}/`);
    await sleep(400);
    for (const key of ['inbox', 'dock']) { await ev(`(document.querySelector('.hcollapse[data-collapse="${key}"]')||{click(){}}).click()`); await sleep(250); }
    await sleep(300);
    const shot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
    if (shot.result?.data) { const f = join(process.env.EXPANDFILL_SHOT, 'expandfill-inbox-dock-collapsed.png'); writeFileSync(f, Buffer.from(shot.result.data, 'base64')); console.log(`   render: ${f}`); }
  }

  console.log(`\n---- right column expand-to-fill: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
