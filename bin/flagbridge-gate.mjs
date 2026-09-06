#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-gate.mjs — the Flag Bridge console multi-width UX gate (ux-spec §8),
// codified from the controller's manual Chrome-MCP pass so it can never regress silently.
//
// Drives the LIVE console (default https://127.0.0.1:8930) over raw Chrome DevTools
// Protocol — no puppeteer, no downloads, no global installs: Node ≥22's built-in
// WebSocket + a local Chrome (`google-chrome` / `chromium` / the puppeteer cache).
//
// For each width {1680,1180,900,625,390(mobile)} × theme {lcars,crt} × state {empty,
// populated} it installs a deterministic fetch override (synthetic 6-ship / 2-question
// fleet, field names copied from the served app.js shipCardHtml / questionCardHtml),
// freezes the 2 s poll (stubbed setInterval), sets the theme, emulates the viewport,
// and asserts the §8 checks. PNGs + a JSON verdict land in
// reports/orchestrator/flagbridge-gate-<date>/. Exit is non-zero on any failed check
// NOT tagged `expected_red` (C1: `#dockpreview` computes display:grid while `hidden`).
//
// Secrets: FLAGBRIDGE_PASS is read via `sudo -n cat` into a variable and posted to
// /login INSIDE the browser; neither the password nor the session cookie is ever
// printed, logged, or written to the verdict.
//
// Usage:  bin/flagbridge-gate.sh            (or: node bin/flagbridge-gate.mjs)
//   env FLAGBRIDGE_GATE_URL   (default https://127.0.0.1:8930)
//       FLAGBRIDGE_ENV_FILE   (default /home/reviewer/.nostromo-flag-review/env)
//       FLAGBRIDGE_PASS       (skips the sudo read if set by the caller)
//       FLAGBRIDGE_GATE_CHROME (explicit browser binary)
//       FLAGBRIDGE_GATE_OUT   (override the output dir)

import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
const BASE = (process.env.FLAGBRIDGE_GATE_URL || 'https://127.0.0.1:8930').replace(/\/$/, '');
const ENV_FILE = process.env.FLAGBRIDGE_ENV_FILE || '/home/reviewer/.nostromo-flag-review/env';
const DATE = new Date().toISOString().slice(0, 10);
const OUT = process.env.FLAGBRIDGE_GATE_OUT || join(REPO, 'reports', 'orchestrator', `flagbridge-gate-${DATE}`);

const WIDTHS = [1680, 1180, 900, 625, 390];
const THEMES = ['lcars', 'crt'];
const STATES = ['empty', 'populated'];
// Tracked-but-tagged checks: a check listed here FAILS today for a KNOWN, scheduled reason
// and must not block the gate until that fix lands — at which point it is REMOVED from
// this set so the check enforces from then on. Never tag a check to hide a new regression,
// and never leave a passing check tagged (that would silently tolerate its regression).
// History: `dockpreview_hidden_display_none` (C1) and `inbox_in_first_viewport` (P1) were
// tagged here until flagbridge #330 landed both fixes; the set is empty since.
const EXPECTED_RED = new Set([]);

// ---------------------------------------------------------------------------------------
// 1. Chrome discovery — never download.
// ---------------------------------------------------------------------------------------
function findChrome() {
  if (process.env.FLAGBRIDGE_GATE_CHROME && existsSync(process.env.FLAGBRIDGE_GATE_CHROME)) {
    return process.env.FLAGBRIDGE_GATE_CHROME;
  }
  for (const name of ['google-chrome', 'google-chrome-stable', 'chromium', 'chromium-browser']) {
    try {
      const p = execFileSync('sh', ['-c', `command -v ${name}`], { encoding: 'utf8' }).trim();
      if (p && existsSync(p)) return p;
    } catch {
      /* not on PATH */
    }
  }
  const cache = join(process.env.HOME || '', '.cache', 'puppeteer', 'chrome');
  if (existsSync(cache)) {
    for (const v of readdirSync(cache)) {
      const p = join(cache, v, 'chrome-linux64', 'chrome');
      if (existsSync(p)) return p;
    }
  }
  return null;
}

