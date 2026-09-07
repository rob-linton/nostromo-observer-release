#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// bin/flagbridge-gate.mjs — the Flag Bridge console multi-width UX gate (ux-spec §8) plus
// the OVERFLOW / CLIPPING detector — both codified from the controller's manual Chrome-MCP
// passes so they can never regress silently.
//
// Drives a console over raw Chrome DevTools Protocol — no puppeteer, no downloads, no
// global installs: Node >=22's built-in WebSocket + a local Chrome (`google-chrome` /
// `chromium` / the puppeteer cache). BY DEFAULT it spawns a console FROM THIS TREE, so a
// verdict is about the tree it was run in; set FLAGBRIDGE_GATE_URL to drive an existing
// console (e.g. the live one) instead. Either way `target_serves_current_tree` reports
// whether the target's served bytes match flagbridge/viewer, so a verdict can never
// silently describe a different build.
//
// CONSOLE: for each width {1680,1180,900,625,390(mobile)} × theme {lcars,crt} × state
// {empty,populated} it installs a deterministic fetch override (synthetic 6-ship /
// 2-question fleet + a ship detail so the drill-in renders; field names copied from the
// served app.js / server.rs), freezes the 2 s poll (stubbed setInterval), sets the theme,
// emulates the viewport, asserts the §8 checks AND runs the overflow detector.
// LOGIN: /login (no session) at the same widths × themes — the overflow detector plus the
// page's own fit checks (wordmark never clipped, password input + Show/Hide toggle fit,
// message region reserved).
//
// Overflow detector (per case, every visible element with a direct text node):
//   clipped              text wider than its box under overflow-x hidden/clip (no ellipsis),
//                        OR text reaching past the padding edge of the first CLIPPING block
//                        ancestor (an inline span cut by its block parent, a spilling <p>
//                        inside a card) — the ancestor case is what a bare scrollWidth
//                        check misses
//   ellipsized_no_title  same, but text-overflow: ellipsis and no title= (unrecoverable)
//   overrun              the element's CONTENT extent (border box, or left+scrollWidth when
//                        the text spills under overflow:visible) reaches >1.5px past any
//                        visible-overflow block ancestor up to the first clipper, past an
//                        auto/scroll ancestor (a nested scrollbar), or past the viewport
//   overlap              two siblings in the sweep row / rail intersect by >1.5px
//   rail_tight           a rail pill's text range is wider than the pill's inner width
//   sweep_rows           at ≤700 the sweep (.cmdbar / .sweep) is ≤ 2 rows (≤110px)
//   min_font             smallest computed font-size of visible text in main ≥12px at ≤700
//   selftest             a known-clipped probe injected before each scan MUST be detected
//                        (non-vacuity: a detector that never fires is not a detector)
// Each is reported BOTH as a tagged `check` (drives the exit code) AND in an additive
// `overflow{}` block per case in verdict.json (counts + the first 10 offenders with a short
// DOM path, text and rect). PNGs + verdict.json land in
// reports/orchestrator/flagbridge-gate-<date>/. Exit is non-zero on any failed check NOT
// tagged expected_red — and a tag that passes everywhere is itself a hard failure (remove it).
//
// Secrets: FLAGBRIDGE_PASS is read via `sudo -n cat` into a variable and posted to
// /login INSIDE the browser; neither the password nor the session cookie is ever
// printed, logged, or written to the verdict, and the variable is stripped from the
// Chrome child's environment. Known exposure: the DevTools port is a loopback TCP port
// with no auth for the life of the run, so another local uid on a shared box could attach
// to the logged-in target during the run window (a pipe transport would close this).
//
// Usage:  bin/flagbridge-gate.sh            (or: node bin/flagbridge-gate.mjs)
//   env FLAGBRIDGE_GATE_URL   (UNSET = spawn a console from this tree; set = drive that URL)
//       FLAGBRIDGE_BIN        (which binary to spawn; default this tree's debug/release build)
//       FLAGBRIDGE_ENV_FILE   (default /home/reviewer/.nostromo-flag-review/env; only read for an external URL)
//       FLAGBRIDGE_PASS       (skips the sudo read if set by the caller)
//       FLAGBRIDGE_GATE_CHROME (explicit browser binary)
//       FLAGBRIDGE_GATE_OUT   (override the output dir)

import { spawn, execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { artifactProvenance, releaseEmbedParity, runInboxOracle, spawnTreeConsole } from './flagbridge-inbox-oracle.mjs';
import { runDocOracle } from './flagbridge-doc-oracle.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = resolve(HERE, '..');
// THE TARGET. Every URL-driven group below (login, console layout, overflow, mockup
// fidelity, superset parity) judges OUR console against a source of truth that lives in
// THIS TREE — the UX spec, the LCARS mockup, bridge/viewer. None of them wants the
// deployed build. This used to default to https://127.0.0.1:8930, the LIVE PRODUCTION
// console, so a caller who forgot FLAGBRIDGE_GATE_URL measured whatever was last deployed
// and reported it as "current main" (on 2026-09-06 that was ~2.5 h and 8 PRs stale). The
// default is now a console spawned from this tree; the live URL is explicit opt-in.
const EXTERNAL_URL = (process.env.FLAGBRIDGE_GATE_URL || '').replace(/\/$/, '');
let BASE = EXTERNAL_URL; // resolved in main(): external if opted into, else the tree console
const ENV_FILE = process.env.FLAGBRIDGE_ENV_FILE || '/home/reviewer/.nostromo-flag-review/env';
const DATE = new Date().toISOString().slice(0, 10);
const OUT = process.env.FLAGBRIDGE_GATE_OUT || join(REPO, 'reports', 'orchestrator', `flagbridge-gate-${DATE}`);

const WIDTHS = [1680, 1180, 900, 625, 390];
const THEMES = ['lcars', 'crt'];
const STATES = ['empty', 'populated', 'unknown'];
const MAX_OFFENDERS = 10;

// MOCKUP FIDELITY — the operator's standing directive is "make production look like the
// mockup". This file IS the design source of truth; the gate parses it rather than encoding
// prose, so the design and the assertions can never drift apart.
//
// Two things the mockup annotates itself, which the checks honour:
//   - `P<n> target` comments mark what production must grow (e.g. "segmented DoD meter (P2
//     target; live = continuous .dodbar)") — these are exactly the fidelity assertions.
//   - `.mock` marks MOCKUP-ONLY controls ("mockup-only controls (theme / state)"): the
//     theme + state toggles. They are NOT production requirements — the mockup's own
//     `#themeToggle` title says "the live console switches theme in SETTINGS" — so the
//     sweep group requires the ONLINE and inbox-count pills but never a theme toggle.
//
// Non-vacuity: every group's matcher is first run against a PROBE built from the mockup's
// own markup and must MATCH there. A matcher that cannot recognise the design it was
// derived from is broken, and says so loudly instead of silently passing production.
const SUPERSET_WIDTHS = [1680, 390];
const MOCKUP = resolve(REPO, 'PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html');

// Tracked-but-tagged checks. A tag names a check that FAILS today for a KNOWN, scheduled
// reason and must not block the gate until that fix lands. Each entry is scoped to the
// theme(s) where the failure was MEASURED, so the same check regressing elsewhere is not
// masked; and a tag whose check passes in every applicable case is reported as a hard
// `tag_vacuous` failure so tags cannot rot. Never tag a check to hide a new regression.
// History: `dockpreview_hidden_display_none` (C1) and `inbox_in_first_viewport` (P1) were
// tagged until flagbridge #330 landed both fixes.
const EXPECTED_RED = [
  // (`min_font_12` — the `.wall-empty .copy` 11px cascade — was tagged here until the
  // console fix deployed on 2026-09-06; the vacuity guard flagged the stale tag and it was
  // removed the same day. The check enforces again.)
  // (`ovf_sweep_rows` — the CRT sweep wrapping to 3–4 rows (121–198px) at ≤700 — was tagged
  // until the console fix landed; measured at 88–89px against a 110px limit in all 8
  // applicable cases on main 9303c40, so the vacuity guard flagged it and it was removed.
  // The check enforces again at every width and theme.)
];
const isExpectedRed = (id, theme) => EXPECTED_RED.some((t) => t.id === id && t.themes.includes(theme));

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

/** A transient console outage (w4/w2 may `systemctl restart nostromo-flagbridge` mid-run):
 *  the run is retried once after 20 s instead of being called a failure. Only genuine
 *  network failures qualify (word-bounded — a CDP column number or a port must never match). */
class TransientError extends Error {}
const TRANSIENT_RE = /\b(ECONNREFUSED|ECONNRESET|ERR_CONNECTION_REFUSED|ERR_CONNECTION_RESET|ERR_EMPTY_RESPONSE|net::ERR_\w+)\b|\bHTTP (502|503)\b/;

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
  // Never let a caller-provided password reach the child's /proc/<pid>/environ.
  const env = { ...process.env };
  delete env.FLAGBRIDGE_PASS;
  const child = spawn(bin, args, { stdio: ['ignore', 'ignore', 'pipe'], env });
  let stderr = '';
  child.stderr.on('data', (d) => (stderr += d.toString()));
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
  throw new Error(`chrome did not expose DevTools on port ${port}\n${stderr.slice(-800)}`);
}

// ---------------------------------------------------------------------------------------
// 4. In-page scripts (stringified into Runtime/Page calls).
// ---------------------------------------------------------------------------------------

/** Synthetic fleet payloads — field names copied from the served app.js renderers:
 *  shipCardHtml reads instance_id/callsign/nickname/endpoint/login_host/health/xo/plan{name,
 *  state,loaded,summary}/dod{done,total}/steps{shipped,total}/crew/open_questions;
 *  questionCardHtml (via questions.mjs renderList) reads id/callsign/severity/question/
 *  context/options[{key,label,effect,recommended}]/asked_at/status. One ship carries a
 *  deliberately long mission title so the card's single-line `.mission` actually has
 *  something to truncate — the detector's subject set must not be vacuous by construction.
 *  The ship detail mirrors server.rs `ship_detail()` (identity/roster/summary/activity) so
 *  the drill-in renders and its crew rows, control bar and feeds get scanned too. */
