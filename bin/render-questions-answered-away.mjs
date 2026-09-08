#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// DoD-8 / questions-UX — RENDER proof that a question answered AWAY from the console (in the
// XO terminal / over Slack / by the Flag XO) now STAYS VISIBLE in the console QUESTIONS panel
// instead of vanishing on its `acked` delta. This is the fix for the reported incident:
// "not a single question has made it to the inbox so far, but I have answered multiple in the
// individual XO terms."
//
// Real wire path — NOT a fetch stub: a PrivateConsole (this tree's debug binary) docks a
// FakeShip that raises questions over the flag-wire exactly as a ship's XO would. One question
// is left OPEN (answerable in the console); one is answered AT THE TERMINAL (the ship pushes
// `answered{by:terminal}` + `acked`, the terminal-answer flow that used to drop it). We then
// read the console's OWN `/api/questions` (proving the retention through the real apply()) and
// Chrome-render #questionsview so a human can open the two images (DIRECTIVE #4).
//
// EXIT 0 = render written + the answered-away question is retained · 1 = a fact failed · 2 = rig broke.

import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, existsSync, writeFileSync, mkdirSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { FakeShip, PrivateConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = join(HERE, '..');
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const OUT = process.env.OUT_DIR || join(REPO, 'reports/orchestrator/renders/questions-answered-away');
const W = 1680, H = 1050;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const broken = (m) => { console.log(`CHECK_BROKEN: ${m}`); process.exit(2); };
let PASS = 0, FAIL = 0;
const ok = (m) => { console.log(`  \x1b[32mok\x1b[0m  ${m}`); PASS++; };
const bad = (m) => { console.log(`  \x1b[31mFAIL\x1b[0m  ${m}`); FAIL++; };
const check = (c, m) => (c ? ok(m) : bad(m));

function which(n) { try { return execFileSync('sh', ['-c', `command -v ${n}`], { encoding: 'utf8' }).trim(); } catch { return ''; } }
async function freePort() { const net = await import('node:net'); return new Promise((res, rej) => { const s = net.createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); s.on('error', rej); }); }

async function cdpConnect(wsUrl) {
  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('cdp ws failed')); });
  let id = 0; const waits = new Map();
  ws.onmessage = (e) => { const m = JSON.parse(e.data); if (m.id && waits.has(m.id)) { waits.get(m.id)(m); waits.delete(m.id); } };
  const send = (method, params = {}, sessionId) => new Promise((res) => { const i = ++id; waits.set(i, res); ws.send(JSON.stringify(sessionId ? { id: i, method, params, sessionId } : { id: i, method, params })); });
  return { send, close: () => { try { ws.close(); } catch {} } };
}

let ship = null, cons = null, chrome = null, cdir = null, BR = null;
const cleanup = () => {
  try { BR && BR.close(); } catch {}
  try { chrome && chrome.kill('SIGKILL'); } catch {}
  try { cons && cons.stop(); } catch {}
  try { ship && ship.stop(); } catch {}
  try { cdir && rmSync(cdir, { recursive: true, force: true }); } catch {}
};
process.on('exit', cleanup);
for (const s of ['SIGINT', 'SIGTERM']) process.on(s, () => { cleanup(); process.exit(130); });

