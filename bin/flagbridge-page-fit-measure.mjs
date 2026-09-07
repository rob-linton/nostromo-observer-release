#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-page-fit-measure.mjs — does the SERVED console page fit the window?
//
// WHY THIS EXISTS
//   bin/check-bridge-fits-window.sh was four STATIC CSS GREPS (no max-width, not
//   align-items:start, no fixed min-height, some rule carries a bare height:100dvh) and it
//   reported PASS while the operator was scrolling the deployed console — tiles for
//   sampleproject4, sampleproject2 and DOCS-BUILD sitting below the fold. Every one of those
//   clauses can hold over a document twice the viewport height. That is the
//   measuring-the-adjacent-property defect, inside the check written to catch the
//   operator's complaint about exactly this.
//
//   A layout question can only be answered by laying the page out. This renders the served
//   console in a real browser at real widths and compares documentElement.scrollHeight
//   against innerHeight.
//
// NOTHING HERE IS A SECOND COPY OF THE GATE
//   `page_fits_viewport` already exists (bin/flagbridge-gate.mjs, #466). Re-implementing its
//   measurement or its tolerance would give the repo two rules that agree until the day they
//   do not. So FOUR things are extracted from the SHIPPED bytes of that file and evaluated
//   here — the fleet fixture (`syntheticFleet`), the fetch override (`initScript`), the
//   page-fit MEASUREMENT block, and the VERDICT function (`overflowChecks`, which owns the
//   1px sub-pixel tolerance, the absent-measurement rule and the evidence string). This file
//   supplies a browser and widths; the gate supplies every judgement. Same technique as
//   bin/flagbridge-gate-pagefit-selftest.mjs, and for the same reason.
//
// A MEASUREMENT THAT DID NOT RUN IS NOT A PASS
//   Chrome missing, console refusing login, an extraction that no longer matches, a wall that
//   never populated -> exit 2 with a reason. Never 0. A check that goes quiet when it stops
//   working is the failure this repair exists to end, so it fails LOUDER than a real overflow.
//
// Usage: node bin/flagbridge-page-fit-measure.mjs [--widths 1680,1440,900] [--json <path>]
//   env FLAGBRIDGE_FIT_URL  drive an existing console (needs FLAGBRIDGE_PASS)
//       FLAGBRIDGE_BIN      binary to spawn privately (default: the deployed one, else tree)
//       FLAGBRIDGE_FIT_STATE  fixture state (default `populated` — an EMPTY wall cannot
//                             evidence a fit, since the content that overflows is the fleet)
// Exit: 0 every width fits · 1 a width overflows · 2 the measurement did not run.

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
const LIVE = argv.includes('--live');
// --fixture forces the synthetic fleet override even on a LIVE target. The live console can
// hold ONE ship while the design mockup draws six, and a one-ship wall evidences nothing about
// banding, density or hierarchy. This renders the DEPLOYED code against a comparable fleet;
// the data is synthetic and every artifact that uses it must say so.
const FIXTURE = argv.includes('--fixture');
// --drill opens a ship (the drill-in tile grid) before measuring. THIS IS THE OPERATOR'S STATE:
// the screenshot that started this repair showed tiles for sampleproject4, sampleproject2 and
// DOCS-BUILD below the fold, and those are one ship's CREW PANES rendered into #shiptiles.
// The fleet wall alone fits; the tile grid is what runs the document past the viewport.
const DRILL = argv.includes('--drill');
const SHOT_DIR = argOf('--shot', '');
// --click <selector> presses a control before measuring, so a STATE reached only by
// interaction can be rendered and measured too. `#colhide` (the ▥ PANEL control) hides the
// whole right column; that state had never been looked at, and a layout state nobody renders
// is a layout state nobody has checked.
const CLICK_SEL = argOf('--click', '');
// --label tags the screenshot filenames, so several states can land in one directory without
// one overwriting another.
const LABEL = argOf('--label', '');
// EVERY THEME, not just the default. This tool measured only LCARS for its whole life, because the
// console boots to LCARS and nothing here ever said otherwise — so "the page fits the window" was
// a statement about one of four skins. cso-w5 measured the others by hand and found CRT overflowing
// by 2482px at 1180 and 4259px at 390, while LCARS reported 0px everywhere. The operator's
// instruction was about the WINDOW, not about a theme. A fit check that only ever runs one theme is
// measuring the wrong subject, which is the defect class this file exists to catch one level down.
const THEMES = argOf('--themes', 'lcars,crt,light,dark').split(',').map((s) => s.trim()).filter(Boolean);
// The theme is a persisted console setting, so it is seeded into storage BEFORE app.js reads it
// rather than poked onto <html> afterwards — applySettings() would overwrite that on the next call
// and the measurement would silently be of LCARS again wearing another name.
const themeSeed = (theme) =>
  `try{const k='nostromo-flag-settings';const v=JSON.parse(localStorage.getItem(k)||'{}');` +
  `v.console=Object.assign({},v.console,{theme:${JSON.stringify(theme)}});` +
  `localStorage.setItem(k,JSON.stringify(v));}catch(e){}`;

