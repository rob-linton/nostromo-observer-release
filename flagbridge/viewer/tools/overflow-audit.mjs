#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// flagbridge/viewer/tools/overflow-audit.mjs — MEASURED label-overrun / clipping audit of the
// console TREE (no deploy, no login): serves this viewer dir statically, installs a fetch override
// for /api/* (empty · populated · long-label STRESS fleets), drives headless Chrome over raw CDP
// (Node ≥22 built-in WebSocket; same discovery/launch pattern as bin/flagbridge-gate.mjs) and, at
// every width × theme × state, walks the live DOM and reports every element whose text is
//   clipped   — overflow hidden/clip and scrollWidth/Height > client (text cut off),
//   spill     — a text-bearing box whose rect runs past its nearest framing box (label overruns an edge),
//   offscreen — a rect past the viewport's right edge,
//   noTitle   — text-overflow:ellipsis actually truncating with NO title tooltip,
//   hscroll   — the document itself scrolls horizontally.
// Output: <out>/findings.json + findings.md (deduped by kind+selector+text, with every tier it occurs
// in) + a PNG per tier. `[data-scroll="x"]` marks the ONE designed horizontal scroller (the docking
// command code block) and is exempt from x-overflow checks; xterm internals are skipped.
//
//   node tools/overflow-audit.mjs [--out DIR] [--widths 1680,1180,900,625,390] [--themes lcars,crt]
//        [--states empty,populated,stress] [--label before|after]
import { execFileSync, spawn } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer as createNet } from 'node:net';
import { createServer as createHttp } from 'node:http';
import { tmpdir } from 'node:os';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const VIEWER = resolve(HERE, '..');
const argv = process.argv.slice(2);
const arg = (k, d) => {
  const i = argv.indexOf(k);
  return i >= 0 && argv[i + 1] != null ? argv[i + 1] : d;
};
const LABEL = arg('--label', 'audit');
const OUT = resolve(arg('--out', join(VIEWER, '..', '..', 'reports', 'orchestrator', `w4-overflow-${LABEL}`)));
const WIDTHS = arg('--widths', '1680,1180,900,625,390').split(',').map(Number);
const THEMES = arg('--themes', 'lcars,crt').split(',');
const STATES = arg('--states', 'empty,populated,stress').split(',');
const NOFONTS = argv.includes('--nofonts');

// ---- artefact provenance --------------------------------------------------------------
// A render is evidence about a TREE, and until now this file recorded which widths and themes
// it used but never WHICH TREE. That made the whole class of "was this ever looked at?"
// unanswerable: the fleet's render instrument reported PR #401 as having no render artifact
// while these PNGs sat on disk, because nothing bound them to a commit.
//
// The honest part is `dirty`. A render taken over uncommitted edits does not show any commit —
// it shows HEAD PLUS something no one else can reconstruct. Recording the sha alone would let
// that be read as "this is what <sha> looks like", which is the same wrong-subject error as
// judging a gate verdict from a stale binary. So the dirty file list travels with it, scoped
// to the files a render actually depends on (the viewer), not the whole repo.
function gitProvenance() {
  const gitRaw = (...a) => {
    try {
      return execFileSync('git', ['-C', VIEWER, ...a], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    } catch {
      return '';
    }
  };
  const git = (...a) => gitRaw(...a).trim();
  const commit = git('rev-parse', 'HEAD');
  if (!commit) return { commit: null, note: 'not a git checkout — this render cannot be bound to a tree' };
  // Only the viewer: a dirty file elsewhere in the repo does not change what these pixels show.
  // NOT `git()` — its .trim() strips the leading space of porcelain's first status line, and
  // the fixed 3-char slice then eats a character off that one path. Measured: the first entry
  // came back as "lagbridge/..." while every later entry was correct, which is exactly the
  // shape of bug that survives a casual read of the output.
  // -z is also NUL-separated, so a path containing a space or a newline cannot corrupt the list.
  const dirty = gitRaw('status', '--porcelain', '-z', '--', '.')
    .split('\0')
    .filter(Boolean)
    .map((e) => e.slice(3))
    .filter(Boolean);
  // Self-check: every path we claim is dirty must exist. A parse that eats a character still
  // produces a plausible-looking list (it did — "lagbridge/..."), and nothing downstream would
  // ever notice, because a provenance block is trusted precisely because it is machine-written.
  const missing = dirty.filter((f) => !existsSync(join(VIEWER, '..', '..', f)));
  let pr = null;
  try {
    const j = execFileSync('gh', ['pr', 'view', '--json', 'number,headRefName'], { cwd: VIEWER, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] });
    pr = JSON.parse(j).number ?? null;
  } catch {
    pr = null; // no PR open for this branch yet, or gh unavailable — absence, not zero
  }
  return {
    commit,
    short: commit.slice(0, 7),
    branch: git('rev-parse', '--abbrev-ref', 'HEAD') || null,
    subject: git('log', '-1', '--format=%s') || null,
    pr,
    dirty: dirty.length > 0,
    dirty_files: dirty,
    // non-empty means the list above is CORRUPT and must not be trusted
    dirty_files_unresolvable: missing,
    // stated explicitly so a consumer does not have to infer it from `dirty`
    shows: dirty.length ? `commit ${commit.slice(0, 7)} PLUS ${dirty.length} uncommitted viewer file(s) — NOT a faithful render of any commit` : `commit ${commit.slice(0, 7)} exactly`,
  };
}
// --mockup: render PLANS/…/flag-bridge-console-lcars-mockup.html (served from the repo root) at the
//   same widths, screenshots only — the render-vs-render half of the mockup diff.
// --live URL: log in to a RUNNING console (FLAGBRIDGE_PASS from the env) and render it as-is (no
//   fetch override — a real docked ship's live ptys); screenshots + the overflow measure.
// --termcols N: pre-seed the persisted settings (localStorage) so the drill grid renders N columns.
// --eval EXPR: after the first render of each state, evaluate EXPR in the page and print the
//   JSON result (a measurement hook — e.g. what text a rendered tile actually exposes).
const EVAL = arg('--eval', '');
const EVAL_DELAY = Number(arg('--eval-delay', '400')) || 0;
const MOCKUP = argv.includes('--mockup');
const LIVE = arg('--live', '');
const TERMCOLS = Number(arg('--termcols', '0')) || 0;
const REPO = resolve(VIEWER, '..', '..');
const MOCKUP_PAGE = '/PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html';