// ---------------------------------------------------------------------------------------
// 2. Password — read into a variable, never printed.
// ---------------------------------------------------------------------------------------
function readPassword() {
  if (process.env.FLAGBRIDGE_PASS) return process.env.FLAGBRIDGE_PASS;
  let text;
  try {
    text = execFileSync('sudo', ['-n', 'cat', ENV_FILE], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
  } catch {
    throw new Error(`cannot read ${ENV_FILE} via sudo -n (set FLAGBRIDGE_PASS or grant sudo -n cat)`);
  }
  const m = text.match(/^\s*(?:export\s+)?FLAGBRIDGE_PASS=(.*)$/m);
  if (!m) throw new Error(`FLAGBRIDGE_PASS not found in ${ENV_FILE}`);
  let v = m[1].trim();
  if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) v = v.slice(1, -1);
  if (!v) throw new Error('FLAGBRIDGE_PASS is empty');
  return v;
}

// ---------------------------------------------------------------------------------------
// 3. A tiny raw-CDP client over Node's built-in WebSocket.
// ---------------------------------------------------------------------------------------
class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
    ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : ev.data.toString());
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message} (${msg.error.code})`));
        else resolve(msg.result);
      } else if (msg.method) {
        const key = `${msg.sessionId || ''}:${msg.method}`;
        for (const fn of this.listeners.get(key) || []) fn(msg.params);
      }
    });
  }
  static connect(url) {
    return new Promise((res, rej) => {
      const ws = new WebSocket(url);
      ws.addEventListener('open', () => res(new Cdp(ws)));
      ws.addEventListener('error', (e) => rej(new Error(`ws error: ${e.message || e}`)));
    });
  }
  send(method, params = {}, sessionId) {
    const id = ++this.id;
    const msg = { id, method, params };
    if (sessionId) msg.sessionId = sessionId;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify(msg));
    });
  }
  on(sessionId, method, fn) {
    const key = `${sessionId || ''}:${method}`;
    if (!this.listeners.has(key)) this.listeners.set(key, []);
    this.listeners.get(key).push(fn);
  }
  close() {
    try {
      this.ws.close();
    } catch {
      /* ignore */
    }
  }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function freePort() {
  return new Promise((res, rej) => {
    const s = createServer();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
    s.on('error', rej);
  });
}

async function launchChrome(bin, port, userDataDir, extra = []) {
  const args = [
    '--headless=new',
    `--remote-debugging-port=${port}`,
    '--ignore-certificate-errors',
    '--no-first-run',
    '--no-default-browser-check',
    `--user-data-dir=${userDataDir}`,
    '--disable-gpu',
    '--disable-dev-shm-usage',
    // Headless Chrome otherwise lays out a classic 15px vertical scrollbar, which makes
    // documentElement.scrollWidth === innerWidth-15 and false-fails the no-hscroll check.
    // Hiding it matches the overlay-scrollbar measurement the manual Chrome-MCP pass made.
    '--hide-scrollbars',
    '--window-size=1680,1050',
    ...extra,
    'about:blank',
  ];
  const child = spawn(bin, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  child.stderr.on('data', (d) => (stderr += d.toString()));
  // Wait for the DevTools endpoint.
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) break;
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) return { child, version: await r.json() };
    } catch {
      /* not up yet */
    }
    await sleep(150);
  }
  try {
    child.kill('SIGKILL');
  } catch {
    /* ignore */
  }
  throw new Error(`chrome did not expose DevTools on :${port}\n${stderr.slice(-800)}`);
}

// ---------------------------------------------------------------------------------------
// 4. In-page scripts (stringified into Runtime/Page calls).
// ---------------------------------------------------------------------------------------

/** Synthetic fleet payloads — field names copied from the served app.js renderers:
 *  shipCardHtml reads instance_id/callsign/nickname/endpoint/login_host/health/xo/plan{name,
 *  state,loaded,summary}/dod{done,total}/steps{shipped,total}/crew/open_questions;
 *  questionCardHtml (via questions.mjs renderList) reads id/callsign/severity/question/
 *  context/options[{key,label,effect,recommended}]/asked_at/status. */
function syntheticFleet(populated) {
  if (!populated) return { fleet: { ships: [] }, questions: { open_badge: 0, questions: [] } };
  const ship = (i, callsign, health, state, extra = {}) => ({
    instance_id: `iid-${callsign.toLowerCase()}-${i}`,
    callsign,
    nickname: callsign,
    endpoint: `10.0.0.${10 + i}:892${i}`,
    login_host: `developer${i}@node-0${1 + (i % 2)}`,
    health,
    xo: ['busy', 'idle', 'stalled', 'parked', 'busy', 'operator'][i % 6],
    crew: 2 + (i % 3),
    open_questions: i < 2 ? 1 : 0,
    plan: { name: `Program ${callsign}`, state, loaded: true, summary: 'A one-sentence mission summary that is long enough to wrap on a narrow card.' },
    dod: { done: i, total: 8 },
    steps: { shipped: 3 * i, total: 31 },
    ...extra,
  });
  const ships = [
    ship(0, 'DALLAS', 'online', 'IN_FLIGHT'),
    ship(1, 'KANE', 'online', 'IN_FLIGHT'),
    ship(2, 'RIPLEY', 'degraded', 'IN_FLIGHT'),
    ship(3, 'LAMBERT', 'online', 'COMPLETE'),
    ship(4, 'ASH', 'dark', 'NONE', { plan: null, dod: null, steps: null }),
    ship(5, 'PARKER', 'online', 'NONE'),
  ];
  const now = Date.now();
  const questions = [
    {
      schema: 'nostromo.question/1',
      id: 'DALLAS-q17',
      instance_id: 'iid-dallas-0',
      callsign: 'DALLAS',
      severity: 'high',
      question: 'Merge #6931 before or after the cert run?',
      context: 'The cert run needs the label regex; #6931 changes it. Merging after avoids a re-run but the run is queued now.',
      options: [
        { key: 1, label: 'before the cert run', effect: 'one re-run avoided', recommended: true },
        { key: 2, label: 'after the cert run', effect: 'one extra run' },
      ],
      asked_at: now - 38 * 60 * 1000,
      seq: 1,
      status: 'open',
    },
    {
      schema: 'nostromo.question/1',
      id: 'KANE-q9',
      instance_id: 'iid-kane-1',
      callsign: 'KANE',
      severity: 'routine',
      question: 'Which of the two flaky tests should be quarantined first?',
      context: 'Both fail ~1 in 5 runs; neither blocks the PR gate today.',
      options: [],
      asked_at: now - 12 * 60 * 1000,
      seq: 2,
      status: 'open',
    },
  ];
  return { fleet: { ships }, questions: { open_badge: 2, questions } };
}

/** Installed via Page.addScriptToEvaluateOnNewDocument BEFORE app.js runs: a fetch
 *  override for the two polled endpoints + a stubbed setInterval so the 2 s poll (and the
 *  arm refresher) never re-render mid-assertion. The boot-time direct poll() still runs. */
function initScript(payloads) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) =>
      Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    return realFetch(url, opts);
  };
  window.setInterval = () => 0; // freeze polls: deterministic DOM for the assertions
  window.__gateInstalled = true;
}

/** The §8 checks, evaluated in-page. Returns [{id, pass, detail}]. */
function checksScript(ctx) {
  const { width, theme, state } = ctx;
  const out = [];
  const add = (id, pass, detail) => out.push({ id, pass: !!pass, detail: String(detail ?? '') });
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const cs = (el) => getComputedStyle(el);
  const visible = (el) => !!el && el.getClientRects().length > 0 && cs(el).display !== 'none' && cs(el).visibility !== 'hidden';
  const iw = window.innerWidth;
  const ih = window.innerHeight;

  // 1. no horizontal scroll
  const sw = document.documentElement.scrollWidth;
  add('no_hscroll', sw === iw, `scrollWidth=${sw} innerWidth=${iw}`);

  // 2. no header overlap at the FLEET WALL eyebrow centre
  const eyebrow = $('#fleetview .eyebrow');
  if (eyebrow) {
    const r = eyebrow.getBoundingClientRect();
    const hit = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    const overlap = hit.filter((el) => el.closest && el.closest('.cmdbar'));
    add('eyebrow_no_cmdbar_overlap', overlap.length === 0, overlap.length ? `${overlap.length} .cmdbar ancestor(s) at eyebrow centre` : 'clear');
  } else add('eyebrow_no_cmdbar_overlap', false, '#fleetview .eyebrow not found');

  // 3. rail: vertical ≥901 (lcars), horizontal+sticky ≤900 with ≥44px pills; hidden under crt
  const rail = $('#lcars-rail');
  if (theme === 'lcars') {
    if (!visible(rail)) add('rail_present', false, '#lcars-rail not visible under lcars');
    else {
      const fd = cs(rail).flexDirection;
      const pos = cs(rail).position;
      if (width >= 901) add('rail_vertical', fd === 'column', `flex-direction=${fd}`);
      else {
        add('rail_horizontal_sticky', fd === 'row' && pos === 'sticky', `flex-direction=${fd} position=${pos}`);
        const pills = $$('#lcars-rail .lc-pill').filter(visible);
        const short = pills.filter((p) => p.getBoundingClientRect().height < 44).length;
        add('rail_pills_44', pills.length > 0 && short === 0, `${pills.length} pills, ${short} under 44px`);
      }
    }
  } else add('rail_hidden_under_crt', !visible(rail), visible(rail) ? 'rail visible under crt' : 'hidden');

  // 3b. exactly one visible Settings + one visible Log out
  const settingsVis = ['#settingsbtn', '#railsettings'].map($).filter(visible).length;
  const logoutVis = ['#logout', '#raillogout'].map($).filter(visible).length;
  add('settings_once', settingsVis === 1, `${settingsVis} visible`);
  add('logout_once', logoutVis === 1, `${logoutVis} visible`);

  if (state === 'empty') {
    // 4. empty state
    const hero = $('#wall .wall-empty');
    add('hero_visible', visible(hero), hero ? 'visible' : '.wall-empty missing');
    add('hero_dock_cmd', !!hero && hero.textContent.includes('bin/nostromo-dock.sh mint'), hero ? 'has dock cmd' : 'no hero');
    const dt = ($('#drilltitle') || {}).textContent || '';
    add('drilltitle_none_selected', dt.trim() === 'SHIP · NONE SELECTED', JSON.stringify(dt.trim()));
    const dp = $('#dockpreview');
    const dpDisplay = dp ? cs(dp).display : 'missing';
    add('dockpreview_hidden_display_none', !!dp && dp.hasAttribute('hidden') && dpDisplay === 'none', `hidden=${dp && dp.hasAttribute('hidden')} display=${dpDisplay}`);
    add('no_ship_cards_at_zero', $$('#wall .ship').length === 0, `${$$('#wall .ship').length} .ship`);
  } else {
    // 5. populated
    add('ships_rendered', $$('#wall .ship').length === 6, `${$$('#wall .ship').length} .ship`);
    add('questions_rendered', $$('#qlist .qcard').length === 2, `${$$('#qlist .qcard').length} .qcard`);
    if (width <= 1180) {
      // Two canonical single-column orders are valid at ≤1180 (ux-spec §3.2 + P1):
      // Wall→Inbox→Ship→Dock→Link, or Inbox→Wall→Ship→Dock→Link when the P1 rule
      // (`body.has-questions #questionsview{order:0}`, scoped to the narrow tier) applies.
      // Assert the observed order is one of the two — never a different permutation.
      const topOf = (id) => (($(`#${id}`) || { getBoundingClientRect: () => ({ top: NaN }) }).getBoundingClientRect().top);
      const observed = ['fleetview', 'questionsview', 'drillview', 'dockview', 'rosterview']
        .map((id) => ({ id, top: topOf(id) }))
        .sort((a, b) => a.top - b.top);
      const seq = observed.map((t) => t.id).join('>');
      const valid = seq === 'fleetview>questionsview>drillview>dockview>rosterview' || seq === 'questionsview>fleetview>drillview>dockview>rosterview';
      const finite = observed.every((t) => Number.isFinite(t.top));
      add('block_order_1180', valid && finite, observed.map((t) => `${t.id}@${Math.round(t.top)}`).join(' → ') + (document.body.classList.contains('has-questions') ? ' [has-questions]' : ''));
      const qv = $('#questionsview');
      const qtop = qv ? qv.getBoundingClientRect().top : NaN;
      add('inbox_in_first_viewport', Number.isFinite(qtop) && qtop < ih, `inbox top=${Math.round(qtop)} innerHeight=${ih}`);
    }
    const cards = [...$$('#wall .ship'), ...$$('#qlist .qcard')].filter(visible);
    const overflow = cards.filter((c) => {
      const r = c.getBoundingClientRect();
      const pw = c.parentElement ? c.parentElement.clientWidth : iw;
      return r.width > pw + 1 || r.right > iw + 1;
    }).length;
    add('cards_fit_column', cards.length > 0 && overflow === 0, `${cards.length} cards, ${overflow} overflow`);
  }

  // 6. min computed font-size ≥12px in main at ≤700
  if (width <= 700) {
    let min = Infinity;
    let minEl = '';
    for (const el of $$('main.workspace *')) {
      if (!visible(el)) continue;
      const hasText = Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
      if (!hasText) continue;
      const fs = parseFloat(cs(el).fontSize);
      if (fs < min) {
        min = fs;
        minEl = `${el.tagName.toLowerCase()}${el.className ? '.' + String(el.className).split(' ')[0] : ''}`;
      }
    }
    add('min_font_12', min >= 12, `min=${min}px (${minEl})`);
  }
  return out;
}

