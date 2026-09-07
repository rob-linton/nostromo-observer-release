#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Operator directive 2026-09-07 (screenshot, FLEET LINK regression):
//   "each ship should expand to fill the pane equally. so one ship should fill the pane,
//    2 ships should split it in half etc"
//
// WHY THIS REPLACES A GREP. `check-fleet-link-fills-column.sh` PASSED while the operator was
// looking at the defect. It greps index.html for `.roster li{… flex:[1-9] …}` and :393 really
// does say `flex:1 0 auto`, so the grep was satisfied by the source being right. A check that
// reads the SOURCE cannot see the RENDER. This one drives a real console in real Chrome and
// measures real geometry.
//
// AND WHY GEOMETRY ALONE IS NOT ENOUGH — this is the trap, and it is the whole point of the
// file. On the CURRENT build the li's bounding box ALREADY fills the pane: `flex:1 0 auto`
// grows it correctly. `align-items:center`, in that same rule for the row's own horizontal
// children, then pins the dot/name/meta to the vertical middle of that tall box. The box is
// full; nothing visible is. A `getBoundingClientRect` assertion would report PASS on exactly
// the screenshot the operator sent. So this measures the VISIBLE extent: the row's painted
// surface if it has one, else the union of its children — what the eye can actually see.
//
// The operator's sentence is about the SHIP, meaning the thing they can see, not the invisible
// box around it.
//
// Asserted at N = 1, 2 and 4 docked ships, and BOTH failure directions (#504's lesson — fixing
// a shortfall by overshooting just moves the defect):
//   * every visible row height ≈ container/N          (each ship gets its equal share)
//   * the rows SUM to the container                   (no shortfall — no dead space)
//   * no row and no sum EXCEEDS the container         (no overflow — the fix cannot overshoot)
//
// Runs entirely against a PRIVATE console this script spawns on an ephemeral port with its own
// throwaway password and state dir. It never touches the operator's :8930. The password is
// generated here, passed to the child's env, and posted from INSIDE the page with fetch() —
// never typed through Chrome, where keystrokes reach whatever has focus.
//
// EXIT 0 pass · 1 a measured property failed · 2 CHECK_BROKEN (rig could not run)

import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, existsSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { randomBytes } from 'node:crypto';

const REPO = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const BIN = join(REPO, 'flagbridge/target/debug/nostromo-flagbridge');
const COUNTS = (process.env.FLEETLINK_COUNTS || '1,2,4').split(',').map(Number);
const TOL_PX = Number(process.env.FLEETLINK_TOL_PX || 6);
// Euclidean RGB distance a row's paint must clear against its ground to count as visible.
// #1c1b22 on #141019 scores 16 and is invisible to the eye; #5A5A6E on #141019 scores 122.
const CONTRAST_MIN = Number(process.env.FLEETLINK_CONTRAST_MIN || 40);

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

function fleetPayload(n) {
  const ships = Array.from({ length: n }, (_, i) => ({
    instance_id: `id-${i}`, callsign: ['DALLAS', 'KANE', 'RIPLEY', 'LAMBERT', 'PARKER', 'ASH'][i % 6],
    nickname: null, endpoint: `10.0.0.${10 + i}:8921`, login_host: `dev${i}@reviewnode`, identified: true,
    health: { kind: 'live' }, xo: 'idle', open_questions: 0, open_questions_known: true,
    plan: { name: `Program ${i}`, state: 'in flight', loaded: true, summary: '' },
    dod: { done: 1, total: 8 }, steps: { shipped: 1, total: 31 }, crew: 2, reachable: true, stale: false,
  }));
  return { fleet: { ships }, questions: { open_badge: 0, open_badge_known: true, unknown: false, questions: [] } };
}