// ------------------------------------------------------------------ static server
const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.woff2': 'font/woff2', '.woff': 'font/woff', '.png': 'image/png', '.json': 'application/json' };
function serveViewer(port) {
  const srv = createHttp((req, res) => {
    let p = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    if (p === '/' || p === '/index.html') p = '/index.html';
    // --mockup serves the REPO root (the mockup lives under PLANS/); otherwise the viewer dir
    const ROOT = MOCKUP ? REPO : VIEWER;
    const f = resolve(ROOT, '.' + p);
    // --nofonts: serve an EMPTY fonts.css so the display face falls back (Antonio → system-ui) —
    // the widest face the rail/sweep pills can ever be asked to fit.
    if (NOFONTS && p === '/assets/fonts.css') {
      res.writeHead(200, { 'content-type': 'text/css' });
      res.end('/* fonts disabled by --nofonts */');
      return;
    }
    if (!f.startsWith(ROOT) || !existsSync(f)) {
      res.writeHead(404, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ ok: false, status: 404, error: 'not found' }));
      return;
    }
    res.writeHead(200, { 'content-type': TYPES[extname(f)] || 'application/octet-stream' });
    res.end(readFileSync(f));
  });
  return new Promise((r) => srv.listen(port, '127.0.0.1', () => r(srv)));
}
function freePort() {
  return new Promise((res, rej) => {
    const s = createNet();
    s.listen(0, '127.0.0.1', () => {
      const { port } = s.address();
      s.close(() => res(port));
    });
    s.on('error', rej);
  });
}
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// ------------------------------------------------------------------ chrome + cdp
function findChrome() {
  for (const p of [process.env.FLAGBRIDGE_GATE_CHROME, '/usr/bin/google-chrome', '/usr/bin/google-chrome-stable', '/usr/bin/chromium', '/usr/bin/chromium-browser']) if (p && existsSync(p)) return p;
  return null;
}
async function launchChrome(bin, port, udd, extra = []) {
  const args = ['--headless=new', `--remote-debugging-port=${port}`, '--no-first-run', '--no-default-browser-check', `--user-data-dir=${udd}`, '--disable-gpu', '--disable-dev-shm-usage', '--hide-scrollbars', '--window-size=1680,1050', ...extra, 'about:blank'];
  const child = spawn(bin, args, { stdio: ['ignore', 'ignore', 'pipe'] });
  let stderr = '';
  child.stderr.on('data', (d) => (stderr += d.toString()));
  const deadline = Date.now() + 15000;
  while (Date.now() < deadline) {
    if (child.exitCode !== null) break;
    try {
      const r = await fetch(`http://127.0.0.1:${port}/json/version`);
      if (r.ok) return { child, version: await r.json() };
    } catch {
      /* not up */
    }
    await sleep(150);
  }
  try {
    child.kill('SIGKILL');
  } catch {
    /* ignore */
  }
  throw new Error(`chrome did not expose DevTools on :${port}\n${stderr.slice(-600)}`);
}
class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.listeners = new Map();
    ws.addEventListener('message', (ev) => {
      const msg = JSON.parse(typeof ev.data === 'string' ? ev.data : ev.data.toString());
      if (msg.id !== undefined && this.pending.has(msg.id)) {
        const { resolve: ok, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(`${msg.error.message} (${msg.error.code})`));
        else ok(msg.result);
      } else if (msg.method) for (const fn of this.listeners.get(`${msg.sessionId || ''}:${msg.method}`) || []) fn(msg.params);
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
    const k = `${sessionId || ''}:${method}`;
    if (!this.listeners.has(k)) this.listeners.set(k, []);
    this.listeners.get(k).push(fn);
  }
  close() {
    try {
      this.ws.close();
    } catch {
      /* ignore */
    }
  }
}
async function navigate(b, S, url) {
  const loaded = new Promise((r) => b.on(S, 'Page.loadEventFired', () => r()));
  await b.send('Page.navigate', { url }, S);
  await Promise.race([loaded, sleep(15000)]);
}
async function evalIn(b, S, expression, awaitPromise = false) {
  const r = await b.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true }, S);
  if (r.exceptionDetails) throw new Error(`page eval failed: ${r.exceptionDetails.text || ''} ${(r.exceptionDetails.exception || {}).description || ''}`.slice(0, 600));
  return r.result ? r.result.value : undefined;
}
async function waitFor(b, S, expr, ms, label) {
  const deadline = Date.now() + ms;
  while (Date.now() < deadline) {
    try {
      if (await evalIn(b, S, `!!(${expr})`)) return;
    } catch {
      /* mid-nav */
    }
    await sleep(120);
  }
  throw new Error(`timeout waiting for ${label}`);
}

// ------------------------------------------------------------------ synthetic fleets
function fleets(state) {
  if (state === 'empty') return { fleet: { ships: [] }, questions: { open_badge: 0, questions: [] }, ships: {} };
  const stress = state === 'stress';
  const L = (s, long) => (stress ? long : s);
  const ship = (i, callsign, health, st, extra = {}) => ({
    instance_id: `iid-${callsign.toLowerCase().replace(/[^a-z0-9]/g, '')}-${i}`,
    callsign,
    nickname: callsign,
    endpoint: L(`10.0.0.${10 + i}:892${i}`, `fleet-gateway-${i}.internal.example-corporation.net:892${i}`),
    login_host: L(`developer${i}@node-0${1 + (i % 2)}`, `developer${i}@flagship-primary-0${1 + (i % 2)}.test.example.invalid`),
    health,
    xo: L(['busy', 'idle', 'stalled', 'parked', 'busy', 'operator'][i % 6], 'awaiting-operator-authorisation'),
    crew: 2 + (i % 3),
    open_questions: i < 2 ? 1 : 0,
    plan: { name: L(`Program ${callsign}`, `Program ${callsign} — NOSTROMO v3 Phase C+D headless stream-json workers and remote bridge consolidation`), state: st, loaded: true, summary: 'A one-sentence mission summary that is long enough to wrap on a narrow card, and in the stress fleet it keeps going for a while longer than any card can show.' },
    dod: { done: i, total: 8 },
    steps: { shipped: 3 * i, total: 31 },
    ...extra,
  });
  const ships = [
    ship(0, L('DALLAS', 'DALLAS-LONG-CALLSIGN-ALPHA-SEVEN'), 'online', 'IN_FLIGHT'),
    ship(1, 'KANE', 'online', 'IN_FLIGHT'),
    ship(2, 'RIPLEY', 'degraded', 'IN_FLIGHT'),
    ship(3, 'LAMBERT', 'online', 'COMPLETE'),
    ship(4, 'ASH', 'dark', 'NONE', { plan: null, dod: null, steps: null }),
    ship(5, L('PARKER', 'unreported'), 'online', 'NONE', stress ? { callsign: '', nickname: '', crew: 0, instance_id: 'iid-9f3e2a7c5d1b4e6f' } : {}),
    // THE SILENT-SHIP CLOCK (#396). Three ships that DOCKED and never reported anything,
    // spanning the range the render has to distinguish. Their link is healthy — that is the
    // whole difficulty: every other signal on these cards says "fine".
    ship(6, 'BRETT', 'online', 'NONE', { identified: false, callsign: '', nickname: '', crew: 0, plan: null, dod: null, steps: null, open_questions: 0, instance_id: 'iid-silent-new-0006', dock_age_ms: 30 * 1000 }),
    ship(7, 'JONES', 'online', 'NONE', { identified: false, callsign: '', nickname: '', crew: 0, plan: null, dod: null, steps: null, open_questions: 0, instance_id: 'iid-silent-old-0007', dock_age_ms: 6 * 3600 * 1000 }),
    ship(8, 'HOLDEN', 'online', 'NONE', { identified: false, callsign: '', nickname: '', crew: 0, plan: null, dod: null, steps: null, open_questions: 0, instance_id: 'iid-silent-unk-0008', dock_age_ms: null }),
  ];
  const now = Date.now();
  const q = (id, iid, callsign, sev, question, context, options, mins) => ({ schema: 'nostromo.question/1', id, instance_id: iid, callsign, severity: sev, question, context, options, asked_at: now - mins * 60000, seq: 1, status: 'open' });
  const questions = [
    q(L('DALLAS-q17', 'DALLAS-LONG-CALLSIGN-ALPHA-SEVEN-q17'), ships[0].instance_id, ships[0].callsign, 'high', L('Merge #6931 before or after the cert run?', 'Merge #6931 before or after the cert run, given https://github.com/example-corporation/very-long-repository-name/pull/6931#issuecomment-2987654321 and the 47-minute queue?'), L('The cert run needs the label regex; #6931 changes it.', 'The cert run needs the label regex; #6931 changes it. Merging after avoids a re-run but the run is queued now — see /var/log/nostromo/flagbridge/cert-run-2026-09-06T19-28-00Z-extremely-long-file-name.log for the queue state.'), [
      { key: 1, label: L('before the cert run', 'before the cert run (rebase #6931 onto main first, then re-queue the certification run with the new label regex)'), effect: L('one re-run avoided', 'one re-run avoided; the queued run is cancelled and re-queued behind the two runs already in flight'), recommended: true },
      { key: 2, label: 'after the cert run', effect: 'one extra run' },
    ], 38),
    q('KANE-q9', ships[1].instance_id, 'KANE', 'routine', 'Which of the two flaky tests should be quarantined first?', 'Both fail ~1 in 5 runs; neither blocks the PR gate today.', [], 12),
  ];
  const detail = {};
  for (const s of ships) {
    const panes = s.crew ? [0, 1, 2].slice(0, s.crew).map((k) => ({ id: `p-${k}`, label: L(k ? `w${k}` : 'xo', k ? `worker-${k}-sampleproject-clone-long-label` : 'controller-xo'), role: k ? 'worker' : 'controller', topic: L(k ? 'building the PR' : 'orchestrating', 'building the flagbridge console P2 registration screen and the label-overrun sweep across every tier'), model: L('Opus 4.8', 'Claude Fable 5.1 (1M context) xhigh effort'), ready: true, connected: true, paused: false, headless: k > 0, cols: 120, rows: 30, console_active_by: 'flag@reviewnode' })) : [];
    detail[s.instance_id] = {
      ...s,
      scope: 'control',
      crew_panes: panes,
      summary: s.plan ? { generated_at: new Date(now - 6000).toISOString(), plan: { ...s.plan, master_plan_sha: '8975d64abc', dod: s.dod, steps: s.steps } } : null,
      activity: [0, 1, 2, 3].map((k) => ({ pane: panes[k % Math.max(1, panes.length)] ? panes[k % panes.length].label : 'xo', text: L(`step ${k} done`, `step ${k} done — https://github.com/example-corporation/very-long-repository-name/pull/${6900 + k} merged as 5089b96f2e8a1c3d and redeployed to fleet-gateway-${k}.internal`) })),
      bus: [0, 1, 2].map((k) => ({ kind: L('git_push', 'milestone_reached'), from: s.callsign || 'unreported', to: k ? 'broadcast' : '', summary: L(`main←#${6930 + k}`, `nb1|src=${(s.callsign || 'x').toLowerCase()}|k=milestone|ttl=3600|m=stage-3 floor PASS on fleet-gateway-${k}.internal with 14/14 lanes green after the very long rebase`) })),
    };
  }
  // An UNREACHABLE ship, carrying the OP-15 contract the console renders from. Without this
  // the fixture cannot put the page into the state the "does the console say so?" property
  // names — the S2 shape. ASH is already dark; this is what the server sends about it.
  const ash = ships.find((x) => x.health === 'dark');
  if (ash) {
    ash.open_questions = null;
    ash.open_questions_known = false;
    ash.open_questions_last_known = 2;
    ash.inbox_state = 'unknown';
    ash.reachable = false;
    ash.stale = true;
  }
  const q2 = {
    open_badge: questions.length,
    open_badge_known: false,
    badge_state: 'partial',
    unknown: true,
    ships_total: ships.length,
    ships_unreadable: ash ? 1 : 0,
    unknown_ships: ash ? [ash.instance_id] : [],
    alerts: ash
      ? [{ severity: 'high', ship: ash.callsign || 'ASH', message: `${ash.callsign || 'ASH'} is UNREACHABLE and was last known to be holding 2 question(s).` }]
      : [],
    questions,
  };
  // The fixture states what it BUILT, so a check can tell its own input drying up from a real
  // render bug. Without this the non-vacuity guard blamed the renderer when the fixture stopped
  // producing an unreachable ship — measured, and the same misattribution silenceCheck had.
  return { fleet: { ships }, questions: q2, ships: detail, built: { unreachable: !!ash } };
}