// ---------------------------------------------------------------------------------------
// 5. The run.
// ---------------------------------------------------------------------------------------
async function main() {
  const chrome = findChrome();
  if (!chrome) {
    console.error('flagbridge-gate: no Chrome/Chromium found (google-chrome, google-chrome-stable, chromium, ~/.cache/puppeteer). Not downloading one. Set FLAGBRIDGE_GATE_CHROME.');
    process.exit(2);
  }
  const password = readPassword(); // never printed
  mkdirSync(OUT, { recursive: true });
  const port = await freePort();
  const udd = mkdtempSync(join(tmpdir(), 'flagbridge-gate-'));
  let chromeProc;
  let launched;
  try {
    launched = await launchChrome(chrome, port, udd);
  } catch (e) {
    // Some boxes need --no-sandbox for a non-root headless launch; retry once.
    launched = await launchChrome(chrome, port, udd, ['--no-sandbox']);
  }
  chromeProc = launched.child;
  console.log(`flagbridge-gate: chrome=${chrome} (${launched.version.Browser}) target=${BASE} out=${OUT}`);

  const browser = await Cdp.connect(launched.version.webSocketDebuggerUrl);
  const results = []; // {width, theme, state, checks:[...]}
  let exitCode = 0;

  const cleanup = () => {
    try {
      browser.close();
    } catch {
      /* ignore */
    }
    try {
      chromeProc.kill('SIGTERM');
    } catch {
      /* ignore */
    }
    try {
      rmSync(udd, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  };
  process.on('SIGINT', () => {
    cleanup();
    process.exit(130);
  });

  try {
    // ---- login once (cookie lives in the browser context; never surfaced) ----
    {
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      await browser.send('Page.enable', {}, sessionId);
      await browser.send('Runtime.enable', {}, sessionId);
      await navigate(browser, sessionId, `${BASE}/login`);
      const r = await browser.send(
        'Runtime.evaluate',
        {
          expression: `fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(password)}})}).then(r=>r.ok)`,
          awaitPromise: true,
          returnByValue: true,
        },
        sessionId,
      );
      if (!r.result || r.result.value !== true) throw new Error('login refused (check FLAGBRIDGE_PASS / the console)');
      await browser.send('Target.closeTarget', { targetId });
      console.log('flagbridge-gate: logged in');
    }

    // ---- state × theme × width ----
    for (const state of STATES) {
      const payloads = syntheticFleet(state === 'populated');
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      const S = sessionId;
      await browser.send('Page.enable', {}, S);
      await browser.send('Runtime.enable', {}, S);
      await browser.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, S);
      // Start at the widest desktop metrics so the first render is a sane layout.
      await browser.send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1050, deviceScaleFactor: 1, mobile: false }, S);
      await navigate(browser, S, `${BASE}/`);
      // Wait for the boot poll() to render: hero at empty, 6 cards when populated.
      const ready = state === 'populated' ? "document.querySelectorAll('#wall .ship').length===6 && document.querySelectorAll('#qlist .qcard').length===2" : "!!document.querySelector('#wall .wall-empty')";
      await waitFor(browser, S, `!!window.__gateInstalled && (${ready})`, 15000, `${state}: first render`);

      for (const theme of THEMES) {
        await evalIn(browser, S, `document.documentElement.dataset.theme=${JSON.stringify(theme)}; true`);
        for (const width of WIDTHS) {
          const mobile = width === 390;
          await browser.send('Emulation.setDeviceMetricsOverride', { width, height: mobile ? 844 : 1050, deviceScaleFactor: 1, mobile }, S);
          await evalIn(browser, S, 'new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>setTimeout(r,60))))', true);
          const checks = await evalIn(browser, S, `(${checksScript.toString()})(${JSON.stringify({ width, theme, state })})`);
          for (const c of checks) c.expected_red = EXPECTED_RED.has(c.id);
          const failedHard = checks.filter((c) => !c.pass && !c.expected_red);
          if (failedHard.length) exitCode = 1;
          results.push({ width, theme, state, checks });
          const shot = await browser.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, S);
          const png = join(OUT, `after-${width}-${state}-${theme}.png`);
          writeFileSync(png, Buffer.from(shot.data, 'base64'));
          const tag = failedHard.length ? 'FAIL' : checks.some((c) => !c.pass) ? 'ok(expected_red)' : 'ok';
          console.log(`  ${state.padEnd(9)} ${theme.padEnd(5)} ${String(width).padStart(4)}px  ${tag}${failedHard.length ? '  ← ' + failedHard.map((c) => c.id).join(', ') : ''}`);
        }
      }
      await browser.send('Target.closeTarget', { targetId });
    }
  } finally {
    cleanup();
  }

  // ---- verdict ----
  const summary = summarize(results);
  const verdict = { schema: 'flagbridge-gate/1', date: DATE, target: BASE, chrome: launched.version.Browser, out: OUT, exit_code: exitCode, summary, results };
  writeFileSync(join(OUT, 'verdict.json'), JSON.stringify(verdict, null, 2));
  console.log('\n' + renderTable(results));
  console.log(`\nflagbridge-gate: ${summary.pass}/${summary.total} checks pass · ${summary.expected_red_failing} expected_red failing · ${summary.hard_failures} HARD failures → exit ${exitCode}`);
  console.log(`verdict: ${join(OUT, 'verdict.json')}`);
  process.exit(exitCode);
}

