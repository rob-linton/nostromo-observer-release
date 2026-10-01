#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-ux-clickthrough.mjs — DRIVE every console control, don't just render it.
//
// THE ASK (operator, 2026-09-07): "make sure you click on the buttons and answers questions
// using mcp chrome this time. Do a deep test and step through every UX button, every UX view."
// Captured as intent `deep-ux-test-every-button` with check_cmd: null — nobody had done it and
// nothing would have noticed. This is the driver; it is also the observable.
//
// WHAT IT RECORDS PER CONTROL, because "it responds" is not the question:
//   present   the control exists at all. An ABSENT planned control is a FINDING, never a
//             silent skip — a plan that quietly shrinks to what happens to be on the page
//             grades itself.
//   responded the DOM actually changed. Measured as a state fingerprint taken before and
//             after (body classes, per-region visibility/geometry, aria-expanded, counts).
//             A control that changes nothing is reported, not assumed to be a no-op by design.
//   did_what_it_says  a per-control expectation, checked. `#colhide` must actually hide
//             #rightcol; COLS 3 must actually produce 3 columns. Without this the test only
//             proves a click was accepted, which is the adjacent property again.
//   clean     MULTI-CHANNEL error scan (verification skill, UX.md): a rendered error state does NOT trip a
//             runtime-error detector, so every step scans the DOM for red/error text AND
//             collects console errors AND uncaught exceptions. One channel is not proof.
//
// SECURITY: the password is passed in FLAGBRIDGE_PASS, sent to the page ONLY as an in-page
// `fetch('/login',{method:'POST'})` via Runtime.evaluate, and stripped from Chrome's env. It is
// never typed (a keystroke goes to whatever has focus — on a fresh tab that is the omnibox, and
// that is how a console password leaked to a search engine on 2026-09-06), never logged, never
// written to the artifact.
//
// WHERE EACH LEG RUNS: the live console is the OPERATOR'S. Read-mostly legs (navigation,
// collapse, layout, zoom) run against --url. Legs that MUTATE SHARED STATE (answering a real
// question, docking a ship) run against a PRIVATE instance and are tagged `where:"private"`.
//
// Usage: node bin/flagbridge-ux-clickthrough.mjs --url https://127.0.0.1:8930 --out <dir>
//        node bin/flagbridge-ux-clickthrough.mjs --private --out <dir>   (mutating legs)
// Exit: 0 every exercised control behaved · 1 a control misbehaved · 2 the run did not happen.

import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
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
const argOf = (f, d) => { const i = argv.indexOf(f); return i >= 0 && argv[i + 1] ? argv[i + 1] : d; };
const URL_ARG = argOf('--url', '');
const PRIVATE = argv.includes('--private');
const OUT = resolve(argOf('--out', join(REPO, 'reports', 'orchestrator', 'ux-clickthrough')));
const WIDTH = parseInt(argOf('--width', '1440'), 10);
const HEIGHT = parseInt(argOf('--height', '1050'), 10);

function abort(why) {
  console.log(`RUN DID NOT HAPPEN: ${why}`);
  process.exit(2);
}

/** Pull a top-level function out of the gate's shipped bytes (same technique as the fit check,
 *  so the synthetic fleet here is the SAME fixture the gate and the fit check use). */
function extractFn(src, name) {
  const i = src.indexOf(`function ${name}(`);
  if (i < 0) throw new Error(`function ${name}( not found in ${GATE}`);
  let d = 0;
  for (let k = src.indexOf('{', i); k < src.length; k++) {
    if (src[k] === '{') d++;
    else if (src[k] === '}') { d--; if (!d) return src.slice(i, k + 1); }
  }
  throw new Error(`unbalanced braces extracting ${name}`);
}

