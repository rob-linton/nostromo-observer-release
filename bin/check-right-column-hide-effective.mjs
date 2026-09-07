#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Operator 2026-09-07: "what happened to the show/hide right hand side panel? did you forget?"
//
// It shipped (#484, the `▥ PANEL` pill at index.html:1425). The question is what a control that
// LOOKS like it did nothing produces. Two things are measured here, because either one alone
// leaves the operator asking that question again:
//
//   1. HIDING ACTUALLY CHANGES THE PAGE, at every width the hide rule applies to. A before/after
//      that is byte-identical is this check FAILING, not passing — that is exactly how this got
//      through the first time.
//   2. THE CONTROL READS AS A CONTROL. It sits among four `pill-btn sw-pill` siblings — THEME,
//      INBOX, ONLINE, LIVE — that are readouts, not buttons. `aria-expanded` already carries the
//      state in the DOM; it must also be VISIBLE, or the operator cannot tell which pill hides
//      the panel and it does not matter that it works.
//
// A NOTE ON THE REPORTED MECHANISM, corrected by measurement rather than assumed. The report was
// that the reflow is gated to (min-width:1181px) while the hide is ungated, so "below 1181 the
// main column does not take the freed width". Brace-aware scan of the stylesheet:
//     :165   body.col-hidden #rightcol{display:none}                       TOP-LEVEL, ungated
//     :195   main.workspace{grid-template-columns:minmax(0,1fr)}           @media (max-width:1180px)
//     :1167  body.col-hidden main.workspace{grid-template-columns:...}     @media (min-width:1181px)
// At 900 the grid is ALREADY one column, so there is no freed WIDTH to take — the columns are
// stacked, and hiding frees HEIGHT. So this asserts "the page demonstrably changed", measured as
// the right column leaving the layout AND the document getting shorter, rather than a width
// growth that cannot happen at that width. At 1440 the width growth IS the effect and is asserted
// as such.
//
// Runs against a PRIVATE console on an ephemeral port with its own state dir and generated
// password; the operator's :8930 is never touched. The password is posted from inside the page
// with fetch(), never typed through Chrome.
//
// EXIT 0 pass · 1 a measured property failed · 2 CHECK_BROKEN (rig could not run)

import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';