function syntheticFleet(state) {
  const populated = state !== 'empty';
  // THE UNKNOWN-INBOX STATE. Until 2026-09-07 this fixture only ever emitted a KNOWN count
  // (`open_questions` on every ship, `open_badge` on the payload), so the gate never once
  // exercised the path the operator's incident actually took: a console that cannot read a
  // ship's inbox must say so, not print a confident number. Shapes below mirror
  // flagbridge/src/server.rs `questions_snapshot()` (:1645-1668) and the ship fields
  // app.js:242-244 reads — copied from the server, not invented, so the fixture cannot
  // drift into testing a payload the console will never see.
  const unknownState = state === 'unknown';
  if (!populated) return { fleet: { ships: [] }, questions: { open_badge: 0, open_badge_known: true, unknown: false, questions: [] }, ship: null };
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
    // CREW_TILES, the ship's own roster. `ship_card` has carried it since #477
    // (server.rs:1739 -> fleet::crew_tiles), and this fixture did not — so every check driven by
    // it was measuring a payload the console never actually receives. Caught by
    // check-simple-view.mjs, which asks for "all ships AND all agents" and found six ships and
    // zero agents: the console was right and the fixture was short. Shape copied from
    // fleet.rs CrewTiles { xo_pane_id, panes } and the PaneSummary the drill already serves.
    crew_tiles: {
      xo_pane_id: `p-${callsign.toLowerCase()}-ctl`,
      panes: [
        { pane_id: `p-${callsign.toLowerCase()}-ctl`, id: `p-${callsign.toLowerCase()}-ctl`, label: 'ctl', role: 'controller', ready: true, paused: false, connected: true, model: 'Opus 4.8', headless: false, topic: 'running /tick' },
        ...Array.from({ length: 1 + (i % 3) }, (_, k) => ({
          pane_id: `p-${callsign.toLowerCase()}-w${k + 1}`, id: `p-${callsign.toLowerCase()}-w${k + 1}`,
          label: `w${k + 1}`, role: 'worker', ready: true, paused: false, connected: true,
          model: k % 2 ? 'Sonnet 5' : 'Opus 4.8', headless: true, topic: `lane ${k + 1}`,
        })),
      ],
    },
    ...extra,
  });
  const ships = [
    ship(0, 'DALLAS', 'online', 'IN_FLIGHT'),
    ship(1, 'KANE', 'online', 'IN_FLIGHT'),
    ship(2, 'RIPLEY', 'degraded', 'IN_FLIGHT'),
    ship(3, 'LAMBERT', 'online', 'COMPLETE', {
      plan: { name: 'NOSTROMO Flag Bridge — fleet console, Docking Code, Fleet Inbox, XO rename, Flag XO (a long mission title)', state: 'COMPLETE', loaded: true, summary: 'Long titles must ellipsize recoverably.' },
    }),
    ship(4, 'ASH', 'dark', 'NONE', { plan: null, dod: null, steps: null }),
    ship(5, 'PARKER', 'online', 'NONE'),
  ];
  // In the unknown state two ships cannot be read: their count is NOT known, and one of
  // them carries a last-known figure so the card's "(last known N)" arm is exercised too.
  if (unknownState) {
    ships[2] = { ...ships[2], open_questions_known: false, inbox_state: 'unknown', open_questions_last_known: 3 };
    ships[4] = { ...ships[4], open_questions_known: false, inbox_state: 'unknown' };
  }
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
  const pane = (id, label, role, topic) => ({
    pane_id: id, id, label, role, ready: true, paused: false, user_active: false, connected: true,
    last_bus_ack_id: 0, bus_queue_len: 0, idle_for_secs: 12, topic, visible: true, model: 'Opus 4.8', headless: role === 'worker',
  });
  const shipDetail = {
    instance_id: 'iid-dallas-0', callsign: 'DALLAS', endpoint: '192.0.2.55:8920', nickname: 'DALLAS', login_host: 'operator0@reviewnode',
    health: 'online', xo: 'busy', scope: 'control',
    // S11 THE SHIP'S OWN CLIENT LIST (#394). Without these two fields the console falls
    // back to its APPROXIMATE bar ("Consoles · partial"), which is NOT the bridge-parity
    // capability — so a fixture that omits them tests the fallback and calls it parity.
    // Shape from server.rs:1598-1599 (`clients` / `console_client_id`) and the rows w4's
    // clients.test.mjs uses: two clients share an IP so the ×N grouping is exercised, and
    // `console_client_id` names one of them so exactly one group can be marked "(you)".
    clients: [
      { id: 1, ip: '192.0.2.105', since_ms: now - 9 * 60 * 1000 },
      { id: 2, ip: '192.0.2.105', since_ms: now - 4 * 60 * 1000 },
      { id: 3, ip: '192.0.2.65', since_ms: now - 90 * 1000 },
    ],
    console_client_id: 2,
    crew_panes: [
      pane('p-ctl', 'ctl', 'controller', 'running /tick'),
      pane('p-w1', 'w1', 'worker', 'S3.2b pairing routes — PR #239'),
      pane('p-w2', 'w2', 'worker', 'bridge TLS + console-auth'),
      pane('p-w3', 'w3', 'worker', 'term DOCKING panel + integration_test'),
    ],
    summary: {
      schema: 'nostromo.harness-summary/1', generated_at: new Date(now - 4 * 60 * 1000).toISOString(), generator: 'tick', instance_id: 'iid-dallas-0',
      plan: { loaded: true, dialect: 'v2', name: 'Program DALLAS', state: 'IN_FLIGHT', master_plan_sha: 'abc123def456', goal: 'One console over 8-10 harnesses.', dod: { total: 8, done: 3 }, steps: { total: 31, shipped: 12, in_progress: 3, not_started: 16 }, operator_gates: [], live_status_delta: 'Nothing blocking.', summary: 'The fleet is building the pairing stage.' },
      workers: [], attention: { operator_items: [], open_questions: [], escalations_1h: 0, intent_violated: 0, directives_open: 0, usage: { five_hour_pct: 41, weekly_pct: 63, resets_at: '' } }, recent: { merged_this_block: ['#239 pairing routes'] },
    },
    activity: [{ label: 'w1', seq: 1, text: 'cargo test green', ts: now - 60000 }],
    bus: [],
  };
  // The questions payload, mirroring server.rs questions_snapshot(). In the unknown state
  // `open_badge` stays a LOWER BOUND (2 received) while two ships are unreadable, so
  // `open_badge_known:false` / `unknown:true` are what make the badge honest.
  const qPayload = unknownState
    ? {
        open_badge: 2, open_badge_received: 2, open_badge_known: false, unknown: true,
        unreachable: 2, badge_state: 'unknown', ships_total: ships.length, ships_unreadable: 2,
        unknown_ships: ['iid-ripley-2', 'iid-ash-4'], alerts: [], pending_answers: [], questions,
      }
    : {
        open_badge: 2, open_badge_received: 2, open_badge_known: true, unknown: false,
        unreachable: 0, badge_state: 'live', ships_total: ships.length, ships_unreadable: 0,
        unknown_ships: [], alerts: [], pending_answers: [], questions,
      };
  return { fleet: { ships }, questions: qPayload, ship: shipDetail };
}

/** IN-PAGE: the console must render "cannot see" DIFFERENTLY from "none pending" — the
 *  operator's incident. Asserted as BOTH HALVES across two states, which is what makes it
 *  non-vacuous: a console that always printed a bare number fails the `unknown` half, and
 *  one that always printed the `N+?` form fails the `populated` half. No degenerate
 *  renderer satisfies both. Anchors: app.js:1609-1628 (badge) and :314-318 (card qbadge). */
function inboxUnknownScript(ctx) {
  const { state } = ctx;
  const out = [];
  const add = (id, pass, detail) => out.push({ id, pass: !!pass, detail: String(detail ?? '') });
  const count = document.getElementById('inboxcount');
  const pill = document.getElementById('inboxpill');
  const txt = count ? (count.textContent || '').trim() : '';
  const pillUnknown = !!pill && pill.classList.contains('unknown');
  const cardsUnknown = document.querySelectorAll('#wall .ship .qbadge.unknown').length;
  const cardsConfident = document.querySelectorAll('#wall .ship .qbadge:not(.unknown)').length;
  if (state === 'unknown') {
    add('inbox_unknown_badge_not_a_confident_number', /^\d+\+\?$/.test(txt), `#inboxcount="${txt}" (want the N+? form, never a bare count)`);
    add('inbox_unknown_pill_marked', pillUnknown && !!pill && !pill.hidden, `pill .unknown=${pillUnknown} hidden=${pill ? pill.hidden : 'no pill'}`);
    add('inbox_unknown_card_badge', cardsUnknown > 0, `${cardsUnknown} card(s) show "⚑ ?" for an unreadable inbox`);
    add('inbox_unknown_title_explains', !!pill && /unknown|unreadable/i.test(pill.getAttribute('title') || ''), `pill title="${(pill && pill.getAttribute('title')) || ''}"`);
  } else if (state === 'populated') {
    // The other half: when every ship IS readable the console must commit to a number.
    add('inbox_known_badge_is_a_number', /^\d+$/.test(txt), `#inboxcount="${txt}" (want a bare count when the total is known)`);
    add('inbox_known_pill_not_marked', !pillUnknown, `pill .unknown=${pillUnknown} (must be false when every ship is readable)`);
    add('inbox_known_no_unknown_cards', cardsUnknown === 0 && cardsConfident > 0, `${cardsUnknown} unknown card badge(s), ${cardsConfident} confident`);
  }
  return out;
}

/** Installed via Page.addScriptToEvaluateOnNewDocument BEFORE app.js runs: a fetch
 *  override for the polled endpoints (+ the ship detail) and a stubbed setInterval so the
 *  2 s poll never re-renders mid-assertion. The boot-time direct poll() still runs. */
function initScript(payloads) {
  const P = payloads;
  const realFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    const u = String(url);
    const json = (obj) =>
      Promise.resolve(new Response(JSON.stringify(obj), { status: 200, headers: { 'content-type': 'application/json' } }));
    if (u.startsWith('/api/fleet')) return json(P.fleet);
    if (u.startsWith('/api/questions') && !/\/answer/.test(u)) return json(P.questions);
    if (P.ship && /^\/api\/ships\/[^/?]+$/.test(u)) return json(P.ship);
    return realFetch(url, opts);
  };
  window.setInterval = () => 0; // freeze polls: deterministic DOM for the assertions
  window.__gateInstalled = true;
}

/** The §8 layout checks (console only), evaluated in-page. Returns [{id, pass, detail}]. */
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

  const sw = document.documentElement.scrollWidth;
  add('no_hscroll', sw === iw, `scrollWidth=${sw} innerWidth=${iw}`);

  // The Fleet Wall heading is the `.panel-h` band (OP-5.5 — the operator made it match the other
  // purple panel banners; the mockup's bare `.eyebrow` was removed by design, #473/#474). The check
  // still guards the real invariant: the heading must not be painted over by the command bar. It
  // reads `#fleetview .panel-h` (the current heading), falling back to a legacy `.eyebrow` if a tree
  // ever restores one.
  const wallHead = $('#fleetview .panel-h') || $('#fleetview .eyebrow');
  if (wallHead) {
    const r = wallHead.getBoundingClientRect();
    const hit = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    const overlap = hit.filter((el) => el.closest && el.closest('.cmdbar'));
    add('eyebrow_no_cmdbar_overlap', overlap.length === 0, overlap.length ? `${overlap.length} .cmdbar ancestor(s) at wall-heading centre` : 'clear');
  } else add('eyebrow_no_cmdbar_overlap', false, '#fleetview heading (.panel-h/.eyebrow) not found');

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
  } else {
    // Under a non-LCARS theme the rail is a fixed SHIP-NAV sidebar (HOME/SIMPLE/ships) by design
    // (index.html: `:root:not([data-theme="lcars"]) #lcars-rail{position:fixed…}`) — the mockup's
    // CRT skin keeps the rail too. So "hidden" was the wrong invariant; the real one is that the
    // rail must NOT DUPLICATE the command bar's SETTINGS/LOG OUT (which it did — each rendered
    // twice). `settings_once`/`logout_once` below assert the count; this asserts the rail itself
    // carries neither nav-duplicate pill under non-LCARS.
    const dupRailNav = ['#railsettings', '#raillogout'].map($).filter(visible).length;
    add('rail_no_dup_nav_under_crt', dupRailNav === 0, dupRailNav ? `${dupRailNav} duplicate nav pill(s) still in the rail under non-lcars` : 'rail carries ship nav only');
  }

  const settingsVis = ['#settingsbtn', '#railsettings'].map($).filter(visible).length;
  const logoutVis = ['#logout', '#raillogout'].map($).filter(visible).length;
  add('settings_once', settingsVis === 1, `${settingsVis} visible`);
  add('logout_once', logoutVis === 1, `${logoutVis} visible`);

  if (state === 'empty') {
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
    add('ships_rendered', $$('#wall .ship').length === 6, `${$$('#wall .ship').length} .ship`);
    add('questions_rendered', $$('#qlist .qcard').length === 2, `${$$('#qlist .qcard').length} .qcard`);
    if (width <= 1180) {
      // Two canonical single-column orders are valid at ≤1180 (ux-spec §3.2 + P1):
      // Wall→Inbox→Ship→Dock→Link, or Inbox→Wall→Ship→Dock→Link when the P1 rule
      // (`body.has-questions #questionsview{order:0}`, scoped to the narrow tier) applies.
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
    // Per-SUBSET non-vacuity. The old guard was `cards.length > 0` over the two sets COMBINED,
    // which the six wall ship cards satisfy on their own — so hiding every question card (a
    // collapsed inbox, a render that never populated) stopped this from measuring question-card
    // fit at all and it stayed green while covering half of what its name claims. `visible` is
    // load-bearing here, so assert the SIZE of each subset against what the fixture guarantees.
    const shipCards = $$('#wall .ship').filter(visible);
    const qCards = $$('#qlist .qcard').filter(visible);
    const cards = [...shipCards, ...qCards];
    const overflow = cards.filter((c) => {
      const r = c.getBoundingClientRect();
      const pw = c.parentElement ? c.parentElement.clientWidth : iw;
      return r.width > pw + 1 || r.right > iw + 1;
    }).length;
    const subjectsOk = shipCards.length === 6 && qCards.length === 2;
    add(
      'cards_fit_column',
      subjectsOk && overflow === 0,
      `${shipCards.length}/6 ship + ${qCards.length}/2 question cards visible, ${overflow} overflow` +
        (subjectsOk ? '' : ' — SUBJECT SET SHRANK: this check stopped measuring what it claims'),
    );
  }
  return out;
}

/** The OVERFLOW / CLIPPING detector, evaluated in-page on the console AND the login page.
 *  ctx: {width, page: 'console'|'login', maxOffenders}. Returns counts, the first
 *  maxOffenders offenders per category (short DOM path + text + rect), the sweep height,
 *  the minimum font-size inside the page's main region, and whether the self-test probe
 *  was detected. */