/** Installed before app.js runs: /api/* → synthetic JSON (repeat polls return identical data,
 *  so the keyed reconcile leaves the DOM alone); the pane WS is stubbed shut. */
function initScript(P) {
  // --termcols: the persisted column choice (settings.mjs reads this key) before app.js boots
  if (P.termCols) {
    try {
      const k = 'nostromo-flag-settings';
      const cur = JSON.parse(localStorage.getItem(k) || '{}');
      cur.console = { ...(cur.console || {}), termCols: P.termCols };
      localStorage.setItem(k, JSON.stringify(cur));
    } catch (_) {
      /* storage unavailable */
    }
  }
  if (P.live) {
    window.__auditInstalled = true;
    return; // a LIVE console: no override, no stubbed sockets — the real thing
  }
  const real = window.fetch.bind(window);
  const json = (obj, status = 200) => Promise.resolve(new Response(JSON.stringify(obj), { status, headers: { 'content-type': 'application/json' } }));
  window.fetch = (url, opts) => {
    const u = String(url);
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (/^\/api\/questions\/[^/]+\/answer$/.test(u)) return json({ ok: true }); // the answer flow succeeds → ANSWERED · <text> renders
    const m = u.match(/^\/api\/ships\/([^/?]+)$/);
    if (m) {
      const d = P.ships[decodeURIComponent(m[1])];
      return d ? json(d) : json({ ok: false, status: 404, error: 'no such ship' }, 404);
    }
    if (u.startsWith('/api/')) return json({ ok: false, status: 404, error: 'stubbed' }, 404);
    return real(url, opts);
  };
  class DeadWs {
    constructor() {
      setTimeout(() => this.onerror && this.onerror(new Event('error')), 0);
    }
    close() {}
  }
  window.WebSocket = DeadWs;
  window.__auditInstalled = true;
}

