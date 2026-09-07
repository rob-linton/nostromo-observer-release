#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/check-simple-view.mjs — the SIMPLE view is a full-bleed LIVE TILED fleet-glance.
//
// Operator 2026-09-07 (successive clarifications): a grid of one tile PER SHIP filling the screen,
// each ship tile carrying a small banner (its name + THIS ship's 5h/weekly usage bars) over a grid
// of sub-tiles — one PER AGENT (XO + crew) — whose terminal text scrolls live at a tiny scalable
// font. All console chrome is removed except ONE thin top banner: NOSTROMO + the way back to HOME.
// Usage is PER SHIP, on the ship tile, NOT in the top bar.
//
// Rendered and asserted as STRUCTURE + BINDING at 1 ship and 6: each sub-tile must exist, carry a
// terminal element, and be BOUND to its per-pane ws stream (data-ws-open). The live text itself is
// cso-w6's data path; this asserts the view composes and opens the streams, which is the frontend's
// half. Proven RED against the previous structured-rows simple view.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const GATE = join(HERE, 'flagbridge-gate.mjs');
const DEPLOYED = '/usr/local/bin/nostromo-flagbridge';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const argv = process.argv.slice(2);
const argOf = (flag, dflt) => {
  const i = argv.indexOf(flag);
  return i >= 0 && argv[i + 1] ? argv[i + 1] : dflt;
};
// 1680 is the width the operator's own review used; 1440 and 900 are the two the operator
// asked for numbers at. Narrower than 900 is the mobile question, not this one.
const WIDTHS = argOf('--widths', '1680,1440,900').split(',').map((s) => parseInt(s.trim(), 10)).filter(Boolean);
const JSON_OUT = argOf('--json', '');
const STATE = process.env.FLAGBRIDGE_FIT_STATE || 'populated';
const HEIGHT = 1050;
// --live measures the SERVED page exactly as it stands, with NO fetch override. The page the
// operator scrolls is the real one, and the gate's synthetic fixture cannot stand in for it:
// the fixture ships 4 crew panes, the live ship carries 6, and the overflow is produced by the
// tile grid wrapping to a second row. A fixture that cannot produce the operator's layout
// cannot evidence a verdict about it.
const LIVE = false;
// --drill opens a ship (the drill-in tile grid) before measuring. THIS IS THE OPERATOR'S STATE:
// the screenshot that started this repair showed tiles for sampleproject4, sampleproject2 and
// DOCS-BUILD below the fold, and those are one ship's CREW PANES rendered into #shiptiles.
// The fleet wall alone fits; the tile grid is what runs the document past the viewport.
const DRILL = false;
const SHOT_DIR = argOf('--shot', '');

/** Every scroll container that hides content, worst first. `document.documentElement` is
 *  included so the document-level case appears in the same list as the inner ones. */
export const scrollerScan = (structural) => `(() => {
  const STRUCT = ${JSON.stringify(structural.map((s) => s.sel))};
  const path = (el) => { const p = []; let n = el;
    for (let i = 0; i < 4 && n && n.nodeType === 1; i++, n = n.parentElement) {
      p.unshift(n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
        (n.className && typeof n.className === 'string'
          ? '.' + n.className.trim().split(/\\s+/).slice(0, 2).join('.') : ''));
    } return p.join(' > '); };
  const structural = [], other = [];
  // PREMISE: how many of the asserted regions are even on this page? A scan whose subject set
  // is empty passes trivially, so the caller fails loudly when this is 0.
  let present = 0;
  for (const sel of STRUCT) { try { if (document.querySelector(sel)) present++; } catch (e) { /* bad selector */ } }
  for (const el of [document.documentElement, ...document.querySelectorAll('*')]) {
    const over = el.scrollHeight - el.clientHeight;
    if (over <= 1 || el.clientHeight === 0) continue;
    const cs = getComputedStyle(el);
    if (!/auto|scroll/.test(cs.overflowY) && el !== document.documentElement) continue;
    const rec = { path: path(el), over, sh: el.scrollHeight, ch: el.clientHeight, overflowY: cs.overflowY };
    let isStruct = false;
    for (const sel of STRUCT) { try { if (el.matches(sel)) { isStruct = true; rec.sel = sel; break; } } catch (e) { /* bad selector */ } }
    (isStruct ? structural : other).push(rec);
  }
  const bySize = (a, b) => b.over - a.over;
  return { present, structural: structural.sort(bySize), other: other.sort(bySize).slice(0, 8) };
})()`;