function overflowScript(ctx) {
  const { width, page, maxOffenders } = ctx;
  const iw = window.innerWidth;
  const ih = window.innerHeight;
  const TOL = 1.5;
  const cs = (el) => getComputedStyle(el);
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const num = (v) => parseFloat(v) || 0;
  const visible = (el) => !!el && el.getClientRects().length > 0 && cs(el).display !== 'none' && cs(el).visibility !== 'hidden';
  const hasText = (el) => Array.from(el.childNodes).some((n) => n.nodeType === 3 && n.textContent.trim());
  const SKIP = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'HTML', 'BODY', 'HEAD', 'TITLE', 'META', 'LINK', 'OPTION']);
  const label = (el) => {
    if (!el || el === document.body) return 'body';
    const one = (e) => e.tagName.toLowerCase() + (e.id ? `#${e.id}` : '') + (e.classList && e.classList.length ? '.' + e.classList[0] : '');
    const parts = [];
    let e = el;
    for (let i = 0; e && e !== document.body && i < 3; i++, e = e.parentElement) parts.unshift(one(e));
    return parts.join(' > ');
  };
  const textOf = (el) => (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60);
  const rectOf = (el) => {
    const r = el.getBoundingClientRect();
    return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
  };
  const off = { clipped: [], ellipsized_no_title: [], overrun: [], overlap: [], rail_tight: [] };
  const counts = { clipped: 0, ellipsized_no_title: 0, overrun: 0, overlap: 0, rail_tight: 0 };
  const push = (cat, el, detail) => {
    counts[cat]++;
    if (off[cat].length < maxOffenders) off[cat].push({ path: label(el), text: textOf(el), rect: rectOf(el), detail });
  };
  // The nearest ancestor that establishes a horizontal box edge: skip display:contents and
  // pure-inline ancestors (they have no meaningful edge of their own).
  const blockAncestor = (el) => {
    let a = el.parentElement;
    while (a && a !== document.documentElement) {
      const d = cs(a).display;
      if (d === 'contents' || d === 'inline') {
        a = a.parentElement;
        continue;
      }
      return a;
    }
    return document.body;
  };

  // Self-test probe: a known-clipped box that the scan below MUST report (non-vacuity).
  const probe = document.createElement('div');
  probe.id = '__gateprobe';
  probe.setAttribute('style', 'position:absolute;left:0;top:0;width:40px;overflow:hidden;white-space:nowrap;font-size:14px;line-height:1;color:transparent;pointer-events:none');
  probe.textContent = 'GATE-PROBE-THIS-TEXT-IS-DELIBERATELY-WIDER-THAN-FORTY-PIXELS';
  document.body.appendChild(probe);

  const els = $$('body *').filter((el) => !SKIP.has(el.tagName) && visible(el) && hasText(el));
  for (const el of els) {
    const s = cs(el);
    const r = el.getBoundingClientRect();
    const clipsX = s.overflowX === 'hidden' || s.overflowX === 'clip';
    const ellipsis = s.textOverflow === 'ellipsis';
    // Chrome applies letter-spacing after the last glyph, so spaced text carries a permanent
    // sub-pixel scrollWidth surplus: tolerate max(1px, one letter-spacing).
    const tolSelf = Math.max(1, num(s.letterSpacing));
    const hasBox = el.clientWidth > 0; // inline boxes report 0/0 — overflow does not apply to them
    const over = hasBox && el.scrollWidth > el.clientWidth + tolSelf;
    if (over && clipsX && !ellipsis) push('clipped', el, `scrollWidth=${el.scrollWidth} clientWidth=${el.clientWidth} overflow-x=${s.overflowX}`);
    if (over && clipsX && ellipsis && !el.hasAttribute('title')) push('ellipsized_no_title', el, `scrollWidth=${el.scrollWidth} clientWidth=${el.clientWidth} (ellipsis, no title)`);

    // Where the text actually reaches: the border box, or left+scrollWidth when the text
    // spills out under overflow:visible (the border box does not grow with the spill).
    const contentRight = over && !clipsX ? r.left + el.scrollWidth : r.right;
    const fixed = s.position === 'fixed';
    if (contentRight > iw + TOL || r.left < -TOL || (fixed && r.bottom > ih + TOL)) {
      push('overrun', el, `viewport: left=${Math.round(r.left)} content-right=${Math.round(contentRight)}${fixed ? ` bottom=${Math.round(r.bottom)}` : ''} (innerWidth=${iw})`);
      continue;
    }
    if (s.position === 'absolute' || fixed) continue; // positioned: no DOM-ancestor edge
    // Walk the block ancestors up to and including the first CLIPPING container: content
    // reaching past a visible-overflow ancestor is an overrun; past a hidden/clip ancestor
    // it is clipped there (this is how an inline span cut by its block parent, or a <p>
    // spilling inside an overflow:hidden card, surfaces); past an auto/scroll ancestor it
    // is a nested scrollbar (an overrun the document-level no-hscroll cannot see).
    let a = blockAncestor(el);
    let hops = 0;
    while (a && a !== document.documentElement && hops++ < 12) {
      const as = cs(a);
      const ar = a.getBoundingClientRect();
      const aR = ar.right - num(as.borderRightWidth);
      const aL = ar.left + num(as.borderLeftWidth);
      const spills = contentRight > aR + TOL || r.left < aL - TOL;
      if (as.overflowX === 'visible') {
        if (spills) {
          push('overrun', el, `past ${label(a)}: content-right=${Math.round(contentRight)} anc.right=${Math.round(aR)} el.left=${Math.round(r.left)} anc.left=${Math.round(aL)}`);
          break;
        }
        a = blockAncestor(a);
        continue;
      }
      if (spills) {
        if (as.overflowX === 'hidden' || as.overflowX === 'clip') {
          if (ellipsis && !el.hasAttribute('title') && hasBox) push('ellipsized_no_title', el, `cut at ${label(a)} (ellipsis, no title)`);
          else push('clipped', el, `cut at ${label(a)}: content-right=${Math.round(contentRight)} anc.right=${Math.round(aR)} (overflow-x=${as.overflowX})`);
        } else push('overrun', el, `nested-scroll past ${label(a)}: content-right=${Math.round(contentRight)} anc.right=${Math.round(aR)} (overflow-x=${as.overflowX})`);
      }
      break; // the first clipping container ends the walk either way
    }
  }

  // Sibling overlap in the sweep row and the rail.
  const groups = page === 'login' ? ['.sweep', '.rail', '.field'] : ['.cmdbar', '#fleetchips', '#lcars-rail'];
  for (const sel of groups) {
    const g = $(sel);
    if (!visible(g)) continue;
    const kids = Array.from(g.children).filter(visible);
    for (let i = 0; i < kids.length; i++)
      for (let j = i + 1; j < kids.length; j++) {
        const a = kids[i].getBoundingClientRect();
        const b = kids[j].getBoundingClientRect();
        const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
        const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
        if (ox > TOL && oy > TOL) push('overlap', kids[i], `overlaps ${label(kids[j])} by ${Math.round(ox)}×${Math.round(oy)}px in ${sel}`);
      }
  }

  // Rail pills: the text must fit the pill's inner width.
  const pillSel = page === 'login' ? '.rail .pill' : '#lcars-rail .lc-pill';
  for (const p of $$(pillSel).filter(visible)) {
    const range = document.createRange();
    range.selectNodeContents(p);
    const tw = range.getBoundingClientRect().width;
    const ps = cs(p);
    const inner = p.clientWidth - num(ps.paddingLeft) - num(ps.paddingRight);
    if (tw > inner + Math.max(TOL, num(ps.letterSpacing))) push('rail_tight', p, `text ${Math.round(tw)}px > inner ${Math.round(inner)}px`);
  }

  // Sweep height (≤700 must be ≤ 2 rows ≈ 110px) and the min font inside main (≤700).
  const sweep = $(page === 'login' ? '.sweep' : '.cmdbar');
  const sweep_h = visible(sweep) ? Math.round(sweep.getBoundingClientRect().height) : null;
  let min_font_px = null;
  let min_font_el = '';
  if (width <= 700) {
    const root = $(page === 'login' ? 'main' : 'main.workspace') || document.body;
    let min = Infinity;
    for (const el of Array.from(root.querySelectorAll('*'))) {
      if (SKIP.has(el.tagName) || !visible(el) || !hasText(el)) continue;
      const fs = num(cs(el).fontSize);
      if (fs < min) {
        min = fs;
        min_font_el = label(el);
      }
    }
    min_font_px = Number.isFinite(min) ? min : null;
  }

  // WHICH REGIONS the scan actually covered. `scanned` is computed but only ever printed, and
  // the self-test probe is absolutely positioned on <body>, so it is detected identically whether
  // the page shows everything or nothing — neither notices the SUBJECT SET shrinking. Hiding a
  // region with display:none drops its whole subtree out of `els` silently, and a clipped count
  // of zero then goes green over a region that was never measured. Naming the regions is immune
  // to element-count drift in a way a threshold on `scanned` is not, and each selector is the
  // region's BODY, not its header, because a collapsed panel keeps its header text.
  const REGION_SEL = { wall: '#wall', inbox: '#qlist', drill: '#drillview .panel-b', dock: '#dockview .panel-b', link: '#rosterlist' };
  const regions = {};
  for (const name of Object.keys(REGION_SEL)) {
    const root = document.querySelector(REGION_SEL[name]);
    regions[name] = root ? els.filter((e) => root.contains(e)).length : 0;
  }

  // Self-test: the probe must have been reported as clipped; then drop it from the results.
  const probeHits = off.clipped.filter((x) => x.path.startsWith('div#__gateprobe'));
  const selftest = probeHits.length > 0;
  off.clipped = off.clipped.filter((x) => !x.path.startsWith('div#__gateprobe'));
  counts.clipped -= probeHits.length;
  probe.remove();

  // DOES THE PAGE ITSELF FIT THE WINDOW. Every other measurement in this file is
  // about clipping WITHIN an element — a child overrunning its parent, text past a
  // padding edge. None of them look at the page as a whole, so a layout that
  // simply runs off the bottom of the viewport produced clipped=0 ellip=0
  // overrun=0 overlap=0 and reported `ok`. That is what happened at 900px on
  // 2026-09-07: the operator reported having to scroll, the frame was rendered by
  // this gate (after-900-empty-lcars.png), and the VERIFY button sat on the
  // bottom edge with the FLEET INBOX and FLEET LINK panels entirely below the
  // fold — while this instrument called it clean at every width.
  //
  // DO NOT SIMPLIFY THIS TO documentElement ALONE. `documentElement.scrollHeight`
  // and `body.scrollHeight` DISAGREE under some margin-collapsing and
  // absolute-positioning arrangements, and whichever one you drop is the one that
  // will be larger on the broken case — which makes the check pass on exactly the
  // layout it exists to catch. The question is whether ANY of the page extends
  // past the fold, so take the larger and record BOTH in the evidence.
  const doc_sh = document.documentElement.scrollHeight;
  const body_sh = document.body ? document.body.scrollHeight : 0;
  const page_h = Math.max(doc_sh, body_sh);
  const page_fit = { page_h, doc_sh, body_sh, ih, over: Math.max(0, page_h - ih) };

  return { counts, offenders: off, scanned: els.length - 1, sweep_h, min_font_px, min_font_el, selftest, regions, page_fit };
}

/** Login-page fit checks (#333): wordmark never clipped, password input + Show/Hide toggle
 *  fit their field and the viewport without overlapping, message region reserved. */
function loginChecksScript() {
  const out = [];
  const add = (id, pass, detail) => out.push({ id, pass: !!pass, detail: String(detail ?? '') });
  const $ = (s) => document.querySelector(s);
  const cs = (el) => getComputedStyle(el);
  const iw = window.innerWidth;
  const TOL = 1.5;
  const inside = (r, c) => r.left >= c.left - TOL && r.right <= c.right + TOL;

  const wm = $('h1.wordmark') || $('.wordmark');
  if (wm) {
    const r = wm.getBoundingClientRect();
    const card = wm.closest('.card') || document.body;
    const c = card.getBoundingClientRect();
    add('login_wordmark_ok', wm.scrollWidth <= wm.clientWidth + 1 && inside(r, c) && r.right <= iw + TOL, `scrollWidth=${wm.scrollWidth} clientWidth=${wm.clientWidth} right=${Math.round(r.right)} card.right=${Math.round(c.right)}`);
  } else add('login_wordmark_ok', false, '.wordmark missing');

  const field = $('.field');
  const input = $('#p') || $('input[type="password"]');
  const toggle = $('#togglepw') || $('.toggle');
  if (field && input && toggle) {
    const f = field.getBoundingClientRect();
    const a = input.getBoundingClientRect();
    const b = toggle.getBoundingClientRect();
    const ox = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const oy = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    const overlap = ox > TOL && oy > TOL;
    const fits = inside(a, f) && inside(b, f) && f.right <= iw + TOL && a.width > 40 && b.width > 0;
    const toggleClipped = toggle.scrollWidth > toggle.clientWidth + 1;
    add('login_field_fits', fits && !overlap && !toggleClipped, `input=[${Math.round(a.left)},${Math.round(a.right)}] toggle=[${Math.round(b.left)},${Math.round(b.right)}] field.right=${Math.round(f.right)} overlap=${overlap} toggleClipped=${toggleClipped}`);
  } else add('login_field_fits', false, `field=${!!field} input=${!!input} toggle=${!!toggle}`);

  const msg = $('#msg') || $('.msg');
  if (msg) {
    const h = msg.getBoundingClientRect().height;
    const fs = parseFloat(cs(msg).fontSize) || 13;
    const empty = !(msg.textContent || '').trim();
    add('login_msg_reserved', h >= fs * 2, `height=${Math.round(h)} font=${fs}px empty=${empty}`);
  } else add('login_msg_reserved', false, '#msg missing');
  return out;
}

/** SUPERSET PARITY (OP-13: "the flag bridge must be a SUPERSET of the original nostromo
 *  bridge"). `bridge/viewer/` is the source of truth: this reads the OLD bridge's own markup
 *  and its JS builders, and every capability below carries the anchor it was derived from.
 *  Throws if an anchor moved — a capability that cannot be located must stop the run, never
 *  silently pass. Also records whether each cited function is actually WIRED in the bridge
 *  (call sites > 0): a defined-but-never-called function is not a capability to be a
 *  superset of, and is reported `bridge_unwired` rather than demanded of the console. */