/** The in-page measurement. Returns [{kind, sel, text, detail}]. */
function measure(ctx) {
  const out = [];
  const iw = window.innerWidth;
  const cs = (el) => getComputedStyle(el);
  const skip = (el) => el.closest('.xterm, #shipterm, script, style') || el.tagName === 'SCRIPT' || el.tagName === 'STYLE';
  const visible = (el) => el.getClientRects().length > 0 && cs(el).display !== 'none' && cs(el).visibility !== 'hidden';
  const selOf = (el) => {
    const parts = [];
    let e = el;
    for (let i = 0; e && e !== document.body && i < 4; i++, e = e.parentElement) {
      const cls = String(e.className || '')
        .split(/\s+/)
        .filter((c) => c && !/^(sel|online|stale|dark|high|live|connecting|p[1-4]|ok|warn|crit|routine|none|flight|done|needs|running|answered|unid)$/.test(c))
        .slice(0, 2)
        .join('.');
      parts.unshift(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + (cls ? '.' + cls : ''));
    }
    return parts.join(' > ');
  };
  const textOf = (el) => (el.value != null && el.tagName !== 'BUTTON' ? el.value || el.placeholder || '' : el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 48);
  const textBearing = (el) => ['INPUT', 'BUTTON', 'SELECT', 'CODE', 'A'].includes(el.tagName) || Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
  const FRAMES = '.panel, .ship, .qcard, .cmdbar, #lcars-rail, #lcars-foot, .crew, .chip, .lc-pill, .qopt, .modal-dialog, .wall-empty, .feed, .field, .step, main.workspace';
  const sw = document.documentElement.scrollWidth;
  if (sw > iw + 1) out.push({ kind: 'hscroll', sel: 'html', text: '', detail: `scrollWidth=${sw} innerWidth=${iw}` });
  // Mobile emulation EXPANDS the layout viewport to the content's min-width instead of scrolling
  // (the page renders zoomed-out) — innerWidth > the requested width is the same defect.
  if (iw > ctx.width + 1) out.push({ kind: 'hscroll', sel: 'html', text: '', detail: `layout viewport expanded to ${iw}px for a ${ctx.width}px device (content min-width too wide)` });
  const textExtent = (el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    const rr = range.getBoundingClientRect();
    range.detach && range.detach();
    return rr;
  };
  let scanned = 0;
  for (const el of document.body.querySelectorAll('*')) {
    if (skip(el) || !visible(el)) continue;
    scanned++;
    const st = cs(el);
    const r = el.getBoundingClientRect();
    if (r.width === 0 && r.height === 0) continue;
    const exemptX = el.hasAttribute('data-scroll') || el.closest('[data-scroll]');
    // a DESIGNED scroller (the docking command) must not actually be scrolling — if it is, the
    // command is cut off behind a scrollbar the operator may not see (review-measured at 901–1540px)
    // (data-scroll="term" — a terminal tile — may legitimately scroll when the operator picks more
    // columns than its pty fits at the 5px minimum font; that is the designed fallback, not a cut)
    if (el.getAttribute('data-scroll') === 'x' && el.scrollWidth > el.clientWidth + 1) out.push({ kind: 'clipped', sel: selOf(el), text: textOf(el), detail: `designed scroller is scrolling: ${el.scrollWidth}>${el.clientWidth}px (the text is cut off)` });
    const ox = st.overflowX;
    const oy = st.overflowY;
    const clipX = (ox === 'hidden' || ox === 'clip') && el.scrollWidth > el.clientWidth + 1;
    const clipY = (oy === 'hidden' || oy === 'clip') && el.scrollHeight > el.clientHeight + 1 && el.clientHeight > 0;
    if (clipX && !exemptX) {
      const ell = st.textOverflow === 'ellipsis';
      if (ell && !el.getAttribute('title')) out.push({ kind: 'noTitle', sel: selOf(el), text: textOf(el), detail: `ellipsis truncating ${el.scrollWidth}>${el.clientWidth}px with no title` });
      else if (!ell) out.push({ kind: 'clipped', sel: selOf(el), text: textOf(el), detail: `overflow-x:${ox} scrollWidth=${el.scrollWidth} clientWidth=${el.clientWidth}` });
    }
    if (clipY && !/^(auto|scroll)$/.test(oy)) {
      // a line-clamp is designed clipping only when it carries a title
      const clamp = st.webkitLineClamp && st.webkitLineClamp !== 'none';
      if (!(clamp && el.getAttribute('title'))) out.push({ kind: 'clipped', sel: selOf(el), text: textOf(el), detail: `overflow-y:${oy} scrollHeight=${el.scrollHeight} clientHeight=${el.clientHeight}` });
    }
    if (!exemptX && (ox === 'auto' || ox === 'scroll') && el.scrollWidth > el.clientWidth + 1) out.push({ kind: 'xscroll', sel: selOf(el), text: textOf(el), detail: `undesigned horizontal scroller ${el.scrollWidth}>${el.clientWidth}px` });
    if (!textBearing(el) || exemptX) continue;
    if (r.right > iw + 1) out.push({ kind: 'offscreen', sel: selOf(el), text: textOf(el), detail: `right=${Math.round(r.right)} > innerWidth=${iw}` });
    const frame = el.parentElement && el.parentElement.closest(FRAMES);
    if (frame && frame !== el) {
      const fr = frame.getBoundingClientRect();
      const fst = cs(frame);
      const padR = parseFloat(fst.paddingRight) || 0;
      const padL = parseFloat(fst.paddingLeft) || 0;
      if (r.right > fr.right - padR + 1.5 || r.left < fr.left + padL - 1.5) out.push({ kind: 'spill', sel: selOf(el), text: textOf(el), detail: `box ${Math.round(r.left)}–${Math.round(r.right)} vs frame ${selOf(frame).split(' > ').pop()} content ${Math.round(fr.left + padL)}–${Math.round(fr.right - padR)}` });
    }
    // text wider than its own box with overflow visible = it visibly runs out of its box
    if (st.overflowX === 'visible' && el.scrollWidth > el.clientWidth + 1 && el.clientWidth > 0 && st.display !== 'inline') out.push({ kind: 'overrun', sel: selOf(el), text: textOf(el), detail: `content ${el.scrollWidth}px in a ${el.clientWidth}px box (overflow visible)` });
    // the glyph extent itself (a Range) — catches text that escapes LEFT (right-aligned pills) or
    // vertically, which scrollWidth never reports.
    if (st.overflowX === 'visible' && st.display !== 'inline' && !['INPUT', 'SELECT'].includes(el.tagName)) {
      const tr = textExtent(el);
      if (tr.width > 0 && (tr.left < r.left - 1.5 || tr.right > r.right + 1.5)) out.push({ kind: 'overrun', sel: selOf(el), text: textOf(el), detail: `glyphs ${Math.round(tr.left)}–${Math.round(tr.right)} escape the box ${Math.round(r.left)}–${Math.round(r.right)}` });
    }
  }
  // non-vacuity: the walk must have examined a real page (hundreds of visible elements)
  out.scanned = scanned;
  return { scanned, findings: out };
}

/** Answer flow: type a long unbreakable token into the FIRST free-text (legacy) card and press
 *  Answer so its `ANSWERED · <text>` state is on the page for the measure pass (the review found
 *  `.qstate` un-wrapped and the fixtures never rendering an answered card). Idempotent: skips when
 *  the card is already answered. Returns findings [{kind:'answer', …}] if the flip did not happen. */
async function answerCheck() {
  const out = [];
  const card = [...document.querySelectorAll('#qlist .qcard')].find((c) => c.querySelector('.qfree:not([hidden])') && c.querySelector('button[data-id]'));
  if (!card) return out; // already answered on this tab, or no free-text card in this state
  const free = card.querySelector('.qfree');
  free.value = 'sha256:0000000000000000000000000000000000000000000000000000000000000000-and-a-very-long-unbreakable-answer-token';
  free.dispatchEvent(new Event('input', { bubbles: true }));
  card.querySelector('button[data-id]').click();
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (card.querySelector('.qstate')) break;
    await new Promise((r) => setTimeout(r, 50));
  }
  if (!card.querySelector('.qstate')) out.push({ kind: 'answer', sel: 'article.qcard', text: card.dataset.id || '', detail: 'the free-text answer did not flip the card to ANSWERED within 3 s' });
  return out;
}

/** Rail-nav behaviour (operator bug 2026-09-06): under LCARS every pill click must visibly
 *  register — `.sel` + aria-current move to the pill, the target section gets `.reveal` and
 *  focus — and, when the page (or the lcars main pane) can scroll, the target lands at the top.
 *  Under crt the rail is hidden by design. Reduced motion is emulated by the runner so the
 *  scroll is instant. Returns findings [{kind:'rail', sel, text, detail}]. */