async function navigate(browser, S, url) {
  const loaded = new Promise((res) => browser.on(S, 'Page.loadEventFired', () => res()));
  await browser.send('Page.navigate', { url }, S);
  await Promise.race([loaded, sleep(15000)]);
}

async function evalIn(browser, S, expression, awaitPromise = false) {
  const r = await browser.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true }, S);
  if (r.exceptionDetails) throw new Error(`page eval failed: ${r.exceptionDetails.text || 'exception'} ${(r.exceptionDetails.exception || {}).description || ''}`.slice(0, 600));
  return r.result ? r.result.value : undefined;
}

async function waitFor(browser, S, expression, timeoutMs, label) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      if (await evalIn(browser, S, `!!(${expression})`)) return;
    } catch {
      /* page mid-navigation */
    }
    await sleep(100);
  }
  throw new Error(`timeout waiting for ${label}`);
}

function summarize(results) {
  let total = 0, pass = 0, red = 0, hard = 0;
  for (const r of results)
    for (const c of r.checks) {
      total++;
      if (c.pass) pass++;
      else if (c.expected_red) red++;
      else hard++;
    }
  return { total, pass, expected_red_failing: red, hard_failures: hard };
}

function renderTable(results) {
  const ids = [...new Set(results.flatMap((r) => r.checks.map((c) => c.id)))];
  const head = ['state', 'theme', 'width', ...ids];
  const rows = results.map((r) => [
    r.state,
    r.theme,
    String(r.width),
    ...ids.map((id) => {
      const c = r.checks.find((x) => x.id === id);
      if (!c) return '·';
      return c.pass ? 'ok' : c.expected_red ? 'RED*' : 'FAIL';
    }),
  ]);
  const w = head.map((h, i) => Math.max(h.length, ...rows.map((row) => row[i].length)));
  const line = (row) => row.map((cell, i) => cell.padEnd(w[i])).join('  ');
  return [line(head), line(w.map((n) => '-'.repeat(n))), ...rows.map(line), '', '* RED = failing but tagged expected_red (a known, scheduled fix) — does not fail the gate'].join('\n');
}

main().catch((e) => {
  console.error(`flagbridge-gate: ${e.message}`);
  process.exit(1);
});