function readBridgeFixtures() {
  const idxPath = resolve(REPO, 'bridge/viewer/index.html');
  const appPath = resolve(REPO, 'bridge/viewer/assets/app.js');
  for (const p of [idxPath, appPath]) if (!existsSync(p)) throw new Error(`old bridge not found at ${p} — superset parity cannot be derived`);
  const idx = readFileSync(idxPath, 'utf8');
  const app = readFileSync(appPath, 'utf8');
  const lineOf = (src, re) => {
    const m = src.match(re);
    if (!m) return null;
    return src.slice(0, m.index).split('\n').length;
  };
  const cut = (name, startRe, endStr) => {
    const m = idx.match(startRe);
    if (!m) throw new Error(`bridge fixture '${name}': start anchor ${startRe} not found in index.html`);
    const to = idx.indexOf(endStr, m.index);
    if (to < 0) throw new Error(`bridge fixture '${name}': end anchor ${JSON.stringify(endStr)} not found`);
    return idx.slice(m.index, to + endStr.length);
  };
  // Static markup straight out of the bridge.
  const fx = {
    topbar: cut('topbar', /<div class="topbar">/, '</div>\n\n'),
    focusArea: cut('focusArea', /<section class="focus-area">/, '</section>'),
    dockKeys: cut('dockKeys', /<div class="keys qk-row pty-only">/, '</div>'),
    busMeter: cut('busMeter', /<div class="bus-meter">/, '</div>'),
    clientsBar: cut('clientsBar', /<div class="clients-bar" id="clients">/, '</div>'),
  };
  // Runtime-built DOM, derived from the bridge's own builders (empty in the static file):
  // ensurePane() builds .tile > .tile-head(.sdot .label .role .stat .zoom) + .tile-body >
  // .term-wrap (xterm's term.open then inserts .xterm); it also pushes a .chip into
  // #switcher. renderClients() fills .clients-bar with .lbl + .client-box entries.
  const tile = (id) =>
    `<div class="tile"><div class="tile-head"><span class="sdot"></span><span class="label">${id}</span>` +
    `<span class="role"></span><span class="stat"></span><span class="zoom" title="zoom">⛶</span></div>` +
    `<div class="tile-body"><div class="term-wrap"><div class="xterm"></div></div></div></div>`;
  fx.grid = `<main class="grid" id="grid">${tile('ctl')}${tile('w1')}</main>`;
  fx.switcher = `<nav class="switcher" id="switcher"><div class="chip"><span class="sdot"></span><span class="ctext">ctl</span></div><div class="chip"><span class="sdot"></span><span class="ctext">w1</span></div></nav>`;
  fx.clients = `<div class="clients-bar" id="clients"><span class="lbl">VIEWERS</span><span class="client-box">192.0.2.105<span class="cnt">×2</span></span></div>`;
  // ndjEventToLines()'s readable transcript shape (the S14 reference), plus the raw NDJSON
  // it exists to prevent — the matcher must accept the former and reject the latter.
  fx.headlessLines = '[init] session=abc123 model=Opus 4.8\n▸ rebased onto origin/main; re-running the gate.\n  ⚙ Bash\n  ↳ tool_result\n▸ 5/6 DoD green — the classifier floor holds.\n';
  fx.headlessRaw = '{"type":"assistant","message":{"content":[{"type":"text","text":"hi"}]},"session_id":"abc"}\n{"type":"result","is_error":false}\n';

  // Per-capability anchors + wiring status, carried into verdict.json.
  const fn = (name) => {
    const line = lineOf(app, new RegExp(`^(?:function |const )${name}\\b`, 'm'));
    if (line === null) throw new Error(`bridge anchor '${name}' not found in app.js — superset capability cannot be derived`);
    const refs = (app.match(new RegExp(`\\b${name}\\b`, 'g')) || []).length;
    return { name, line, call_sites: refs - 1, wired: refs - 1 > 0 };
  };
  fx.anchors = {
    S1: { markup: 'index.html .cols-ctl [data-cols]', fn: fn('setGridCols') },
    S2: { markup: 'index.html main.grid#grid', fn: fn('ensurePane'), fn2: fn('layoutGrid') },
    S3: { markup: 'index.html #tobottom', fn: fn('focusToLive') },
    S4: { markup: 'index.html #pause', fn: fn('setPaused') },
    S5: { markup: 'index.html #back/.focus-stage', fn: fn('focusPane'), fn2: fn('backToGrid') },
    S6: { markup: 'index.html #zoomin/#zoomout', fn: fn('zoomFocus') },
    S7: { markup: 'index.html #fitw', fn: fn('fitFocusWidth') },
    // S8: anchor on the ENTRY POINT. `cyclePane` appears wired because `nextPane`/`prevPane`
    // call it — but nothing calls THOSE, so the whole cluster is unreachable in the bridge.
    S8: { markup: '(none — keyboard/JS only)', fn: fn('nextPane'), fn2: fn('prevPane'), fn3: fn('cyclePane') },
    S9: { markup: 'index.html nav.switcher#switcher', fn: fn('ensurePane') },
    S10: { markup: 'index.html .keys.qk-row.pty-only [data-char]', fn: null },
    S11: { markup: 'index.html .clients-bar#clients', fn: fn('renderClients') },
    S12: { markup: 'index.html .link-led#led/#ledtext', fn: null },
    S13: { markup: 'index.html .bus-meter/#bus-fill', fn: fn('updateBusMeter') },
    S14: { markup: '(runtime transcript)', fn: fn('ndjEventToLines'), fn2: fn('writeHeadless') },
    S15: { markup: 'index.html viewport meta', fn: fn('isPhone') },
  };
  return fx;
}

/** SUPERSET-PARITY matchers (OP-13), evaluated in-page. Same discipline as the fidelity
 *  group: every matcher runs FIRST against a probe built from the OLD BRIDGE's own markup
 *  (must match) and then against the live console (the verdict). Matchers assert the
 *  CAPABILITY, not the bridge's exact class names — the console may express it in its own
 *  idiom — but each is anchored to the bridge fragment it was derived from. */
function supersetScript(ctx) {
  const { fixtures, width } = ctx;
  const q = (root, sel) => Array.from(root.querySelectorAll(sel));
  const txt = (el) => (el ? (el.textContent || '').replace(/\s+/g, ' ').trim() : '');
  const vis = (el) => !!el && el.getClientRects().length > 0;
  // Every control-ish element with its accessible-ish label, for idiom-tolerant matching.
  const controls = (root) =>
    q(root, 'button,select,a,[role="button"],[data-cols],[data-char],[data-key],input[type="radio"]').map((el) => ({
      el,
      t: (txt(el) + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.id || '') + ' ' + (el.className && el.className.baseVal === undefined ? el.className : '')).toLowerCase(),
    }));
  const anyCtl = (root, re) => controls(root).filter((c) => re.test(c.t));
  const termCount = (root) => new Set([...q(root, '.xterm'), ...q(root, '.term-wrap'), ...q(root, '[id$="term"],[class*="terminal"]')].map((e) => e.closest('.tile,.term-wrap,[id$="term"]') || e)).size;

  const M = {
    // S1 — COLS 1|2|3|4 (bridge .cols-ctl [data-cols], setGridCols)
    S1_cols: (root) => {
      const byData = new Set(q(root, '[data-cols]').map((e) => e.dataset.cols));
      const wanted = ['1', '2', '3', '4'];
      if (wanted.every((n) => byData.has(n))) return { pass: true, detail: `[data-cols] offers ${[...byData].sort().join('|')}` };
      const sel = q(root, 'select').find((s) => /col/i.test(s.id + ' ' + (s.getAttribute('aria-label') || '')) && wanted.every((n) => q(s, 'option').some((o) => o.value === n || txt(o) === n)));
      return { pass: !!sel, detail: sel ? 'select offers 1|2|3|4' : `no 1|2|3|4 column control (found data-cols: ${[...byData].join('|') || 'none'})` };
    },
    // S2 — one LIVE terminal per crew pane, all at once (bridge ensurePane/layoutGrid)
    S2_multi_pane_grid: (root) => {
      const terms = termCount(root);
      const panes = Math.max(q(root, '.tile').length, q(root, '.crew').length, q(root, '[data-pane]').length);
      if (!panes) return { pass: false, detail: 'no panes found in this root' };
      return { pass: terms >= panes && panes >= 2, detail: `${terms} live terminal(s) for ${panes} pane(s)` + (terms < panes ? ' — a single-terminal selector is NOT the grid' : '') };
    },
    // S3 — autoscroll / follow-live (bridge #tobottom, focusToLive)
    //   The bare alternative `live` used to be in this regex and made the check UNFAILABLE:
    //   `controls()` folds an element's text into the haystack, and a ship card renders the
    //   status word "LIVE" (app.js:301 `<span class="linkb live">…LIVE</span>`), so a card
    //   matched and S3 reported "follow-live control: <the whole card text>". It would have
    //   stayed green with every follow control deleted. Measured 2026-09-07 on main 32c3d48.
    //   The idiom must name FOLLOWING or SCROLLING TO THE BOTTOM — a status word saying a
    //   link is live is not a control.
    S3_autoscroll: (root) => {
      const c = anyCtl(root, /tobottom|follow|⤓|⏬|scroll.*bottom|bottom.*live/);
      return { pass: c.length > 0, detail: c.length ? `follow-live control: "${txt(c[0].el) || c[0].el.id}"` : 'no follow-live / scroll-to-bottom control' };
    },
    // S4 — PAUSE output (bridge #pause, setPaused)
    S4_pause: (root) => {
      const c = anyCtl(root, /\bpause\b|❚❚|⏸/);
      return { pass: c.length > 0, detail: c.length ? `pause control: "${txt(c[0].el) || c[0].el.id}"` : 'no pause-output control' };
    },
    // S5 — FOCUS one pane + back to grid (bridge focusPane/backToGrid, #back/.focus-stage)
    S5_focus_back: (root) => {
      const back = anyCtl(root, /\bback\b|‹ ?grid|< ?grid|to ?grid|grid ?view|all ?panes/);
      const stage = q(root, '.focus-stage,.focus-area,[class*="focus"]').length > 0;
      return { pass: back.length > 0 && stage, detail: `back-to-grid=${back.length > 0} focus-stage=${stage}` };
    },
    // S6 — ZOOM in/out (bridge #zoomin/#zoomout, zoomFocus)
    S6_zoom: (root) => {
      const zin = anyCtl(root, /zoomin|zoom in|a\+|⛶|zoom/);
      const zout = anyCtl(root, /zoomout|zoom out|a−|a-/);
      return { pass: zin.length > 0 && zout.length > 0, detail: `zoom-in=${zin.length} zoom-out=${zout.length}` };
    },
    // S7 — FIT WIDTH (bridge #fitw, fitFocusWidth)
    S7_fit_width: (root) => {
      const c = anyCtl(root, /fitw|fit ?w|fit width/);
      return { pass: c.length > 0, detail: c.length ? `fit-width control: "${txt(c[0].el) || c[0].el.id}"` : 'no fit-width control' };
    },
    // S9 — pane SWITCHER strip (bridge nav.switcher chips; a pane <select> is the same
    //      capability in another idiom and counts, a single non-selectable label does not)
    S9_switcher: (root) => {
      const chips = q(root, '.switcher .chip, nav.switcher > *').filter(vis).length || q(root, '.switcher .chip').length;
      const sel = q(root, 'select').find((s) => /pane/i.test(s.id + ' ' + (s.getAttribute('aria-label') || '')) && q(s, 'option').length >= 2);
      return { pass: chips >= 2 || !!sel, detail: chips >= 2 ? `switcher strip with ${chips} pane chips` : sel ? `pane <select> with ${q(sel, 'option').length} options` : 'no pane switcher' };
    },
    // S10 — quick-key row into the pty (bridge .keys.qk-row [data-char] 1-9 y n)
    S10_quick_keys: (root) => {
      const chars = new Set(q(root, '[data-char]').map((e) => e.dataset.char));
      const want = ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'y', 'n'];
      const missing = want.filter((c) => !chars.has(c));
      if (!chars.size) {
        const keyish = q(root, '[data-key],.ctlkey').map((e) => e.dataset.key || txt(e));
        return { pass: false, detail: `no [data-char] quick-key row (other key controls: ${keyish.join(',') || 'none'})` };
      }
      return { pass: missing.length === 0, detail: missing.length ? `quick-keys missing: ${missing.join(',')}` : `quick-keys 1-9,y,n present` };
    },
    // S11 — connected CLIENTS/viewers bar (bridge .clients-bar, renderClients)
    //   Tightened 2026-09-07 with #394. The old form matched `[class*="client"]` and counted
    //   any non-empty <span>, so it passed on the APPROXIMATE fallback bar the console draws
    //   when the ship reports nothing ("Consoles · partial" + a single "this console" row).
    //   That is the console's own guess, NOT the bridge's capability of showing the ship's
    //   attached clients — passing on it would have reported the S11 partial as closed.
    //   Parity requires the SHIP'S list: the real source, grouped by IP as the bridge groups
    //   it (bridge/viewer/assets/app.js:348-364).
    S11_clients_bar: (root) => {
      const bar = root.querySelector('#clients.clients-bar, .clients-bar#clients, .clients-bar');
      if (!bar) return { pass: false, detail: 'no connected-clients/viewers bar' };
      const lbl = bar.querySelector('.lbl');
      const lblText = txt(lbl);
      const lblTitle = (lbl && lbl.getAttribute('title')) || '';
      const boxes = q(bar, '.client-box');
      const approx = /partial/i.test(lblText) || /has not reported/i.test(lblTitle);
      const grouped = boxes.filter((b) => b.querySelector('.cnt')).length;
      const you = boxes.filter((b) => /\(you\)/.test(txt(b))).length;
      return {
        pass: boxes.length > 0 && !approx,
        detail: approx
          ? `APPROXIMATE fallback ("${lblText}") — the console's own guess, not the ship's list`
          : `${boxes.length} client-box(es) from the ship's list, label="${lblText}", ${grouped} grouped \u00d7N, ${you} marked (you)`,
      };
    },
    // S12 — link LED (bridge .link-led/#ledtext)
    S12_link_led: (root) => {
      const led = root.querySelector('.link-led, #led, [class*="link-led"]');
      if (led) return { pass: true, detail: `link LED: "${txt(led)}"` };
      const alt = q(root, '[class*="led"],[id*="led"],[class*="link"]').find((e) => /link|online|offline|live/i.test(txt(e)) && e.querySelector('.dot,[class*="dot"]'));
      return { pass: !!alt, detail: alt ? `link indicator: "${txt(alt)}"` : 'no link LED / connection indicator with a status dot' };
    },
    // S13 — BUS throughput meter (bridge .bus-meter/#bus-fill, updateBusMeter)
    S13_bus_meter: (root) => {
      const m = root.querySelector('.bus-meter, .barmeter, [class*="bus-meter"]');
      if (m) return { pass: true, detail: `bus meter: "${txt(m).slice(0, 40)}"` };
      const alt = q(root, '[class*="bus"]').find((e) => e.querySelector('[class*="track"],[class*="fill"],[class*="bg"] i,[class*="seg"]'));
      return { pass: !!alt, detail: alt ? `bus throughput meter (${alt.className})` : 'no BUS throughput meter (a text log is not a meter)' };
    },
    // S14 — headless events rendered as READABLE LINES, never raw NDJSON
    //      (bridge ndjEventToLines/writeHeadless). Most of this fleet is headless.
    S14_headless_readable: (root) => {
      const wells = q(root, '.xterm, .term-wrap, pre, [id$="term"], [class*="transcript"]').filter((e) => txt(e).length > 20);
      if (!wells.length) return { pass: false, detail: 'no rendered terminal/transcript text to judge' };
      const raw = wells.filter((e) => /\{"type"\s*:\s*"(assistant|user|result|system)"/.test(txt(e)));
      const readable = wells.filter((e) => /(^|\s)(▸|⚙|↳|\[init\])/.test(txt(e)));
      return {
        pass: raw.length === 0 && readable.length > 0,
        detail: `${wells.length} text region(s): ${readable.length} readable-line, ${raw.length} raw-NDJSON` + (raw.length ? ' — headless events are NOT being projected' : readable.length ? '' : ' — no readable transcript markers'),
      };
    },
    // S15 — phone / mobile layout (bridge isPhone + viewport meta). Narrow widths only.
    S15_phone_layout: (root) => {
      if (width > 430) return { pass: true, detail: `n/a at ${width}px (asserted at ≤430)`, skipped: true };
      const meta = document.querySelector('meta[name="viewport"]');
      const dev = document.body.dataset ? document.body.dataset.device : '';
      const phoneish = /phone|mobile|narrow|compact/i.test(String(dev)) || root.querySelector('[data-device="phone"],[class*="phone"],[class*="mobile"]');
      return { pass: !!meta && !!phoneish, detail: `viewport-meta=${!!meta} device-adaptation=${dev ? `body[data-device="${dev}"]` : !!phoneish}` };
    },
  };

  // Probe roots: the OLD BRIDGE's own markup per capability. A matcher that cannot see the
  // bridge is broken and must say so rather than judge the console.
  const F = fixtures;
  const probeHtml = {
    S1_cols: F.topbar,
    S2_multi_pane_grid: F.grid,
    S3_autoscroll: F.focusArea,
    S4_pause: F.topbar,
    S5_focus_back: F.focusArea,
    S6_zoom: F.focusArea,
    S7_fit_width: F.focusArea,
    S9_switcher: F.switcher,
    S10_quick_keys: F.dockKeys,
    S11_clients_bar: F.clients,
    S12_link_led: F.topbar,
    S13_bus_meter: F.busMeter,
    S14_headless_readable: `<div class="term-wrap"><pre>${F.headlessLines}</pre></div>`,
    S15_phone_layout: '<div data-device="phone"></div>',
  };
  const probe = document.createElement('div');
  probe.id = '__supprobe';
  probe.setAttribute('style', 'position:absolute;left:-99999px;top:0;width:1400px;height:1px;overflow:hidden;pointer-events:none');
  document.body.appendChild(probe);

  const out = {};
  for (const [id, match] of Object.entries(M)) {
    let probeRes = { pass: true, detail: 'no DOM probe (behavioural capability)' };
    if (probeHtml[id]) {
      probe.innerHTML = probeHtml[id];
      try {
        probeRes = match(probe);
      } catch (e) {
        probeRes = { pass: false, detail: `probe threw: ${e.message}` };
      }
    }
    probe.innerHTML = ''; // never let the probe satisfy a live assertion
    let liveRes;
    try {
      liveRes = match(document.body);
    } catch (e) {
      liveRes = { pass: false, detail: `live threw: ${e.message}` };
    }
    out[id] = { probe_ok: probeRes.pass, probe_detail: probeRes.detail, pass: liveRes.pass, detail: liveRes.detail, skipped: !!liveRes.skipped };
  }
  // S14 negative control: raw NDJSON must be REJECTED, else the matcher proves nothing.
  probe.innerHTML = `<div class="term-wrap"><pre>${F.headlessRaw}</pre></div>`;
  let neg = { pass: true };
  try {
    neg = M.S14_headless_readable(probe);
  } catch {
    /* treated as rejected */
  }
  out.S14_headless_readable.probe_ok = out.S14_headless_readable.probe_ok && neg.pass === false;
  if (neg.pass) out.S14_headless_readable.probe_detail += ' — NEGATIVE CONTROL FAILED: raw NDJSON was accepted as readable';
  probe.remove();
  return out;
}