// DOES THE CONSOLE ACTUALLY SAY SO? — asserted on the SCREEN, not on the payload.
//
// bin/flagbridge-inbox-oracle.mjs's B6_unreachable_alerts claims "the console says loudly when
// it cannot poll a ship" and tests it like this (line 661-662):
//
//   const body = JSON.stringify(q.json||{}) + JSON.stringify(fleet.json||{});
//   const loud = /unreachable|link[_ -]?lost|unknown|stale|cannot|degraded|dark/i.test(body);
//
// That is a substring test over the whole concatenated payload, so a FIELD NAME satisfies it.
// Measured against a fully healthy fleet — nothing unreachable, nothing stale, nothing dark —
// it matches on `"unknown": false` and reports PASS. The OP-15 contract guarantees that key is
// always present, so the check can no longer fail at all. It also never looks at the screen,
// which is where "says loudly" would have to happen.
//
// This asserts the property where it lives: with an unreachable ship in the fleet, the console
// must SHOW it — an alert, an honest badge, and a heading that does not claim a confident count.
function unreachableCheck(ctx) {
  const out = [];
  const bad = (detail, sel = '#questionsview') => out.push({ kind: 'unreachable-ux', sel, text: '', detail });
  const txt = (el) => (el ? (el.textContent || '').trim() : '');
  const dark = [...document.querySelectorAll('.ship')].filter((c) => /LINK LOST|UNPAIRED|DARK/i.test(txt(c)));
  // NON-VACUITY: this can only speak if the fixture actually produced an unreachable ship.
  if (!(ctx.built && ctx.built.unreachable)) { bad('FIXTURE DRIFT, not a render bug: the fixture built no unreachable ship, so this run could not test whether the console says so'); return out; }
  if (!dark.length) { bad('the fixture built an unreachable ship but NO card on the wall reads as unreachable'); return out; }
  // 1. an alert is RENDERED (the server writes them for exactly this; they were discarded unread until #379)
  const alerts = [...document.querySelectorAll('#qalerts .qalert')];
  const alertsBox = document.getElementById('qalerts');
  if (!alerts.length) bad('a ship is unreachable and the inbox shows NO alert');
  else if (alertsBox && alertsBox.hidden) bad('the alert exists in the DOM but the container is hidden');
  else if (!/unreachable/i.test(alerts.map(txt).join(' '))) bad(`an alert renders but does not say what is wrong: "${txt(alerts[0]).slice(0, 80)}"`);
  // 2. the inbox heading does NOT state a confident count while a ship cannot be read
  const head = txt(document.querySelector('#questionsview .secthead, #questionsview h2, #inboxhead'));
  if (head && !/at least|unreadable|\?/i.test(head)) bad(`the inbox heading reads "${head}" — a confident count while ${dark.length} ship(s) cannot be read`);
  // 3. the unreachable ship's own card says its question count is unknown
  const badge = dark[0].querySelector('.qbadge.unknown');
  if (!badge) bad(`the unreachable ship's card shows no unknown-count badge (card reads "${txt(dark[0]).slice(0, 70)}")`);
  // 4. THE CONTROL. A ship that IS reachable must not be dressed as unreachable, or this
  //    passes on a console that shouts about everything — the mirror of a check that passes
  //    because a key name matched.
  const healthy = [...document.querySelectorAll('.ship')].filter((c) => !/LINK LOST|UNPAIRED|DARK/i.test(txt(c)));
  const wrong = healthy.filter((c) => c.querySelector('.qbadge.unknown') && !c.querySelector('.notrep'));
  if (!healthy.length) bad('no reachable ship in the fixture — the control could not run');
  if (wrong.length) bad(`${wrong.length} REACHABLE ship(s) carry an unknown-count badge — the console is crying wolf`);
  return out;
}

// A FAKE PANE SOCKET, so the headless-projection capability can be tested with actual bytes.
//
// The gate's fixture stubs `window.fetch` and NOTHING else — no WebSocket — so not one byte of
// pane output ever reaches a tile. Its S14_headless_readable check therefore asserts that
// headless NDJSON is projected readably while ZERO headless NDJSON exists: the `readable` half
// is satisfied by the `[init]` placeholder the viewer writes locally before any stream, and the
// `raw.length === 0` half is a claim about an empty universe. Both halves pass on no data.
//
// This installs a WebSocket answering /api/ships/:id/ws with the real frame shape
// ({t:'out', b64, seq}) carrying genuine stream-json rows, so the projection is exercised.
function installPaneSocket() {
  const NDJSON =
    [
      { type: 'system', subtype: 'init', session_id: 'sess-0123456789ab', model: 'Opus 4.8' },
      { type: 'assistant', message: { content: [{ type: 'text', text: 'rebasing onto main before the gate run' }] } },
      { type: 'assistant', message: { content: [{ type: 'tool_use', name: 'Bash' }] } },
      { type: 'result', subtype: 'success', is_error: false, result: 'gate 705/705' },
    ]
      .map((o) => JSON.stringify(o))
      .join('\n') + '\n';
  const Real = window.WebSocket;
  window.WebSocket = function (url) {
    const self = this;
    this.readyState = 1;
    this.close = () => { self.readyState = 3; };
    this.send = () => {};
    const u = String(url);
    if (!/\/api\/ships\/[^/]+\/ws/.test(u)) return new Real(url);
    // WHICH pane this socket is for decides WHICH bytes are correct. The fixture marks pane 0
    // (the XO) as a pty pane and the workers as headless, and a pty pane is SUPPOSED to print
    // its bytes verbatim. Feeding NDJSON to it produced a raw-JSON tile on the first run — a
    // real finding about the fixture, not the viewer, and the reason this decides per pane.
    const pane = decodeURIComponent((/[?&]pane=([^&]*)/.exec(u) || [, ''])[1]);
    const headless = pane !== 'p-0';
    const payload = headless ? NDJSON : 'xo $ cargo test --no-fail-fast\r\n705/705 checks pass\r\n';
    setTimeout(() => {
      if (typeof self.onopen === 'function') self.onopen({});
      // btoa is latin1-only; a stream-json line is ASCII, which is the case under test.
      if (typeof self.onmessage === 'function') self.onmessage({ data: JSON.stringify({ t: 'out', b64: btoa(payload), seq: 1 }) });
    }, 40);
  };
  window.WebSocket.OPEN = 1;
  window.__paneSocketInstalled = true;
}

