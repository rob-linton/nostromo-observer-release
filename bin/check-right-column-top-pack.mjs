#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Operator 2026-09-07, with a screenshot: "when the fleet inbox is collapsed it still leaves a
// bunch of empty space under it" — then, correcting the first remedy: "when anything is collapsed
// dont let it expand to fill."
//
// So the right column is TOP-PACKED: every panel sits at its natural height (collapsed = just its
// header; expanded = its content height), stacked from the top, and whatever space is left over
// ends up at the BOTTOM of the column. Nothing stretches to fill. Collapsing a panel makes the
// panels below it shift UP against it — no mid-column void, and no other panel grows.
//
// WHY THE OLD BUILD PHOTOGRAPHED A VOID: at >=1181px #questionsview and #rosterview carried
// `flex:1 1 auto`, so a collapsed inbox kept growing into a tall empty box (its body was
// display:none but the flex item still filled the free space), and an empty inbox did the same.
// The header sat at the top of a stretched box and the rest was the void.
//
// THE INVARIANT THIS MEASURES, at dsf=1, in three states (inbox open+full / inbox open+empty /
// inbox collapsed): every right-column panel's BOX height equals its CONTENT height (no panel is
// taller than what it shows), consecutive panels have no gap beyond the flex gap (top-packed, no
// mid-column void), and no panel's height GREW when the inbox collapsed. A check that only asserts
// "the inbox can collapse" passes on the build the operator photographed; this measures that the
// space is not left as a void and that nothing expanded to absorb it.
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
      return { id, shown: true, top: Math.round(b.top), bottom: Math.round(b.bottom), h: Math.round(b.height), contentH: Math.round(contentBot - contentTop), order: Number(cs.order) || 0 };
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

  // Assert top-packing on a measurement: box==content for every panel, no mid-column gap, and
  // whatever slack exists is BELOW the last panel.
  const GAP_TOL = 22;   // the flex column-gap is 18px; allow a little rounding
  const H_TOL = 6;
  function assertTopPacked(label, m) {
    if (m.err) { bad(`${label}: ${m.err}`); return; }
    const shown = m.panels.filter((p) => p.shown).sort((a, b) => a.order - b.order || a.top - b.top);
    if (!shown.length) { bad(`${label}: no right-column panels shown`); return; }
    console.log(`   ${label}: ${shown.map((p) => `${p.id.replace('view','')} ${p.h}px(content ${p.contentH})`).join('  ')}  aside ${m.asideH}px`);
    // 1. No panel is taller than its content — nothing stretched to fill.
    for (const p of shown) {
      if (p.h <= p.contentH + H_TOL) ok(`${label}: ${p.id} is natural height (box ${p.h} ≈ content ${p.contentH})`);
      else bad(`${label}: ${p.id} box ${p.h}px is TALLER than its content ${p.contentH}px by ${p.h - p.contentH}px — it stretched to fill, which is the void`);
    }
    // 2. No gap between consecutive panels beyond the flex gap — top-packed, no mid-column void.
    for (let i = 1; i < shown.length; i++) {
      const gap = shown[i].top - shown[i - 1].bottom;
      if (gap <= GAP_TOL) ok(`${label}: no void between ${shown[i-1].id} and ${shown[i].id} (gap ${gap}px)`);
      else bad(`${label}: a ${gap}px VOID sits between ${shown[i-1].id} and ${shown[i].id} — panels are not packed`);
    }
    // 3. Slack goes to the BOTTOM when the stack fits; when it does not, the column SCROLLS
    //    rather than clipping — overflow that scrolls is not a void, an amputated panel is.
    //    Assertion #1 (box==content) already guarantees no panel is itself a void; this one is
    //    about where the leftover, or the overflow, lands.
    const last = shown[shown.length - 1];
    const slackBelow = m.asideBottom - last.bottom;
    if (slackBelow >= -H_TOL) {
      ok(`${label}: leftover space (${slackBelow}px) is BELOW the last panel, not between panels`);
    } else if (m.asideScrolls) {
      ok(`${label}: the stack exceeds the column (${m.asideScrollH} > ${m.asideClientH}px) and the aside SCROLLS — natural heights, nothing clipped`);
    } else {
      bad(`${label}: the last panel overflows the column by ${-slackBelow}px and the aside does NOT scroll (${m.asideScrollH} vs ${m.asideClientH}) — content is clipped`);
    }
    return shown;
  }

  const heightsById = (m) => Object.fromEntries(m.panels.filter((p) => p.shown).map((p) => [p.id, p.h]));

  // STATE A — inbox OPEN with questions.
  await setFixture(fixturePayload());
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(600);
  let a = await ev(PROBE);
  if (a.err) broken(a.err);
  if (!a.hasQuestions) { bad('fixture did not take: body.has-questions is not set with a populated inbox'); }
  console.log(`\n[A] inbox OPEN + ${a.panels.length} panels, has-questions=${a.hasQuestions}`);
  assertTopPacked('A open+full', a);
  const beforeH = heightsById(a);

  // STATE B — inbox OPEN but EMPTY (0 questions). The panel must not grow into a void.
  await setFixture({ fleet: fixturePayload().fleet, questions: emptyQuestions });
  await goto(`${BASE}/`);
  await sleep(600);
  const b = await ev(PROBE);
  console.log(`\n[B] inbox OPEN + EMPTY, has-questions=${b.hasQuestions}`);
  assertTopPacked('B open+empty', b);

  // STATE C — inbox COLLAPSED. Panels below must shift UP; nothing may grow.
  await setFixture(fixturePayload());
  await goto(`${BASE}/`);
  await sleep(600);
  // collapse via the inbox chevron, exactly as the operator would
  await ev(`(document.querySelector('.hcollapse[data-collapse="inbox"]')||{click(){}}).click()`);
  await sleep(500);
  const c = await ev(PROBE);
  console.log(`\n[C] inbox COLLAPSED, inbox-collapsed=${c.inboxCollapsed}, ANSWER ALL shown=${c.answerAllShown}`);
  if (!c.inboxCollapsed) { bad('C: clicking the inbox chevron did not set body.inbox-collapsed — nothing below is meaningful'); }
  else {
    assertTopPacked('C collapsed', c);
    // no panel grew relative to the OPEN+FULL state
    const afterH = heightsById(c);
    for (const id of Object.keys(afterH)) {
      if (beforeH[id] == null) continue;
      if (afterH[id] <= beforeH[id] + H_TOL) ok(`C: ${id} did not grow when the inbox collapsed (${beforeH[id]}->${afterH[id]}px)`);
      else bad(`C: ${id} GREW ${beforeH[id]}->${afterH[id]}px when the inbox collapsed — a panel expanded to absorb the freed space, which the operator forbade`);
    }
    // q3: ANSWER ALL hidden while collapsed
    if (c.answerAllShown === false) ok('C: ANSWER ALL is hidden while the inbox is collapsed');
    else if (c.answerAllShown === true) bad('C: ANSWER ALL is still shown while the inbox is collapsed');
  }

  if (process.env.TOPPACK_SHOT) {
    for (const [tag, setup] of [['open-full', () => setFixture(fixturePayload())], ['collapsed', null]]) {
      // (renders captured inline above would need re-nav; capture the collapsed state we are in)
    }
    const shot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
    if (shot.result?.data) { const f = join(process.env.TOPPACK_SHOT, `toppack-collapsed.png`); writeFileSync(f, Buffer.from(shot.result.data, 'base64')); console.log(`   render (collapsed): ${f}`); }
  }

  console.log(`\n---- right column top-pack: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