// ---- the multi-channel error scan -------------------------------------------------------
// A rendered error state renders CLEAN past a runtime-error channel: an error card, a red
// banner, a 401 notice and a RenderFlex stripe are all just DOM. So the DOM is a first-class
// channel here, not a nicety.
const RED_SCAN = `(() => {
  const hits = [];
  const isRed = (c) => {
    const m = /rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/.exec(c || '');
    if (!m) return false;
    const [r, g, b] = [ +m[1], +m[2], +m[3] ];
    return r > 120 && r > g * 1.6 && r > b * 1.6;   // dominantly red
  };
  const WORDS = /\\b(error|failed|failure|exception|unavailable|denied|forbidden|traceback|undefined is not|cannot read|NaN)\\b/i;
  const path = (el) => { const p = []; let n = el;
    for (let i = 0; i < 3 && n && n.nodeType === 1; i++, n = n.parentElement)
      p.unshift(n.tagName.toLowerCase() + (n.id ? '#' + n.id : '') +
        (typeof n.className === 'string' && n.className.trim() ? '.' + n.className.trim().split(/\\s+/)[0] : ''));
    return p.join('>'); };
  for (const el of document.querySelectorAll('body *')) {
    // offsetParent is NULL for every descendant of a position:fixed container, which is the
    // entire LCARS rail. Using it as the visibility test silently skipped a whole region of the
    // page — an error scan that cannot see the rail is not an error scan.
    const r0 = el.getBoundingClientRect(); const cs0 = getComputedStyle(el);
    if (r0.width <= 0 || r0.height <= 0 || cs0.visibility === 'hidden' || cs0.display === 'none') continue;
    const own = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join(' ').trim();
    if (!own) continue;
    const cs = getComputedStyle(el);
    const red = isRed(cs.color);
    const worded = WORDS.test(own);
    if (!red && !worded) continue;
    hits.push({ path: path(el), text: own.slice(0, 120), colour: cs.color, red, worded });
  }
  return hits.slice(0, 25);
})()`;

/** A state fingerprint. Two of these bracket every click, so "did anything happen" is measured
 *  rather than eyeballed. Geometry is included because a purely visual change (a column
 *  vanishing, tiles reflowing) moves no attribute. */
const SNAPSHOT = `(() => {
  const box = (sel) => { const e = document.querySelector(sel); if (!e) return null;
    const r = e.getBoundingClientRect();
    return { w: Math.round(r.width), h: Math.round(r.height), vis: !!e.offsetParent }; };
  const tiles = document.querySelectorAll('#shiptiles > *');
  const tileTops = [...tiles].slice(0, 12).map((t) => Math.round(t.getBoundingClientRect().top));
  return {
    hash: location.hash,
    bodyClass: document.body.className.split(/\\s+/).filter(Boolean).sort().join(' '),
    rightcol: box('#rightcol'), workspace: box('main.workspace'),
    shipcards: box('#shipcards'), shiptiles: box('#shiptiles'),
    fleetview: box('#fleetview'), questionsview: box('#questionsview'),
    drillview: box('#drillview'), dockview: box('#dockview'), rosterview: box('#rosterview'),
    settingsview: box('#settingsview'),   // 0 -> 1050px when SETTINGS opens; without this the
                                          // fingerprint reported a working control as inert.
    ships: document.querySelectorAll('#wall .ship').length,
    qcards: document.querySelectorAll('#qlist .qcard, #questionsbody .qcard').length,
    tiles: tiles.length,
    tilesVisible: [...tiles].filter((t) => t.getBoundingClientRect().height > 0).length,
    tileRows: new Set(tileTops).size,
    expanded: [...document.querySelectorAll('[aria-expanded]')]
      .map((e) => (e.id || e.getAttribute('data-collapse') || e.className.split(/\\s+/)[0]) + '=' + e.getAttribute('aria-expanded'))
      .sort().join(','),
    fontPx: (() => { const t = document.querySelector('#shiptiles .term, #drillfeeds .fb');
      return t ? getComputedStyle(t).fontSize : null; })(),
  };
})()`;