const MEASURE = `(() => {
  const ul = document.getElementById('rosterlist');
  if (!ul) return { err: 'no #rosterlist' };
  const c = ul.getBoundingClientRect();
  const rows = [...ul.children].map((li) => {
    const b = li.getBoundingClientRect();
    const cs = getComputedStyle(li);
    const rgb = (v) => { const n = (String(v).match(/[0-9.]+/g) || []).map(Number); return n.length >= 3 ? n.slice(0, 3) : null; };
    const alphaOf = (v) => { const n = (String(v).match(/[0-9.]+/g) || []).map(Number); return /rgba/.test(String(v)) ? (n[3] === undefined ? 1 : n[3]) : (/rgb/.test(String(v)) ? 1 : 0); };
    // The row's ground: the nearest ancestor that actually paints one. Contrast is only
    // meaningful against what the row sits on.
    let groundEl = li.parentElement, ground = null;
    while (groundEl) { const g = getComputedStyle(groundEl).backgroundColor; if (alphaOf(g) > 0) { ground = rgb(g); break; } groundEl = groundEl.parentElement; }
    if (!ground) ground = [0, 0, 0];
    const dist = (a, b) => (a && b) ? Math.round(Math.hypot(a[0]-b[0], a[1]-b[1], a[2]-b[2])) : 0;
    const bg = cs.backgroundColor || '';
    const bgAlpha = alphaOf(bg);
    const bgContrast = bgAlpha > 0 ? dist(rgb(bg), ground) : 0;
    const bw = ['Top','Right','Bottom','Left'].map((s) => parseFloat(cs['border' + s + 'Width']) || 0);
    const boxed = bw.every((w) => w > 0);
    const bc = cs.borderTopColor || '';
    const borderContrast = boxed && alphaOf(bc) > 0 ? dist(rgb(bc), ground) : 0;
    const kids = [...li.children].map((k) => k.getBoundingClientRect()).filter((k) => k.height > 0);
    const contentH = kids.length ? Math.max(...kids.map((k) => k.bottom)) - Math.min(...kids.map((k) => k.top)) : 0;
    return { boxH: b.height, contentH, bgAlpha, boxed, bgContrast, borderContrast, cls: li.className || '' };
  });
  return { containerH: c.height, rows };
})()`;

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

  // LOG IN FROM INSIDE THE PAGE. Never fill()/type() a password through Chrome: keystrokes go
  // to whatever has focus, and on a fresh page that is the omnibox.
  await goto(`${BASE}/login`);
  const okLogin = await ev(`fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`, true);
  if (!okLogin) broken('login refused by the private console');

  for (const n of COUNTS) {
    const payload = fleetPayload(n);
    // Deterministic fleet: override fetch BEFORE the app boots, so the roster renders N ships.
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
    await goto(`${BASE}/`);
    let m = null;
    for (let i = 0; i < 60; i++) {
      m = await ev(MEASURE);
      if (m && !m.err && m.rows.length === n) break;
      await sleep(200);
    }
    if (!m || m.err) { bad(`N=${n}: ${m ? m.err : 'no measurement'}`); continue; }
    if (m.rows.length !== n) { bad(`N=${n}: roster rendered ${m.rows.length} rows, not ${n} — the fixture never took, so nothing below would mean anything`); continue; }

    const H = m.containerH, share = H / n;
    console.log(`\nN=${n}  #rosterlist height ${H.toFixed(1)}px  → each ship's share ${share.toFixed(1)}px`);
    for (const [i, r] of m.rows.entries()) {
      // THE VISIBLE EXTENT. If the row paints a surface (background or a full border) the eye
      // sees the whole box; if it does not, the eye sees only the content.
      // A SURFACE YOU CANNOT SEE IS NOT A SURFACE. `bgAlpha > 0` was the first cut of this
      // and it passed on --surface-raised (#1c1b22) against a #141019 ground: 16 units of
      // euclidean RGB distance, which I shipped, looked at, and could not distinguish from
      // the void the operator photographed. The same near-invisible-fill defect this whole
      // task is about, committed one level up inside the check written to catch it. So the
      // paint must CLEAR A CONTRAST FLOOR against the ground the row actually sits on.
      const seen = Math.max(r.bgContrast, r.borderContrast);
      const painted = seen >= CONTRAST_MIN;
      const visible = painted ? r.boxH : r.contentH;
      const how = painted
        ? `painted box (contrast ${seen} vs ground)`
        : (r.bgAlpha > 0 || r.boxed)
          ? `content only — the row paints a surface but at contrast ${seen}, under the ${CONTRAST_MIN} floor, so it reads as void`
          : 'content only (row paints nothing)';
      console.log(`   row ${i}: box ${r.boxH.toFixed(1)}px  visible ${visible.toFixed(1)}px  [${how}]`);
      if (Math.abs(visible - share) <= Math.max(TOL_PX, share * 0.06)) ok(`N=${n} row ${i}: visible ${visible.toFixed(1)}px ≈ share ${share.toFixed(1)}px`);
      else bad(`N=${n} row ${i}: VISIBLE height ${visible.toFixed(1)}px, but its equal share of the pane is ${share.toFixed(1)}px (box says ${r.boxH.toFixed(1)}px — ${r.bgAlpha > 0 || r.boxed ? 'painted' : 'the box grew and nothing visible grew with it'})`);
      if (visible <= H + TOL_PX) ok(`N=${n} row ${i}: does not overflow the pane`);
      else bad(`N=${n} row ${i}: OVERFLOWS the pane (${visible.toFixed(1)}px > ${H.toFixed(1)}px)`);
    }
    // Evidence a human can look at. DIRECTIVE #4: a geometry verdict nobody eyeballed is still
    // a number; set FLEETLINK_SHOT=<dir> and this leaves a PNG per N to open.
    if (process.env.FLEETLINK_SHOT) {
      const shot = await BR.send('Page.captureScreenshot', { format: 'png' }, S);
      if (shot.result?.data) {
        const f = join(process.env.FLEETLINK_SHOT, `fleetlink-N${n}.png`);
        writeFileSync(f, Buffer.from(shot.result.data, 'base64'));
        console.log(`   render: ${f}`);
      }
    }
    const sum = m.rows.reduce((a, r) => a + r.boxH, 0);
    if (Math.abs(sum - H) <= Math.max(TOL_PX, H * 0.03)) ok(`N=${n}: rows sum to the pane (${sum.toFixed(1)} vs ${H.toFixed(1)}) — no dead space, no overflow`);
    else bad(`N=${n}: rows sum to ${sum.toFixed(1)}px against a ${H.toFixed(1)}px pane — ${sum < H ? 'DEAD SPACE' : 'OVERFLOW'}`);
  }

  console.log(`\n---- fleet link rows fill: ${PASS} passed, ${FAIL} failed ----`);
  process.exit(FAIL === 0 ? 0 : 1);
} catch (e) {
  broken(String(e && e.message ? e.message : e));
}