/** Turn a supersetScript result into checks (one per capability + its non-vacuity probe). */
function supersetChecks(s, bridgeUnwired) {
  const out = [];
  for (const [id, r] of Object.entries(s)) {
    if (!r.probe_ok) out.push({ id: `sup_${id}__probe`, pass: false, detail: `MATCHER BROKEN — did not match the old bridge fixture: ${r.probe_detail}` });
    if (r.skipped) continue;
    out.push({ id: `sup_${id}`, pass: r.pass, detail: r.detail });
  }
  // A capability the bridge defines but never wires is not a capability to be a superset of.
  for (const id of bridgeUnwired) out.push({ id: `sup_${id}__bridge_unwired`, pass: true, detail: 'the OLD BRIDGE defines this but never calls it (dead code) — no parity requirement; not counted' });
  return out;
}

/** Slice the mockup into the fragments each fidelity group is derived from. Throws if any
 *  anchor is missing — the mockup is the source of truth, so a fixture that cannot be cut
 *  means the design moved and the gate must be re-derived, never silently skipped. */
function readMockupFixtures() {
  if (!existsSync(MOCKUP)) throw new Error(`mockup not found at ${MOCKUP} — the fidelity group cannot be derived`);
  const src = readFileSync(MOCKUP, 'utf8');
  const cut = (name, startRe, endStr) => {
    const m = src.match(startRe);
    if (!m) throw new Error(`mockup fixture '${name}': start anchor ${startRe} not found`);
    const from = m.index;
    const to = src.indexOf(endStr, from);
    if (to < 0) throw new Error(`mockup fixture '${name}': end anchor ${JSON.stringify(endStr)} not found`);
    return src.slice(from, to + endStr.length);
  };
  const fx = {
    sweep: cut('sweep', /<header class="sweep">/, '</header>'),
    ship: cut('ship', /<article class="ship [^"]*" data-ship="RIPLEY">/, '</article>'),
    footer: cut('footer', /<footer class="footer"/, '</footer>'),
    // The populated drill-in body: terminal well + crew row + data cascade.
    drill: cut('drill', /<div class="pb po">/, '<!-- EMPTY (§4.2)'),
  };
  // The mockup's own gap annotations, carried into the verdict so a reader can see WHICH
  // design promises the gate is enforcing.
  fx.p_targets = [...src.matchAll(/P(\d) target[^)*]*/g)].map((m) => m[0].trim()).slice(0, 20);
  return fx;
}

/** MOCKUP FIDELITY matchers, evaluated in-page. Each group is a pure structural matcher run
 *  TWICE: against a probe built from the mockup's own markup (must match — non-vacuity) and
 *  against the live document (the verdict). Structural only (elements/classes/counts/text),
 *  never computed colour, so the probe needs none of the mockup's CSS. */
function fidelityScript(ctx) {
  const { fixtures } = ctx;
  const q = (root, sel) => Array.from(root.querySelectorAll(sel));
  const txt = (el) => (el.textContent || '').replace(/\s+/g, ' ').trim();

  // Each group: match(root) -> {pass, detail}. `root` is the probe container or document.
  const GROUPS = {
    // (1) SWEEP PILLS — mockup: `.sw-pill` status pills in the header sweep + a chip
    //     carrying the `.qbadge` open-question count. `.mock` pills (theme/state) are
    //     mockup-only per the mockup's own CSS comment and are NOT required.
    fid_sweep_pills: (root) => {
      const sweep = root.querySelector('.sweep, .cmdbar');
      if (!sweep) return { pass: false, detail: 'no .sweep/.cmdbar in this root' };
      const pills = q(sweep, '.sw-pill').filter((p) => !p.classList.contains('mock'));
      const online = pills.some((p) => /ONLINE/i.test(txt(p)));
      const inbox = q(sweep, '.qbadge').length > 0 || pills.some((p) => /⚑|open/i.test(txt(p)));
      return {
        pass: online && inbox,
        detail: `non-mock .sw-pill=${pills.length} online=${online} inbox-count=${inbox}` + (pills.length ? ` [${pills.map(txt).slice(0, 4).join(' | ')}]` : ''),
      };
    },
    // (2) DoD METER SEGMENTED — mockup: `.meter > .seg` per card ("P2 target; live =
    //     continuous .dodbar"). A single continuous bar must NOT satisfy this.
    fid_dod_segmented: (root) => {
      const meters = q(root, '.meter');
      const segs = q(root, '.meter .seg');
      const cards = q(root, '.ship').length;
      const continuous = q(root, '.dodbar').length;
      return {
        pass: meters.length > 0 && segs.length >= 2 * Math.max(1, meters.length) && continuous === 0,
        detail: `.meter=${meters.length} .meter .seg=${segs.length} legacy .dodbar=${continuous} cards=${cards}`,
      };
    },
    // (3) SHIP CARD — mockup: a 14px left status `.stripe` element ("P2 target; live = 3px
    //     border") AND a TEXT health badge `.state-tag` ("status pill — distinct hue FAMILY
    //     + text label + shape"), i.e. never colour-only.
    fid_ship_card: (root) => {
      const cards = q(root, '.ship');
      if (!cards.length) return { pass: false, detail: 'no .ship cards in this root' };
      const bad = [];
      for (const c of cards) {
        const stripe = c.querySelector('.stripe') || (parseFloat(getComputedStyle(c).borderLeftWidth) || 0) >= 8;
        const tag = c.querySelector('.state-tag');
        const tagText = tag && txt(tag).length > 0;
        if (!stripe || !tagText) bad.push(`${c.dataset.ship || txt(c.querySelector('.call')) || '?'}(stripe=${!!stripe},badge=${!!tagText})`);
      }
      return { pass: bad.length === 0, detail: `${cards.length} cards, ${bad.length} missing stripe/text-badge${bad.length ? ': ' + bad.slice(0, 4).join(' ') : ''}` };
    },
    // (4) FOOTER STARDATE — mockup: `.footer .stardate` ("P4 target; live = wordmark + …").
    fid_footer_stardate: (root) => {
      const foot = root.querySelector('.footer, #lcars-foot');
      if (!foot) return { pass: false, detail: 'no .footer/#lcars-foot in this root' };
      const el = foot.querySelector('.stardate');
      const has = !!el || /STARDATE/i.test(txt(foot));
      return { pass: has, detail: has ? `stardate: "${txt(el || foot).slice(0, 40)}"` : `footer has no STARDATE: "${txt(foot).slice(0, 60)}"` };
    },
    // (5a) DRILL TERMINAL — mockup: the terminal `<pre>` lives in a `.well` carrying a
    //      titled `.wtab` tab ("P2 target; live = shipbar select + SCROLLBACK"), not a bare box.
    fid_drill_terminal_panel: (root) => {
      const well = root.querySelector('.well');
      const tab = well && well.querySelector('.wtab');
      const pre = well && well.querySelector('pre');
      return { pass: !!(well && tab && txt(tab).length && pre), detail: `.well=${!!well} .wtab=${!!tab}${tab ? ` "${txt(tab).slice(0, 28)}"` : ''} pre=${!!pre}` };
    },
    // (5b) CREW CHIPS — mockup: each `.crew` carries the node name `.cn`, its topic `.cw`
    //      and its model `.cm`.
    fid_drill_crew_chips: (root) => {
      const crew = q(root, '.crew');
      if (!crew.length) return { pass: false, detail: 'no .crew chips in this root' };
      const bad = crew.filter((c) => !(c.querySelector('.cw') && txt(c.querySelector('.cw'))) || !(c.querySelector('.cm') && txt(c.querySelector('.cm'))));
      return { pass: bad.length === 0, detail: `${crew.length} crew chips, ${bad.length} missing topic(.cw)/model(.cm)` };
    },
    // (5c) IN-DRILL ROSTER — mockup: `.cascade` with a `Roster` heading and `.crow` rows
    //      each carrying a state pill `.chip`.
    fid_drill_roster: (root) => {
      const rows = q(root, '.crow');
      const head = q(root, '.casc-h').some((h) => /roster/i.test(txt(h)));
      const withPill = rows.filter((r) => r.querySelector('.chip') && txt(r.querySelector('.chip')).length).length;
      return { pass: rows.length > 0 && head && withPill === rows.length, detail: `.crow=${rows.length} with-state-pill=${withPill} roster-heading=${head}` };
    },
    // (5d) BUS THROUGHPUT — mockup: `.barmeter .bg > i` segments (segmented, not one bar).
    fid_drill_bus_segmented: (root) => {
      const bm = root.querySelector('.barmeter');
      const segs = bm ? q(bm, '.bg i').length : 0;
      const head = q(root, '.casc-h').some((h) => /bus/i.test(txt(h)));
      return { pass: !!bm && segs >= 4 && head, detail: `.barmeter=${!!bm} segments=${segs} bus-heading=${head}` };
    },
  };

  // Build the probe from the mockup's own markup; every matcher must recognise it.
  const probe = document.createElement('div');
  probe.id = '__fidprobe';
  probe.setAttribute('style', 'position:absolute;left:-99999px;top:0;width:1200px;height:1px;overflow:hidden;pointer-events:none');
  probe.innerHTML = `<div class="sweep-wrap">${fixtures.sweep}</div><div class="wall">${fixtures.ship}</div>${fixtures.footer}<div class="panel">${fixtures.drill}</div>`;
  document.body.appendChild(probe);

  const out = {};
  for (const [id, match] of Object.entries(GROUPS)) {
    let probeRes, liveRes;
    try {
      probeRes = match(probe);
    } catch (e) {
      probeRes = { pass: false, detail: `probe threw: ${e.message}` };
    }
    try {
      // Judge production against the document EXCLUDING the probe subtree.
      probe.setAttribute('data-probe-hidden', '1');
      const realRoot = document.body;
      const saved = probe.innerHTML;
      probe.innerHTML = ''; // the probe must never satisfy a live assertion
      liveRes = match(realRoot);
      probe.innerHTML = saved;
    } catch (e) {
      liveRes = { pass: false, detail: `live threw: ${e.message}` };
    }
    out[id] = { probe_ok: probeRes.pass, probe_detail: probeRes.detail, pass: liveRes.pass, detail: liveRes.detail };
  }
  probe.remove();
  return out;
}