// S14 HEADLESS PROJECTION — asserted against bytes that actually arrived.
//
// The capability: a headless (stream-json) pane's output is NDJSON, and the console must render
// it as readable lines rather than dumping raw JSON at the operator. Testing that without ever
// delivering a byte is the S2 shape — the fixture cannot produce the state the check names.
function headlessCheck(ctx) {
  const out = [];
  const bad = (detail, sel = '#shiptiles .tile') => out.push({ kind: 'headless', sel, text: '', detail });
  if (!window.__paneSocketInstalled) { bad('the pane-socket stub did not install — this run delivered no bytes and could assert nothing'); return out; }
  const tiles = [...document.querySelectorAll('#shiptiles .tile')];
  if (!tiles.length) { bad('no tiles rendered — drill-in absent, nothing to assert'); return out; }
  const textOf = (t) => { const r = t.querySelector('.xterm-rows'); return r ? r.textContent : ''; };
  // NON-VACUITY: the projection can only be judged if bytes landed. The `[init]` line the viewer
  // writes locally does NOT count — it is exactly what makes a byte-free fixture look green.
  const withStream = tiles.filter((t) => /(^|\s)(\u25b8|\u2699|\u21b3)/.test(textOf(t)));
  // only HEADLESS tiles are judged for raw JSON: a pty tile printing its bytes verbatim is
  // correct behaviour, and conflating the two is how a fixture bug reads as a viewer bug.
  const headlessTiles = tiles.filter((t) => (t.dataset.pane || '') !== 'p-0');
  const rawJson = headlessTiles.filter((t) => /\{"type"\s*:\s*"(assistant|user|result|system)"/.test(textOf(t)));
  if (rawJson.length) { bad(`${rawJson.length} tile(s) show RAW NDJSON — the headless projection is not running: ${textOf(rawJson[0]).slice(0, 90)}`); return out; }
  if (!withStream.length) {
    const initOnly = tiles.filter((t) => /\[init\]/.test(textOf(t))).length;
    bad(`no tile shows a PROJECTED line after real NDJSON was delivered; ${initOnly}/${tiles.length} show only the local [init] placeholder — which is what a byte-free fixture passes on`);
    return out;
  }
  const joined = tiles.map(textOf).join(' ');
  if (!/rebasing onto main/.test(joined)) bad('the projected line lost the assistant text it was supposed to carry');
  if (!/\u2699\s*Bash/.test(joined)) bad('a tool_use event did not project to a tool line');
  return out;
}

// EVERY CAPABILITY MUST BE ON SCREEN, not merely in the DOM.
//
// Measured 2026-09-07 against bin/flagbridge-gate.mjs: it defines
//   const vis = (el) => !!el && el.getClientRects().length > 0;   (line 853)
// and calls it ZERO times. So all 14 superset matchers and all 8 fidelity matchers assert on
// elements without ever asking whether they are visible. Proven with a one-line mutation —
// `.clients-bar{display:none}` makes the connected-clients bar invisible to the operator, and
// the gate still reports 705/705, superset 14/14 PRESENT, with S11 describing in detail the
// boxes nobody can see. One CSS line defeats every structural check at once.
//
// This is the fourth shape, and the widest: not "the wrong content" but "content the operator
// cannot see". It is cheap to close — the helper the gate needs already exists there, unused.
//
// NOTE — the question-card region (.qcard/.qopts/.qact) is deliberately NOT covered here.
// cso-w1 is mid-round in exactly that CSS; asserting on it from this side would put two
// workers in the same rules. It should be added once that work lands.
function visibilityCheck(ctx) {
  const out = [];
  const bad = (sel, detail) => out.push({ kind: 'invisible', sel, text: '', detail });
  // (capability, selector) — the elements the console's own parity claims rest on.
  // Some capabilities are DELIBERATELY absent on a tier. That is design, not a defect — but a
  // muted expectation is an unfalsifiable one, so each is stated with its rule and checked in
  // BOTH directions: hidden where it should not be is a finding, and VISIBLE where it should
  // be hidden is also a finding (the responsive rule has regressed).
  //
  // Worth recording separately: the gate runs OP-13 superset parity at [1680, 390] and reports
  // sup_S1_cols PRESENT at 390, where this control does not exist for the user at all. Its
  // matcher reads [data-cols] attributes, which are in the DOM either way.
  const HIDDEN_BY_DESIGN = {
    '.cols-ctl': { below: 700, rule: '@media (max-width:700px){.shipbar .cols-ctl{display:none}} — a phone gets one column anyway' },
  };
  const CAPS = [
    ['S1 cols', '.cols-ctl'],
    ['S2 tiles', '#shiptiles'],
    ['S4 pause', '#pause'],
    ['S6 zoom', '#shipzoom'],
    ['S7 fit width', '#fitw'],
    ['S9 switcher', '#switcher'],
    ['S11 clients bar', '.clients-bar#clients'],
    ['S12 link LED', '#shipdot'],
    ['S13 bus meter', '#drillcascade .barmeter'],
    ['fleet wall', '#wall'],
    ['ship card', '.ship'],
    ['card link badge', '.ship .linkb'],
    ['sweep pills', '.cmdbar .sw-pill'],
    ['footer online', '#lcars-foot .online'],
  ];
  const seen = (el) => el && el.getClientRects().length > 0;
  const sized = (el) => { const r = el.getBoundingClientRect(); return r.width >= 1 && r.height >= 1; };
  let matched = 0;
  for (const [cap, sel] of CAPS) {
    const el = document.querySelector(sel);
    if (!el) continue;            // absent is the SUPERSET check's business, not this one
    matched += 1;
    const cs = getComputedStyle(el);
    const design = HIDDEN_BY_DESIGN[sel];
    const expectHidden = !!design && ctx.width < design.below;
    if (expectHidden) {
      if (seen(el)) bad(sel, `${cap}: VISIBLE at ${ctx.width}px where it is meant to be hidden — ${design.rule}`);
      continue;
    }
    if (!seen(el)) bad(sel, `${cap}: in the DOM but NOT RENDERED (display:${cs.display}) — a structural check would certify it`);
    else if (!sized(el)) bad(sel, `${cap}: rendered at zero size (${Math.round(el.getBoundingClientRect().width)}x${Math.round(el.getBoundingClientRect().height)})`);
    else if (cs.visibility === 'hidden' || Number(cs.opacity) === 0) bad(sel, `${cap}: visibility:${cs.visibility} opacity:${cs.opacity} — occupies space, shows nothing`);
  }
  // Non-vacuity. This check can only speak about selectors that MATCHED; if the markup is
  // renamed out from under it, it must say so rather than report a clean sweep of nothing.
  if (matched < 8) bad('(fixture)', `only ${matched}/${CAPS.length} capability selectors matched — this run could not assess visibility (markup renamed?)`);
  return out;
}

// THE SILENT-SHIP CLOCK — a DOM assertion, deliberately not a source grep.
//
// #395 established that a grep-level test cannot see a gutted renderer: a string inside dead
// code greps identically to one inside live code. So the ONE oracle that can prove the wall
// actually shows this reads the rendered page. If the field arrives and the renderer ignores
// it, every `.silent` element disappears and this fails.
function silenceCheck(ctx) {
  const out = [];
  const card = (iid) => document.querySelector(`.ship[data-ship="${iid}"]`);
  const clock = (iid) => { const c = card(iid); return c ? c.querySelector('.linkb .silent') : null; };
  const seen = (el) => (el ? el.textContent.trim() : null);
  const colour = (el) => (el ? getComputedStyle(el).color : null);
  const bad = (detail, sel = '.linkb .silent') => out.push({ kind: 'silence', sel, text: '', detail });

  const NEW = 'iid-silent-new-0006', OLD = 'iid-silent-old-0007', UNK = 'iid-silent-unk-0008';
  // non-vacuity FIRST: a check whose fixture never rendered proves nothing, and reporting
  // "clean" over a page that has no silent ships on it is the failure this guards against.
  const cards = [NEW, OLD, UNK].filter((i) => card(i));
  if (cards.length !== 3) {
    bad(`fixture did not render: only ${cards.length}/3 silent ships on the wall — this run measured nothing`);
    return out;
  }
  // Distinguish "the renderer ignores the field" from "the fixture stopped producing silent
  // ships" — a guard that misreports its own cause sends the next reader down the wrong path.
  // `.notrep` renders only for a ship the console has no report from, so it identifies which.
  const silentByFixture = [NEW, OLD, UNK].filter((i) => card(i).querySelector('.notrep'));
  if (silentByFixture.length !== 3) {
    bad(`FIXTURE DRIFT, not a render bug: only ${silentByFixture.length}/3 fixture ships are unreported — this run could not test the clock`);
    return out;
  }
  const eNew = clock(NEW), eOld = clock(OLD), eUnk = clock(UNK);
  if (!eNew || !eOld || !eUnk) {
    bad(`the wall IGNORES dock_age_ms: only ${[eNew, eOld, eUnk].filter(Boolean).length}/3 unreported ships render a clock`);
    return out;
  }
  // the defect, stated as an assertion: thirty seconds and six hours must not look the same
  if (seen(eNew) === seen(eOld)) bad(`30s and 6h render IDENTICALLY ("${seen(eNew)}") — the exact state this closes`);
  if (colour(eNew) === colour(eOld)) bad(`30s and 6h share a colour (${colour(eOld)}) — a duration alone is easy to skim past`);
  if (!eOld.classList.contains('crit')) bad(`a 6h silent ship is not marked critical (classes: ${eOld.className})`);
  if (!eNew.classList.contains('new')) bad(`a 30s silent ship is not marked new (classes: ${eNew.className})`);
  if (!seen(eUnk) || eUnk.classList.contains('new')) bad(`an UNKNOWN dock age renders as "${seen(eUnk)}" / ${eUnk.className} — unknown must not read as harmless`);
  // it must not be dressed as a freshness claim about data the ship never sent
  for (const [id, el] of [[NEW, eNew], [OLD, eOld], [UNK, eUnk]]) {
    if (/fresh/i.test(seen(el) || '')) bad(`${id} calls its silence "fresh" — that word means summary_age_ms on this card`);
  }
  // THE CONTROL. Without it this passes on a renderer that badges every ship silent.
  // Key on the REAL marker, not an id prefix. The stress fleet contains a genuinely
  // unreported ship (callsign '', crew 0) whose id does not start with iid-silent-, and the
  // prefix version flagged it as a false positive on the first full run — the control was
  // wrong, not the renderer.
  const reporting = [...document.querySelectorAll('.ship')].filter((c) => !c.querySelector('.notrep'));
  const wrong = reporting.filter((c) => c.querySelector('.linkb .silent'));
  if (!reporting.length) bad('no reporting ships in the fixture — the control could not run');
  if (wrong.length) bad(`${wrong.length} ship(s) that DID report also show a silent clock: ${wrong.slice(0, 3).map((c) => c.dataset.ship).join(', ')}`);
  return out;
}

async function railCheck(ctx) {
  const out = [];
  const cs = (el) => getComputedStyle(el);
  const rail = document.getElementById('lcars-rail');
  const visible = (el) => !!el && el.getClientRects().length > 0 && cs(el).display !== 'none';
  if (ctx.theme !== 'lcars') {
    if (visible(rail)) out.push({ kind: 'rail', sel: 'nav#lcars-rail', text: '', detail: 'rail visible under a non-LCARS theme' });
    return out;
  }
  if (!visible(rail)) {
    out.push({ kind: 'rail', sel: 'nav#lcars-rail', text: '', detail: 'rail not visible under lcars' });
    return out;
  }
  const pills = [...document.querySelectorAll('#lcars-rail a.lc-pill')];
  if (pills.length !== 4) out.push({ kind: 'rail', sel: 'nav#lcars-rail', text: '', detail: `${pills.length} nav pills (expected 4)` });
  const main = document.querySelector('main.workspace');
  const scroller = () => {
    const se = document.scrollingElement;
    if (main && cs(main).overflowY === 'auto' && main.scrollHeight > main.clientHeight + 1) return main;
    if (se.scrollHeight > se.clientHeight + 1) return se;
    return null;
  };
  const settle = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(() => setTimeout(r, 60))));
  for (const p of pills) {
    const hash = p.getAttribute('href');
    const t = document.querySelector(hash);
    const sc = scroller();
    const before = sc ? sc.scrollTop : 0;
    p.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
    await settle();
    const label = p.textContent.replace(/\s+/g, ' ').trim();
    if (!p.classList.contains('sel') || p.getAttribute('aria-current') !== 'true') out.push({ kind: 'rail', sel: `a.lc-pill[href="${hash}"]`, text: label, detail: 'click did not set .sel + aria-current on the pill' });
    const others = pills.filter((q) => q !== p && q.classList.contains('sel'));
    if (others.length) out.push({ kind: 'rail', sel: `a.lc-pill[href="${hash}"]`, text: label, detail: `${others.length} other pill(s) still .sel` });
    if (!t) {
      out.push({ kind: 'rail', sel: `a.lc-pill[href="${hash}"]`, text: label, detail: 'target section missing' });
      continue;
    }
    if (!t.classList.contains('reveal')) out.push({ kind: 'rail', sel: hash, text: label, detail: 'target did not get the .reveal outline' });
    if (document.activeElement !== t) out.push({ kind: 'rail', sel: hash, text: label, detail: `target not focused (activeElement=${document.activeElement && document.activeElement.tagName})` });
    if (sc) {
      const top = t.getBoundingClientRect().top - (sc === main ? main.getBoundingClientRect().top : 0);
      const atTop = Math.abs(top) <= 12;
      const maxScroll = sc.scrollHeight - sc.clientHeight;
      const pinned = sc.scrollTop >= maxScroll - 2; // the section is near the end: it cannot reach the top
      if (!atTop && !pinned) out.push({ kind: 'rail', sel: hash, text: label, detail: `scrollable (${sc === main ? 'main.workspace' : 'page'}) but the target is ${Math.round(top)}px from the top (scrollTop ${before}→${sc.scrollTop})` });
    }
    if (location.hash !== hash) out.push({ kind: 'rail', sel: hash, text: label, detail: `location.hash is ${location.hash || '(empty)'}` });
  }
  // hash sync: a fresh load at #dockview must highlight DOCK without a click
  history.replaceState(null, '', '#questionsview');
  window.dispatchEvent(new HashChangeEvent('hashchange'));
  await settle();
  const inbox = document.querySelector('#lcars-rail a.lc-pill[href="#questionsview"]');
  if (!inbox || !inbox.classList.contains('sel')) out.push({ kind: 'rail', sel: 'a.lc-pill[href="#questionsview"]', text: 'INBOX', detail: 'hashchange to #questionsview did not select INBOX' });
  history.replaceState(null, '', ' ');
  return out;
}