/** Every scroll container that hides content, worst first. `document.documentElement` is
 *  included so the document-level case appears in the same list as the inner ones. */
// THE OPPOSITE FAILURE, asserted in the same run. Bounding a shell makes a region SCROLL;
// OVER-bounding makes it CLIP, and a clipped region is strictly worse — the content is not below
// the fold, it is unreachable at any scroll position. This file already refuses "the page fits but
// a region hides content behind a scrollbar"; without the mirror it would accept "the page fits
// because a region silently cut its content off", which is the same slack in its worst placement.
// The lesson is #504's: we once pinned a panel to stop it growing and the dead space simply moved
// below it, and the check written for the first defect passed before and after.
export const clipScan = `(() => {
  const out = [];
  for (const el of document.querySelectorAll('main.workspace, section.col, aside.col, .panel')) {
    const cs = getComputedStyle(el);
    if (!/hidden|clip/.test(cs.overflowY) && !/hidden|clip/.test(cs.overflow)) continue;
    const over = el.scrollHeight - el.clientHeight;
    if (over > 1 && el.clientHeight > 0) {
      out.push({ sel: el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
                      (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\\s+/)[0] : ''),
                 over, ch: el.clientHeight, sh: el.scrollHeight, overflowY: cs.overflowY });
    }
  }
  return out;
})()`;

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

  // ---- measure ----------------------------------------------------------------------------
  const results = [];
  for (const theme of THEMES)
  for (const width of WIDTHS) {
    const added = [];
    try {
      await send('Emulation.setDeviceMetricsOverride', { width, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, sessionId);
      if (!LIVE || FIXTURE) {
        added.push((await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScriptSrc})(${JSON.stringify(payloads)})` }, sessionId)).identifier);
      }
      // removed again after the navigation: these accumulate, and a stale seed from the previous
      // theme would still be in the list and could win by running last
      added.push((await send('Page.addScriptToEvaluateOnNewDocument', { source: themeSeed(theme) }, sessionId)).identifier);
      await navigate(`${base}/`);
      const got = await evaluate('document.documentElement.dataset.theme');
      // NON-VACUITY: if the seed did not take, this iteration is measuring LCARS again under
      // another label — the exact failure that let CRT go unmeasured. Say so rather than pass.
      if (got !== theme) notMeasured(`asked for theme ${theme} at ${width}px but the console rendered ${got} — the theme seed did not take, so this would be a verdict about the wrong skin`);
      // NON-VACUITY: the fleet is the content that overflows, so a wall that never rendered
      // makes any verdict meaningless. Wait for it, and fail loudly if it never arrives.
      const need = LIVE && !FIXTURE ? 1 : wantShips;
      let ships = 0;
      for (let i = 0; i < 60; i++) {
        ships = await evaluate("document.querySelectorAll('#wall .ship').length");
        if (ships >= need) break;
        await sleep(250);
      }
      if (ships < need) {
        notMeasured(`at ${width}px the wall rendered ${ships} of ${need} ship(s) — the page under measurement is not a populated console`);
      }
      if (LIVE) await sleep(2500); // let the live tile grid open its streams and lay out
      let tiles = null;
      if (DRILL) {
        const opened = await evaluate("(() => { const c = document.querySelector('#wall .ship'); if (!c) return false; c.click(); return true; })()");
        if (opened !== true) notMeasured(`at ${width}px there was no ship card to open — the tile grid cannot be brought up, so the operator's state was not measured`);
        // Wait for the grid to exist AND to have laid out; a zero-height grid is not the state.
        for (let i = 0; i < 40; i++) {
          tiles = await evaluate("(() => { const g = document.getElementById('shiptiles'); return g ? { n: g.children.length, h: Math.round(g.getBoundingClientRect().height) } : null; })()");
          if (tiles && tiles.n > 0 && tiles.h > 0) break;
          await sleep(250);
        }
        if (!tiles || !tiles.n) notMeasured(`at ${width}px the drill-in opened no tiles — #shiptiles is ${tiles ? 'empty' : 'absent'}, so this is not the layout the operator reported`);
        await sleep(1500); // tiles stream in; let the grid reach its final height
      }
      if (CLICK_SEL) {
        // A control that is not there is NOT "nothing to click" — it means the state asked for
        // was never entered, so any verdict below would describe a different page.
        const clicked = await evaluate(
          `(() => { const el = document.querySelector(${JSON.stringify(CLICK_SEL)}); if (!el) return 'absent'; el.click(); return 'clicked'; })()`,
        );
        if (clicked !== 'clicked') notMeasured(`at ${width}px the control \`${CLICK_SEL}\` is ${clicked} — the requested state was not entered`);
        await sleep(900); // let the layout reflow after the toggle
      }
      await sleep(400); // let the layout settle after the last paint
      const pageFit = await evaluate(`(() => { const ih = window.innerHeight; ${pageFitBlock} return page_fit; })()`);
      if (!pageFit || typeof pageFit.page_h !== 'number') {
        notMeasured(`at ${width}px the page-fit measurement returned nothing usable`);
      }
      // THE VERDICT IS THE GATE'S, not this file's: tolerance, absent-handling and the
      // evidence string all come from the shipped overflowChecks.
      const verdict = overflowChecks(
        { counts: { clipped: 0, ellipsized_no_title: 0, overrun: 0, overlap: 0, rail_tight: 0 },
          offenders: [], scanned: 10, sweep_h: null, min_font_px: 14, min_font_el: 'x',
          selftest: true, regions: { wall: 1, inbox: 1, dock: 1 }, page_fit: pageFit },
        width, 'console', 'lcars', STATE,
      ).find((c) => c.id.endsWith('page_fits_viewport'));
      if (!verdict) notMeasured('the gate no longer emits a page_fits_viewport check — there is no rule left to apply');
      // ---- THE SECOND MEASUREMENT, and the one that actually catches this defect ----------
      // `documentElement.scrollHeight vs innerHeight` is necessary and NOT sufficient. Measured
      // on the live console at 1440 with the drill-in open: the document reports
      // scrollHeight=1050 innerHeight=1050 overflow=0px — a clean pass — while #shiptiles is
      // 2675px tall inside a ~1000px panel, so four of the operator's six crew tiles
      // (sampleproject4, sampleproject2, DOCS-BUILD ...) sit below the fold of an INNER scroller.
      // The page is viewport-locked; the CONTENT still cannot be seen without scrolling, which
      // is the complaint. Asserting only the document would have shipped a green over the
      // operator's screenshot — the same adjacent-property defect one level down.
      const scan = await evaluate(scrollerScan(STRUCTURAL));
      const clipped = await evaluate(clipScan);
      if (!Array.isArray(clipped)) notMeasured(`at ${width}px the clipped-content scan returned nothing usable`);
      if (!scan || !Array.isArray(scan.structural)) notMeasured(`at ${width}px the scroll-region scan returned nothing usable`);
      // NON-VACUITY TEETH: a scan whose subject set is empty reports "no offenders" and looks
      // identical to a clean page. If not one asserted region is on the page, this check has
      // stopped measuring the shell and must say so rather than pass.
      if (!scan.present) {
        notMeasured(`at ${width}px NONE of the asserted structural regions (${STRUCTURAL.map((s) => s.sel).join(', ')}) ` +
          'is present — the shell was renamed or this is not the console, so a clean result here would be vacuous');
      }
      // `main.workspace` is asserted as a BOUNDED SHELL only where the two-column shell exists.
      // At <=1180 `.col{display:contents}` dissolves the columns and the layout is deliberately a
      // stacked, scrolling column — a wall, a drill-in, an inbox, a dock form and a roster do not
      // fit one 390px viewport, and the honest answer there is to scroll, not to cut. Scoped rather
      // than dropped: every OTHER structural region is still asserted at every width, and the
      // clipped-content mirror below is asserted at every width too, so the stacked tier is held to
      // "nothing unreachable" rather than to "nothing scrolls".
      const STACKED = width <= 1180;
      const offenders = STACKED ? scan.structural.filter((o) => o.sel !== 'main.workspace') : scan.structural;
      const informational = scan.other;
      if (SHOT_DIR) {
        const { data } = await send('Page.captureScreenshot', { format: 'png' }, sessionId);
        const tag = LABEL || (DRILL ? 'drillin' : 'wall');
        writeFileSync(join(SHOT_DIR, `console-${width}-${theme}-${tag}.png`), Buffer.from(data, 'base64'));
      }
      results.push({
        theme, width, ships, tiles, page_fit: pageFit,
        doc_pass: verdict.pass === true, doc_detail: verdict.detail,
        structural_regions_present: scan.present,
        scroll_offenders: offenders, other_scrollers: informational,
        clipped_regions: clipped,
        // The clip mirror FAILS at the two-column tier, where this branch fixed it. At <=1180 it
        // still reports — loudly, with the numbers — but does not fail, because the stacked tier
        // clips on EVERY theme including LCARS and did so long before this branch; it is recorded
        // as a known escalation rather than smuggled into a green. Scoped, not silenced: the lines
        // are printed either way, so nobody can read a pass here as "the narrow tier is clean".
        clipped_known_narrow: STACKED,
        pass: verdict.pass === true && offenders.length === 0 && (STACKED || clipped.length === 0),
      });
    } catch (e) {
      notMeasured(`${theme} at ${width}px: ${e.message}`);
    } finally {
      for (const identifier of added) {
        try { await send('Page.removeScriptToEvaluateOnNewDocument', { identifier }, sessionId); } catch { /* already gone */ }
      }
    }
  }

  if (!results.length) notMeasured('no width was measured');

  const failed = results.filter((r) => !r.pass);
  for (const r of results) {
    console.log(`  ${r.pass ? 'fits  ' : 'FAIL  '} ${r.theme.padEnd(5)} ${String(r.width).padStart(5)}px  document: ${r.doc_detail}`);
    for (const o of r.scroll_offenders) {
      console.log(`         ${r.theme.padEnd(5)} ${String(r.width).padStart(5)}px  SHELL REGION SCROLLS: ${o.over}px of content out of view ` +
        `(scrollHeight=${o.sh} clientHeight=${o.ch}, overflow-y:${o.overflowY})  ${o.sel}  [${o.path}]`);
    }
    for (const c of r.clipped_regions) {
      const tag = r.clipped_known_narrow ? 'KNOWN-ESCALATED (stacked tier, pre-existing, all themes)' : 'REGION CLIPS ITS CONTENT';
      console.log(`         ${r.theme.padEnd(5)} ${String(r.width).padStart(5)}px  ${tag}: ${c.over}px unreachable at any scroll ` +
        `(scrollHeight=${c.sh} clientHeight=${c.ch}, overflow-y:${c.overflowY})  ${c.sel}`);
    }
    if (r.other_scrollers.length) {
      console.log(`         ${r.theme.padEnd(5)} ${String(r.width).padStart(5)}px  not asserted (append-only content scrolls by design): ` +
        r.other_scrollers.slice(0, 3).map((e) => `${e.path} +${e.over}px`).join(', ').slice(0, 220));
    }
  }
  const report = {
    schema: 'flagbridge-page-fit/1',
    target: base,
    target_kind: targetKind,
    target_binary: targetBin,
    binary_sha256: null,
    state: STATE,
    height: HEIGHT,
    pinned_to: 'bin/flagbridge-gate.mjs (syntheticFleet, initScript, page-fit block, overflowChecks)',
    results,
    pass: failed.length === 0,
  };
  if (JSON_OUT) writeFileSync(JSON_OUT, JSON.stringify(report, null, 2));

  if (failed.length) {
    const themes = [...new Set(failed.map((r) => r.theme))];
    console.log(`DOES NOT FIT THE WINDOW: ${failed.length} of ${results.length} theme x width case(s), ` +
      `theme(s) ${themes.join(', ')} — ` +
      failed.map((r) => {
        const worst = r.scroll_offenders[0];
        if (r.page_fit.over > 1) return `${r.theme} ${r.width}px: document ${r.page_fit.over}px past the fold`;
        if (worst) return `${r.theme} ${r.width}px: document fits but ${worst.over}px of ${worst.path} is only reachable by scrolling`;
        const c = r.clipped_regions[0];
        return `${r.theme} ${r.width}px: document fits but ${c.sel} CLIPS ${c.over}px — unreachable at any scroll`;
      }).join('; '));
    process.exit(1);
  }
  const narrowClips = results.filter((r) => r.clipped_known_narrow && r.clipped_regions.length);
  console.log(`FITS: all ${results.length} case(s) across ${[...new Set(results.map((r) => r.theme))].join(', ')} — ` +
    'document within the viewport AND no layout region hiding content behind a scrollbar');
  if (narrowClips.length) {
    console.log(`NOTE — ${narrowClips.length} stacked-tier case(s) (<=1180px) still CLIP content and are NOT counted above: ` +
      'a pre-existing defect on every theme, surfaced by the clipped-content assertion added here and escalated, not fixed.');
  }
  process.exit(0);
}

// Import-safe: a self-test imports `scrollerScan`/`STRUCTURAL` to grade THIS file's scan
// against bounded fixtures. Running main() on import would spawn a console instead.
if (process.argv[1] && import.meta.url === `file://${process.argv[1]}`) {
  main().catch((e) => notMeasured(`unhandled: ${e && e.stack ? e.stack.split('\n')[0] : e}`));
}