/** Turn a fidelityScript result into checks: one per group, plus the non-vacuity probe. */
function fidelityChecks(f) {
  const out = [];
  for (const [id, r] of Object.entries(f)) {
    // A matcher that cannot see the mockup is broken — surface that, not a production verdict.
    if (!r.probe_ok) out.push({ id: `${id}__probe`, pass: false, detail: `MATCHER BROKEN — did not match the mockup fixture: ${r.probe_detail}` });
    out.push({ id, pass: r.pass, detail: r.detail });
  }
  return out;
}

/** Turn an overflowScript result into checks (prefix = 'ovf' | 'login'). */
function overflowChecks(o, width, page, theme, state) {
  const out = [];
  const add = (id, pass, detail) => out.push({ id, pass: !!pass, detail: String(detail ?? '') });
  const p = page === 'login' ? 'login' : 'ovf';
  add(`${p}_selftest`, o.selftest, o.selftest ? 'probe detected' : 'the known-clipped probe was NOT detected — the detector is not scanning');
  // NON-VACUITY OF THE SUBJECT SET. `${p}_clipped` reports "0 of N scanned" and asserts only the
  // zero; N is printed and never checked. So anything that removes a region from the scan —
  // display:none on a collapsed panel, a render that silently failed — shrinks what is measured
  // while every count stays at zero and the whole overflow group reports clean. The probe cannot
  // catch it either: it is position:absolute on <body> and fires at 100% coverage and at 1%.
  // Assert the regions BY NAME instead. In the empty state the drill body and the roster are
  // legitimately hidden (body.no-ships), so only the always-populated regions are required.
  if (page === 'console' && o.regions) {
    const required = state === 'empty' ? ['wall', 'inbox', 'dock'] : ['wall', 'inbox', 'drill', 'dock', 'link'];
    const empty = required.filter((r) => !(o.regions[r] > 0));
    add(
      `${p}_subject_regions`,
      empty.length === 0,
      empty.length === 0
        ? required.map((r) => `${r}=${o.regions[r]}`).join(' ')
        : `NOT MEASURED: ${empty.join(', ')} — the scan covered no element in ${empty.length === 1 ? 'that region' : 'those regions'}, so a clean overflow verdict does not cover ${empty.length === 1 ? 'it' : 'them'} (${required.map((r) => `${r}=${o.regions[r]}`).join(' ')})`,
    );
  }
  // The measured numbers go in the detail, not just a verdict: "page_fits_viewport
  // failed" cannot be argued with later, whereas "scrollHeight=1487 innerHeight=1050
  // overflow=437px" can be checked by anyone against a render.
  //
  // The tolerance is 1px for sub-pixel rounding ONLY. It is deliberately not a
  // "reasonable" allowance: an allowance large enough to be comfortable is large
  // enough to hide a control sitting on the fold, which is the defect.
  if (o.page_fit) {
    const f = o.page_fit;
    add(
      `${p}_page_fits_viewport`,
      f.over <= 1,
      `scrollHeight=${Math.round(f.page_h)} innerHeight=${Math.round(f.ih)} overflow=${Math.round(f.over)}px`
        + (f.over > 1 ? ' — the page runs past the fold; content below it is unreachable without scrolling' : ''),
    );
  } else {
    // A missing measurement is a FAILURE, not a silent skip: "could not measure"
    // and "fits" must never read the same.
    add(`${p}_page_fits_viewport`, false, 'page_fit was not measured — the check did not run, which is not a pass');
  }
  add(`${p}_clipped`, o.counts.clipped === 0, `${o.counts.clipped} of ${o.scanned} scanned`);
  add(`${p}_ellipsized_no_title`, o.counts.ellipsized_no_title === 0, `${o.counts.ellipsized_no_title}`);
  add(`${p}_overrun`, o.counts.overrun === 0, `${o.counts.overrun}`);
  add(`${p}_overlap`, o.counts.overlap === 0, `${o.counts.overlap}`);
  if (theme === 'lcars') add(`${p}_rail_tight`, o.counts.rail_tight === 0, `${o.counts.rail_tight}`);
  if (width <= 700) {
    add(`${p}_sweep_rows`, o.sweep_h === null || o.sweep_h <= 110, `sweep height=${o.sweep_h}px (≤110)`);
    add(page === 'login' ? 'login_min_font_12' : 'min_font_12', o.min_font_px !== null && o.min_font_px >= 12, `min=${o.min_font_px}px (${o.min_font_el})`);
  }
  return out;
}

function overflowBlock(o, width) {
  return {
    clipped: o.counts.clipped,
    overrun: o.counts.overrun,
    ellipsized_no_title: o.counts.ellipsized_no_title,
    overlap: o.counts.overlap,
    rail_tight: o.counts.rail_tight,
    sweep_rows_ok: width > 700 ? null : o.sweep_h === null || o.sweep_h <= 110,
    sweep_h: o.sweep_h,
    min_font_ok: width > 700 ? null : o.min_font_px !== null && o.min_font_px >= 12,
    min_font_px: o.min_font_px,
    min_font_el: o.min_font_el || null,
    selftest: o.selftest,
    scanned: o.scanned,
    regions: o.regions || null,
    offenders: o.offenders,
  };
}

// ---------------------------------------------------------------------------------------
// 5. The run.
// ---------------------------------------------------------------------------------------
async function runGate(chrome, password, fixtures, bridge, bridgeUnwired) {
  const port = await freePort();
  const udd = mkdtempSync(join(tmpdir(), 'flagbridge-gate-'));
  let launched = null;
  let browser = null;
  const results = [];
  let servedAssets = [];
  // Defined BEFORE launch so an early failure (connect refused, launch failed) never
  // orphans Chrome or leaks the profile; awaits the child's exit before removing it.
  const cleanup = async () => {
    if (browser) browser.close();
    if (launched && launched.child.exitCode === null) {
      const exited = new Promise((r) => launched.child.once('exit', r));
      try {
        launched.child.kill('SIGTERM');
      } catch {
        /* ignore */
      }
      await Promise.race([exited, sleep(2500)]);
      if (launched.child.exitCode === null) {
        try {
          launched.child.kill('SIGKILL');
        } catch {
          /* ignore */
        }
      }
    }
    try {
      rmSync(udd, { recursive: true, force: true });
    } catch {
      /* ignore */
    }
  };
  const onInt = () => {
    cleanup().finally(() => process.exit(130));
  };
  process.on('SIGINT', onInt);

  try {
    try {
      launched = await launchChrome(chrome, port, udd);
    } catch {
      launched = await launchChrome(chrome, port, udd, ['--no-sandbox']); // some boxes need it for non-root headless
    }
    browser = await Cdp.connect(launched.version.webSocketDebuggerUrl);
  } catch (e) {
    process.off('SIGINT', onInt);
    await cleanup();
    throw e;
  }

  const settle = (S) => evalIn(browser, S, 'new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>setTimeout(r,60))))', true);
  const metrics = (S, width) =>
    browser.send('Emulation.setDeviceMetricsOverride', { width, height: width === 390 ? 844 : 1050, deviceScaleFactor: 1, mobile: width === 390 }, S);
  const shot = async (S, name) => {
    const s = await browser.send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, S);
    writeFileSync(join(OUT, name), Buffer.from(s.data, 'base64'));
  };
  const record = (r) => {
    const failedHard = r.checks.filter((c) => !c.pass && !c.expected_red);
    results.push(r);
    const tag = failedHard.length ? 'FAIL' : r.checks.some((c) => !c.pass) ? 'ok(expected_red)' : 'ok';
    const ov = r.overflow;
    console.log(
      `  ${r.state.padEnd(9)} ${r.theme.padEnd(5)} ${String(r.width).padStart(4)}px  ${tag.padEnd(16)} ovf clipped=${ov.clipped} ellip=${ov.ellipsized_no_title} overrun=${ov.overrun} overlap=${ov.overlap} rail=${ov.rail_tight}` +
        (ov.sweep_h !== null && r.width <= 700 ? ` sweep=${ov.sweep_h}px` : '') +
        (ov.min_font_px !== null ? ` minfont=${ov.min_font_px}px` : '') +
        (ov.selftest ? '' : ' SELFTEST-FAILED') +
        (failedHard.length ? `  ← ${failedHard.map((c) => c.id).join(', ')}` : ''),
    );
  };
  const tagChecks = (checks, theme) => {
    for (const c of checks) c.expected_red = isExpectedRed(c.id, theme);
    return checks;
  };

  try {
    console.log(`flagbridge-gate: chrome=${chrome} (${launched.version.Browser}) target=${BASE} out=${OUT}`);

    // ---- LOGIN PAGE (no session): overflow detector + the #333 fit checks ----
    console.log('login page:');
    {
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId: S } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      await browser.send('Page.enable', {}, S);
      await browser.send('Runtime.enable', {}, S);
      await metrics(S, 1680);
      await navigate(browser, S, `${BASE}/login`);
      await waitFor(browser, S, "!!document.querySelector('.wordmark') && !!document.querySelector('#p')", 15000, 'login: first render', "({wordmark:!!document.querySelector('.wordmark'),input:!!document.querySelector('#p')})");
      for (const theme of THEMES) {
        await evalIn(browser, S, `document.documentElement.dataset.theme=${JSON.stringify(theme)}; true`);
        for (const width of WIDTHS) {
          await metrics(S, width);
          await settle(S);
          const o = await evalIn(browser, S, `(${overflowScript.toString()})(${JSON.stringify({ width, page: 'login', maxOffenders: MAX_OFFENDERS })})`);
          const checks = tagChecks([...(await evalIn(browser, S, `(${loginChecksScript.toString()})()`)), ...overflowChecks(o, width, 'login', theme, null)], theme);
          await shot(S, `login-${width}-${theme}.png`);
          record({ width, theme, state: 'login', checks, overflow: overflowBlock(o, width) });
        }
      }
      await browser.send('Target.closeTarget', { targetId });
    }

    // ---- login once (cookie lives in the browser context; never surfaced) ----
    {
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      await browser.send('Page.enable', {}, sessionId);
      await browser.send('Runtime.enable', {}, sessionId);
      await navigate(browser, sessionId, `${BASE}/login`);
      // Sent straight over CDP (never through evalIn) so no exception text can echo it.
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
      // PROVENANCE OF THE SERVED SURFACE, collected here because this page already holds
      // the session cookie and (for an https target) the cert exception. Hash in-page and
      // compare to the tree in Node: bytes are the only honest answer to "is this target
      // running what I am about to report on?".
      servedAssets = await evalIn(browser, sessionId, `(${servedAssetsScript.toString()})(${JSON.stringify(viewerAssetPaths())})`, true);
      await browser.send('Target.closeTarget', { targetId });
      console.log('console (logged in):');
    }

    // ---- CONSOLE: state × theme × width ----
    for (const state of STATES) {
      const payloads = syntheticFleet(state);
      const { targetId } = await browser.send('Target.createTarget', { url: 'about:blank' });
      const { sessionId: S } = await browser.send('Target.attachToTarget', { targetId, flatten: true });
      await browser.send('Page.enable', {}, S);
      await browser.send('Runtime.enable', {}, S);
      await browser.send('Page.addScriptToEvaluateOnNewDocument', { source: `(${initScript.toString()})(${JSON.stringify(payloads)})` }, S);
      await metrics(S, 1680);
      await navigate(browser, S, `${BASE}/`);
      const ready =
        state === 'populated'
          ? "document.querySelectorAll('#wall .ship').length===6 && document.querySelectorAll('#qlist .qcard').length===2"
          : state === 'unknown'
            ? "document.querySelectorAll('#wall .ship').length===6 && !!document.getElementById('inboxcount')"
            : "!!document.querySelector('#wall .wall-empty')";
      await waitFor(browser, S, `!!window.__gateInstalled && (${ready})`, 15000, `${state}: first render`, "({installed:!!window.__gateInstalled,ships:document.querySelectorAll('#wall .ship').length,questions:document.querySelectorAll('#qlist .qcard').length,hero:!!document.querySelector('#wall .wall-empty')})");
      let drill = null;
      if (state !== 'empty') {
        // Select the first ship so the drill-in (crew rows, control bar, feeds) renders and
        // is scanned too. Non-fatal: a partial render still widens the scanned surface.
        await evalIn(browser, S, "(()=>{const b=document.querySelector('#wall .ship'); if(b) b.click(); return !!b})()");
        try {
          await waitFor(browser, S, "(document.getElementById('drilltitle')||{}).textContent.trim()!=='SHIP · NONE SELECTED'", 4000, 'drill-in render');
          drill = 'rendered';
        } catch {
          drill = 'not-rendered';
        }
        await settle(S);
        console.log(`  (drill-in: ${drill})`);
      }

      for (const theme of THEMES) {
        await evalIn(browser, S, `document.documentElement.dataset.theme=${JSON.stringify(theme)}; true`);
        for (const width of WIDTHS) {
          await metrics(S, width);
          await settle(S);
          const layout = await evalIn(browser, S, `(${checksScript.toString()})(${JSON.stringify({ width, theme, state })})`);
          const o = await evalIn(browser, S, `(${overflowScript.toString()})(${JSON.stringify({ width, page: 'console', maxOffenders: MAX_OFFENDERS })})`);
          // MOCKUP FIDELITY: the mockup is the LCARS design with a ship selected, so the
          // group runs on lcars + populated (structural, hence width-independent).
          let fid = null;
          if (theme === 'lcars' && state === 'populated') {
            fid = await evalIn(browser, S, `(${fidelityScript.toString()})(${JSON.stringify({ fixtures })})`);
          }
          // OP-13 superset parity: needs the populated fleet drilled into a ship; run on
          // both themes at a desktop width (full affordances) + a phone width (S15).
          let sup = null;
          if (state === 'populated' && SUPERSET_WIDTHS.includes(width)) {
            sup = await evalIn(browser, S, `(${supersetScript.toString()})(${JSON.stringify({ fixtures: bridge, width })})`);
          }
          // The unknown-vs-known inbox badge: structural, so run it once per state at a
          // single theme+width rather than in every cell.
          let inboxUx = [];
          if (theme === 'lcars' && width === 1680 && state !== 'empty') {
            inboxUx = await evalIn(browser, S, `(${inboxUnknownScript.toString()})(${JSON.stringify({ state })})`);
          }
          const checks = tagChecks([...layout, ...overflowChecks(o, width, 'console', theme, state), ...(fid ? fidelityChecks(fid) : []), ...(sup ? supersetChecks(sup, bridgeUnwired) : []), ...inboxUx], theme);
          await shot(S, `after-${width}-${state}-${theme}.png`);
          record({ width, theme, state, drill, checks, overflow: overflowBlock(o, width), fidelity: fid, superset: sup });
        }
      }
      await browser.send('Target.closeTarget', { targetId });
    }
  } finally {
    process.off('SIGINT', onInt);
    await cleanup();
  }
  return { results, chromeVersion: launched.version.Browser, servedAssets };
}