const REPO = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
// Euclidean RGB distance the control must clear against the readouts to read as a control.
const AFFORDANCE_MIN = Number(process.env.COLHIDE_AFFORDANCE_MIN || 40);
const WIDTHS = (process.env.COLHIDE_WIDTHS || '900,1440').split(',').map(Number);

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

  const PROBE = `(() => {
    const main = document.querySelector('main.workspace');
    const right = document.getElementById('rightcol');
    const left = document.querySelector('main.workspace > section.col');
    const btn = document.getElementById('colhide');
    const r = (e) => { const b = e ? e.getBoundingClientRect() : null; return b ? { w: Math.round(b.width), h: Math.round(b.height) } : { w: 0, h: 0 }; };
    const lr = r(left);
    return {
      hasBtn: !!btn, hasLeft: !!left,
      ariaExpanded: btn ? btn.getAttribute('aria-expanded') : null,
      leftW: lr.w, leftH: lr.h, leftArea: lr.w * lr.h,
      // #rightcol is display:contents below 1181px, so it HAS no box of its own — its own rect
      // is 0x0 whether it is shown or hidden. Measure its CHILDREN, which are the real grid
      // items at that width, or the check reads "already gone" in the shown state.
      rightDisplay: right ? getComputedStyle(right).display : 'absent',
      rightKidsArea: right ? [...right.children].reduce((a, k) => { const b = k.getBoundingClientRect(); return a + Math.round(b.width) * Math.round(b.height); }, 0) : 0,
      gridCols: main ? getComputedStyle(main).gridTemplateColumns : '',
      blocks: main ? [...main.querySelectorAll(':scope > *, :scope > .col > *, :scope > #rightcol > *')].map((e) => { const b = e.getBoundingClientRect(); const c = getComputedStyle(e); return { id: e.id || e.className.slice(0,18), top: Math.round(b.top), h: Math.round(b.height), order: c.order, disp: c.display }; }).filter((x) => x.id) : [],
      // main.workspace is the scroll container (overflow:auto, :190) — the shell above it is
      // viewport-locked, so THIS is where a shortened page shows up at a stacked width.
      wsScrollH: main ? Math.round(main.scrollHeight) : 0,
      wsClientH: main ? Math.round(main.clientHeight) : 0,
      // At <=1180px BOTH .col wrappers are display:contents (served_console asserts this as
      // "dissolves the two .col wrappers"), so neither is a box and leftArea is legitimately 0.
      colsDissolved: !!left && getComputedStyle(left).display === 'contents',
      // At <=1180px the order is #fleetview(1) #questionsview(2) #drillview(3) #dockview(4)
      // #rosterview(5) (:218) — the INBOX sits BETWEEN the wall and the drill-in. So hiding the
      // right column removes a block from ABOVE the drill-in and it must move up. That is the
      // visible effect at a stacked width, and it is what the operator would see change.
      noShips: document.body.classList.contains('no-ships'),
      drillTop: (() => { const d = document.getElementById('drillview'); return d ? Math.round(d.getBoundingClientRect().top) : null; })(),
    };
  })()`;

  // Does the control LOOK like a control? Compare it to the readout pills it sits among.
  // Does the control LOOK like a control? Compared against the READOUT pills it sits among —
  // the role=status spans (ONLINE, LIVE) and the inbox link — not against the other buttons.
  // Signature equality alone would be satisfied by a one-unit colour nudge, which is the
  // near-invisible-fill defect in another dress, so the difference must clear a CONTRAST FLOOR.
  const AFFORDANCE = `(() => {
    const btn = document.getElementById('colhide');
    if (!btn) return { err: 'no #colhide' };
    const readouts = [...document.querySelectorAll('.pill-btn.sw-pill')].filter((e) => e.tagName !== 'BUTTON');
    const rgb = (v) => { const n = (String(v).match(/[0-9.]+/g) || []).map(Number); return n.length >= 3 ? n.slice(0, 3) : [0,0,0]; };
    const dist = (a, b) => Math.round(Math.hypot(a[0]-b[0], a[1]-b[1], a[2]-b[2]));
    // A BORDER COLOUR ON A border-style:none EDGE PAINTS NOTHING. LCARS sets border:none on
    // every command-bar pill, so a rule that only changes border-color leaves the button looking
    // exactly as it did while the computed borderColor dutifully reports the new value. Counting
    // that as a difference is the same accept-an-invisible-surface hole this file exists to close,
    // so a border only contributes when it has width AND a style that draws.
    const sig = (e) => {
      const c = getComputedStyle(e);
      const drawn = parseFloat(c.borderTopWidth) > 0 && c.borderTopStyle !== 'none' && c.borderTopStyle !== 'hidden';
      return { s: [c.backgroundColor, drawn ? c.borderColor : 'none', drawn ? c.borderWidth : '0', c.color, c.boxShadow].join('|'),
               bg: rgb(c.backgroundColor), bd: drawn ? rgb(c.borderColor) : null };
    };
    const mine = sig(btn);
    let identical = 0, minDelta = 1e9;
    for (const e of readouts) {
      const o = sig(e);
      if (o.s === mine.s) identical++;
      // Compare only what is actually painted: fills always, edges only when both draw one.
      const edge = (mine.bd && o.bd) ? dist(mine.bd, o.bd) : (mine.bd || o.bd ? 999 : 0);
      minDelta = Math.min(minDelta, Math.max(dist(mine.bg, o.bg), edge));
    }
    return { sig: mine.s, identical, readouts: readouts.length, minDelta: readouts.length ? minDelta : 0 };
  })()`;

  for (const width of WIDTHS) {
    await BR.send('Emulation.setDeviceMetricsOverride', { width, height: 900, deviceScaleFactor: 1, mobile: false }, S);
    await BR.send('Page.addScriptToEvaluateOnNewDocument', { source: `
      (() => { const P = ${JSON.stringify(fixturePayload())};
        const real = window.fetch.bind(window);
        window.fetch = (u, o) => {
          const s = String((u && u.url) || u);
          if (s.includes('/api/fleet')) return Promise.resolve(new Response(JSON.stringify(P.fleet), {status:200, headers:{'Content-Type':'application/json'}}));
          if (s.includes('/api/questions')) return Promise.resolve(new Response(JSON.stringify(P.questions), {status:200, headers:{'Content-Type':'application/json'}}));
          return real(u, o);
        };
      })();` }, S);
    await goto(`${BASE}/`);
    // THE COLLAPSE STATE PERSISTS. Without this reset the second width inherits the first
    // width's hidden state, starts collapsed, and the "click" SHOWS the column — so every
    // assertion below reads backwards. That is what the first run of this check did, and its
    // 1440px failures were artifacts of its own rig rather than anything about the product.
    await ev('localStorage.clear()');
    await goto(`${BASE}/`);
    await sleep(500);

    let before = await ev(PROBE);
    if (!before.hasBtn) { bad(`${width}px: no #colhide control in the page at all`); continue; }
    if (!before.hasLeft) { bad(`${width}px: no main.workspace > section.col to measure`); continue; }
    if (before.ariaExpanded !== 'true') {
      // Still collapsed after a reset: put it back to shown so the measurement starts from a
      // known state rather than from whatever survived.
      await ev(`document.getElementById('colhide').click()`); await sleep(400);
      before = await ev(PROBE);
    }
    if (before.ariaExpanded !== 'true') { bad(`${width}px: cannot reach the SHOWN state (aria-expanded=${before.ariaExpanded}) — nothing below could be graded`); continue; }
    // NON-VACUITY: the fixture must actually have taken. An empty console reorders the stack
    // (body.no-ships) and shows stub blocks, so a verdict from it is about a different page.
    if (before.noShips) { bad(`${width}px: body.no-ships is set — the fixture did not take, so this would be grading a layout the operator never sees`); continue; }
    if (before.rightKidsArea <= 0) { bad(`${width}px: the right column occupies 0px2 while SHOWN — nothing to hide, so hiding it proves nothing`); continue; }

    // Affordance, measured at the SHOWN state.
    const aff = await ev(AFFORDANCE);
    const affPressed = await (async () => {
      await ev(`document.getElementById('colhide').click()`);
      await sleep(350);
      const a = await ev(AFFORDANCE);
      await ev(`document.getElementById('colhide').click()`);
      await sleep(350);
      return a;
    })();

    // THE EFFECT. Click it and measure again.
    await ev(`document.getElementById('colhide').click()`);
    await sleep(450);
    const after = await ev(PROBE);

    console.log(`\n${width}px  grid "${before.gridCols}"`);
    console.log(`   shown : left ${before.leftW}x${before.leftH} (area ${before.leftArea})  right display=${before.rightDisplay} kids-area ${before.rightKidsArea}  aria-expanded=${before.ariaExpanded}`);
    if (process.env.COLHIDE_DUMP) {
      console.log('   BLOCKS shown :', JSON.stringify(before.blocks));
      console.log('   BLOCKS hidden:', JSON.stringify(after.blocks));
    }
    console.log(`   hidden: left ${after.leftW}x${after.leftH} (area ${after.leftArea})  right display=${after.rightDisplay} kids-area ${after.rightKidsArea}  aria-expanded=${after.ariaExpanded}`);

    // 1. The state actually toggled — otherwise everything below is measuring a no-op click.
    if (after.ariaExpanded === 'false' && before.ariaExpanded === 'true') ok(`${width}px: the control toggled aria-expanded true -> false`);
    else bad(`${width}px: aria-expanded did not toggle (${before.ariaExpanded} -> ${after.ariaExpanded}) — the click did nothing, so nothing below would mean anything`);

    // 2. The right column left the layout.
    if (after.rightDisplay === 'none' || after.rightKidsArea === 0) ok(`${width}px: the right column left the layout`);
    else bad(`${width}px: the right column is STILL laid out (display=${after.rightDisplay}, children occupy ${after.rightKidsArea}px2)`);

    // 3. THE PAGE DEMONSTRABLY CHANGED. A byte-identical before/after is the failure.
    //    The shell is viewport-locked for every theme (`height:100dvh;overflow:hidden`, :90), so
    //    documentElement.scrollHeight CANNOT change and is useless as the signal — an arm built
    //    on it would be inert by construction. What must change is the space the MAIN column
    //    gets: its WIDTH at a two-column width, its HEIGHT at a stacked one. Area covers both.
    const grew = after.leftArea > before.leftArea * 1.02;
    const shrank = after.wsScrollH < before.wsScrollH - 8;
    if (before.colsDissolved) {
      // Stacked width: there is no main column to widen, because both .col wrappers are
      // display:contents. The freed space is VERTICAL, and it shows in the scroll container.
      // WHAT COUNTS AS "THE PAGE REFLOWED" AT A STACKED WIDTH, arrived at by measurement after
      // two wrong guesses. `scrollHeight` is bounded below by clientHeight and saturates on a
      // page that fits, so it cannot move. And a named block is not a reliable probe either:
      // #drillview looked like the right one because :218 orders the inbox above it, but with
      // open questions `has-questions` promotes the inbox to order 0, the wall grows into the
      // freed space and the drill-in moves DOWN — so an arm watching the drill-in reported
      // "nothing changed" about a page that had visibly reflowed.
      // The order-independent property: some block that is STILL VISIBLE must have moved or
      // resized. That is true however the stack is ordered.
      const stillVisible = (b) => b.disp !== 'none' && b.h > 0;
      const beforeMap = new Map(before.blocks.filter(stillVisible).map((b) => [b.id, b]));
      const moved = after.blocks.filter(stillVisible).filter((b) => {
        const p0 = beforeMap.get(b.id);
        return p0 && (Math.abs(b.top - p0.top) > 8 || Math.abs(b.h - p0.h) > 8);
      });
      if (moved.length || shrank) {
        const how = moved.map((b) => { const p0 = beforeMap.get(b.id); return `${b.id} ${p0.top}->${b.top}px top, ${p0.h}->${b.h}px tall`; }).join('; ');
        ok(`${width}px (.col wrappers dissolved): the page reflowed — ${how || `workspace ${before.wsScrollH}->${after.wsScrollH}px`}`);
      } else {
        bad(`${width}px: NOTHING CHANGED. The right column is hidden and no remaining block moved or resized. A control that provably does nothing.`);
      }
    } else if (grew) {
      const how = after.leftW > before.leftW + 8 ? `width ${before.leftW}->${after.leftW}px` : `height ${before.leftH}->${after.leftH}px`;
      ok(`${width}px: the main column took the freed space — ${how} (area ${before.leftArea}->${after.leftArea})`);
    } else {
      bad(`${width}px: NOTHING CHANGED. The right column is hidden and the main column did not grow: ${before.leftW}x${before.leftH} -> ${after.leftW}x${after.leftH}. A control that provably does nothing.`);
    }

    // 4. At a two-column width the freed WIDTH specifically must be taken.
    if (!before.colsDissolved && before.gridCols.trim().split(/\s+/).length > 1) {
      if (after.leftW > before.leftW + 8) ok(`${width}px: two columns collapsed to one and the main column took the width`);
      else bad(`${width}px: the grid had two columns but the main column did not widen (${before.leftW}->${after.leftW}px) — the reflow rule does not apply at this width`);
    }

    // 5. AFFORDANCE. The control must not be visually identical to the readouts beside it, and
    //    must look different pressed vs unpressed — the state is already in aria-expanded.
    if (aff.err) { bad(`${width}px: ${aff.err}`); }
    else {
      if (aff.identical === 0 && aff.minDelta >= AFFORDANCE_MIN) {
        ok(`${width}px: the control is visually distinct from the ${aff.readouts} readout pills beside it (closest differs by ${aff.minDelta})`);
      } else if (aff.identical > 0) {
        bad(`${width}px: the control is visually IDENTICAL to ${aff.identical} of ${aff.readouts} readout pills beside it — nothing says it is a toggle rather than a status line`);
      } else {
        bad(`${width}px: the control differs from the readout pills by only ${aff.minDelta}, under the ${AFFORDANCE_MIN} floor — a difference that small is not an affordance`);
      }
      if (affPressed.sig !== aff.sig) ok(`${width}px: pressed and unpressed look different`);
      else bad(`${width}px: pressed and unpressed are visually IDENTICAL — aria-expanded flips in the DOM and nothing on screen does`);
    }

    if (process.env.COLHIDE_SHOT) {
      const shot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
      if (shot.result?.data) {
        const f = join(process.env.COLHIDE_SHOT, `colhide-${width}-hidden.png`);
        writeFileSync(f, Buffer.from(shot.result.data, 'base64'));
        console.log(`   render (hidden): ${f}`);
      }
    }
  }

  console.log(`\n---- right column hide: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
