#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// OP-2 Questions-UX v1 — RENDER the QUESTIONS panel populated with a RICH question (context
// paragraph + preferred-first options + "Something else") AND a LEGACY no-option question, at
// dsf=1, so the DoD's "Chrome-verified" clause has committed visual evidence a human can open.
// Private console on an ephemeral port; the operator's :8930 is never touched; password posted
// in-page via fetch(), never typed. Renders and asserts the load-bearing DOM facts; per-clause
// code fidelity is audited separately by the op2-questions-ux-fidelity workflow.
// EXIT 0 render written + DOM facts hold · 1 a DOM fact missing · 2 CHECK_BROKEN (rig failed).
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

  const RICH = {
    open_badge: 2, open_badge_known: true, unknown: false,
    questions: [
      { id: 'DALLAS-q1', callsign: 'DALLAS', severity: 'high', status: 'open',
        question: 'Merge #6931 before or after the cert run?',
        context: 'PR #6931 is the stage-3 auto-classification fix. The rung-2 certification run (~$1.43, ~40 min, paid) is queued right behind it. Merge first and the cert validates the fix directly — but a regression burns the paid run red. Merge after and the cert certifies a known-green baseline, so #6931 lands on a certified main. A sequencing call, not a spend call — the run is already authorized.',
        asked_at: Date.now() - 240000,
        options: [
          { key: 1, label: 'Merge after the cert run', effect: 'Cert certifies the known-green baseline; #6931 rebases onto a certified main. Safest, no extra spend.', recommended: true },
          { key: 2, label: 'Merge before', effect: 'One run covers baseline + fix — but a #6931 regression fails the paid run and needs a re-run.' },
          { key: 3, label: 'Hold #6931 for its own cert', effect: 'Cleanest isolation, but a second paid run (~$1.43).' },
        ] },
      { id: 'DALLAS-q2', callsign: 'DALLAS', severity: 'routine', status: 'open',
        question: 'A LEGACY question with no options at all — does it still render an answer box?',
        context: '', asked_at: Date.now() - 600000, options: [] },
      { id: 'DALLAS-q3', callsign: 'DALLAS', severity: 'routine', status: 'open',
        question: 'Bump the crew slot count to 5?',
        context: 'The next sprint has 6 parallel lanes but this ship runs 4 crew slots.',
        asked_at: Date.now() - 120000,
        options: [
          { key: 1, label: 'Keep 4 slots', effect: 'Fits RAM + disk headroom; the 6 lanes queue two-deep.', recommended: true },
          { key: 2, label: 'Bump to 5', effect: '+25% throughput; watch aggregate RSS and the 80% disk line.' },
        ] },
    ],
  };

  await goto(`${BASE}/login`);
  const okLogin = await ev(`fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`, true);
  if (!okLogin) broken('login refused by the private console');

  await BR.send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1100, deviceScaleFactor: 1, mobile: false }, S);
  await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
    (() => { const F = ${JSON.stringify(fixturePayload().fleet)}, Q = ${JSON.stringify(RICH)};
      const real = window.fetch.bind(window);
      window.__answerPosts = [];
      window.fetch = (u, o) => {
        const s = String((u && u.url) || u);
        // capture the answer round-trip so a browser CLICK can be verified end to end
        if (s.indexOf('/api/questions/') !== -1 && s.indexOf('/answer') !== -1 && o && String(o.method||'').toUpperCase() === 'POST') {
          let body = null; try { body = JSON.parse(o.body); } catch (_) { body = o.body; }
          window.__answerPosts.push({ url: s, body });
          return Promise.resolve(new Response(JSON.stringify({ ok: true }), {status:200, headers:{'Content-Type':'application/json'}}));
        }
        if (s.includes('/api/questions')) return Promise.resolve(new Response(JSON.stringify(Q), {status:200, headers:{'Content-Type':'application/json'}}));
        if (s.includes('/api/fleet')) return Promise.resolve(new Response(JSON.stringify(F), {status:200, headers:{'Content-Type':'application/json'}}));
        return real(u, o);
      };
    })();` }, S);
  await goto(`${BASE}/`);
  await ev('localStorage.clear()');
  await goto(`${BASE}/`);
  await sleep(800);

  const facts = await ev(`(() => {
    const all = [...document.querySelectorAll('.qcard')];
    const ctx = document.querySelector('.qcard .qcontext');
    const opts = [...document.querySelectorAll('.qcard .qopt')];
    const recIdx = opts.findIndex((o) => o.querySelector('.rec'));
    const firstChecked = (() => { const r = document.querySelector('.qcard input[type=radio]'); return r ? r.checked : null; })();
    const somethingElse = all.some((c) => /something else/i.test(c.textContent) && c.querySelector('input[value="__free__"], .qfree'));
    const legacy = all.find((c) => /q2/.test(c.textContent));
    const legacyAnswerBox = legacy ? !!legacy.querySelector('input.qfree, input[placeholder="answer"]') : false;
    const legacyHasOptions = legacy ? legacy.querySelectorAll('.qopt').length : -1;
    return { cards: all.length, contextText: ctx ? ctx.textContent.trim().slice(0, 60) : null,
      optionCount: opts.length, recommendedIndex: recIdx, firstRadioChecked: firstChecked,
      somethingElse, legacyPresent: !!legacy, legacyAnswerBox, legacyHasOptions };
  })()`);

  console.log('\nrendered QUESTIONS panel facts:');
  console.log(JSON.stringify(facts, null, 2));
  const check = (cond, msg) => cond ? ok(msg) : bad(msg);
  check(facts.cards >= 3, `all three cards rendered (${facts.cards})`);
  check(!!facts.contextText, `context paragraph present ("${facts.contextText}…")`);
  check(facts.optionCount >= 3, `multiple-choice options rendered (${facts.optionCount})`);
  check(facts.recommendedIndex === 0, `the RECOMMENDED option is FIRST (index ${facts.recommendedIndex})`);
  check(facts.firstRadioChecked === true, `the first option is pre-selected`);
  check(facts.somethingElse === true, `a "Something else" free-text option is present`);
  check(facts.legacyPresent && facts.legacyHasOptions === 0, `the legacy card has zero options (${facts.legacyHasOptions})`);
  check(facts.legacyAnswerBox === true, `the legacy no-option card still renders an answer box`);

  const shotDir = process.env.OP2_SHOT || '/tmp';
  const full = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (full.result?.data) { const f = join(shotDir, "op2-questions-panel.png"); writeFileSync(f, Buffer.from(full.result.data, 'base64')); console.log(`\n   render: ${f}`); }

  // second shot: scroll the inbox body so the "Something else" option + the LEGACY card are visible
  await ev(`(() => { const b = document.getElementById('questionsbody'); if (b) b.scrollTop = b.scrollHeight; })()`);
  await sleep(400);
  const scrolled = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  if (scrolled.result?.data) { const f2 = join(shotDir, "op2-questions-panel-scrolled.png"); writeFileSync(f2, Buffer.from(scrolled.result.data, 'base64')); console.log(`   render (scrolled): ${f2}`); }

  // ---- THE ANSWER ROUND-TRIP, IN A REAL BROWSER (audit gap #5: previously proven only at the
  // API level by flagbridge-inbox-oracle.mjs B7, never through a rendered click). Drive the two
  // answer shapes the DoD implies — a chosen OPTION and the "Something else" FREE TEXT — and
  // assert the POST the console issues carries them. This is the render's own real code path
  // (submitAnswer/buildAnswerRequest), not a stub.

  // (a) OPTION answer on q3 (ROUTINE, so a single press submits) -> proves option_key
  await ev(`(() => {
    const card = [...document.querySelectorAll('.qcard')].find((c) => /q3/.test(c.textContent));
    if (!card) return;
    const radios = card.querySelectorAll('input[type=radio]');
    radios[1].click();                                    // option 2 (not the pre-checked #1)
    (card.querySelector('.qact button') || card.querySelector('button[data-id]') || card.querySelector('button')).click();
  })()`);
  await sleep(400);
  // (b) "Something else" FREE TEXT on q1 (HIGH -> needsConfirm, so press twice WITHOUT changing
  //     the selection between presses)
  await ev(`(() => {
    const card = [...document.querySelectorAll('.qcard')].find((c) => /q1/.test(c.textContent));
    if (!card) return;
    const free = [...card.querySelectorAll('input[type=radio]')].find((r) => r.value === '__free__');
    if (free) free.click();
    const box = card.querySelector('input.qfree');
    if (box) { box.value = 'do something the options did not list'; box.dispatchEvent(new Event('input', {bubbles:true})); }
    const btn = card.querySelector('.qact button') || card.querySelector('button[data-id]') || card.querySelector('button');
    if (btn) { btn.click(); btn.click(); }               // arm, then confirm (high severity)
  })()`);
  await sleep(400);
  // (c) LEGACY free-text answer on q2 (routine, single press)
  await ev(`(() => {
    const card = [...document.querySelectorAll('.qcard')].find((c) => /q2/.test(c.textContent));
    if (!card) return;
    const box = card.querySelector('input.qfree') || card.querySelector('input[placeholder="answer"]');
    if (box) { box.value = 'a plain legacy answer'; box.dispatchEvent(new Event('input', {bubbles:true})); }
    const btn = card.querySelector('.qact button') || card.querySelector('button[data-id]') || card.querySelector('button');
    if (btn) btn.click();
  })()`);
  await sleep(400);

  const posts = await ev(`window.__answerPosts || []`);
  console.log(`\nanswer POSTs the console issued from real clicks: ${JSON.stringify(posts)}`);
  check(posts.length >= 1, `a rendered click submitted at least one answer (${posts.length} POST(s) to /api/questions/:id/answer)`);
  const optionPost = posts.find((p) => p.body && p.body.option_key !== undefined && p.body.option_key !== null && p.body.option_key !== '__free__');
  const freePost = posts.find((p) => p.body && (p.body.option_key === undefined || p.body.option_key === null) && typeof (p.body.text || p.body.answer) === 'string' && String(p.body.text || p.body.answer).length > 0);
  check(!!optionPost, `a chosen OPTION submits its option_key (${optionPost ? JSON.stringify(optionPost.body) : 'none seen'})`);
  check(!!freePost, `free text (Something else / legacy) submits its text (${freePost ? JSON.stringify(freePost.body).slice(0,90) : 'none seen'})`);

  console.log(`\n---- OP-2 questions render: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