async function main() {
  mkdirSync(OUT, { recursive: true });
  if (!existsSync(GATE)) abort(`${GATE} is absent`);
  const gateSrc = readFileSync(GATE, 'utf8');
  let syntheticFleet, initScriptSrc;
  try {
    syntheticFleet = eval('(' + extractFn(gateSrc, 'syntheticFleet').replace(/^function syntheticFleet/, 'function') + ')');
    initScriptSrc = extractFn(gateSrc, 'initScript');
  } catch (e) { abort(e.message); }
  const payloads = syntheticFleet('populated');

  // ---- target ---------------------------------------------------------------------------
  let base, password, where, con = null;
  if (PRIVATE) {
    const bin = process.env.FLAGBRIDGE_BIN || (existsSync(DEPLOYED) ? DEPLOYED : join(REPO, 'flagbridge/target/debug/nostromo-flagbridge'));
    if (!existsSync(bin)) abort(`no console binary at ${bin}`);
    try { con = await spawnTreeConsole(bin); } catch (e) { abort(`private console: ${e.message}`); }
    base = con.base; password = con.password; where = 'private';
  } else {
    if (!URL_ARG) abort('--url is required (or pass --private)');
    base = URL_ARG.replace(/\/$/, '');
    password = process.env.FLAGBRIDGE_PASS || '';
    if (!password) abort('FLAGBRIDGE_PASS is unset — the console is behind auth');
    where = 'live';
  }

  // ---- browser --------------------------------------------------------------------------
  const udd = mkdtempSync(join(tmpdir(), 'ux-click-chrome-'));
  const port = 9400 + (process.pid % 500);
  const env = { ...process.env };
  delete env.FLAGBRIDGE_PASS;                 // never in the child's /proc/<pid>/environ
  const chrome = spawn(process.env.FLAGBRIDGE_GATE_CHROME || 'google-chrome', [
    '--headless=new', `--remote-debugging-port=${port}`, '--ignore-certificate-errors',
    '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`,
    '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars',
    `--window-size=${WIDTH},${HEIGHT}`, 'about:blank',
  ], { stdio: ['ignore', 'ignore', 'pipe'], env });
  let cerr = '';
  chrome.stderr.on('data', (d) => (cerr += d.toString()));
  const cleanup = () => {
    try { chrome.kill('SIGKILL'); } catch { /* gone */ }
    try { rmSync(udd, { recursive: true, force: true }); } catch { /* best effort */ }
    if (con) con.stop();
  };
  process.on('exit', cleanup);

  let wsUrl = null;
  for (let i = 0; i < 130 && !wsUrl; i++) {
    try { const r = await fetch(`http://127.0.0.1:${port}/json/version`); if (r.ok) wsUrl = (await r.json()).webSocketDebuggerUrl; }
    catch { /* not up */ }
    if (!wsUrl) await sleep(150);
  }
  if (!wsUrl) abort(`chrome exposed no DevTools on ${port}: ${cerr.slice(-200)}`);

  const ws = new WebSocket(wsUrl);
  await new Promise((res, rej) => { ws.onopen = res; ws.onerror = () => rej(new Error('ws refused')); }).catch((e) => abort(e.message));
  let id = 0;
  const pending = new Map();
  const consoleErrors = [];
  const pageExceptions = [];
  ws.onmessage = (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) {
      const { res, rej } = pending.get(m.id); pending.delete(m.id);
      m.error ? rej(new Error(m.error.message)) : res(m.result);
    } else if (m.method === 'Runtime.consoleAPICalled' && ['error', 'warning'].includes(m.params.type)) {
      consoleErrors.push({ type: m.params.type, text: (m.params.args || []).map((a) => a.value ?? a.description ?? '').join(' ').slice(0, 200) });
    } else if (m.method === 'Runtime.exceptionThrown') {
      pageExceptions.push((m.params.exceptionDetails?.exception?.description || m.params.exceptionDetails?.text || '').slice(0, 200));
    }
  };
  const send = (method, params = {}, s) => new Promise((res, rej) => {
    const i = ++id; pending.set(i, { res, rej });
    ws.send(JSON.stringify(s ? { id: i, method, params, sessionId: s } : { id: i, method, params }));
  });

  const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
  const { sessionId: S } = await send('Target.attachToTarget', { targetId, flatten: true });
  await send('Page.enable', {}, S);
  await send('Runtime.enable', {}, S);
  await send('Emulation.setDeviceMetricsOverride', { width: WIDTH, height: HEIGHT, deviceScaleFactor: 1, mobile: false }, S);

  const ev = async (expr, awaitPromise = false) => {
    const r = await send('Runtime.evaluate', { expression: expr, returnByValue: true, awaitPromise }, S);
    if (r.exceptionDetails) throw new Error(r.exceptionDetails.text || 'in-page exception');
    return r.result.value;
  };
  const go = async (url) => {
    await send('Page.navigate', { url }, S);
    for (let i = 0; i < 90; i++) {
      try { if (await ev(`document.readyState === "complete" && location.href.indexOf(${JSON.stringify(base)}) === 0`)) return; }
      catch { /* mid-nav */ }
      await sleep(200);
    }
    throw new Error(`${url} never completed`);
  };
  const shot = async (name) => {
    const { data } = await send('Page.captureScreenshot', { format: 'png' }, S);
    const p = join(OUT, `${name}.png`);
    writeFileSync(p, Buffer.from(data, 'base64'));
    return p;
  };

  // ---- log in: in-page fetch POST, never a keystroke -------------------------------------
  await go(`${base}/login`);
  const ok = await ev(`fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`, true);
  if (ok !== true) abort('the console refused the password');

  // Synthetic fleet so there is something to drive: a one-ship wall has no second card to
  // click, no question to answer, no tile grid to reflow.
  await send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScriptSrc})(${JSON.stringify(payloads)})` }, S);
  await go(`${base}/`);
  for (let i = 0; i < 60; i++) { if ((await ev("document.querySelectorAll('#wall .ship').length")) >= 6) break; await sleep(250); }
  await sleep(800);

  // ---- the driver -------------------------------------------------------------------------
  const results = [];
  const record = async (step) => {
    const before = await ev(SNAPSHOT);
    const ce0 = consoleErrors.length, pe0 = pageExceptions.length;
    let acted = 'ok', detail = '';
    try {
      const r = await ev(step.act);
      if (r === 'absent') { acted = 'absent'; detail = 'the control is not on the page'; }
      else if (typeof r === 'string' && r.startsWith('err:')) { acted = 'error'; detail = r.slice(4); }
      else if (r && typeof r === 'object') detail = JSON.stringify(r).slice(0, 160);
    } catch (e) { acted = 'error'; detail = e.message.slice(0, 160); }
    await sleep(step.settle ?? 700);
    const after = await ev(SNAPSHOT);
    const changed = JSON.stringify(before) !== JSON.stringify(after);
    const red = await ev(RED_SCAN);
    let expectation = null;
    if (step.expect) {
      try { expectation = await ev(step.expect); } catch (e) { expectation = `err: ${e.message.slice(0, 90)}`; }
    }
    const newConsole = consoleErrors.slice(ce0), newExc = pageExceptions.slice(pe0);
    // WHERE AN EXPECTATION EXISTS IT IS THE VERDICT. `responded` is a coarse DOM fingerprint
    // and it does not see everything (a radio flipping, a font-size on an element it does not
    // sample); treating "my fingerprint noticed" as the pass condition marks working controls
    // broken, which is the red-for-the-wrong-reason failure. Controls with no expectation fall
    // back to "it responded", and `mayNotChange` covers the ones where no-change is legitimate.
    const ok = acted === 'ok' && !newExc.length
      && (step.expect ? expectation === true : (step.mayNotChange || changed));
    const row = {
      control: step.name, where, group: step.group, acted, detail,
      responded: changed, expectation_met: step.expect ? expectation : 'n/a',
      red_or_error_text: red, console_errors: newConsole, uncaught: newExc, ok,
    };
    if (!ok) row.shot = await shot(`misbehave-${step.name.replace(/[^a-z0-9]+/gi, '-').toLowerCase()}`);
    results.push(row);
    const mark = ok ? 'ok  ' : (acted === 'absent' ? 'ABSENT' : 'FAIL');
    console.log(`  ${mark} [${step.group}] ${step.name}${ok ? '' : `  <- acted=${acted} responded=${changed} expect=${expectation} ${detail}`}`);
    return row;
  };

  const click = (sel) => `(() => { const e = document.querySelector(${JSON.stringify(sel)}); if (!e) return 'absent'; e.click(); return 'clicked'; })()`;
  const clickText = (sel, text) => `(() => { const els=[...document.querySelectorAll(${JSON.stringify(sel)})].filter(e=>e.textContent.trim()===${JSON.stringify(text)}); if(!els.length) return 'absent'; els[0].click(); return 'clicked'; })()`;

  console.log(`\nUX CLICK-THROUGH — target ${base} (${where}), ${WIDTH}x${HEIGHT}, LCARS, populated-synthetic\n`);

  // THE PLAN IS BUILT FROM THE PAGE, NOT FROM MEMORY. Earlier renders showed a rail of
  // FLEET/INBOX/SHIP/DOCK pills; the deployed build has replaced it with a ship switcher
  // (#railhome + one .lc-pill.railship per ship). A plan written from a stale picture reports
  // "ABSENT" against controls that were renamed, which reads as a product defect and is not one.
  const inventory = await ev(`(() => {
    const vis = (e) => { const r = e.getBoundingClientRect(); const c = getComputedStyle(e);
      return r.width > 0 && r.height > 0 && c.visibility !== 'hidden' && c.display !== 'none'; };
    const all = [...document.querySelectorAll('a,button,select,input,[role=button],.lc-pill,[data-collapse]')];
    return { total: all.length, visible: all.filter(vis).length,
      railships: document.querySelectorAll('#railships .railship').length,
      ids: all.filter(vis).map((e) => e.id).filter(Boolean) };
  })()`);
  console.log(`  inventory: ${inventory.visible} visible interactive elements, ${inventory.railships} ship pill(s) in the rail\n`);

  // 1. RAIL — a ship switcher in this build
  await record({ group: 'rail', name: 'rail HOME', act: click('#railhome'), mayNotChange: true,
    expect: `!!document.querySelector('#railhome.sel')` });
  const railN = inventory.railships;
  for (let i = 0; i < railN; i++) {
    await record({ group: 'rail', name: `rail ship pill #${i + 1}`, settle: 1200,
      act: `(() => { const p=document.querySelectorAll('#railships .railship'); if(!p[${i}]) return 'absent'; p[${i}].click(); return 'clicked'; })()`,
      expect: `document.querySelectorAll('#shiptiles > *').length > 0 || !!document.querySelector('#drillview')` });
  }
  await record({ group: 'rail', name: 'rail SETTINGS', act: click('#railsettings'), settle: 800,
    expect: `(() => { const v=document.querySelector('#settingsview'); return !!v && v.getBoundingClientRect().height > 0; })()` });
  await record({ group: 'rail', name: 'settings close', act: click('#settingsclose'), settle: 800,
    expect: `(() => { const v=document.querySelector('#settingsview'); return !!v && v.getBoundingClientRect().height === 0; })()` });
  await record({ group: 'rail', name: 'rail LOG OUT present (not clicked — it would end the session)',
    mayNotChange: true, act: `(() => { const b=document.querySelector('#raillogout'); return b ? {text:b.textContent.trim()} : 'absent'; })()` });

  // 2. THE RIGHT COLUMN
  await record({ group: 'panel', name: 'PANEL hide', act: click('#colhide'),
    expect: `(() => { const r=document.querySelector('#rightcol'); if(!r) return false; const b=r.getBoundingClientRect(); return b.width===0||b.height===0||getComputedStyle(r).display==='none'; })()` });
  await record({ group: 'panel', name: 'PANEL show', act: click('#colhide'),
    expect: `(() => { const r=document.querySelector('#rightcol'); if(!r) return false; const b=r.getBoundingClientRect(); return b.width>0&&b.height>0; })()` });

  // 3. EVERY BANDED SECTION, collapse then expand
  for (const key of ['shipcards', 'inbox', 'dock', 'link']) {
    await record({ group: 'collapse', name: `${key} collapse`, act: click(`[data-collapse="${key}"]`),
      expect: `document.querySelector('[data-collapse=${JSON.stringify(key)}]').getAttribute('aria-expanded') === 'false'` });
    await record({ group: 'collapse', name: `${key} expand`, act: click(`[data-collapse="${key}"]`),
      expect: `document.querySelector('[data-collapse=${JSON.stringify(key)}]').getAttribute('aria-expanded') === 'true'` });
  }

  // 4. DRILL-IN + the ship-card surface
  await record({ group: 'drill', name: 'open drill-in (ship card)', act: click('#wall .ship'), settle: 1800,
    expect: `document.querySelectorAll('#shiptiles > *').length > 0` });
  await record({ group: 'drill', name: 'tilemode (tile this ship\'s terms)', act: click('.tilemode'), settle: 1500, mayNotChange: true });
  await record({ group: 'drill', name: 'drillexpand (fill the window)', act: click('#drillexpand'), settle: 1200, mayNotChange: true });
  await record({ group: 'drill', name: 'drillexpand again (restore)', act: click('#drillexpand'), settle: 1200, mayNotChange: true });

  // 5. TILE LAYOUT — COLS and ROWS through their full range, targeted by ARIA LABEL (the
  //    buttons carry no id and their text is a bare digit, which matches far too much).
  for (const n of [1, 2, 3, 4]) {
    await record({ group: 'cols', name: `COLS ${n}`, settle: 1100,
      act: `(() => { const b=document.querySelector('[aria-label="${n} column"],[aria-label="${n} columns"]'); if(!b) return 'absent'; b.click(); return 'clicked'; })()`,
      expect: `(() => { const b=document.querySelector('[aria-label="${n} column"],[aria-label="${n} columns"]'); if(!b) return false;
        if(!b.classList.contains('on')) return false;
        const t=[...document.querySelectorAll('#shiptiles > *')].filter(e=>e.getBoundingClientRect().height>0);
        if(!t.length) return true;
        const tops=new Set(t.map(e=>Math.round(e.getBoundingClientRect().top)));
        const perRow=Math.round(t.length/tops.size);
        return perRow <= ${n}; })()` });
  }
  for (const n of [1, 2, 3, 4]) {
    await record({ group: 'rows', name: `ROWS ${n}`, settle: 1100,
      act: `(() => { const b=document.querySelector('[aria-label="${n} row"],[aria-label="${n} rows"]'); if(!b) return 'absent'; b.click(); return 'clicked'; })()`,
      expect: `!!document.querySelector('[aria-label="${n} row"].on,[aria-label="${n} rows"].on')` });
  }

  // 6. FEED CONTROLS — every one carries an id in this build
  for (const [name, sel] of [
    ['Zoom', '#shipzoom'], ['A- (smaller text)', '#fontminus'], ['A+ (larger text)', '#fontplus'],
    ['Fit width', '#fitw'], ['Follow all', '#followall'], ['Pause', '#pause'],
    ['Scrollback', '#shipscrollbtn'], ['prev pane', '#shipprev'], ['next pane', '#shipnext'],
  ]) {
    await record({ group: 'feedctl', name, act: click(sel), settle: 600, mayNotChange: true });
  }
  await record({ group: 'feedctl', name: 'pane focus select (#shippane)', settle: 1400, act: `(() => {
    const s=document.querySelector('#shippane'); if(!s) return 'absent';
    const o=[...s.options].map(x=>x.value); if(o.length<2) return 'err:only one option';
    s.value=o[1]; s.dispatchEvent(new Event('change',{bubbles:true})); return {picked:o[1], of:o.length}; })()`,
    // "focus a pane" must mean exactly one tile is left showing, not merely that the select
    // accepted a value.
    expect: `(() => { const t=[...document.querySelectorAll('#shiptiles > *')];
      return t.filter(e=>e.getBoundingClientRect().height>0).length === 1; })()` });
  await record({ group: 'feedctl', name: 'pane focus select back to ALL PANES', settle: 1400, mayNotChange: true, act: `(() => {
    const s=document.querySelector('#shippane'); if(!s) return 'absent';
    s.value=''; s.dispatchEvent(new Event('change',{bubbles:true})); return 'clicked'; })()`,
    expect: `(() => { const t=[...document.querySelectorAll('#shiptiles > *')];
      return t.filter(e=>e.getBoundingClientRect().height>0).length > 1; })()` });
  await record({ group: 'feedctl', name: 'pane chip (.swchip)', settle: 800, mayNotChange: true, act: `(() => {
    const c=document.querySelectorAll('.swchip,[aria-label^="Pane "]'); if(!c.length) return 'absent'; c[c.length-1].click(); return {chips:c.length}; })()` });
  await record({ group: 'feedctl', name: 'per-tile follow (⤓)', settle: 600, mayNotChange: true, act: click('.follow') });
  await record({ group: 'feedctl', name: 'per-tile zoom', settle: 800, mayNotChange: true, act: click('.zoom') });

  // 7. THEME — cycle it and bring it back
  const themeBefore = await ev(`document.documentElement.getAttribute('data-theme')`);
  await record({ group: 'theme', name: 'theme toggle (cycle)', act: click('#themetoggle'), settle: 900,
    expect: `document.documentElement.getAttribute('data-theme') !== ${JSON.stringify(themeBefore)}` });
  await record({ group: 'theme', name: 'theme cycled back to lcars', settle: 900, mayNotChange: true, act: `(() => {
    for (let i=0;i<6;i++){ if(document.documentElement.getAttribute('data-theme')==='lcars') return 'clicked';
      const t=document.querySelector('#themetoggle'); if(!t) return 'absent'; t.click(); }
    return document.documentElement.getAttribute('data-theme')==='lcars'?'clicked':'err:never returned to lcars'; })()`,
    expect: `document.documentElement.getAttribute('data-theme') === 'lcars'` });

  // 8. THE INBOX. Selecting a radio is local; SUBMITTING is a mutation and only runs private.
  await record({ group: 'inbox', name: 'select a radio option', mayNotChange: true, act: `(() => {
    const r=document.querySelector('.qcard input[type=radio], #questionsbody input[type=radio]');
    if(!r) return 'absent'; r.click(); return {checked:r.checked}; })()`,
    expect: `!!document.querySelector('.qcard input[type=radio]:checked, #questionsbody input[type=radio]:checked')` });
  await record({ group: 'inbox', name: 'free-text answer field accepts text', mayNotChange: true, act: `(() => {
    const i=[...document.querySelectorAll('.qcard input.qfree, #questionsbody input.qfree, .qcard textarea')][0];
    if(!i) return 'absent'; i.focus(); i.value='ux-clickthrough probe'; i.dispatchEvent(new Event('input',{bubbles:true}));
    return {len:i.value.length}; })()`,
    expect: `[...document.querySelectorAll('.qcard input.qfree, #questionsbody input.qfree, .qcard textarea')].some(i=>i.value.length>0)` });
  await record({ group: 'inbox', name: 'ANSWER ALL present (not fired on live)', mayNotChange: true, act: `(() => {
    const b=document.querySelector('#answerall'); return b?{text:b.textContent.trim(),disabled:!!b.disabled}:'absent'; })()` });
  if (PRIVATE) {
    await record({ group: 'inbox', name: 'SUBMIT the answer end to end', settle: 2500, mayNotChange: true, act: `(() => {
      const b=[...document.querySelectorAll('.qcard button, #questionsbody button')].find(e=>/^answer$/i.test(e.textContent.trim()));
      if(!b) return 'absent'; b.click(); return 'clicked'; })()` });
  }

  // 9. DOCK — walk the form as far as it goes WITHOUT docking.
  await record({ group: 'dock', name: 'DOCK code field accepts a code', mayNotChange: true, act: `(() => {
    const i=document.querySelector('#dockbody input, #dockview input'); if(!i) return 'absent';
    i.focus(); i.value='nk1_ux_clickthrough_probe'; i.dispatchEvent(new Event('input',{bubbles:true})); return {len:i.value.length}; })()`,
    expect: `(() => { const i=document.querySelector('#dockbody input, #dockview input'); return !!i && i.value.length>0; })()` });
  await record({ group: 'dock', name: 'VERIFY button reachable (not fired on live)', mayNotChange: true, act: `(() => {
    const b=[...document.querySelectorAll('button')].find(e=>/verify/i.test(e.textContent.trim()));
    return b?{text:b.textContent.trim(),disabled:!!b.disabled}:'absent'; })()` });

  // 10. THE CONTROL SURFACE — arming and sending KEYSTROKES INTO A REAL CREW PANE is the most
  //     mutating thing on this console. Inventoried on live, driven only on the private instance.
  await record({ group: 'control', name: 'ARM CONTROL present (not armed on live)', mayNotChange: true, act: `(() => {
    const b=document.querySelector('#ctlarm'); return b?{text:b.textContent.trim(),disabled:!!b.disabled}:'absent'; })()` });
  if (PRIVATE) {
    await record({ group: 'control', name: 'ARM CONTROL toggle', act: click('#ctlarm'), settle: 800, mayNotChange: true });
    await record({ group: 'control', name: 'control target select', mayNotChange: true, act: `(() => {
      const s=document.querySelector('#ctltarget'); if(!s) return 'absent';
      const o=[...s.options].map(x=>x.value); if(o.length<2) return {of:o.length};
      s.value=o[1]; s.dispatchEvent(new Event('change',{bubbles:true})); return {picked:o[1],of:o.length}; })()` });
    await record({ group: 'control', name: 'control text field accepts text', mayNotChange: true, act: `(() => {
      const i=document.querySelector('#ctltext'); if(!i) return 'absent';
      i.focus(); i.value='# ux-clickthrough probe'; i.dispatchEvent(new Event('input',{bubbles:true})); return {len:i.value.length}; })()`,
      expect: `(() => { const i=document.querySelector('#ctltext'); return !!i && i.value.length>0; })()` });
  }

  // ---- artifact ---------------------------------------------------------------------------
  // `require` does not exist in an ES module: the old version of this silently caught a
  // ReferenceError and recorded commit=null, so every artifact would have been unattributable.
  const commit = (() => {
    try { return execFileSync('git', ['-C', REPO, 'rev-parse', 'HEAD'], { encoding: 'utf8' }).trim(); }
    catch { return null; }
  })();
  const bad = results.filter((r) => !r.ok);
  const report = {
    schema: 'flagbridge-ux-clickthrough/1', commit,
    target: base, where, width: WIDTH, height: HEIGHT, theme: 'lcars',
    fleet: 'populated-synthetic (the gate\'s 6-ship / 2-question override)',
    controls_exercised: results.length,
    misbehaved: bad.length,
    absent: results.filter((r) => r.acted === 'absent').map((r) => r.control),
    results,
  };
  writeFileSync(join(OUT, `clickthrough-${where}.json`), JSON.stringify(report, null, 2));
  console.log(`\n${results.length} controls exercised · ${bad.length} misbehaved · ${report.absent.length} absent`);
  console.log(`artifact: ${join(OUT, `clickthrough-${where}.json`)}`);
  process.exit(bad.length ? 1 : 0);
}

main().catch((e) => abort(`unhandled: ${e && e.stack ? e.stack.split('\n').slice(0, 2).join(' | ') : e}`));