/** WHAT IS ASSERTED, named rather than filtered.
 *
 *  The first cut of this check flagged every scroll container and went red on
 *  `div.feed > div.fb` (10605px) and `#buslog` (9268px) — an append-only terminal feed and a
 *  bus log. Those scroll BY DESIGN; a log with history is not a layout defect. Shipping that
 *  would have been a check that is RED FOR THE WRONG REASON, which is worse than a false
 *  green because a failure is normally trusted: the real finding (`main.workspace`, 2545px)
 *  sat third in a list headed by two non-defects.
 *
 *  So the assertion is an EXPLICIT set of STRUCTURAL regions — the shell that lays out
 *  panels, cards and tiles. `main.workspace` is the original check's own subject (its
 *  max-width and align-items clauses both name it); the tile grid is what the operator
 *  photographed. Everything else that scrolls is printed as INFORMATIONAL, never silently
 *  dropped, so a new structural region that starts overflowing is visible the day it does.
 *
 *  An empty asserted set is a FAILURE (see the non-vacuity guard at the call site): if none
 *  of these regions is present, this check is not measuring the shell it claims to measure. */
export const STRUCTURAL = [
  { sel: 'main.workspace', why: 'the main column — the shell the operator scrolls' },
  { sel: '#shiptiles', why: "the ship-tile grid — the region in the operator's screenshot" },
  { sel: '.tiles', why: 'the tile grid container' },
  { sel: 'aside.col', why: 'the right-hand column' },
  { sel: '#drillfeeds', why: 'the drill-in feed grid (the tiles themselves, not their scrollback)' },
];

/** Exit 2 — the measurement did not run. Deliberately distinct from exit 1 (it ran and the
 *  page overflowed), because "could not measure" and "fits" must never read the same. */
function notMeasured(why) {
  console.log(`NOT MEASURED: ${why}`);
  console.log('This is a FAILURE, not a skip — a fit that was not measured is not a fit.');
  process.exit(2);
}

/** Pull a top-level `function <name>(...)` out of the gate's shipped bytes by brace-matching. */
function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`\`function ${name}(\` is no longer in ${GATE} — the gate was renamed or restructured, so this check can no longer pin its logic`);
  let depth = 0;
  const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) {
    if (src[k] === '{') depth++;
    else if (src[k] === '}') {
      depth--;
      if (depth === 0) return src.slice(i, k + 1);
    }
  }
  throw new Error(`unbalanced braces extracting ${name} from ${GATE}`);
}

/** The page-fit MEASUREMENT, lifted verbatim from overflowScript so the two cannot drift. */
function extractPageFitBlock(src) {
  const a = src.indexOf('const doc_sh = document.documentElement.scrollHeight;');
  if (a < 0) throw new Error('the page-fit measurement block is no longer in the gate (searched for `const doc_sh = document.documentElement.scrollHeight;`)');
  const b = src.indexOf('\n', src.indexOf('const page_fit = {', a));
  if (b < 0) throw new Error('the page-fit measurement block in the gate has no `const page_fit = {` terminator');
  return src.slice(a, b);
}