try {
  if (!existsSync(BIN)) broken(`no console binary at ${BIN} — (cd flagbridge && cargo build --bin nostromo-flagbridge)`);
  const chromeBin = which('google-chrome') || which('chromium') || which('chromium-browser');
  if (!chromeBin) broken('no chrome/chromium on PATH');
  mkdirSync(OUT, { recursive: true });

  // --- Real wire: dock a fake ship to a private console from this tree. --------------------
  ship = await new FakeShip('iid-dallas', 'DALLAS').start();
  const dir = mkdtempSync(join(tmpdir(), `qaway-${process.env.USER || 'u'}-`));
  cons = await new PrivateConsole(dir, BIN).start();
  const docked = await cons.dock(ship);
  if (!(docked.json && docked.json.ok)) broken(`fake ship did not dock: ${docked.status} ${docked.text.slice(0, 160)}`);
  for (let i = 0; i < 40 && ship.sockets.size === 0; i++) await sleep(200);
  if (!ship.sockets.size) broken('console never opened the ship WS');

  const HIGH_OPTS = [
    { key: 1, label: 'Merge after the cert run', effect: 'Cert certifies the known-green baseline; #6931 rebases onto a certified main. Safest, no extra spend.', recommended: true },
    { key: 2, label: 'Merge before', effect: 'One run covers baseline + fix — but a #6931 regression fails the paid run and needs a re-run.' },
  ];
  // (1) An OPEN question — answerable right here in the console.
  ship.raiseQuestion('DALLAS-q1', 'Merge #6931 before or after the cert run?', 'high', HIGH_OPTS);
  // (2) A second OPEN routine question.
  ship.raiseQuestion('DALLAS-q2', 'Bump the crew slot count to 5?', 'routine',
    [{ key: 1, label: 'Keep 4 slots', effect: 'Fits RAM headroom; the 6 lanes queue two-deep.', recommended: true }, { key: 2, label: 'Bump to 5', effect: '+25% throughput; watch aggregate RSS.' }]);
  // (3) A question answered AT THE TERMINAL — the ship pushes answered{by:terminal} + acked,
  //     exactly the flow that used to DROP it from the console inbox.
  const { q: q3 } = ship.raiseQuestion('DALLAS-q3', 'Reseed the stage-2 fixtures now?', 'routine',
    [{ key: 1, label: 'Reseed now', effect: 'Clears the stale rows before the next run.', recommended: true }]);
  await sleep(400);
  const now = Date.now();
  ship.push({ t: 'question', event: 'answered', question: { ...q3, status: 'answered', answer: { text: 'Reseed now', option_key: 1, by: 'terminal', at: now } } });
  ship.push({ t: 'question', event: 'acked', question: { ...q3, status: 'acked', answer: { text: 'Reseed now', option_key: 1, by: 'terminal', at: now }, ack_at: now + 5 } });
  const q3raised = ship.raised.find((x) => x.id === 'DALLAS-q3'); if (q3raised) q3raised.status = 'acked';

  // --- Read the console's OWN /api/questions — the real apply() result. --------------------
  let qres = null;
  for (let i = 0; i < 40; i++) {
    qres = await cons.questions();
    const ids = (qres.json?.questions || []).map((q) => q.id);
    if (ids.includes('DALLAS-q1') && ids.includes('DALLAS-q3')) break;
    await sleep(200);
  }
  const list = qres.json?.questions || [];
  const byId = Object.fromEntries(list.map((q) => [q.id, q]));
  const probe = {
    open_badge: qres.json?.open_badge,
    open_badge_received: qres.json?.open_badge_received,
    count: list.length,
    ids: list.map((q) => q.id),
    q3: byId['DALLAS-q3'] ? { status: byId['DALLAS-q3'].status, answer_by: byId['DALLAS-q3'].answer?.by } : null,
  };
  console.log('\n/api/questions (real apply() output):');
  console.log(JSON.stringify(probe, null, 2));
  check(!!byId['DALLAS-q1'] && byId['DALLAS-q1'].status === 'open', 'the OPEN question is present and answerable (DALLAS-q1)');
  check(!!byId['DALLAS-q3'], 'the answered-at-terminal question is RETAINED, not dropped (DALLAS-q3)');
  check(byId['DALLAS-q3']?.status === 'acked', 'DALLAS-q3 shows its terminal (acked) status');
  check(byId['DALLAS-q3']?.answer?.by === 'terminal', 'DALLAS-q3 keeps its "answered at the terminal" provenance');
  check(probe.open_badge === 2, `the ? N badge counts only the 2 OPEN questions, not the resolved trail (open_badge=${probe.open_badge})`);
  writeFileSync(join(OUT, 'api-questions.json'), JSON.stringify(probe, null, 2));

  // --- Chrome-render #questionsview so a human can open it (DIRECTIVE #4). -----------------
  const cport = await freePort();
  cdir = mkdtempSync(join(tmpdir(), `qaway-chrome-${process.env.USER || 'u'}-`));
  chrome = spawn(chromeBin, ['--headless=new', `--remote-debugging-port=${cport}`, '--no-first-run', '--no-default-browser-check', `--user-data-dir=${cdir}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', `--window-size=${W},${H}`, 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore'] });
  let wsUrl = '';
  for (let i = 0; i < 160 && !wsUrl; i++) { try { const r = await fetch(`http://127.0.0.1:${cport}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; } catch {} if (!wsUrl) await sleep(150); }
  if (!wsUrl) broken('chrome did not expose DevTools');
  BR = await cdpConnect(wsUrl);
  const t = await BR.send('Target.createTarget', { url: 'about:blank' });
  const at = await BR.send('Target.attachToTarget', { targetId: t.result.targetId, flatten: true });
  const S = at.result.sessionId;
  const ev = async (expr, awaitPromise = false) => { const r = await BR.send('Runtime.evaluate', { expression: expr, awaitPromise, returnByValue: true }, S); const d = r.result; if (d?.exceptionDetails) throw new Error(d.exceptionDetails.exception?.description || d.exceptionDetails.text); return d?.result?.value; };
  const goto = async (url) => { await BR.send('Page.enable', {}, S); await BR.send('Page.navigate', { url }, S); for (let i = 0; i < 120; i++) { if (await ev('document.readyState === "complete"')) break; await sleep(100); } };
  await BR.send('Emulation.setDeviceMetricsOverride', { width: W, height: H, deviceScaleFactor: 1, mobile: false }, S);
  await goto(`${cons.base}/login`);
  const okLogin = await ev(`fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:${JSON.stringify('inbox-oracle-test-pass')}})}).then(r=>r.ok)`, true);
  if (!okLogin) broken('login refused by the private console');
  await goto(`${cons.base}/`);
  await sleep(600);
  // A single docked ship auto-lands on the 'console' (XO terminal) view; the QUESTIONS panel
  // lives in the HOME overview's aside (desktop ≥1181px). Switch to HOME, then reveal the inbox.
  await ev(`(() => { const h = document.getElementById('railhome'); if (h) h.click(); })()`);
  await sleep(700);
  await ev(`(() => { const p = document.getElementById('inboxpill'); if (p) p.click(); })()`);
  await sleep(900);

  const domFacts = await ev(`(() => {
    const cards = [...document.querySelectorAll('.qcard')];
    const byText = (re) => cards.find((c) => re.test(c.textContent));
    const q3 = byText(/q3|Reseed the stage-2/i);
    return {
      view: document.body.getAttribute('data-view'),
      cards: cards.length,
      q3Present: !!q3,
      q3StateText: q3 ? (q3.textContent.match(/answered[^\\n]*terminal|cleared|resolved/i) || [''])[0] : null,
    };
  })()`);
  console.log('\nrendered #questionsview DOM facts:');
  console.log(JSON.stringify(domFacts, null, 2));
  check(domFacts.cards >= 3, `all three cards rendered in the panel (${domFacts.cards})`);
  check(domFacts.q3Present, 'the answered-at-terminal card is visible in the rendered panel');

  const full = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  const f = join(OUT, 'questions-panel-answered-away.png');
  writeFileSync(f, Buffer.from(full.result.data, 'base64'));
  console.log(`\n   render: ${f}`);

  // The whole inbox COLUMN (q1 + q2 open, q3 the resolved trail below) captured beyond the
  // viewport, so the answered-at-terminal card is visible in one image.
  const view = await ev(`(() => { const v = document.getElementById('questionsview'); if (!v) return null; const b = v.getBoundingClientRect(); return { x: Math.max(0, b.x - 4), y: Math.max(0, b.y - 4), width: b.width + 8, height: v.scrollHeight + 8 }; })()`);
  if (view) { const clip = await BR.send('Page.captureScreenshot', { format: 'png', clip: { ...view, scale: 1 }, captureBeyondViewport: true }, S); const f2 = join(OUT, 'questions-panel-answered-away-column.png'); writeFileSync(f2, Buffer.from(clip.result.data, 'base64')); console.log(`   render (full column): ${f2}`); }

  // A scrolled shot: push the inbox body to the bottom so the resolved q3 card is on-screen.
  await ev(`(() => { const b = document.getElementById('questionsbody'); if (b) b.scrollTop = b.scrollHeight; })()`);
  await sleep(500);
  const scrolled = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  const f3 = join(OUT, 'questions-panel-answered-away-scrolled.png');
  writeFileSync(f3, Buffer.from(scrolled.result.data, 'base64'));
  console.log(`   render (scrolled to q3): ${f3}`);

  // ---- CONSOLE ANSWER ROUND-TRIP (the answer leg, orchestrator addendum) -----------------
  // The operator answers an OPEN question IN THE CONSOLE — the primary path the fix enables
  // ("answerable THERE, never dropping into an XO term"). This leg is authenticated by the
  // console session and does NOT depend on the Slack operator allowlist (that gates only the
  // *Slack* -ask reply path — verified separately by the broker slack::/inbox:: tests). Click
  // ANSWER on the routine q2, then prove the console delivered it to the ship AND retains it.
  await ev(`(() => { const b = document.getElementById('questionsbody'); if (b) b.scrollTop = 0; })()`);
  await sleep(300);
  const clicked = await ev(`(() => { const b = document.querySelector('button[data-id="DALLAS-q2"]'); if (b) { b.click(); return true; } return false; })()`);
  for (let i = 0; i < 40 && ship.answers.filter((a) => a.id === 'DALLAS-q2').length === 0; i++) await sleep(150);
  const q2Delivered = ship.answers.filter((a) => a.id === 'DALLAS-q2').length > 0;
  let q2State = null;
  for (let i = 0; i < 50; i++) { const j = (await cons.questions()).json; const c = (j?.questions || []).find((q) => q.id === 'DALLAS-q2'); q2State = c?.status; if (q2State === 'acked' || q2State === 'answered') break; await sleep(150); }
  const finalBadge = (await cons.questions()).json?.open_badge;
  console.log('\nconsole answer round-trip:');
  console.log(JSON.stringify({ clicked, q2Delivered, q2State, open_badge_after: finalBadge }, null, 2));
  check(clicked, 'the ANSWER button for q2 was present and clicked in the console UI');
  check(q2Delivered, 'the console DELIVERED the answer to the ship over the wire (ship.answers has DALLAS-q2)');
  check(q2State === 'acked' || q2State === 'answered', `q2 is RETAINED as resolved after being answered in the console (status=${q2State})`);
  check(finalBadge === 1, `the open badge dropped to 1 after answering q2 in the console (open_badge=${finalBadge})`);
  await sleep(600);
  const answeredShot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
  const f4 = join(OUT, 'questions-panel-console-answered.png');
  writeFileSync(f4, Buffer.from(answeredShot.result.data, 'base64'));
  console.log(`   render (after console answer): ${f4}`);

  console.log(`\n---- questions-answered-away render: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.stack ? e.stack : e));
}