async function main() {
  const chrome = findChrome();
  if (!chrome) {
    console.error('flagbridge-gate: no Chrome/Chromium found (google-chrome, google-chrome-stable, chromium, ~/.cache/puppeteer). Not downloading one. Set FLAGBRIDGE_GATE_CHROME.');
    process.exit(2);
  }
  // Resolve the target BEFORE anything else, and say plainly which one it is: a verdict
  // read as "current main" must never quietly be about production.
  let treeConsole = null;
  let password;
  if (EXTERNAL_URL) {
    BASE = EXTERNAL_URL;
    password = readPassword(); // never printed
    console.log(`flagbridge-gate: target=${BASE} (EXTERNAL, via FLAGBRIDGE_GATE_URL) — provenance is checked against this tree below`);
  } else {
    treeConsole = await spawnTreeConsole();
    // Registered immediately: a throw anywhere below (or a Ctrl-C) must not orphan the
    // console we just started.
    process.on('exit', () => treeConsole && treeConsole.stop());
    for (const sig of ['SIGINT', 'SIGTERM']) process.on(sig, () => { if (treeConsole) treeConsole.stop(); process.exit(130); });
    BASE = treeConsole.base;
    password = treeConsole.password;
    console.log(`flagbridge-gate: target=${BASE} (spawned from ${treeConsole.bin.replace(REPO + '/', '')}) — set FLAGBRIDGE_GATE_URL to drive an existing console instead`);
  }
  // Derived from the mockup up-front: a missing/moved anchor must stop the run loudly.
  const fixtures = readMockupFixtures();
  const bridge = readBridgeFixtures();
  const bridgeUnwired = Object.entries(bridge.anchors).filter(([, a]) => a.fn && !a.fn.wired).map(([k]) => k);
  console.log(`flagbridge-gate: OP-13 superset parity from bridge/viewer (${Object.keys(bridge.anchors).length} capabilities` + (bridgeUnwired.length ? `, ${bridgeUnwired.join('/')} UNWIRED in the bridge` : '') + ')');
  console.log(`flagbridge-gate: mockup fixtures cut from ${MOCKUP.replace(REPO + '/', '')} (${fixtures.p_targets.length} P-target annotations)`);
  mkdirSync(OUT, { recursive: true });

  let run;
  try {
    run = await runGate(chrome, password, fixtures, bridge, bridgeUnwired);
  } catch (e) {
    if (!(e instanceof TransientError) && !TRANSIENT_RE.test(String(e.message))) throw e;
    // The console may be mid-restart (a crew deploy). Wait and try once more.
    console.log(`flagbridge-gate: console unreachable (${String(e.message).split('\n')[0].slice(0, 120)}) — waiting 20 s and retrying once`);
    await sleep(20000);
    run = await runGate(chrome, password, fixtures, bridge, bridgeUnwired);
  }
  const { results, chromeVersion, servedAssets } = run;

  // ---- TARGET PROVENANCE: does the console we just measured actually serve THIS tree?
  // Every group above judges our console against tree-side sources of truth, so a target
  // serving different bytes makes all of them describe a different build. One loud check,
  // the same mechanism the inbox group uses for its binary.
  const targetProv = artifactProvenance({ kind: 'served', base: BASE, observed: servedAssets });
  // DISCLOSE THE TAUTOLOGY. A debug console serves viewer/ from disk (rust-embed is
  // dynamic under cfg(debug_assertions)), so this comparison holds the tree against
  // itself: it confirms the UX verdict is about this tree, but proves NOTHING about what
  // a release build would embed. Measured 2026-09-07: with a new asset in the tree and
  // absent from the release binary, this check passed green on the debug target.
  const debugTarget = !EXTERNAL_URL && /\/target\/debug\//.test(String((treeConsole && treeConsole.bin) || ''));
  const targetDetail = targetProv.detail + (debugTarget && !targetProv.stale ? ' — NOTE: a debug console serves viewer/ from disk, so this is tautological; embed parity is proven by release_embed_parity below' : '');
  console.log(`\ntarget provenance: ${targetDetail}`);
  // The codified catch: a viewer file in the tree but absent from the RELEASE binary.
  const embed = await releaseEmbedParity(viewerAssetPaths());
  console.log(`release embed parity: ${embed.detail}`);
  results.push({
    width: 0, theme: '-', state: 'target',
    checks: [
      { id: 'target_serves_current_tree', pass: !targetProv.stale, detail: targetDetail, expected_red: false },
      { id: 'release_embed_parity', pass: !embed.stale, detail: embed.detail, expected_red: false },
    ],
  });

  // ---- OP-15: the Fleet-Inbox oracle (its own private console + fake ship; the operator's
  // dock is never touched). Non-vacuity: `checked === 0` is a LOUD failure, never a skip.
  console.log('\ninbox oracle (private console + fake ship raising questions over the wire):');
  const inbox = await runInboxOracle();
  for (const r of inbox.results || []) console.log(`  ${r.pass ? 'PASS' : 'FAIL'} ${r.id.padEnd(42)} ${r.detail}${r.premise === 'ok' ? '' : `   [${r.premise}]`}`);
  const inboxChecks = [
    { id: 'inbox_non_vacuous', pass: inbox.checked > 0, detail: inbox.checked > 0 ? `${inbox.checked} properties exercised end-to-end` : `checked=0 — the oracle proved NOTHING${inbox.error ? ': ' + inbox.error : ''}` },
    ...(inbox.results || []).map((r) => ({ id: `inbox_${r.id}`, pass: r.pass, detail: r.detail })),
  ];
  for (const c of inboxChecks) c.expected_red = false;
  results.push({ width: 0, theme: '-', state: 'inbox', checks: inboxChecks });
  console.log(`  inbox: checked=${inbox.checked} failing=[${(inbox.failing || []).join(', ')}]`);

  // ---- DOC-VS-CODE: docs asserting a shipped state, checked against the TREE (never
  // against another doc — that is how ledger [S5.4] went green on a README overclaim).
  console.log('\ndoc-vs-code oracle (claims verified against the tree, never another doc):');
  const docs = runDocOracle();
  for (const d of docs.results.filter((r) => r.state !== 'TRUE'))
    console.log(`  ${d.state.padEnd(12)} ${d.doc}:${d.line}${d.missing.length ? `  missing[${d.missing.join(',')}]` : ''}\n      ${d.text.slice(0, 110)}`);
  const docChecks = [
    { id: 'docs_selftest', pass: docs.selftest.ok, detail: docs.selftest.ok ? 'the extractor tells TRUE/FALSE/PARTIAL/UNVERIFIABLE apart on known fixtures' : `EXTRACTOR BROKEN — ${docs.selftest.failures.join('; ')}` },
    { id: 'docs_non_vacuous', pass: docs.checked > 0, detail: docs.checked > 0 ? `${docs.checked} claims extracted from ${docs.docs_scanned} docs` : 'checked=0 — the extractor matched NOTHING; it proves nothing' },
    { id: 'docs_no_false_claims', pass: docs.counts.FALSE === 0, detail: `${docs.counts.FALSE} claim(s) name artifacts that do not exist` },
    { id: 'docs_no_partial_claims', pass: docs.counts.PARTIAL === 0, detail: `${docs.counts.PARTIAL} claim(s) are PARTIALLY true (never rounded up to pass)` },
    { id: 'docs_no_unverifiable_claims', pass: docs.counts.UNVERIFIABLE === 0, detail: `${docs.counts.UNVERIFIABLE} shipped-state claim(s) name nothing checkable` },
  ];
  const bst = selfTestBuckets();
  docChecks.push({ id: 'buckets_selftest', pass: bst.ok, detail: bst.detail });
  for (const c of docChecks) c.expected_red = false;
  results.push({ width: 0, theme: '-', state: 'docs', checks: docChecks });
  console.log(`  docs: checked=${docs.checked} ${JSON.stringify(docs.counts)} failing=${docs.failing.length}`);

  // A tag whose check passed in every case it applied to is stale: that is a hard failure
  // (the header's promise), so the set can never rot into silently tolerating a regression.
  const vacuous = EXPECTED_RED.filter((t) => {
    const applicable = results.filter((r) => t.themes.includes(r.theme) && r.checks.some((c) => c.id === t.id));
    return applicable.length > 0 && applicable.every((r) => r.checks.find((c) => c.id === t.id).pass);
  }).map((t) => t.id);

  const summary = summarize(results);
  summary.tag_vacuous = vacuous;
  summary.hard_failures += vacuous.length;
  const exitCode = summary.hard_failures ? 1 : 0;
  // WHAT THIS VERDICT IS ABOUT, recorded IN the artifact. A consumer that has to identify a
  // run from its directory NAME is guessing: the ledger's intent check globbed
  // `flagbridge-gate-main-*` and picked with `sorted()` — alphabetical, not chronological —
  // so it read a superseded run; and separately, runs written under any other prefix (the
  // default is `flagbridge-gate-<date>`) were invisible to that glob entirely. Both are the
  // same defect: identity inferred from a path. `commit` + `generated_at` make the artifact
  // self-identifying, so a selector can pick the newest run FOR A COMMIT exactly.
  const commit = (() => {
    try {
      return execFileSync('git', ['-C', REPO, 'rev-parse', '--short', 'HEAD'], { encoding: 'utf8' }).trim();
    } catch {
      return null;
    }
  })();
  const verdict = { schema: 'flagbridge-gate/4', commit, generated_at: new Date().toISOString(), date: DATE, target: BASE, target_kind: EXTERNAL_URL ? 'external' : 'tree-spawned', target_provenance: targetProv, release_embed_parity: embed, chrome: chromeVersion, out: OUT, exit_code: exitCode, expected_red: EXPECTED_RED, mockup: { path: MOCKUP.replace(REPO + '/', ''), p_targets: fixtures.p_targets }, superset: { source: 'bridge/viewer', anchors: bridge.anchors, bridge_unwired: bridgeUnwired }, summary, inbox, docs, results };
  writeFileSync(join(OUT, 'verdict.json'), JSON.stringify(verdict, null, 2));
  console.log('\n' + renderTable(results));
  console.log('\n' + renderOffenders(results));
  for (const id of vacuous) console.log(`\nTAG VACUOUS: expected_red '${id}' passed in every applicable case — remove it from EXPECTED_RED (counted as a hard failure)`);
  // Print the AGGREGATE state per capability, not the first case's — reading one case and
  // labelling it PRESENT is how the table came to say PRESENT while the summary said MISSING.
  const stateOfCap = (b, id) => (b.partial.includes(id) ? 'PARTIAL ' : b.missing.includes(id) ? 'MISSING ' : 'PRESENT ');
  const caseNote = (b, id) => (b.partial.includes(id) ? `passes ${b.cases[id].pass.join(',')} · FAILS ${b.cases[id].fail.join(',')} — ` : '');
  const detailFor = (key, id, wantFail) => {
    const row = results.find((r) => r[key] && r[key][id] && !r[key][id].skipped && (wantFail ? !r[key][id].pass : true));
    return row ? row[key][id] : null;
  };
  const fid = summary.fidelity;
  if (fid.checked) {
    console.log(`\nMOCKUP FIDELITY (vs ${MOCKUP.replace(REPO + '/', '')}; lcars × populated):`);
    for (const id of Object.keys(fid.cases)) {
      const x = detailFor('fidelity', id, fid.failing.includes(id)) || {};
      const st = fid.partial.includes(id) ? 'PARTIAL ' : fid.missing.includes(id) ? 'RED     ' : 'MATCHES ';
      console.log(`  ${st} ${id.padEnd(26)} ${caseNote(fid, id)}${x.detail}${x.probe_ok === false ? '   [MATCHER BROKEN: ' + x.probe_detail + ']' : ''}`);
    }
    if (fid.matcher_broken.length) console.log(`  !! matcher(s) failed to recognise the mockup: ${fid.matcher_broken.join(', ')}`);
  }
  const sup = summary.superset;
  if (sup.checked) {
    console.log(`\nOP-13 SUPERSET PARITY (vs bridge/viewer; populated + drilled, ${SUPERSET_WIDTHS.join('/')}px):`);
    for (const id of Object.keys(sup.cases)) {
      const failing = sup.missing.includes(id) || sup.partial.includes(id);
      const x = detailFor('superset', id, failing) || {};
      const a = bridge.anchors[id.split('_')[0]] || {};
      const anch = a.fn ? `${a.fn.name}():${a.fn.line}` : a.markup || '';
      console.log(`  ${stateOfCap(sup, id)} ${id.padEnd(24)} ${String(anch).padEnd(24)} ${caseNote(sup, id)}${x.detail}${x.probe_ok === false ? '  [MATCHER BROKEN]' : ''}`);
    }
    for (const id of bridgeUnwired) console.log(`  n/a      ${id.padEnd(24)} ${'dead code in bridge'.padEnd(24)} defined but never called — no parity requirement`);
  }
  for (const v of summary.bucket_violations) console.log(`\nBUCKET VIOLATION: ${v} — the buckets must be a partition; this is a bug in summarize() (counted as a hard failure)`);
  const ov = summary.overflow;
  console.log(
    `\nflagbridge-gate: ${summary.pass}/${summary.total} checks pass · ${summary.expected_red_failing} expected_red failing · ${summary.hard_failures} HARD failures → exit ${exitCode}` +
      `\nsuperset: ${sup.checked ? `${sup.missing.length} MISSING (${sup.missing.join(', ') || 'none'}) · ${sup.partial.length} PARTIAL (${sup.partial.map((id) => `${id} fails ${sup.cases[id].fail.join(',')}`).join('; ') || 'none'}) · ${sup.present.length} present of ${Object.keys(sup.cases).length}` : 'not run'}` +
      `\nfidelity: ${fid.checked ? `${fid.missing.length} RED (${fid.missing.join(', ') || 'none'}) · ${fid.partial.length} PARTIAL (${fid.partial.join(', ') || 'none'}) of ${Object.keys(fid.cases).length} groups` : 'not run'}` +
      `${summary.bucket_violations.length ? `\nbucket violations: ${summary.bucket_violations.length} (present ∩ missing ∩ partial must be empty)` : ''}` +
      `\noverflow totals: clipped=${ov.clipped} ellipsized_no_title=${ov.ellipsized_no_title} overrun=${ov.overrun} overlap=${ov.overlap} rail_tight=${ov.rail_tight} sweep_rows_failing=${ov.sweep_rows_failing} min_font_failing=${ov.min_font_failing} selftest_failing=${ov.selftest_failing}`,
  );
  console.log(`verdict: ${join(OUT, 'verdict.json')}`);
  if (treeConsole) treeConsole.stop();
  process.exit(exitCode);
}