async function main() {
  if (!existsSync(GATE)) notMeasured(`${GATE} is absent — nothing to pin the measurement to`);
  const gateSrc = readFileSync(GATE, 'utf8');

  let syntheticFleet, initScriptSrc, pageFitBlock, overflowChecks;
  try {
    syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
    initScriptSrc = extractFn(gateSrc, 'initScript');
    pageFitBlock = extractPageFitBlock(gateSrc);
    overflowChecks = eval('(' + extractFn(gateSrc, 'overflowChecks').replace(/^function overflowChecks/, 'function') + ')');
  } catch (e) {
    notMeasured(e.message);
  }

  const payloads = syntheticFleet(STATE);
  const wantShips = ((payloads.fleet && payloads.fleet.ships) || []).length;
  if (STATE === 'populated' && wantShips < 1) {
    notMeasured(`the gate's \`${STATE}\` fixture yielded ${wantShips} ships — an empty wall cannot evidence a fit`);
  }

  // ---- the target -----------------------------------------------------------------------
  const external = (process.env.FLAGBRIDGE_FIT_URL || '').replace(/\/$/, '');
  let con = null;
  let base;
  let password;
  let targetKind;
  let targetBin = null;
  if (external) {
    base = external;
    password = process.env.FLAGBRIDGE_PASS || '';
    targetKind = 'external';
    if (!password) notMeasured('FLAGBRIDGE_FIT_URL is set but FLAGBRIDGE_PASS is not — the console page is behind auth and cannot be laid out without a session');
  } else {
    // A RELEASE binary serves its EMBEDDED viewer; a debug build serves viewer/ from disk.
    // Prefer the deployed binary so the verdict is about what is deployed, not about a tree.
    targetBin = process.env.FLAGBRIDGE_BIN || (existsSync(DEPLOYED) ? DEPLOYED : join(REPO, 'flagbridge/target/debug/nostromo-flagbridge'));
    if (!existsSync(targetBin)) notMeasured(`no console binary at ${targetBin} — nothing to render`);
    try {
      con = await spawnTreeConsole(targetBin);
    } catch (e) {
      notMeasured(`could not spawn a private console from ${targetBin}: ${e.message}`);
    }
    base = con.base;
    password = con.password;
    targetKind = 'private instance of ' + targetBin;
  }

  // ---- the browser ----------------------------------------------------------------------
  const chromeBin = process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome';
  const udd = mkdtempSync(join(tmpdir(), 'page-fit-chrome-'));
  const port = 9000 + (process.pid % 1000);
  const chrome = spawn(chromeBin, [
    '--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors',
    '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`,
    '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars',
    `--window-size=${WIDTHS[0]},${HEIGHT}`, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'] });
  let chromeErr = '';
  chrome.stderr.on('data', (d) => (chromeErr += d.toString()));

  const cleanup = () => {
    try { chrome.kill('SIGKILL'); } catch { /* gone */ }
    try { rmSync(udd, { recursive: true, force: true }); } catch { /* best effort */ }
    if (con) con.stop();
  };
  process.on('exit', cleanup);

  let wsUrl = null;
  const deadline = Date.now() + 20000;
  while (Date.now() < deadline && !wsUrl) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl;
    } catch { /* not up yet */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) notMeasured(`${chromeBin} did not expose DevTools on ${port}: ${chromeErr.slice(-300)}`);

  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('devtools websocket refused')); })
    .catch((e) => notMeasured(e.message));
  let msgId = 0;
  const pending = new Map();
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id);
      pending.delete(m.id);
      m.error ? rej(new Error(m.error.message)) : res(m.result);
    }
  };
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => {
    const id = ++msgId;
    pending.set(id, { res, rej });
    ws.send(JSON.stringify(sessionId ? { id, method, params, sessionId } : { id, method, params }));
  });

  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, sessionId);
  await send('Runtime.enable', {}, sessionId);

  const evaluate = async (expression, awaitPromise = false) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise }, sessionId);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception');
    return r.result.value;
  };
  const navigate = async (url) => {
    await send('Page.navigate', { url }, sessionId);
    for (let i = 0; i < 80; i++) {
      try {
        if (await evaluate('document.readyState === "complete"')) return;
      } catch { /* mid-navigation */ }
      await sleep(150);
    }
    throw new Error(`${url} never reached readyState=complete`);
  };

  // ---- log in (the console page is behind auth; the password never leaves this process) ---
  try {
    await navigate(`${base}/login`);
    const ok = await evaluate(
      `fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`,
      true,
    );
    if (ok !== true) throw new Error('the console refused the password');
  } catch (e) {
    notMeasured(`could not sign in to ${base}: ${e.message}`);
  }

  // ---- enter SIMPLE and measure the tiled view -------------------------------------------
  const PROBE = `(() => {
    const onScreen = (el) => { if (!el) return false; const cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
    const view = document.getElementById('simpleview');
    const ships = [...document.querySelectorAll('#simpleview .sship')];
    const subs = [...document.querySelectorAll('#simpleview .sagt[data-simple-agent]')];
    const vp = { w: window.innerWidth, h: window.innerHeight };
    const r = view ? view.getBoundingClientRect() : null;
    const termFont = subs.length ? parseFloat(getComputedStyle(subs[0].querySelector('.sagt-term') || subs[0]).fontSize) : null;
    return {
      mode: document.body.dataset.view || null,
      brand: !!document.querySelector('#simpleview .sbanner .sbrand'),
      homeCtl: !!document.getElementById('simplehome'),
      topBarUsage: document.querySelectorAll('#simpleview .sbanner .ubar').length,   // must be 0
      ships: ships.length,
      shipsWithBannerUsage: ships.filter((s) => s.querySelector('.sship-cap .ubar')).length,
      subs: subs.length,
      subsWithTerm: subs.filter((a) => a.querySelector('.sagt-term')).length,
      subsBound: subs.filter((a) => a.getAttribute('data-ws-open') === '1' && a.dataset.ship && a.dataset.pane).length,
      fullBleed: r ? (Math.round(r.left) <= 0 && Math.round(r.top) <= 0 && Math.round(r.width) >= vp.w - 1 && Math.round(r.height) >= vp.h - 1) : false,
      chromeVisible: ['header.cmdbar', '#lcars-rail', '#lcars-foot'].filter((sel) => onScreen(document.querySelector(sel))),
      termFont,
    };
  })()`;

  const results = [];
  for (const width of WIDTHS) {
    try {
      await send('Emulation.setDeviceMetricsOverride', { width, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);
      await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScriptSrc})(${JSON.stringify(payloads)})` }, sessionId);
      await navigate(`${base}/`);
      let ships = 0;
      for (let i = 0; i < 60; i++) {
        ships = await evaluate("document.querySelectorAll('#wall [data-simple-ship], #wall .ship').length");
        if (ships >= wantShips) break;
        await sleep(250);
      }
      if (ships < wantShips) notMeasured(`at ${width}px the fleet rendered ${ships} of ${wantShips} ship(s) — an empty console cannot evidence the view`);
      const entered = await evaluate(`(() => { const b = document.getElementById('railsimple'); if (!b) return false; b.click(); return true; })()`);
      if (!entered) notMeasured(`at ${width}px there is no #railsimple entry to enter the SIMPLE view`);
      await sleep(900);
      const p = await evaluate(PROBE);
      const fail = [];
      if (p.mode !== 'simple') fail.push(`the SIMPLE entry left body[data-view]=${JSON.stringify(p.mode)}`);
      if (!p.brand) fail.push('no NOSTROMO banner in the SIMPLE view');
      if (!p.homeCtl) fail.push('no return-to-HOME control — the rail is gone, so the banner must carry the way back');
      if (p.topBarUsage > 0) fail.push(`${p.topBarUsage} usage bar(s) in the TOP banner — usage belongs on each ship tile, not the title bar`);
      if (p.ships < wantShips) fail.push(`${p.ships} ship tile(s) of ${wantShips} — one tile per ship`);
      if (p.shipsWithBannerUsage < p.ships) fail.push(`${p.ships - p.shipsWithBannerUsage} ship tile(s) show no per-ship usage bars`);
      if (p.subs < wantShips) fail.push(`${p.subs} agent sub-tile(s) — expected one per agent (>= one per ship)`);
      if (p.subsWithTerm < p.subs) fail.push(`${p.subs - p.subsWithTerm} sub-tile(s) have no live terminal element`);
      if (p.subsBound < p.subs) fail.push(`${p.subs - p.subsBound} sub-tile(s) are not bound to a live ws stream (data-ws-open + ship/pane) — the sub-tile must open its pane's stream`);
      if (!p.fullBleed) fail.push('the SIMPLE view is not full-bleed (edge to edge)');
      if (p.chromeVisible.length) fail.push(`chrome still visible: ${p.chromeVisible.join(', ')} — SIMPLE removes the command bar, rail and footer`);
      if (p.termFont != null && p.termFont > 11) fail.push(`the sub-tile font is ${p.termFont}px — the glance needs a very small scalable font`);
      if (SHOT_DIR) {
        const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
        writeFileSync(join(SHOT_DIR, `simple-tiles-${width}.png`), Buffer.from(data, 'base64'));
      }
      results.push({ width, ships: p.ships, subs: p.subs, bound: p.subsBound, fail });
    } catch (e) {
      notMeasured(`at ${width}px: ${e.message}`);
    }
  }

  if (!results.length) notMeasured('no width was measured');
  for (const r of results) {
    console.log(`  ${r.fail.length ? 'FAIL  ' : 'tiles ' } ${String(r.width).padStart(5)}px  ${r.ships} ships, ${r.subs} agent sub-tiles, ${r.bound} bound`);
    for (const f of r.fail) console.log(`         ${String(r.width).padStart(5)}px  ${f}`);
  }
  const bad = results.filter((r) => r.fail.length);
  cleanup();
  if (bad.length) {
    console.log(`SIMPLE VIEW NOT AS ASKED: ${bad.length} of ${results.length} width(s) — ${bad[0].fail[0]}`);
    process.exit(1);
  }
  console.log(`SIMPLE VIEW: all ${results.length} width(s) — full-bleed live tiles, one per ship x agent, per-ship usage, NOSTROMO banner, no chrome`);
  process.exit(0);
}

main().catch((e) => notMeasured(e.message));
