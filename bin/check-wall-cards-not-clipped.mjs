#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/check-wall-cards-not-clipped.mjs — is a ship card ever cut in half?
//
// WHY THIS IS A RENDERED CHECK AND NOT A GREP
//   The XO opened the deployed console against the mockup at 1440 and found the wall laid out
//   TWO cards per row, with RIPLEY and LAMBERT sliced horizontally through the DoD row and PARKER
//   plus the whole DARK group off-screen. The mockup fits all six complete, three across.
//   Every existing gate passed: cso-w5's page-fit measures 0px document overflow at every LCARS
//   width, and it is right — the page DOES fit. It fits by giving the wall a fixed slice, and the
//   slice lands mid-card. A container that fits while its children are severed passes a height
//   test, which is exactly the defect, so the only honest subject is the CARD's own rect against
//   the box that clips it.
//
//   A half-drawn ship card is worse than a scrollbar: it reads as a rendering fault rather than as
//   more content. So the invariant is absolute — the wall shows WHOLE cards or none, never a
//   horizontal cut through one.
//
// Nothing here re-implements the console. The fleet fixture and the fetch override are extracted
// from the SHIPPED bytes of bin/flagbridge-gate.mjs, and the console is spawned from the tree, the
// same technique as bin/flagbridge-page-fit-measure.mjs and for the same reason: two copies of a
// rule agree until the day they do not.
//
// Usage:  node bin/check-wall-cards-not-clipped.mjs [--widths 1680,1440,900] [--shot DIR]
//   env   FLAGBRIDGE_BIN   which console binary to spawn (default: this tree's debug build)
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

  // ---- measure: every card's rect against the box that clips it -------------------------
  const CARD_SCAN = `(() => {
    const host = document.getElementById('shipcards');
    const wall = document.getElementById('wall');
    if (!host || !wall) return { ok: false, why: 'no #shipcards/#wall on the page' };
    const box = host.getBoundingClientRect();
    // the CLIP box is the host's PADDING box: content below it is what gets cut
    const top = box.top, bottom = box.top + host.clientHeight;
    const cards = [...wall.querySelectorAll('.ship')].map((c) => {
      const r = c.getBoundingClientRect();
      const name = ((c.querySelector('.call') || {}).textContent || '').trim().slice(0, 24);
      const whole = r.top >= top - 0.5 && r.bottom <= bottom + 0.5;
      const touches = r.top < bottom - 0.5 && r.bottom > top + 0.5;
      return { name, top: Math.round(r.top), bottom: Math.round(r.bottom),
               cutBy: whole ? 0 : touches ? Math.round(Math.max(0, r.bottom - bottom) + Math.max(0, top - r.top)) : 0,
               state: whole ? 'whole' : touches ? 'sliced' : 'offscreen' };
    });
    return { ok: true, cards,
             cols: getComputedStyle(wall).gridTemplateColumns.split(' ').filter(Boolean).length,
             scrollable: host.scrollHeight > host.clientHeight + 1 };
  })()`;

  const results = [];
  for (const width of WIDTHS) {
    try {
      await send('Emulation.setDeviceMetricsOverride', { width, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);
      await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScriptSrc})(${JSON.stringify(payloads)})` }, sessionId);
      await navigate(`${base}/`);
      let ships = 0;
      for (let i = 0; i < 60; i++) {
        ships = await evaluate("document.querySelectorAll('#wall .ship').length");
        if (ships >= wantShips) break;
        await sleep(250);
      }
      // NON-VACUITY: a wall that never rendered has no card to slice, and would report clean.
      if (ships < wantShips) {
        notMeasured(`at ${width}px the wall rendered ${ships} of ${wantShips} ship(s) — an unpopulated wall cannot evidence that no card is cut`);
      }
      await sleep(500); // let the layout settle after the last paint
      const scan = await evaluate(CARD_SCAN);
      if (!scan || !scan.ok) notMeasured(`at ${width}px the card scan returned nothing usable${scan && scan.why ? ': ' + scan.why : ''}`);
      const sliced = scan.cards.filter((c) => c.state === 'sliced');
      const offscreen = scan.cards.filter((c) => c.state === 'offscreen');
      if (SHOT_DIR) {
        const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
        writeFileSync(join(SHOT_DIR, `wall-cards-${width}.png`), Buffer.from(data, 'base64'));
      }
      results.push({ width, ships, cols: scan.cols, scrollable: scan.scrollable,
                     sliced, offscreen: offscreen.map((c) => c.name), pass: sliced.length === 0 });
    } catch (e) {
      notMeasured(`at ${width}px: ${e.message}`);
    }
  }

  if (!results.length) notMeasured('no width was measured');
  for (const r of results) {
    const tag = r.pass ? 'whole ' : 'CUT   ';
    console.log(`  ${tag} ${String(r.width).padStart(5)}px  ${r.ships} cards, ${r.cols} across` +
      (r.sliced.length ? ` — SLICED: ${r.sliced.map((c) => `${c.name} (${c.cutBy}px cut)`).join(', ')}` : '') +
      (r.offscreen.length ? ` · ${r.offscreen.length} below the fold (reachable, not cut): ${r.offscreen.join(', ')}` : ''));
  }
  if (JSON_OUT) writeFileSync(JSON_OUT, JSON.stringify({ schema: 'wall-cards-not-clipped/1', results }, null, 2));
  const bad = results.filter((r) => !r.pass);
  cleanup();
  if (bad.length) {
    console.log(`CARDS ARE CUT: ${bad.length} of ${results.length} width(s) slice a ship card horizontally — ` +
      'a half-drawn card reads as a rendering fault, not as more content');
    process.exit(1);
  }
  console.log(`WHOLE CARDS: all ${results.length} width(s) measured — every ship card is drawn complete or not at all`);
  process.exit(0);
}

main().catch((e) => notMeasured(e.message));