async function navigate(browser, S, url) {
  const loaded = new Promise((res) => browser.on(S, 'Page.loadEventFired', () => res()));
  const r = await browser.send('Page.navigate', { url }, S);
  if (r && r.errorText) throw new TransientError(`navigate ${url}: ${r.errorText}`);
  await Promise.race([loaded, sleep(15000)]);
}

/** The static viewer assets this tree holds, as the routes the console serves them on.
 *  Only `flagbridge/viewer/assets/*` — `index.html`/`login.html` are served through routes
 *  that redirect or inject state, so a byte comparison there would false-fail. */
function viewerAssetPaths() {
  const dir = join(REPO, 'flagbridge/viewer/assets');
  if (!existsSync(dir)) return [];
  // Files only — a subdirectory (e.g. assets/fonts/) is not a served route and would 404.
  return readdirSync(dir, { withFileTypes: true })
    .filter((e) => e.isFile() && !e.name.startsWith('.'))
    .map((e) => `/assets/${e.name}`)
    .sort();
}

/** IN-PAGE: fetch each asset from the live target and hash it, so the comparison is against
 *  the bytes the target actually serves rather than anything it claims about itself. */
async function servedAssetsScript(paths) {
  const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, '0')).join('');
  const out = [];
  for (const p of paths) {
    try {
      const r = await fetch(p, { cache: 'no-store' });
      if (!r.ok) {
        out.push({ path: p, error: `HTTP ${r.status}` });
        continue;
      }
      const buf = await r.arrayBuffer();
      out.push({ path: p, bytes: buf.byteLength, sha256: hex(await crypto.subtle.digest('SHA-256', buf)) });
    } catch (e) {
      out.push({ path: p, error: String((e && e.message) || e).slice(0, 80) });
    }
  }
  return out;
}

async function evalIn(browser, S, expression, awaitPromise = false) {
  const r = await browser.send('Runtime.evaluate', { expression, awaitPromise, returnByValue: true }, S);
  if (r.exceptionDetails) throw new Error(`page eval failed: ${r.exceptionDetails.text || 'exception'} ${(r.exceptionDetails.exception || {}).description || ''}`.slice(0, 600));
  return r.result ? r.result.value : undefined;
}

/** Poll an in-page condition. A timeout is NOT assumed transient: it reports the observed
 *  state (via `probeExpr`) so a real render regression fails loudly instead of being retried. */
async function waitFor(browser, S, expression, timeoutMs, label, probeExpr) {
  const deadline = Date.now() + timeoutMs;
  let lastNetErr = null;
  while (Date.now() < deadline) {
    try {
      if (await evalIn(browser, S, `!!(${expression})`)) return;
      lastNetErr = null;
    } catch (e) {
      lastNetErr = e; // page mid-navigation / gone
    }
    await sleep(100);
  }
  if (lastNetErr) throw new TransientError(`${label}: page unreachable while waiting (${String(lastNetErr.message).slice(0, 80)})`);
  let observed = '';
  if (probeExpr) {
    try {
      observed = JSON.stringify(await evalIn(browser, S, probeExpr));
    } catch {
      /* ignore */
    }
  }
  throw new Error(`timeout waiting for ${label}${observed ? ` — observed ${observed}` : ''}`);
}

// A capability/group is probed once per CASE (theme × width). Collapsing those cases with
// `(pass ? present : missing).add(id)` puts anything that passes in one case and fails in
// another into BOTH sets at once — the S14 contradiction. Bucket per capability instead,
// so a mixed result gets the third state it actually has (PARTIAL) rather than two
// contradictory ones. `cases` keeps the per-case split so PARTIAL is actionable.
function bucketByCase(acc) {
  const present = [], missing = [], partial = [], cases = {};
  for (const [id, v] of acc) {
    cases[id] = { pass: v.pass.slice().sort(), fail: v.fail.slice().sort() };
    if (v.fail.length === 0) present.push(id);
    else if (v.pass.length === 0) missing.push(id);
    else partial.push(id);
  }
  return { present: present.sort(), missing: missing.sort(), partial: partial.sort(), cases };
}

// The impossible state made impossible rather than merely absent: the three buckets are a
// partition, so any pairwise intersection is a bug in this aggregation itself. Reported as
// a LOUD hard failure — never silently reconciled.
function assertDisjoint(group, b) {
  const viol = [];
  for (const [an, a, bn, c] of [['present', b.present, 'missing', b.missing], ['present', b.present, 'partial', b.partial], ['missing', b.missing, 'partial', b.partial]]) {
    const both = a.filter((id) => c.includes(id));
    if (both.length) viol.push(`${group}: ${both.join(', ')} in BOTH ${an} and ${bn}`);
  }
  return viol;
}

// Teeth for the assertion above: a detector that has quietly stopped detecting reports the
// same clean run as a genuinely clean one. Prove on EVERY run that assertDisjoint still
// fires on a known-overlapping input, and that a partition still passes.
function selfTestBuckets() {
  const overlapping = { present: ['A', 'B'], missing: ['B'], partial: [] };
  const clean = { present: ['A'], missing: ['B'], partial: ['C'] };
  const caught = assertDisjoint('selftest', overlapping);
  const quiet = assertDisjoint('selftest', clean);
  // Also prove the bucketer itself partitions a mixed capability rather than double-filing it.
  const b = bucketByCase(new Map([['M', { pass: ['x'], fail: ['y'] }], ['P', { pass: ['x'], fail: [] }], ['G', { pass: [], fail: ['y'] }]]));
  const partitions = b.partial.join() === 'M' && b.present.join() === 'P' && b.missing.join() === 'G';
  const ok = caught.length === 1 && quiet.length === 0 && partitions;
  return { ok, detail: ok ? 'assertDisjoint fires on an overlapping input, stays quiet on a partition, and bucketByCase files a mixed capability as PARTIAL only' : `DETECTOR BROKEN — caught=${caught.length} (want 1) quiet=${quiet.length} (want 0) partitions=${partitions}` };
}

function summarize(results) {
  let total = 0, pass = 0, red = 0, hard = 0;
  const overflow = { clipped: 0, ellipsized_no_title: 0, overrun: 0, overlap: 0, rail_tight: 0, sweep_rows_failing: 0, min_font_failing: 0, selftest_failing: 0 };
  const fidAcc = new Map(), supAcc = new Map();
  const fidelity = { groups: 0, matcher_broken: new Set() };
  const superset = { checked: 0, matcher_broken: new Set() };
  const note = (acc, id, ok, label) => {
    if (!acc.has(id)) acc.set(id, { pass: [], fail: [] });
    acc.get(id)[ok ? 'pass' : 'fail'].push(label);
  };
  for (const r of results) {
    for (const c of r.checks) {
      total++;
      if (c.pass) pass++;
      else if (c.expected_red) red++;
      else hard++;
    }
    const label = `${r.theme}@${r.width}`;
    // NOT gated on r.overflow: these groups run on rows that need not carry an overflow
    // block, and an early `continue` here would silently zero a whole group.
    if (r.superset) {
      for (const [id, x] of Object.entries(r.superset)) {
        if (x.skipped) continue;
        superset.checked++;
        note(supAcc, id, x.pass, label);
        if (!x.probe_ok) superset.matcher_broken.add(id);
      }
    }
    if (r.fidelity) {
      for (const [id, x] of Object.entries(r.fidelity)) {
        fidelity.groups++;
        note(fidAcc, id, x.pass, label);
        if (!x.probe_ok) fidelity.matcher_broken.add(id);
      }
    }
    const o = r.overflow;
    if (!o) continue;
    overflow.clipped += o.clipped;
    overflow.ellipsized_no_title += o.ellipsized_no_title;
    overflow.overrun += o.overrun;
    overflow.overlap += o.overlap;
    overflow.rail_tight += o.rail_tight;
    if (o.sweep_rows_ok === false) overflow.sweep_rows_failing++;
    if (o.min_font_ok === false) overflow.min_font_failing++;
    if (!o.selftest) overflow.selftest_failing++;
  }
  const supB = bucketByCase(supAcc), fidB = bucketByCase(fidAcc);
  const bucket_violations = [...assertDisjoint('superset', supB), ...assertDisjoint('fidelity', fidB)];
  hard += bucket_violations.length;
  return {
    total, pass, expected_red_failing: red, hard_failures: hard, overflow, bucket_violations,
    // `failing` = missing ∪ partial: anything not clean in every case. Kept so a consumer
    // reading only `failing` can never read a PARTIAL as a pass.
    fidelity: { checked: fidelity.groups, failing: [...fidB.missing, ...fidB.partial].sort(), missing: fidB.missing, partial: fidB.partial, cases: fidB.cases, matcher_broken: [...fidelity.matcher_broken].sort() },
    superset: { checked: superset.checked, present: supB.present, missing: supB.missing, partial: supB.partial, cases: supB.cases, matcher_broken: [...superset.matcher_broken].sort() },
  };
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
  return [line(head), line(w.map((n) => '-'.repeat(n))), ...rows.map(line), '', '* RED = failing but tagged expected_red (a known, scheduled fix, scoped to the theme it was measured in) — does not fail the gate'].join('\n');
}

function renderOffenders(results) {
  const lines = ['OFFENDERS (first 10 per case per category; path — "text" [x,y,w,h] detail):'];
  let any = false;
  for (const r of results) {
    const o = r.overflow;
    if (!o) continue;
    const cats = Object.entries(o.offenders).filter(([, v]) => v.length);
    if (!cats.length) continue;
    any = true;
    lines.push(`  ${r.state} ${r.theme} ${r.width}px`);
    for (const [cat, list] of cats)
      for (const x of list) lines.push(`    ${cat.padEnd(19)} ${x.path} — "${x.text}" [${x.rect.join(',')}] ${x.detail}`);
  }
  if (!any) lines.push('  none');
  return lines.join('\n');
}

main().catch((e) => {
  console.error(`flagbridge-gate: ${e.message}`);
  process.exit(1);
});
