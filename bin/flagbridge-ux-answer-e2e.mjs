#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-ux-answer-e2e.mjs — answer a question BY CLICKING, and prove the ack reached
// the ship rather than merely clearing the card.
//
// THE OPERATOR'S WORDING IS THE SPEC: "answer a question end-to-end — pick a radio, submit, and
// confirm the ack actually reaches the ship's XO rather than just clearing the card." A card
// that disappears is the ADJACENT PROPERTY: a console that dropped the answer on the floor and
// a console that delivered it look identical from the browser. Both halves, so:
//   deny-side   the card clears / the question leaves the inbox   (what the UI shows)
//   preserve-side  the SHIP received the answer body               (what actually matters)
// The second half needs an INDEPENDENT oracle, so this docks a real FakeShip (the same one the
// inbox oracle uses) and reads `ship.answers` — a record the console cannot fake, because the
// ship object lives in THIS process and is written only by a real HTTP delivery from the console.
//
// WHERE THIS RUNS, AND WHY IT MUST: answering mutates shared state. Doing this against the
// operator's live console would answer a REAL question on a REAL ship. So this leg is
// private-instance-only, by construction — there is no --url.
//
// The password is the private console's own; it is never typed into the browser (the login is
// an in-page fetch POST) and never printed.
//
// Usage: node bin/flagbridge-ux-answer-e2e.mjs --out <dir>
// Exit: 0 both halves proven for both answer kinds · 1 a half failed · 2 the run did not happen.

import { spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { FakeShip, PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const argv = process.argv.slice(2);
const argOf = (f, d) => { const i = argv.indexOf(f); return i >= 0 && argv[i + 1] ? argv[i + 1] : d; };
const OUT = resolve(argOf('--out', join(REPO, 'reports', 'orchestrator', 'ux-clickthrough')));

function abort(why) { console.log(`RUN DID NOT HAPPEN: ${why}`); process.exit(2); }
const until = async (fn, ms) => { const end = Date.now() + ms; while (Date.now() < end) { const v = await fn(); if (v) return v; await sleep(200); } return null; };

async function main() {
  mkdirSync(OUT, { recursive: true });
  const dir = mkdtempSync(join(tmpdir(), 'ux-answer-'));
  let ship = null; let cons = null; let chrome = null; let udd = null;
  const results = [];
  const cleanup = () => {
    try { chrome && chrome.kill('SIGKILL'); } catch { /* gone */ }
    for (const d of [udd, dir]) { try { d && rmSync(d, { recursive: true, force: true }); } catch { /* best effort */ } }
    try { cons && cons.proc && cons.proc.kill(); } catch { /* gone */ }
    try { ship && ship.stop && ship.stop(); } catch { /* gone */ }
  };
  process.on('exit', cleanup);

  try {
    ship = await new FakeShip('iid-ux-e2e', 'PROBE').start();
    cons = await new PrivateConsole(dir).start();
    const docked = await cons.dock(ship);
    if (!(docked.json && docked.json.ok)) abort(`the fake ship did not dock: ${docked.status}`);
    if (!(await until(async () => ship.sockets.size > 0, 10000))) abort('the console never opened the ship WS');
  } catch (e) { abort(`setup: ${e.message}`); }

  // Two questions: one with OPTIONS (the radio path) and one with none (the free-text path).
  // `raiseQuestion` hardcodes `options: []`, so it can only ever produce the free-text card —
  // the first run of this leg reported `absent:radio` and that was MY fixture, not a defect in
  // the console. The radio path needs a question that actually carries options, pushed with the
  // same wire schema the helper uses. Field names copied from the served questions renderer
  // (key/label/effect/recommended).
  // Options must ride the FIRST announce (the console keeps what it first saw), so they go
  // through the helper's known-good delivery path rather than being attached afterwards.
  // `key` is a u8 SERVER-SIDE (flagbridge/src/inbox.rs QuestionOption). Sending 'a'/'b' made
  // serde reject the whole question, so it was dropped from the inbox with no error anywhere in
  // the UI — which read, twice, like a console defect and was mine. Proven from the Rust type,
  // not inferred from the symptom.
  ship.raiseQuestion('UX-E2E-radio', 'Radio path: which option should the XO take?', 'high', [
    { key: 1, label: 'Take the safe option', effect: 'no extra spend', recommended: true },
    { key: 2, label: 'Take the fast option', effect: 'one extra run' },
  ]);
  ship.raiseQuestion('UX-E2E-free', 'Free-text path: tell the XO what to do.', 'routine');
  await sleep(1200);

  // ---- browser ---------------------------------------------------------------------------
  udd = mkdtempSync(join(tmpdir(), 'ux-answer-chrome-'));
  const port = 9600 + (process.pid % 150);
  chrome = spawn(process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome', [
    '--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors',
    '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`,
    '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1440,1050', 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'ignore'] });
  let wsUrl = null;
  for (let i = 0; i < 130 && !wsUrl; i++) {
    try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; }
    catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) abort(`chrome exposed no DevTools on ${port}`);
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('ws refused')); }).catch((e) => abort(e.message));
  let id = 0; const pending = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data);
    if (m.id && pending.has(m.id)) { const { res, rej } = pending.get(m.id); pending.delete(m.id); m.error ? rej(new Error(m.error.message)) : res(m.result); } };
  const send = (method, params = {}, s) => new Promise((res, rej) => {
    const i = ++id; pending.set(i, { res, rej });
    ws.send(JSON.stringify(s ? { id: i, method, params, sessionId: s } : { id: i, method, params })); });
  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: S } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, S); await send('Runtime.enable', {}, S);
  await send('Emulation.setDeviceMetricsOverride', { width: 1440, height: 1050, deviceScaleFactor: 1, mobile: false }, S);
  const ev = async (x, a = false) => {
    const r = await send('Runtime.evaluate', { expression: x, returnByValue: true, awaitPromise: a }, S);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception');
    return r.result.value; };
  const go = async (u) => { await send('Page.navigate', { url: u }, S);
    for (let i = 0; i < 90; i++) { try { if (await ev(`document.readyState==="complete" && location.href.indexOf(${JSON.stringify(cons.base)})===0`)) return; } catch { /* mid-nav */ } await sleep(200); } };
  const shot = async (n) => { const { data } = await send('Page.captureScreenshot', { format: 'png' }, S);
    const p = join(OUT, `${n}.png`); writeFileSync(p, Buffer.from(data, 'base64')); return p; };

  await go(`${cons.base}/login`);
  const ok = await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(cons.password ?? 'inbox-oracle-test-pass')}})}).then(r=>r.ok)`, true);
  if (ok !== true) abort('the private console refused its own password');
  await go(`${cons.base}/`);
  if (!(await until(async () => (await ev("document.querySelectorAll('.qcard').length")) >= 2, 15000))) {
    // Do not abort on a bare count: say WHICH questions the console actually holds, so a
    // fixture bug (mine) is distinguishable from a delivery bug (the console's).
    const seen = await ev("[...document.querySelectorAll('.qcard')].map(c=>c.textContent.slice(0,60))");
    const api = await ev("fetch('/api/questions').then(r=>r.json()).then(j=>JSON.stringify(j).slice(0,600)).catch(e=>'ERR '+e.message)", true);
    abort(`only ${(seen || []).length} question card(s) reached the inbox. cards=${JSON.stringify(seen)} api=${api}`);
  }

  const leg = async (name, qid, act) => {
    const before = ship.answers.length;
    const cardsBefore = await ev("document.querySelectorAll('.qcard').length");
    let acted;
    try { acted = await ev(act); } catch (e) { acted = `err:${e.message.slice(0, 90)}`; }
    // The ship is the independent oracle: this array is written only by a real HTTP delivery
    // from the console to the ship. Poll it rather than assuming the click was synchronous.
    const delivered = await until(async () => ship.answers.length > before, 12000);
    await sleep(900);
    const cardsAfter = await ev("document.querySelectorAll('.qcard').length");
    const got = ship.answers.slice(before);
    const forThisQ = got.filter((a) => String(a.id).includes(qid));
    const row = {
      leg: name, where: 'private', question: qid, acted,
      ack_reached_ship: !!delivered && forThisQ.length > 0,
      ship_answer_body: forThisQ[0] ? JSON.stringify(forThisQ[0].body).slice(0, 200) : null,
      card_cleared: cardsAfter < cardsBefore,
      cards_before: cardsBefore, cards_after: cardsAfter,
    };
    // BOTH halves. A cleared card with no delivery is the exact failure this leg exists to catch.
    row.ok = row.ack_reached_ship && row.card_cleared;
    if (!row.ok) {
      // WHY it failed, from the three places that could say so: the card's own error slot
      // (`.qerr`, which the renderer emits for exactly this), the console's view of the
      // answer (`pending_answers`), and the button's state. Without these a failure is just
      // "it didn't work", which no one can act on.
      row.qerr = await ev(`[...document.querySelectorAll('.qcard .qerr')].map(e=>e.textContent.trim()).filter(Boolean)`);
      row.button_state = await ev(`(() => { const c=[...document.querySelectorAll('.qcard')].find(x=>x.textContent.includes(${JSON.stringify(qid)}));
        if(!c) return null; const b=[...c.querySelectorAll('button')].find(e=>/^answer$/i.test(e.textContent.trim()));
        const r=c.querySelector('input[type=radio]:checked');
        return { button: b?{disabled:!!b.disabled,text:b.textContent.trim()}:null, checked: r?r.value:null,
                 radios: c.querySelectorAll('input[type=radio]').length }; })()`);
      row.console_view = await ev(`fetch('/api/questions').then(r=>r.json()).then(j=>JSON.stringify({pending:j.pending_answers,ids:(j.questions||[]).map(q=>({id:q.id,status:q.status,pending:q.answer_pending,opts:(q.options||[]).length}))})).catch(e=>'ERR '+e.message)`, true);
      row.shot = await shot(`answer-e2e-${name.replace(/\s+/g,'-')}`);
    }
    results.push(row);
    console.log(`  ${row.ok ? 'ok  ' : 'FAIL'} ${name}: ack_reached_ship=${row.ack_reached_ship} card_cleared=${row.card_cleared} ${row.ship_answer_body || ''}`);
    return row;
  };

  console.log(`\nANSWER END-TO-END — private console ${cons.base}, fake ship PROBE docked\n`);

  await leg('radio answer', 'UX-E2E-radio', `(() => {
    const card=[...document.querySelectorAll('.qcard')].find(c=>c.textContent.includes('UX-E2E-radio')||c.textContent.includes('Radio path'));
    if(!card) return 'absent:card';
    const r=card.querySelector('input[type=radio]'); if(!r) return 'absent:radio';
    r.click();
    const b=[...card.querySelectorAll('button')].find(e=>/^answer$/i.test(e.textContent.trim()));
    if(!b) return 'absent:answer-button';
    b.click(); return 'clicked';
  })()`);

  await leg('free-text answer', 'UX-E2E-free', `(() => {
    const card=[...document.querySelectorAll('.qcard')].find(c=>c.textContent.includes('UX-E2E-free')||c.textContent.includes('Free-text path'));
    if(!card) return 'absent:card';
    const i=card.querySelector('input.qfree, textarea'); if(!i) return 'absent:free-input';
    i.focus(); i.value='ux-e2e: proceed with the safe option'; i.dispatchEvent(new Event('input',{bubbles:true}));
    const b=[...card.querySelectorAll('button')].find(e=>/^answer$/i.test(e.textContent.trim()));
    if(!b) return 'absent:answer-button';
    b.click(); return 'clicked';
  })()`);

  const bad = results.filter((r) => !r.ok);
  writeFileSync(join(OUT, 'clickthrough-private-answer-e2e.json'), JSON.stringify({
    schema: 'flagbridge-ux-answer-e2e/1', where: 'private', console: cons.base,
    oracle: 'a docked FakeShip in this process; ship.answers is written only by a real HTTP delivery from the console',
    legs: results.length, failed: bad.length, results,
  }, null, 2));
  console.log(`\n${results.length} legs · ${bad.length} failed`);
  console.log(`artifact: ${join(OUT, 'clickthrough-private-answer-e2e.json')}`);
  process.exit(bad.length ? 1 : 0);
}

main().catch((e) => abort(`unhandled: ${e && e.stack ? e.stack.split('\n').slice(0, 2).join(' | ') : e}`));