// ------------------------------------------------------------------ run
async function main() {
  const chrome = findChrome();
  if (!chrome) {
    console.error('overflow-audit: no Chrome found (set FLAGBRIDGE_GATE_CHROME)');
    process.exit(2);
  }
  mkdirSync(OUT, { recursive: true });
  const httpPort = await freePort();
  const srv = await serveViewer(httpPort);
  const cdpPort = await freePort();
  const udd = mkdtempSync(join(tmpdir(), 'w4-overflow-'));
  let launched;
  try {
    launched = await launchChrome(chrome, cdpPort, udd);
  } catch {
    launched = await launchChrome(chrome, cdpPort, udd, ['--no-sandbox']);
  }
  const cleanup = () => {
    try {
      launched.child.kill('SIGTERM');
    } catch {
      /* ignore */
    }
    try {
      srv.close();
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
  const all = [];
  const shots = []; // every PNG written, recorded so findings.json can name its own artefacts
  try {
    const browser = await Cdp.connect(launched.version.webSocketDebuggerUrl);
    // --mockup / --live render ONE page (the mockup file, or the running console) — no synthetic
    // fleet; the "state" is whatever that page shows
    const states = MOCKUP ? ['mockup'] : LIVE ? ['live'] : STATES;
    for (const state of states) {
      const F = MOCKUP || LIVE ? null : fleets(state);
      const P = MOCKUP ? { termCols: TERMCOLS } : LIVE ? { live: true, termCols: TERMCOLS } : { ...F, termCols: TERMCOLS };
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId: S } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      await browser.send('Page.enable', {}, S);
      await browser.send('Runtime.enable', {}, S);
      // Surface page errors: a tool that only times out tells you nothing about WHY.
      browser.on(S, 'Runtime.exceptionThrown', (p) => {
        const d = (p && p.exceptionDetails) || {};
        const msg = (d.exception && (d.exception.description || d.exception.value)) || d.text || 'exception';
        console.log(`  !! page exception: ${String(msg).split('\n')[0].slice(0, 200)}`);
      });
      browser.on(S, 'Runtime.consoleAPICalled', (p) => {
        if (!p || p.type !== 'error') return;
        console.log(`  !! console.error: ${(p.args || []).map((a) => a.description || a.value).join(' ').slice(0, 200)}`);
      });
      if (!MOCKUP) await browser.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(P)})` }, S);
      if (!MOCKUP) await browser.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${installPaneSocket.toString()})()` }, S);
      await browser.send('Emulation.setDeviceMetricsOverride', { width: 1680, height: 1050, deviceScaleFactor: 1, mobile: false }, S);
      if (LIVE) {
        // log in INSIDE the browser (the cookie never leaves it); the password comes from the env
        const pw = process.env.FLAGBRIDGE_PASS || '';
        if (!pw) throw new Error('--live needs FLAGBRIDGE_PASS in the environment');
        await navigate(browser, S, `${LIVE.replace(/\/$/, '')}/login`);
        const ok = await evalIn(browser, S, `fetch('/login',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({password:${JSON.stringify(pw)}})}).then(r=>r.ok)`, true);
        if (ok !== true) throw new Error('--live: login refused');
        await navigate(browser, S, `${LIVE.replace(/\/$/, '')}/`);
      } else if (MOCKUP) {
        await navigate(browser, S, `http://127.0.0.1:${httpPort}${MOCKUP_PAGE}`);
      } else {
        await navigate(browser, S, `http://127.0.0.1:${httpPort}/`);
      }
      const ready = MOCKUP ? "!!document.querySelector('#wall')" : LIVE ? "!!document.querySelector('#wall .ship, #wall .wall-empty')" : state === 'empty' ? "!!document.querySelector('#wall .wall-empty')" : `document.querySelectorAll('#wall .ship').length===${P.fleet.ships.length} && document.querySelectorAll('#qlist .qcard').length===${P.questions.questions.length} && !!document.querySelector('#drillfeeds .feed')`;
      await waitFor(browser, S, MOCKUP ? ready : `!!window.__auditInstalled && (${ready})`, 15000, `${state}: first render`);
      if (LIVE) await sleep(2500); // let the live tiles connect + paint real pty output
      // answer the free-text card once per state so `ANSWERED · <long token>` is measured on every tier
      if (!MOCKUP && !LIVE && state !== 'empty') {
        const ans = await evalIn(browser, S, `(${answerCheck.toString()})()`, true);
        for (const f of ans) all.push({ ...f, tier: `*/*/${state}` });
        if (ans.length) console.log(`  ${state.padEnd(9)} answer-flow: ${ans.map((f) => f.detail).join('; ')}`);
      }
      for (const theme of THEMES) {
        await evalIn(browser, S, `document.documentElement.dataset.theme=${JSON.stringify(theme)}; true`);
        for (const width of WIDTHS) {
          const mobile = width === 390;
          await browser.send('Emulation.setDeviceMetricsOverride', { width, height: mobile ? 844 : 1050, deviceScaleFactor: 1, mobile }, S);
          await evalIn(browser, S, 'new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>setTimeout(r,80))))', true);
          if (EVAL) {
            // the measurement hook runs AT THIS TIER (after its settle), never at the initial render
            await sleep(EVAL_DELAY);
            const v = await evalIn(browser, S, `(async () => { const r = (${EVAL}); return JSON.stringify(await r); })()`, true);
            console.log(`  ${state.padEnd(9)} ${theme.padEnd(5)} ${String(width).padStart(4)}px eval → ${String(v).slice(0, 1200)}`);
          }
          if (MOCKUP) {
            // screenshots only — the mockup is the reference, not the thing under test
            const shot = await browser.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true }, S);
            writeFileSync(join(OUT, `${LABEL}-mockup-${theme}-${width}.png`), Buffer.from(shot.data, 'base64'));
            shots.push({ file: `${LABEL}-mockup-${theme}-${width}.png`, theme, width, state: 'mockup' });
            console.log(`  mockup    ${theme.padEnd(5)} ${String(width).padStart(4)}px  rendered`);
            continue;
          }
          const { scanned, findings } = await evalIn(browser, S, `(${measure.toString()})(${JSON.stringify({ width, theme, state })})`);
          // a "clean" verdict over a page that was not there is no verdict — fail loudly
          if (!(scanned >= 50)) throw new Error(`${theme}/${width}/${state}: only ${scanned} visible elements scanned — the page did not render (vacuous run)`);
          for (const f of findings) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          // rail-nav behaviour (clicks every pill; reduced motion emulated → instant scroll)
          await browser.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] }, S);
          const rail = await evalIn(browser, S, `(${railCheck.toString()})(${JSON.stringify({ width, theme, state })})`, true);
          await browser.send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: '' }] }, S);
          for (const f of rail) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          findings.push(...rail);
          // the silent-ship clock, asserted in the DOM (see silenceCheck)
          const vis = await evalIn(browser, S, `(${visibilityCheck.toString()})(${JSON.stringify({ width, theme, state })})`);
          for (const f of vis) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          findings.push(...vis);
          const unreach = await evalIn(browser, S, `(${unreachableCheck.toString()})(${JSON.stringify({ width, theme, state, built: (F && F.built) || {} })})`);
          for (const f of unreach) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          findings.push(...unreach);
          const headless = await evalIn(browser, S, `(${headlessCheck.toString()})(${JSON.stringify({ width, theme, state })})`);
          for (const f of headless) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          findings.push(...headless);
          const silence = await evalIn(browser, S, `(${silenceCheck.toString()})(${JSON.stringify({ width, theme, state })})`);
          for (const f of silence) all.push({ ...f, tier: `${theme}/${width}/${state}` });
          findings.push(...silence);
          // restore the scroll position so the screenshot shows the top of the page
          await evalIn(browser, S, "(document.querySelector('main.workspace')||{}).scrollTop=0; window.scrollTo(0,0); true");
          const shot = await browser.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: true }, S);
          writeFileSync(join(OUT, `${LABEL}-${state}-${theme}-${width}.png`), Buffer.from(shot.data, 'base64'));
          shots.push({ file: `${LABEL}-${state}-${theme}-${width}.png`, theme, width, state });
          console.log(`  ${state.padEnd(9)} ${theme.padEnd(5)} ${String(width).padStart(4)}px  ${findings.length ? findings.length + ' finding(s)' : 'clean'}  (${scanned} elements scanned)`);
        }
      }
      await browser.send('Target.closeTarget', { targetId });
    }
    browser.close();
  } finally {
    cleanup();
  }
  // dedupe by kind+sel+text, keep every tier
  const byKey = new Map();
  for (const f of all) {
    const k = `${f.kind}|${f.sel}|${f.text}`;
    if (!byKey.has(k)) byKey.set(k, { kind: f.kind, sel: f.sel, text: f.text, detail: f.detail, tiers: [] });
    byKey.get(k).tiers.push(f.tier);
  }
  const rows = [...byKey.values()].sort((a, b) => a.kind.localeCompare(b.kind) || b.tiers.length - a.tiers.length);
  const provenance = gitProvenance();
  if (provenance.dirty_files_unresolvable && provenance.dirty_files_unresolvable.length) {
    console.error(`overflow-audit: provenance is CORRUPT — ${provenance.dirty_files_unresolvable.length} claimed-dirty path(s) do not exist: ${provenance.dirty_files_unresolvable.join(', ')}`);
    process.exitCode = 1;
  }
  writeFileSync(
    join(OUT, 'findings.json'),
    JSON.stringify(
      {
        schema: 'flagbridge-render-audit/2',
        label: LABEL,
        // WHICH TREE these pixels show. Without this a render cannot prove anything about a PR.
        provenance,
        // the artefacts themselves, so a consumer does not have to guess the naming scheme
        renders: shots,
        widths: WIDTHS,
        themes: THEMES,
        states: STATES,
        total: all.length,
        unique: rows.length,
        findings: rows,
      },
      null,
      2,
    ),
  );
  const md = [`# overflow audit — ${LABEL}`, '', `${all.length} raw findings · ${rows.length} unique (kind · selector · text)`, '', '| kind | selector | text | detail (first) | tiers |', '|---|---|---|---|---|', ...rows.map((r) => `| ${r.kind} | \`${r.sel}\` | ${r.text.replace(/\|/g, '\\|')} | ${r.detail.replace(/\|/g, '\\|')} | ${r.tiers.length}: ${r.tiers.slice(0, 6).join(', ')}${r.tiers.length > 6 ? ' …' : ''} |`)];
  writeFileSync(join(OUT, 'findings.md'), md.join('\n') + '\n');
  console.log(`\noverflow-audit(${LABEL}): ${all.length} raw · ${rows.length} unique → ${join(OUT, 'findings.md')}`);
  // honour a provenance failure: a hard exit(0) here would have swallowed it, which is the
  // same class of defect as reading a gate's exit code without checking WHAT failed.
  process.exit(process.exitCode || 0);
}
main().catch((e) => {
  console.error('overflow-audit failed:', e.message || e);
  process.exit(1);
});
