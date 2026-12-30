// app.js — the Flag Bridge console: ONE unified full-bleed dashboard (OP-6) on the [data-theme]
// token seam. P1 (ux-spec §5, §9.2 C2–C6, §9.4 items 1–3): the console never lies about itself
// (derived liveness + backoff + pause-hidden), never destroys the operator's hands (keyed poll
// reconcile — a card holding focus, a user-chosen radio or typed text is never rebuilt), every
// submit ends in an explicit result (pending / ANSWERED / inline error / CONFIRM second press),
// a 404 never renders a phantom ship, and the wall ranks by attention in labelled groups.

import { rankFleet } from './ranking.mjs';
import { renderList, needsConfirm, confirmText } from './questions.mjs';
import { DockFlow } from './dock.mjs';
import { missionModel, progressBar } from './mission.mjs';
import { shipPlanBandHtml, toggleShipPlan } from './ship-plan-header.mjs';
import { activityModel, trafficModel } from './activity.mjs';
import { ArmState } from './picker.mjs';
import { SettingsModel, THEMES, ARM_WINDOW_MIN } from './settings.mjs';
import { deviceMode } from './phone.mjs';
import { groupClients, SOURCE } from './clients.mjs';
import { silenceOf } from './silence.mjs';
import { undockOffer, undockConfirmMessage } from './undock.mjs';

const VISIBLE_ACTIVITY = 40;
const VISIBLE_BUS = 25;
const POLL_MS = 2000;
const POLL_MAX_MS = 15000;
const STALE_AFTER_S = 8;

const esc = (s) =>
  String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fmtBar = (pb) => (pb && typeof pb === 'object' ? `${pb.done ?? '?'}/${pb.total ?? '?'}` : String(pb ?? '—'));
const hhmm = (ms) => {
  const d = new Date(ms);
  const p = (n) => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}`;
};

// ---- (C3) api(): an explicit error contract. 2xx → the parsed body; non-2xx / network error →
// {ok:false,status,error}. Callers test `failed(res)` and RENDER the failure — never silent.
async function api(url, opts) {
  try {
    const r = await fetch(url, opts);
    if (r.status === 401) {
      location.href = `/login?reason=expired&next=${encodeURIComponent(location.pathname)}`;
      return { ok: false, status: 401, error: 'session expired' };
    }
    let body = null;
    try {
      body = await r.json();
    } catch (_) {
      body = null;
    }
    if (!r.ok) {
      // w2's `/api/ships/:id` 404 is `{ok:false,status:404,error}`; older bodies carry `error` only.
      return { ok: false, status: r.status, error: (body && (body.error || body.message)) || r.statusText || `HTTP ${r.status}` };
    }
    return body;
  } catch (e) {
    return { ok: false, status: 0, error: String((e && e.message) || e || 'network error') };
  }
}
const failed = (res) => !res || res.ok === false;
const failText = (res) => (res && res.status ? `HTTP ${res.status}` : (res && res.error) || 'network error');

const shipLabel = (s) => s.callsign || s.nickname || s.endpoint || s.instance_id || '—';
const roleDisplay = (r) => (r === 'controller' ? 'XO' : r === 'worker' ? 'Crew' : r || '');
const id6 = (s) => String(s || '').slice(-6);
// A pane's VISIBLE name. Operator 2026-09-07: "there are long light blue guid looking agent titles,
// use their nicknames, they actually have them" — the tile's green/red STATE line was interpolating
// the raw pane id while the header directly above it already showed the nickname, so one tile
// carried both. The fallback is the SHORT id, not the bare one: a pane that has not registered a
// label still must not put a guid on screen, which is the thing being complained about. One helper
// rather than four call sites, so the identity cannot drift between the header and the state line.
const paneName = (sum) => (sum && sum.label) || id6(sum && sum.id);

// (§9.4 item 3) identified = has a label AND crew panes have reported (w2's `identified` wins
// when present). An unreported ship renders as UNIDENTIFIED · <id6>, never as a bare "—".
const isIdentified = (s, crewCount) =>
  typeof s.identified === 'boolean' ? s.identified : !!(s.callsign || s.nickname) && (crewCount ?? s.crew ?? 0) > 0;
const displayName = (s, crewCount) => (isIdentified(s, crewCount) ? shipLabel(s) : `UNIDENTIFIED · ${id6(s.instance_id)}`);

// health (a string today; w2 may normalise to an enum object {kind}) → card state + dot class.
function healthClass(health) {
  const raw = health && typeof health === 'object' ? health.kind : health;
  const h = String(raw || '').toLowerCase();
  if (h === 'online') return { card: 'online', dot: 'ok', label: 'fresh', kind: 'Online' };
  if (h === 'degraded') return { card: 'stale', dot: 'warn', label: 'STALE', kind: 'Degraded' };
  if (h === 'unpaired') return { card: 'dark', dot: 'dark', label: 'UNPAIRED', kind: 'Unpaired' };
  return { card: 'dark', dot: 'dark', label: 'DARK', kind: 'LinkLost' };
}
function planPill(plan, dark) {
  if (dark) return { cls: 'dark', label: 'Dark' };
  const st = String((plan && plan.state) || '').toUpperCase();
  if (st === 'IN_FLIGHT') return { cls: 'flight', label: 'In Flight' };
  if (st === 'COMPLETE') return { cls: 'done', label: 'Complete' };
  if (st === 'NONE' || st === '') return { cls: 'none', label: plan ? 'No plan loaded' : 'No plan' };
  return { cls: 'none', label: st };
}

let lastQuestions = { questions: [] };
let selectedShip = null;
let lastShipDetail = null;
let armState = new ArmState();
let controlBuiltFor = null;
let shipTerm = null;
let shipWs = null;
let shipViewFor = null;
let shipPaneKey = ''; // the pane-id set the tile grid was built for
// Is the CONSOLE -> SHIP link down right now? (distinct from the browser -> console socket)
let shipLinkDown = false;
// (a) keyed reconcile state
const wallEls = new Map(); // instance_id -> {hash, el}
let wallOrder = '';
const cardEls = new Map(); // question id -> {hash, el}
let cardOrder = '';
// DIV4: the inbox shows the first N questions as full cards; the rest fold into a "+N MORE" strip.
// Clicking a strip row expands THAT question (adds its id here) so it renders as a full card.
const MAX_INBOX_CARDS = 5;
const inboxExpanded = new Set(); // question ids the operator clicked to expand from the +N-more strip
const drafts = new Map(); // question id -> {optionKey, text}
const answered = new Map(); // question id -> {text, at} (local flip until the poll reflects it)
const confirmArmed = new Map(); // question id -> timeout (CONFIRM second press window)
let feedHash = '';
let crewHash = '';
let subHash = '';

// ---- SETTINGS ----
const SETTINGS_KEY = 'nostromo-flag-settings';
function loadSettings() {
  try {
    return JSON.parse(localStorage.getItem(SETTINGS_KEY) || '{}');
  } catch (_) {
    return {};
  }
}
const settings = new SettingsModel(loadSettings());
function saveSettings() {
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(settings.toJSON()));
  } catch (_) {
    /* private mode / quota */
  }
}
const THEME_LABELS = { lcars: 'LCARS · Star Trek (default)', crt: 'CRT green', light: 'Light', dark: 'Dark', graphite: 'Graphite · orange' };
function applySettings() {
  const c = settings.console;
  // LCARS is the default (operator order 2026-09-06); an unknown persisted value falls back to it.
  const theme = THEMES.includes(c.theme) ? c.theme : 'lcars';
  document.documentElement.dataset.theme = theme;
  document.body.classList.toggle('reduced-motion', !!c.reducedMotion);
  document.body.classList.toggle('read-only', !!c.globalReadOnly);
  // P2.1: the sweep's ◱ THEME pill always shows the CURRENT theme name
  const tn = document.getElementById('themename');
  if (tn) tn.textContent = theme.toUpperCase();
  const tt = document.getElementById('themetoggle');
  if (tt) tt.title = `Theme: ${THEME_LABELS[theme] || theme} — click to cycle`;
  const sel = document.getElementById('setTheme');
  if (sel && sel.value !== theme) sel.value = theme;
}
// P2.1 (mockup fidelity): one click cycles the theme in the sweep itself and persists it.
function cycleTheme() {
  const i = THEMES.indexOf(settings.console.theme);
  settings.setTheme(THEMES[(i + 1) % THEMES.length]);
  saveSettings();
  applySettings();
}
const reducedMotion = () =>
  !!settings.console.reducedMotion || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

// ---- (C2) derived liveness: LIVE / STALE ≥8 s / LINK LOST, with an "updated Ns ago" stamp ----
const link = { state: 'connecting', lastOk: 0, failures: 0, error: '' };
function renderLink() {
  const pill = document.getElementById('linkpill');
  const badge = document.getElementById('badge');
  if (!pill || !badge) return;
  const age = link.lastOk ? Math.max(0, Math.round((Date.now() - link.lastOk) / 1000)) : null;
  let st = link.state;
  if (st === 'live' && age != null && age >= STALE_AFTER_S) st = 'stale';
  pill.className = `pill-btn sw-pill ${st}`; // keep .sw-pill (the mockup's sweep-pill class)
  badge.textContent =
    st === 'live'
      ? `LIVE · updated ${age ?? 0}s ago`
      : st === 'stale'
        ? `STALE · updated ${age}s ago`
        : st === 'lost'
          ? `LINK LOST${age != null ? ` · last ${age}s ago` : ''}${link.error ? ` · ${link.error}` : ''}`
          : 'connecting…';
}
function markLinkOk() {
  link.state = 'live';
  link.lastOk = Date.now();
  link.failures = 0;
  link.error = '';
  renderLink();
}
function markLinkFail(err) {
  link.failures += 1;
  link.state = 'lost';
  link.error = err || '';
  renderLink();
}

// ============ P2.1 (1)+(5): fleet-online pill + footer ============
// ● ONLINE reflects the FLEET (all docked ships online → ONLINE · n/N; some → DEGRADED; none →
// OFFLINE; no ships → NO SHIPS) — distinct from #linkpill, this console's own link liveness.
function renderFleetOnline(total, online) {
  // the mockup's ● ONLINE pill: the word stays ONLINE (it names the readout), the count says how
  // many are, and the dot's hue says whether that is all (ok) / some (warn) / none (crit)
  let cls;
  if (!total) cls = 'dark';
  else if (online === total) cls = 'ok';
  else if (online > 0) cls = 'warn';
  else cls = 'crit';
  const txt = total ? `ONLINE · ${online}/${total}` : 'ONLINE · 0 SHIPS';
  const pill = document.getElementById('onlinepill');
  const t = document.getElementById('onlinetext');
  if (pill) pill.className = `pill-btn sw-pill fleet ${cls}`; // keep .sw-pill (the mockup's sweep-pill class)
  if (t) t.textContent = txt;
  if (pill) pill.title = total ? `${online} of ${total} docked ships online` : 'no ships docked';
  const foot = document.getElementById('footonline');
  if (foot) {
    foot.className = `online ${cls}`;
    foot.innerHTML = `<span class="dot ${cls}"></span> ${esc(txt)}`;
  }
}

// ============ FLEET WALL — (V10) ranking-shape mapping + labelled attention groups ============
function planProgress(s) {
  const dod = s.dod && typeof s.dod === 'object' ? s.dod : null;
  const steps = s.steps && typeof s.steps === 'object' ? s.steps : null;
  const pct = dod && dod.total ? Math.round((100 * (dod.done || 0)) / dod.total) : 0;
  return { dod, steps, pct };
}
// Map the API row to ranking.mjs's contract (openQuestions / health.kind / summaryStale /
// summaryAgeMs). Consumes w2's normalised fields when present, else derives them.
function toRankShape(s) {
  const hc = healthClass(s.health);
  return {
    ...s,
    nickname: shipLabel(s),
    // OP-15: `open_questions` is NULL when the console CANNOT READ this ship — never 0. Coercing
    // it here (`|| 0`) is what turns "I cannot see" into "nothing pending", which is the exact
    // confusion that cost an operator 47 minutes. Keep the three facts apart all the way to the
    // pixels: the count (null when unknown), whether it is known, and the last figure we could
    // stand behind.
    openQuestions: typeof s.open_questions === 'number' ? s.open_questions : null,
    openQuestionsKnown: s.open_questions_known === true || (s.open_questions_known === undefined && typeof s.open_questions === 'number'),
    openQuestionsLastKnown: typeof s.open_questions_last_known === 'number' ? s.open_questions_last_known : null,
    inboxState: typeof s.inbox_state === 'string' ? s.inbox_state : null,
    health: { kind: hc.kind, brokerOffline: !!s.broker_offline },
    summaryStale: hc.kind === 'Degraded',
    summaryAgeMs: typeof s.summary_age_ms === 'number' ? s.summary_age_ms : undefined,
    // #396's dock clock — the ONLY age a ship that never reported has. Typed, not coerced:
    // null means the console cannot say how long, which is not the same as zero.
    dockAgeMs: typeof s.dock_age_ms === 'number' ? s.dock_age_ms : null,
    // §9.8 / runbook 09: a console the operator did not dock is bound to this ship. The Rust card
    // sets `new_console_paired` (snake) from the ship's active-pairings list; ranking.mjs reads
    // `newConsolePaired` (camel) and raises the severity-3 "new console paired" attention row.
    newConsolePaired: !!s.new_console_paired,
    // F1 (S5.2): the ATTENTION alerts the Rust console computed (`fleet::attention_of`),
    // carried verbatim on the card as `s.alerts = [{severity, kind, reason, pane}]`. This
    // was a hardcoded `[]` — the whole server model was tested-green but never surfaced, so
    // the wall re-derived only the partial subset it could see. `ranking.mjs` now prefers
    // these server alerts (the complete, authoritative set).
    alerts: Array.isArray(s.alerts) ? s.alerts.filter((a) => a && typeof a.severity === 'number') : [],
    identified: isIdentified(s),
    _hc: hc,
  };
}
// A ship whose question count we CANNOT read needs the operator as much as one with a question:
// the honest reading of "unknown" is "go and look", not "nothing to do".
const inboxUnknown = (s) => !s.openQuestionsKnown;
const needsYou = (s) => inboxUnknown(s) || (s.openQuestions || 0) > 0;
const groupOf = (s) => (s._hc.card === 'dark' ? 'dark' : needsYou(s) ? 'needs' : 'running');
const GROUPS = [
  ['needs', 'NEEDS YOU'],
  ['running', 'RUNNING'],
  ['dark', 'DARK'],
];

// P2.1 mockup fidelity: the card's hue family — ONLINE (blue) · ACTIVE (orange: an online ship
// whose XO is working) · STALE (gold) · DARK (grey-violet). Drives the 14px stripe + the state tag.
const STATE_LABEL = { online: 'Online', active: 'Active', stale: 'Stale', dark: 'Dark' };
function cardStateOf(s) {
  const card = s._hc.card;
  if (card === 'online') return String(s.xo || '').toLowerCase() === 'busy' ? 'active' : 'online';
  if (card === 'stale') return 'stale';
  return 'dark';
}
function fmtAge(ms) {
  if (typeof ms !== 'number' || !Number.isFinite(ms) || ms < 0) return '—';
  const sec = Math.round(ms / 1000);
  if (sec < 60) return `${sec}s`;
  const min = Math.round(sec / 60);
  if (min < 60) return `${min}m`;
  const h = Math.floor(min / 60);
  return `${h}h ${min % 60}m`;
}
// OP-15, applied to TIMESTAMPS. A ship the console cannot reach has no freshness to state, and
// neither age field can be trusted to say so. Measured on a live ship at failed_polls=82,
// reachable=false, transport_health="link-lost": the server still sent `summary_age_ms: 0` AND
// re-stamped `last_seen_ms` to 4s ago — every FAILED poll bumps it. Rendered straight, both read
// "updated just now" for a ship that has been gone for minutes, in green, beside a LINK LOST
// badge. So the age claim is gated on the link, not on the number being present.
// Explicit signals only: an ABSENT reachable/stale keeps its old meaning (see openQuestionsKnown).
const linkDown = (s) => s.reachable === false || s.stale === true;
const freshText = (s) => (linkDown(s) ? '—' : fmtAge(s.summaryAgeMs));
// the SEGMENTED DoD meter (mockup): one segment per DoD item (capped at 12 segments, scaled)
function meterHtml(done, total, label) {
  const segs = total ? Math.max(1, Math.min(12, total)) : 6;
  const on = total ? Math.round((Math.min(done || 0, total) / total) * segs) : 0;
  let h = `<div class="meter" role="img" aria-label="${esc(label)}">`;
  for (let i = 0; i < segs; i++) h += `<span class="seg${i < on ? ' on' : ''}"></span>`;
  return `${h}<span class="lab tnum">${esc(label)}</span></div>`;
}
function linkBadge(s) {
  const k = s._hc.kind;
  if (k === 'Online') {
    // A ship that has never reported is ONLINE and says nothing else — which is how one
    // docked six hours ago read identically to one docked thirty seconds ago (#396). The
    // link verdict stays LIVE, because it IS live; what follows it is the silence, not a
    // freshness claim about data that was never sent.
    const q = silenceOf(s);
    const clock = q ? ` · <span class="silent ${esc(q.level)}" title="${esc(q.title)}">${esc(q.label)}${q.age === null ? ' ?' : ' ' + esc(fmtAge(q.age))}</span>` : '';
    return `<span class="linkb live"><span class="dot ok"></span>LIVE${clock}</span>`;
  }
  if (k === 'Degraded') return `<span class="linkb stale"><span class="dot warn"></span>STALE${typeof s.summaryAgeMs === 'number' ? ' · ' + esc(fmtAge(s.summaryAgeMs)) : ''}</span>`;
  if (k === 'Unpaired') return '<span class="linkb lost"><span class="dot crit"></span>UNPAIRED</span>';
  return '<span class="linkb lost"><span class="dot crit"></span>LINK LOST</span>';
}
// ============ PER-TILE MODE: an XO badge, or the ship's terms tiled ============
// Operator: "so if i want to show all of the terms tiled in the ship bridge, i can, so its like
// the original ship bridge, but with the ability to tile them for the entire fleet."
//
// WHAT A CREW TILE SHOWS, and why it is not a terminal. w4's measured data-path study
// (Documentation/PLANS/FLAG-BRIDGE-GRID-DATAPATH.md) recommends: "Tiles from /api/fleet,
// drill-in from the existing per-pane WS. Do not stream N full terminals to make thumbnails."
// It also found the trap that makes the naive version worse than useless: FIVE OF SIX crew panes
// are HEADLESS, and a headless pane's /scrollback is 117 bytes of HTTP 200 with an EMPTY `text`
// — because `pane_scrollback` reads `ring_text`, which a headless pane never fills. So a tile
// built the obvious way renders NOTHING AT ALL, silently, on five tiles out of six. Not raw
// JSON, which at least looks broken — blank, which looks finished.
// So a crew tile renders the pane MODEL that /api/fleet already carries (state, label, topic,
// model, headless), which is real per-pane information that updates on the 2s poll, and it says
// "headless" where that is what the pane is. Live bytes stay in the drill-in, one ship at a time.
const TILE_MODE_KEY = 'flagbridge.tilemode.v1';
const TILE_MODES = ['xo', 'crew'];
function loadTileMode() {
  try {
    const v = localStorage.getItem(TILE_MODE_KEY);
    return TILE_MODES.includes(v) ? v : 'xo'; // anything unrecognised means "never chosen"
  } catch (_) {
    return 'xo';
  }
}
let tileMode = loadTileMode();
function setTileMode(mode) {
  tileMode = TILE_MODES.includes(mode) ? mode : 'xo';
  try {
    localStorage.setItem(TILE_MODE_KEY, tileMode);
  } catch (_) {
    /* storage blocked — the choice still holds for this session */
  }
  document.body.classList.toggle('tiles-crew', tileMode === 'crew');
  for (const b of document.querySelectorAll('[data-tilemode]')) {
    b.setAttribute('aria-pressed', tileMode === 'crew' ? 'true' : 'false');
    const lbl = tileMode === 'crew' ? 'Show the XO only' : "Tile this ship's terms";
    b.title = lbl;
    b.setAttribute('aria-label', lbl);
  }
  renderFleet(lastFleet || { ships: [] }); // repaint the wall in the new mode
}
/** One pane, as a tile. The same fields the drill's crew chips use, so a pane reads the same
 *  in both places rather than growing a second vocabulary. */
function crewTileHtml(p) {
  const st = p.paused ? 'warn' : p.connected === false ? 'dark' : p.ready ? 'ok' : 'warn';
  const what = p.topic || roleDisplay(p.role) || '';
  // `headless` is stated, not hidden: it is WHY there is no terminal here, and an operator who
  // is not told reads the absence as a broken tile.
  const kind = p.headless ? '<span class="phl" title="stream-json session — its transcript lives in the drill-in">headless</span>' : '';
  return (
    `<div class="ptile ${st}">` +
    `<span class="dot ${st}"></span>` +
    `<span class="pn">${esc(p.label || p.id || '')}</span>` +
    `<span class="pw" title="${esc(what)}">${esc(what)}</span>` +
    `<span class="pm">${esc(p.model || '?')}</span>${kind}` +
    `</div>`
  );
}
function crewTilesHtml(s) {
  const panes = (s.crew_tiles && Array.isArray(s.crew_tiles.panes)) ? s.crew_tiles.panes : [];
  if (!panes.length) return `<div class="crewtiles empty"><span class="feedempty">no crew reported yet</span></div>`;
  // controller first, then the crew in roster order — the same order the drill uses
  const ordered = [...panes.filter((p) => p.role === 'controller'), ...panes.filter((p) => p.role !== 'controller')];
  return `<div class="crewtiles">${ordered.map(crewTileHtml).join('')}</div>`;
}

function shipCardHtml(s) {
  const st = cardStateOf(s);
  const dark = st === 'dark';
  const pill = planPill(s.plan, dark);
  const { dod, steps } = planProgress(s);
  const missionPlain = s.identified ? (s.plan ? s.plan.name || 'NO PLAN LOADED' : 'awaiting a MASTER_PLAN') : 'awaiting first XO report';
  const q = s.openQuestions;
  const qUnknown = inboxUnknown(s);
  const lastKnown = s.openQuestionsLastKnown;
  const qBadge = qUnknown
    ? `<span class="qbadge unknown" title="question count unknown — the console cannot read this ship's inbox${lastKnown != null ? ` (last known ${lastKnown})` : ''}">⚑ ?</span>`
    : q
      ? `<span class="qbadge">⚑ ${q}</span>`
      : '';
  const dodLab = dod ? `DoD ${dod.done ?? 0}/${dod.total ?? 0}` : 'DoD —';
  const stepsTxt = steps ? fmtBar(progressBar(steps.shipped ?? steps.done, steps.total)) : '—';
  const call = s.identified ? esc(shipLabel(s)) : `Unidentified<span class="id6">· ${esc(id6(s.instance_id))}</span>`;
  const tag = s.identified ? `<span class="state-tag ${st}">${STATE_LABEL[st]}</span>` : '<span class="state-tag none">No plan</span>';
  const prov = !s.identified ? `docked · ${esc(s.endpoint || '')}` : dark ? `last known · ${esc(s.login_host || s.endpoint || '')}` : esc(s.login_host || s.endpoint || '');
  // P2 overrun sweep: the mission is a 2-line clamp WITH the full text as its title; the footer
  // text sits in a .fmeta span (min-width:0 + overflow-wrap) so a long login@host wraps in-card.
  return (
    `<div class="stripe" aria-hidden="true"></div>` +
    `<div class="top"><button type="button" class="call" aria-pressed="${s.instance_id === selectedShip}" title="${esc(displayName(s))}">${call}</button>${tag}` +
    `<span class="xo">XO ${esc(s.xo || '—')}</span>${qBadge}` +
    `<button class="tilemode" type="button" data-tilemode aria-pressed="${tileMode === 'crew' ? 'true' : 'false'}" title="${tileMode === 'crew' ? 'Show the XO only' : "Tile this ship's terms"}" aria-label="${tileMode === 'crew' ? 'Show the XO only' : "Tile this ship's terms"}">▤</button></div>` +
    `<div class="mission" title="${esc(missionPlain)}">${esc(missionPlain)}</div>` +
    shipPlanBandHtml(s, { variant: 'home' }) +
    meterHtml(dod ? dod.done : 0, dod ? dod.total : 0, dodLab) +
    `<div class="metrics"><span class="plan-pill ${pill.cls}">${esc(pill.label)}</span><span>steps <b class="tnum">${esc(stepsTxt)}</b></span><span>crew <b class="tnum">${s.crew || 0}</b></span><span>fresh <b class="tnum">${esc(freshText(s))}</b></span></div>` +
    (tileMode === 'crew' ? crewTilesHtml(s) : '') +
    `<div class="foot">${linkBadge(s)}<span class="fmeta">${s.identified ? '' : '<span class="notrep">XO not reported yet · </span>'}${prov}</span></div>`
  );
}
// What the silent clock will actually DISPLAY. Hashing this (not `dockAgeMs`) is what keeps
// a ticking clock from re-rendering every card every second while still repainting the moment
// the text or the severity changes.
function silenceKey(s) {
  const q = silenceOf(s);
  return q ? `${q.level}:${q.age === null ? '?' : fmtAge(q.age)}` : null;
}
function shipCardHash(s) {
  return JSON.stringify([cardStateOf(s), s._hc.kind, s.xo, s.openQuestions, s.openQuestionsKnown, s.openQuestionsLastKnown, s.inboxState, s.plan, s.dod, s.steps, s.crew, s.login_host, s.endpoint, s.identified, s.callsign, s.nickname, typeof s.summaryAgeMs === 'number' ? Math.round(s.summaryAgeMs / 1000) : null,
    // the silent clock, hashed as its RENDERED form rather than raw ms: the card must
    // repaint when the displayed text changes and NOT once a second for every ship.
    // the mode, and a signature of the pane set: without these a card keeps its old body when the
    // operator flips modes or a crew pane appears, which is the "it did not update" class of bug.
    // Placed BEFORE silenceKey so the hash still ENDS `silenceKey(s)]);` — served_console asserts
    // that literal, and appending past it broke an assertion about a property I had not touched.
    tileMode,
    tileMode === 'crew' && s.crew_tiles && Array.isArray(s.crew_tiles.panes)
      ? s.crew_tiles.panes.map((p) => [p.id, p.label, p.role, p.ready, p.paused, p.connected, p.topic, p.model, p.headless].join('~')).join('|')
      : null,
    // ship-plan-header: repaint the card when the expander's data changes (plan.summary is in
    // s.plan already; workers/attention are separate fleet-object fields).
    JSON.stringify([s.workers || null, s.attention || null]),
    silenceKey(s)]);
}

// Pairing codes are minted by the ship's broker. This is an API reference.
const DOCK_CMD = 'POST /pairing/keys';

// P2 (operator order 2026-09-06): the 0-ships hero is the console's WELCOME — designed to the #333
// login welcome (gold stripe, elbow radius, display-face heading, purpose line) with a three-step
// registration strip. The docking command is a copyable code block with a SEPARATE copy pill.
function wallEmptyHtml() {
  return (
    `<div class="wall-empty panel welcome" id="welcome">` +
    `<span class="eyebrow">▚ No ships docked</span>` +
    `<h2 class="welcome-h">No ships docked — <span class="hl">welcome aboard</span></h2>` +
    `<p class="lede">The Flag Bridge shows every NOSTROMO ship that docks here — its XO, crew, mission progress and the questions it needs answered. Register your first ship in three steps.</p>` +
    `<ol class="steps reg">` +
    `<li class="step"><span class="n">01</span><div class="sbody"><span class="st">Mint a docking code on the ship</span>` +
    `<div class="cmdblock"><code class="cmd" id="dockcmd" data-scroll="x">${esc(DOCK_CMD)}</code><button class="copy" id="copycmd" type="button" aria-label="Copy the broker API route">Copy</button></div>` +
    `<span class="sd">Use the ship’s DOCKING panel or request a code from its authenticated broker API. Treat the code as a secret.</span></div></li>` +
    `<li class="step"><span class="n">02</span><div class="sbody"><span class="st">Paste it into DOCK A SHIP → VERIFY</span>` +
    `<span class="sd">The console decodes the code and shows the ship's endpoint and access scope before anything connects.</span></div></li>` +
    `<li class="step"><span class="n">03</span><div class="sbody"><span class="st">DOCK — the ship appears here</span>` +
    `<span class="sd">Within ~10 s its XO, crew, mission progress and open questions arrive on this wall.</span></div></li>` +
    `</ol>` +
    `<div class="welcome-actions"><button class="primary" id="emptydock" type="button">⚓ DOCK A SHIP</button>` +
    `<span class="ghost-note">Docking pairs this console with one ship's XO. Nothing is sent to a ship until you press DOCK.</span></div>` +
    `</div>`
  );
}

function renderDrillEmpty(msg) {
  teardownShipTerminal();
  shipViewFor = null;
  shipPaneKey = '';
  controlBuiltFor = null;
  lastShipDetail = null;
  crewHash = subHash = feedHash = cascadeHash = '';
  document.getElementById('drilldot').className = 'dot dark';
  document.getElementById('drilltitle').textContent = 'SHIP · NONE SELECTED';
  // An EXPANDED bridge with no ship in it covers the whole console with an empty panel and no
  // obvious way back to the wall. Losing the ship collapses it.
  document.body.classList.remove('bridge-expanded');
  const expandBtn = document.getElementById('drillexpand');
  if (expandBtn) expandBtn.setAttribute('aria-pressed', 'false');
  // first run: the hint lives in the header row too, because body.no-ships collapses the panel
  // body to a single line (registration is the focus).
  document.getElementById('drillsub').innerHTML = `<span>${esc(msg)}</span>`;
  document.getElementById('drillcrew').innerHTML = `<div class="feedempty">${esc(msg)}</div>`;
  document.getElementById('drillship').innerHTML = '';
  const ctl = document.getElementById('drillcontrol');
  ctl.innerHTML = '';
  ctl.className = '';
  document.getElementById('drillfeeds').innerHTML = '';
}

// (§9.4 item 3) auto-select the highest-attention IDENTIFIED ship (prefer open questions).
function pickAutoSelect(ranked) {
  const ident = ranked.filter((s) => s.identified);
  const pool = ident.length ? ident : ranked;
  const withQ = pool.filter(needsYou);
  return ((withQ[0] || pool[0]) || {}).instance_id || null;
}

let lastFleet = null; // the raw /api/fleet payload, so a tile-mode flip repaints immediately
function renderFleet(data) {
  lastFleet = data;
  const ranked = rankFleet((data.ships || []).map(toRankShape));
  lastRanked = ranked; // the drill's ROSTER · N NODES cascade reads the fleet from here

  let online = 0,
    stale = 0,
    dark = 0,
    openq = 0,
    openqUnknownShips = 0;
  for (const s of ranked) {
    if (s._hc.card === 'online') online++;
    else if (s._hc.card === 'stale') stale++;
    else dark++;
    // sum only the counts we can stand behind; count the rest separately so the chip can say
    // "at least N, and I cannot see M ships" instead of quietly under-reporting
    if (inboxUnknown(s)) openqUnknownShips++;
    else openq += s.openQuestions || 0;
  }
  document.getElementById('fleetchips').innerHTML = ranked.length
    ? `<span class="chip"><span class="dot ok"></span><b class="tnum">${ranked.length}</b> <span class="lbl">ships</span></span>` +
      `<span class="chip"><span class="dot ok"></span><b class="tnum">${online}</b> <span class="lbl">online</span></span>` +
      `<span class="chip"><span class="dot warn"></span><b class="tnum">${stale}</b> <span class="lbl">stale</span></span>` +
      `<span class="chip"><span class="dot dark"></span><b class="tnum">${dark}</b> <span class="lbl">dark</span></span>` +
      (openq || openqUnknownShips
        ? `<span class="chip"><span class="qbadge${openqUnknownShips ? ' unknown' : ''}" title="${openqUnknownShips ? `at least ${openq} open — ${openqUnknownShips} ship(s) unreadable, so the true total is unknown` : `${openq} open`}">⚑ ${openq}${openqUnknownShips ? '+?' : ''}</span> <span class="lbl">open</span></span>`
        : '')
    : `<span class="chip"><span class="dot dark"></span><b>NO SHIPS DOCKED</b></span>`;
  document.getElementById('wallcount').textContent = `· ${ranked.length} ship${ranked.length === 1 ? '' : 's'}`;
  renderRail(ranked); // the rail IS the ship list, so it is drawn from the same ranked fleet
  if (document.body.dataset.view === 'simple') renderSimple(ranked);
  else if (document.body.dataset.view === 'console') renderConsoleHome(ranked);
  requestAnimationFrame(fitWallToWholeRows); // after the cards have laid out, never mid-card
  // P2.1 (1)+(5): the sweep's ● ONLINE pill and the footer's ● ONLINE mirror the FLEET-online state
  // (distinct from #linkpill, which is this console's own link liveness)
  renderFleetOnline(ranked.length, online);

  const wall = document.getElementById('wall');
  // P2 first run: body.no-ships demotes the empty Inbox / Ship / Fleet Link panels to compact rows
  // and leads the aside with DOCK, so the welcome + registration is the focus.
  document.body.classList.toggle('no-ships', !ranked.length);
  if (!ranked.length) {
    wallEls.clear();
    wallOrder = '';
    if (!wall.querySelector('.wall-empty')) {
      wall.innerHTML = wallEmptyHtml();
      wall.querySelector('#emptydock').addEventListener('click', () => {
        const dc = document.getElementById('dockcode');
        dc.scrollIntoView({ block: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' });
        dc.focus();
      });
      wall.querySelector('#copycmd').addEventListener('click', async (ev) => {
        try {
          await navigator.clipboard.writeText(DOCK_CMD);
          ev.target.textContent = 'Copied';
          setTimeout(() => (ev.target.textContent = 'Copy'), 1200);
        } catch (_) {
          /* clipboard unavailable — the command is visible to select by hand */
        }
      });
    }
    document.getElementById('rosterlist').innerHTML = '<li class="feedempty">no ships docked</li>';
    document.getElementById('buslog').innerHTML = '<div class="busrow"><code>no traffic yet</code></div>';
    selectedShip = null;
    renderDrillEmpty('No ship docked — dock one to see its XO, crew, live terminal and feeds here.');
    return;
  }

  // (a) keyed reconcile: patch each card in place only when its content hash changed; rebuild
  // the wall's order only when the id sequence changed AND no card holds focus.
  const seen = new Set();
  const desired = [];
  for (const [key, label] of GROUPS) {
    const members = ranked.filter((s) => groupOf(s) === key);
    if (!members.length) continue;
    const hdr = document.createElement('div');
    hdr.className = `wall-group ${key}`;
    hdr.innerHTML = `${label} <span class="count">· ${members.length}</span>`;
    desired.push(hdr);
    for (const s of members) {
      const id = s.instance_id;
      seen.add(id);
      const hash = shipCardHash(s);
      let rec = wallEls.get(id);
      if (!rec) {
        // The ship selector, tile mode and plan toggle are separate native buttons.
        const el = document.createElement('div');
        el.className = 'ship';
        el.dataset.ship = id;
        el.addEventListener('click', (ev) => {
          if (ev.target.closest('button:not(.call), a, input, select, textarea')) return;
          railView = id;
          selectShip(id);
        });
        rec = { hash: '', el };
        wallEls.set(id, rec);
      }
      if (rec.hash !== hash) {
        const focused = rec.el.contains(document.activeElement)
          ? ['button.call', '[data-tilemode]', '[data-shipplan-x]'].find((selector) => document.activeElement.matches(selector))
          : null;
        rec.el.innerHTML = shipCardHtml(s);
        if (focused) rec.el.querySelector(focused)?.focus({ preventScroll: true });
        rec.hash = hash;
      }
      rec.el.className = `ship ${cardStateOf(s)}${s.identified ? '' : ' unid'}${id === selectedShip ? ' sel' : ''}`;
      rec.el.querySelector('button.call').setAttribute('aria-pressed', id === selectedShip ? 'true' : 'false');
      desired.push(rec.el);
    }
  }
  for (const [id, rec] of wallEls) if (!seen.has(id)) {
    rec.el.remove();
    wallEls.delete(id);
  }
  const order = desired.map((n) => n.dataset.ship || n.className).join('|');
  const focusInside = wall.contains(document.activeElement) && document.activeElement !== wall;
  if (order !== wallOrder && !focusInside) {
    wall.replaceChildren(...desired);
    wallOrder = order;
  } else if (!wall.children.length) {
    wall.replaceChildren(...desired);
    wallOrder = order;
  }

  // the mockup's FLEET LINK rows: RDY · 6s / STALE · 41m / LINK LOST · 2h 10m / UNIDENTIFIED · 40 s
  const linkWord = (s) => (!s.identified ? 'UNIDENTIFIED' : s._hc.card === 'online' ? 'RDY' : s._hc.card === 'stale' ? 'STALE' : s._hc.kind === 'Unpaired' ? 'UNPAIRED' : 'LINK LOST');
  document.getElementById('rosterlist').innerHTML = ranked
    .map((s) => `<li><span class="dot ${s._hc.dot}"></span><span class="rname">${esc(displayName(s))}</span><span class="rmeta">${esc(linkWord(s))} · ${esc(freshText(s))}</span></li>`)
    .join('');

  if (!selectedShip || !ranked.some((s) => s.instance_id === selectedShip)) {
    const pick = pickAutoSelect(ranked);
    if (pick) selectShip(pick);
  }
}

/** S11 CONNECTED CLIENTS — the ship's OWN list of who is attached to it.
 *
 *  Parity with the original bridge's `renderClients` (bridge/viewer/assets/app.js:348):
 *  group by IP, count duplicates as ×N, mark one group "(you)" by client id, and never
 *  render a bar that claims nobody is there. Superset: the console additionally shows the
 *  named consoles the pane roster attributes work to, and labels the bar as APPROXIMATE
 *  when the ship has not reported a list rather than passing the fallback off as complete.
 *
 *  The grouping is in clients.mjs so it can be tested without a DOM.
 */
function renderClients(model) {
  const bar = document.getElementById('clients');
  if (!bar) return;
  const approx = model.source === SOURCE.APPROXIMATE;
  // Say which of the two this is. An operator deciding whether anyone else is looking at
  // a ship needs to know whether they are reading the ship's answer or the console's guess.
  const lbl = approx ? 'Consoles · partial' : 'Consoles';
  const lblTitle = approx
    ? "the ship has not reported its client list — showing only what this console can see for itself"
    : "reported by the ship: every client attached to its bridge";
  let html = `<span class="lbl" title="${esc(lblTitle)}">${esc(lbl)}</span>`;
  for (const g of model.boxes) {
    const cnt = g.n > 1 ? ` <span class="cnt">&times;${g.n}</span>` : '';
    const you = g.you ? ' <span class="cnt">(you)</span>' : '';
    const title =
      g.kind === 'self'
        ? 'this console'
        : g.kind === 'console'
          ? 'a console the ship reports as active on one of its panes'
          : 'attached to this ship\u2019s bridge';
    html += `<span class="client-box${g.you ? ' me' : ''}${g.kind === 'console' ? ' named' : ''}" title="${esc(title)}">${esc(g.label)}${cnt}${you}</span>`;
  }
  // The ship listed its clients but never said which one is us. Marking a row "(you)" on a
  // guess is worse than marking none — two consoles behind one NAT share an IP.
  if (!model.youKnown) {
    html += `<span class="client-box unknown" title="the ship did not report this console\u2019s own id, so none of these rows can be identified as you">? which is me</span>`;
  }
  if (bar.innerHTML !== html) bar.innerHTML = html;
}

// ============ D3 / D4 / D6 — the drill's DATA CASCADE beside the LIVE FEED (mockup) ============
// ROSTER · N NODES (the fleet, RDY / STALE / LOST + age) · BUS THROUGHPUT (events in the last
// hour, 10 segments, full at 10 — the term sidebar's convention) · TRAFFIC (kind + summary).
let cascadeHash = '';
let lastRanked = [];
function busTs(ev) {
  const o = ev && typeof ev === 'object' ? ev : {};
  for (const k of ['ts_ms', 'at_ms', 'ts', 'at', 'time']) {
    const v = o[k];
    if (typeof v === 'number') return v > 1e12 ? v : v * 1000;
    if (typeof v === 'string' && /^\d{4}-/.test(v)) {
      const t = Date.parse(v);
      if (!Number.isNaN(t)) return t;
    }
  }
  return null;
}
// ============ ACCOUNTS / USAGE (per ship) ============
// Operator 2026-09-07: bring the WHOLE local NOSTROMO-LINK ACCOUNTS/USAGE panel to the remote
// console, per ship. The ship's bridge `/api/usage` -> UsageView already carries
// {autoswap, accounts:[...]} — derived numbers only (H10 strips the account uuid + email); the
// panel renders each account's 5h+7d bars + % + reset countdowns + the active marker + the
// AUTO/MANUAL mode + ENABLED/DISABLED auto-eligibility. This is the DISPLAY half (PR1): read-only.
// The ACTIVATE / AUTO<->MANUAL / ENABLED controls are PR2 — they proxy to the ship's broker
// POST /usage/{swap,autoswap} and gate behind the console CONTROL scope + ARM-CONTROL.
function usageTier(util) { return util >= 90 ? 'crit' : util >= 70 ? 'warn' : 'ok'; }
// "time until reset" from an epoch-ms instant, matching the term panel's _countdown: d/h/m
// granularity, 'now' at/after the boundary. Re-rendered every 2 s poll, so it counts down live.
function usageCountdown(ms) {
  if (typeof ms !== 'number') return '';
  const rem = ms - Date.now();
  if (rem <= 0) return 'now';
  const mins = Math.floor(rem / 60000);
  const d = Math.floor(mins / 1440);
  const h = Math.floor((mins % 1440) / 60);
  const mm = mins % 60;
  if (d > 0) return `${d}d${h}h`;
  if (h > 0) return `${h}h${mm}m`;
  return `${mm}m`;
}
function usageBarRow(tag, w) {
  const util = Math.max(0, Math.min(100, Number(w && w.utilization) || 0));
  const v = Math.round(util);
  const pct = String(v).padStart(3, ' ');
  const reset = usageCountdown(w && w.resets_at_ms);
  // A CSS-drawn track+fill (the console's own bar idiom — .utrack / .barmeter), NOT the term's
  // filled/empty text cells: those block codepoints fall outside every @font-face unicode-range
  // and would force a janky mid-string system-font substitution (the font_coverage gate).
  return `<div class="acct-bar t-${usageTier(util)}"><span class="acct-tag">${tag}</span>` +
    `<span class="acct-track" role="img" aria-label="${tag} ${v}% used"><i style="width:${v}%"></i></span>` +
    `<span class="acct-pct tnum">${esc(pct)}%</span>` +
    `<span class="acct-reset tnum">${esc(reset)}</span></div>`;
}
// An object map, NOT a switch — a switch's per-state labels here would sit BEFORE the docking
// state machine in app.js and hijack the served-console dock test's string-search slice boundary
// (it locates the dock error state by a raw substring scan). `fresh`/unknown shows no chip.
const USAGE_STATE_CHIPS = {
  needs_login: `<span class="acct-chip crit" title="the refresh token is dead — this account needs a re-login">LOGIN?</span>`,
  stale: `<span class="acct-chip warn" title="last fetch failed — showing last-known">~stale</span>`,
  error: `<span class="acct-chip crit" title="the last usage fetch errored — showing last-known">!err</span>`,
};
function usageStateChip(state) {
  return USAGE_STATE_CHIPS[state] || '';
}
// Whether this console may drive the ACCOUNTS controls on `ship`: control/xo pairing scope, not
// global-read-only, and (for the live/armed state) the shared CONTROL arm is up. Same gate as the
// CONTROL panel — the account buttons share ITS ⌁ Arm control interlock.
function accountsCtl(ship) {
  const scope = (ship && ship.scope) || 'view';
  const canControl = !settings.console.globalReadOnly && (scope === 'control' || scope === 'xo');
  return { canControl, armed: canControl && armState.isArmed(Date.now()) };
}
// Delegated (document-level, survives the 2 s cascade re-render) handler for the ACCOUNTS
// controls. ARM + a window.confirm are enforced here; the server + the ship's bridge re-run the
// scope gate. Success shows in #ctlnote and the panel reflects the change on the next poll; the
// account uuid is never sent — ACTIVATE carries only the label the operator sees and confirmed.
async function onAccountControlClick(e) {
  if (e.target.closest && e.target.closest('#consolehome')) return; // the console home has its OWN scoped handler
  const actBtn = e.target.closest('[data-usage-activate]');
  const swBtn = e.target.closest('[data-usage-autoswap]');
  if (!actBtn && !swBtn) return;
  const id = selectedShip;
  const ship = lastShipDetail;
  if (!id || !ship) return;
  const note = document.getElementById('ctlnote');
  const setMsg = (m, isErr) => { if (note) { note.textContent = m; note.className = isErr ? 'err' : ''; } };
  if (!accountsCtl(ship).canControl) { setMsg('view-scope: this console cannot control this ship', true); return; }
  if (!armState.isArmed(Date.now())) { setMsg('arm control first (⌁ Arm control)', true); return; }
  if (actBtn) {
    const label = actBtn.dataset.usageActivate;
    if (!window.confirm(`Activate "${label}" on ${displayName(ship)}?\n\nThe ship switches its active Claude login to this account; in-flight work continues on the new account.`)) {
      setMsg('activate cancelled');
      return;
    }
    actBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/usage/swap`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ label }),
    });
    if (failed(res)) { setMsg(`activate refused: ${(res && res.error) || failText(res)}`, true); actBtn.disabled = false; return; }
    setMsg(`✓ activating "${label}" — the panel updates on the next poll`);
  } else {
    const enable = swBtn.dataset.usageAutoswap === '1';
    const msg = enable
      ? `Turn auto-swap ON for ${displayName(ship)}?\n\nThe ship will swap accounts automatically when one nears its cap.\nNote: this reverts to MANUAL if the ship's broker restarts.`
      : `Turn auto-swap OFF (MANUAL) for ${displayName(ship)}?\n\nAccounts change only when you ACTIVATE one.`;
    if (!window.confirm(msg)) { setMsg('auto-swap change cancelled'); return; }
    swBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/usage/autoswap`, {
      method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ enabled: enable }),
    });
    if (failed(res)) { setMsg(`auto-swap refused: ${(res && res.error) || failText(res)}`, true); swBtn.disabled = false; return; }
    setMsg(`✓ auto-swap ${enable ? 'ON' : 'OFF'} — the panel updates on the next poll`);
  }
}
document.addEventListener('click', onAccountControlClick);
// `ctl` = { canControl, armed } from renderCascade (control/xo scope, not global-read-only, and
// the shared CONTROL arm). When canControl the AUTO/MANUAL toggle + per-account ACTIVATE render as
// live buttons (gated on the arm; a confirm fires on click); otherwise they are display-only
// badges (PR1 behaviour, and what a VIEW-scope console always sees). ENABLED/DISABLED stays
// display-only in both — there is no broker endpoint to write per-account auto-eligibility (§9.8).
function accountsCascadeHtml(usage, ctl) {
  const u = usage && typeof usage === 'object' ? usage : {};
  const accounts = Array.isArray(u.accounts) ? u.accounts : [];
  const autoswap = u.autoswap === true;
  const canControl = !!(ctl && ctl.canControl);
  const armed = !!(ctl && ctl.armed);
  const dis = armed ? '' : ' disabled';
  const armTitle = armed ? '' : ' — arm control below first';
  const modeCls = autoswap ? 'auto' : 'manual';
  const modeLab = autoswap ? 'AUTO' : 'MANUAL';
  // AUTO (amber, armed — will swap on its own) vs MANUAL (calm, safe default) — same colour sense
  // as the term panel. A live toggle when controllable, else a display-only badge.
  const modeCtl = canControl
    ? `<button type="button" class="acct-mode acct-ctl ${modeCls}" data-usage-autoswap="${autoswap ? '0' : '1'}"${dis} title="${autoswap ? 'AUTO is on — click to switch to MANUAL' : 'MANUAL — click to turn AUTO on'}${armTitle}">${modeLab}</button>`
    : `<span class="acct-mode ${modeCls}" title="${autoswap ? 'AUTO — this ship swaps accounts on its own when one caps' : 'MANUAL — no automatic account swap'}">${modeLab}</span>`;
  const head = `<div class="casc-h acct-head">Accounts${modeCtl}</div>`;
  if (!accounts.length) {
    return head + `<div class="feedempty">not reported by this ship yet</div>`;
  }
  // The autoswap-reverts-on-restart caveat (usage.rs autoswap_default=false) — surfaced whenever
  // the toggle is available, so a remotely-set AUTO is never a silent surprise after a restart.
  const caveat = canControl
    ? `<div class="acct-caveat">AUTO reverts to MANUAL if the ship's broker restarts</div>`
    : '';
  let active = null;
  for (const a of accounts) if (a && a.is_active) active = a;
  const activeUtil = active
    ? Math.max(Number(active.five_hour && active.five_hour.utilization) || 0,
               Number(active.seven_day && active.seven_day.utilization) || 0)
    : 0;
  const advise = active && activeUtil >= 90 && !autoswap
    ? `<div class="acct-advise" title="! active ${Math.round(activeUtil)}% — near cap">! active ${Math.round(activeUtil)}% — near cap</div>`
    : '';
  const rows = accounts
    .map((a) => {
      const on = !!(a && a.is_active);
      // ● (active) / · (inactive) — both inside the shipped icon font's unicode-range, unlike the
      // term's ◉ (U+25C9, uncovered). ● is the console's own live/active dot vocabulary.
      const marker = on ? '●' : '·';
      const label = (a && a.label) || '(account)';
      const enabled = !!(a && a.auto_enabled);
      const enCls = enabled ? 'en' : 'dis';
      const enLab = enabled ? 'ENABLED' : 'DISABLED';
      // ACTIVATE is offered for an inactive account whose token is live (needs_login can't be
      // activated). ENABLED/DISABLED stays a display-only badge (no write endpoint).
      const canActivate = canControl && !on && (a && a.state) !== 'needs_login';
      const activateBtn = canActivate
        ? `<button type="button" class="acct-activate acct-ctl" data-usage-activate="${esc(label)}"${dis} title="Activate this account on the ship${armTitle}">ACTIVATE</button>`
        : '';
      return (
        `<div class="acct-row${on ? ' active' : ''}">` +
        `<div class="acct-id"><span class="acct-mark${on ? ' on' : ''}">${marker}</span>` +
        `<span class="acct-label" title="${esc(label)}">${esc(label)}</span>` +
        usageStateChip(a && a.state) +
        `<span class="acct-badge ${enCls}" title="${enabled ? 'eligible for auto-swap' : 'excluded from auto-swap target selection'}">${enLab}</span>` +
        activateBtn +
        `</div>` +
        usageBarRow('5h', a && a.five_hour) +
        usageBarRow('7d', a && a.seven_day) +
        `</div>`
      );
    })
    .join('');
  return head + caveat + advise + rows;
}
function renderCascade(ship) {
  const el = document.getElementById('drillcascade');
  if (!el) return;
  const rows = lastRanked
    .map((s) => {
      const chip = s._hc.card === 'online' ? ['online', 'RDY'] : s._hc.card === 'stale' ? ['stale', 'STALE'] : ['dark', 'LOST'];
      return `<div class="crow${s.instance_id === ship.instance_id ? ' me' : ''}"><span class="nm">${esc(displayName(s))}</span><span class="chip ${chip[0]}">${chip[1]}</span><span class="st tnum">${esc(freshText(s))}</span></div>`;
    })
    .join('');
  const bus = Array.isArray(ship.bus) ? ship.bus : [];
  const now = Date.now();
  const stamped = bus.map(busTs).filter((t) => t != null);
  const perHour = stamped.length ? stamped.filter((t) => now - t <= 3600e3).length : bus.length;
  let segs = '';
  for (let i = 0; i < 10; i++) segs += `<i${i < Math.min(10, perHour) ? ' class="on"' : ''}></i>`;
  const traffic = trafficModel(bus).rows.slice(-4).reverse();
  const tlog = traffic.length ? traffic.map((r) => `<b>${esc(r.kind)}</b>  ${esc(r.summary || (r.from ? `${r.from}${r.to ? '→' + r.to : ''}` : ''))}`).join('<br>') : '<span class="feedempty">no traffic yet</span>';
  // CREW SLOTS — the ship's own slot inventory (`GET /api/slots` on its bridge). The original
  // nostromo bridge served this and the flag bridge fetched it and dropped it, so an operator
  // could see a harness's slot inventory on the old bridge and not here. An UNREPORTED
  // inventory renders as "not reported", never as a confident 0 of 0: the console must not
  // state capacity it has not been told.
  const sl = ship.slots && typeof ship.slots === 'object' ? ship.slots : null;
  let slotsHtml;
  if (!sl) {
    slotsHtml =
      `<div class="casc-h">Crew slots</div>` +
      `<div class="feedempty">not reported by this ship yet</div>`;
  } else {
    const total = Number(sl.total) || 0;
    const filled = Number(sl.filled) || 0;
    const free = Number(sl.free ?? Math.max(0, total - filled));
    const hidden = Number(sl.hidden) || 0;
    let ssegs = '';
    for (let i = 0; i < Math.min(12, Math.max(total, filled)); i++) ssegs += `<i${i < filled ? ' class="on"' : ''}></i>`;
    slotsHtml =
      `<div class="casc-h">Crew slots · ${filled}/${total} filled</div>` +
      `<div class="barmeter" role="img" aria-label="${filled} of ${total} crew slots filled${hidden ? `, ${hidden} hidden` : ''}">` +
      `<div class="bg">${ssegs}</div><span class="lb tnum">${String(free).padStart(2, '0')} free</span></div>` +
      (hidden ? `<div class="tlog"><b>hidden</b>  ${hidden} slot${hidden === 1 ? '' : 's'} not shown on this ship</div>` : '');
  }
  const html =
    `<div class="casc-h">Roster · ${lastRanked.length} node${lastRanked.length === 1 ? '' : 's'}</div>${rows || '<div class="feedempty">no ships docked</div>'}` +
    slotsHtml +
    `<div class="casc-h">Bus throughput</div><div class="barmeter" role="img" aria-label="${perHour} bus events in the last hour"><div class="bg">${segs}</div><span class="lb tnum">${String(perHour).padStart(2, '0')}/h</span></div>` +
    accountsCascadeHtml(ship.usage, accountsCtl(ship)) +
    `<div class="casc-h">Traffic</div><div class="tlog">${tlog}</div>`;
  if (html !== cascadeHash) {
    el.innerHTML = html;
    cascadeHash = html;
    // FIX A v2: the stage matches the cascade's height (applyTileGrid), so when the cascade
    // changes size (roster/ACCOUNTS grew or shrank) re-lay the grid — after layout settles so the
    // new cascade height is read. `applyTileGrid` is hoisted; the tiles may not exist yet on the
    // very first paint, and it no-ops safely then.
    requestAnimationFrame(() => applyTileGrid());
  }
}

// ============ DRILL-IN ============
function renderDrillUnavailable(res) {
  document.getElementById('drillsub').innerHTML = `<span class="unavail">data unavailable (${esc(failText(res))}) — retrying</span>`;
  subHash = '';
}

async function selectShip(id) {
  if (!id) return;
  const changed = id !== selectedShip;
  selectedShip = id;
  for (const c of document.querySelectorAll('#wall .ship')) {
    const on = c.dataset.ship === id;
    c.classList.toggle('sel', on);
    c.querySelector('button.call').setAttribute('aria-pressed', on ? 'true' : 'false');
  }
  if (changed) {
    document.getElementById('drilltitle').textContent = '…';
    crewHash = subHash = feedHash = '';
  }

  const ship = await api(`/api/ships/${encodeURIComponent(id)}`);
  // a response for a ship that is no longer the selection (a card click racing the poll's
  // auto-select) must not render — or clear — the drill of the ship that IS selected
  if (id !== selectedShip) return;
  // (I3 / d) a non-200 never renders a phantom. `api()` returns a TRUTHY {ok:false,status,error}
  // on failure, so the render is gated on `failed()` (ok === false), never on truthiness.
  if (failed(ship)) {
    // #327: a DELETE undock of the selected ship → 404, and the fleet no longer lists it. Then the
    // drill is CLEARED (no stale crew/feeds of a ship that is gone); otherwise keep the selection,
    // say so, retry next poll.
    if (ship && ship.status === 404 && !wallEls.has(id)) {
      selectedShip = null;
      renderDrillEmpty(wallEls.size ? 'Ship undocked — select another on the Fleet Wall.' : 'No ship docked — dock one to see its XO, crew, live terminal and feeds here.');
      return;
    }
    renderDrillUnavailable(ship);
    return;
  }
  lastShipDetail = ship;

  const panes = ship.crew_panes || [];
  const identified = isIdentified(ship, panes.length);
  const hc = healthClass(ship.health);
  const m = missionModel(ship.summary, Date.now());
  const plan = (ship.summary && ship.summary.plan) || {};
  const hasDod = !!(plan.dod && (plan.dod.total != null || plan.dod.done != null));
  const hasSteps = !!(plan.steps && (plan.steps.total != null || plan.steps.shipped != null || plan.steps.done != null));
  const pill = planPill(ship.summary && ship.summary.plan ? { state: ship.summary.plan.state || '' } : null, hc.card === 'dark');
  document.getElementById('drilldot').className = `dot ${hc.dot}`;
  document.getElementById('drilltitle').textContent = displayName(ship, panes.length);
  const subHtml = !identified
    ? `<span class="notrep">awaiting first XO report</span><span>${esc(ship.health || '')} · ${esc(ship.login_host || ship.endpoint || '')}</span>`
    : m.loaded
      ? `<span class="plan-pill ${pill.cls}">${esc(pill.label)}</span>` +
        (m.sha ? `<span>${esc(String(m.sha).slice(0, 8))}</span>` : '') +
        // An ABSENT dod/steps block is not "0 of 0 done" — it is "the ship never told us".
        // progressBar coerces a missing block to {done:0,total:0}, so ask the summary itself.
        `<span>DoD <b>${esc(hasDod ? fmtBar(m.dod) : '—')}</b></span><span>steps <b>${esc(hasSteps ? fmtBar(m.steps) : '—')}</b></span>` +
        // and the freshness stamp only earns the OK colour when there IS a freshness to state
        (m.freshness && !linkDown(ship)
          ? `<span style="color:var(--ok)">● fresh ${esc(m.freshness)}</span>`
          : `<span class="unavail">● freshness unknown</span>`)
      : `<span class="plan-pill none">No plan loaded</span><span>${esc(m.notice || '')}</span><span>${esc(ship.health || '')} · XO ${esc(ship.xo || '')}</span>`;
  if (subHtml !== subHash) {
    document.getElementById('drillsub').innerHTML = subHtml;
    subHash = subHtml;
  }

  // D2: pane + TOPIC + MODEL badge. The topic comes from the pane itself, else from the
  // ship summary's workers[] (matched by label — the XO's own topic line), else the role word.
  const workers = (ship.summary && Array.isArray(ship.summary.workers) ? ship.summary.workers : []);
  const topicOf = (p) => {
    if (p.topic) return p.topic;
    const w = workers.find((x) => x && x.label === p.label);
    if (w && (w.topic || w.current_step)) return [w.topic, w.current_step].filter(Boolean).join(' · ');
    return roleDisplay(p.role);
  };
  const crewHtml =
    `<div class="crew-row">` +
    (panes
      .map((p) => {
        const st = p.paused ? 'warn' : p.connected === false ? 'dark' : p.ready ? 'ok' : 'warn';
        const what = topicOf(p);
        // the mockup's chip anatomy: .cn node · .cw topic · .cm model (a ship that reports no
        // model shows "?" rather than dropping the badge)
        return `<div class="crew"><span class="dot ${st}" style="width:7px;height:7px"></span><span class="cn">${esc(p.label || p.id || '')}</span><span class="cw" title="${esc(what)}">${esc(what)}</span><span class="cm" title="model">${esc(p.model || '?')}</span></div>`;
      })
      .join('') || '<span class="feedempty">no crew reported yet — the roster fills in with the XO\'s first report</span>') +
    `</div>`;
  if (crewHtml !== crewHash) {
    document.getElementById('drillcrew').innerHTML = crewHtml;
    crewHash = crewHtml;
  }

  // rebuild the tile grid when the ship changes OR its pane set changes (a new crew pane, a
  // pane gone); otherwise the tiles (and their sockets) persist across polls
  const paneKey = panes.map((p) => p.id).join('|');
  if (shipViewFor !== id || paneKey !== shipPaneKey) {
    buildShipView(id, ship);
    shipViewFor = id;
    shipPaneKey = paneKey;
  }
  // the console<->ship link, re-read every poll: a tile that says LIVE must mean the SHIP is live
  const linkDownNow = hc.card === 'dark' || hc.kind === 'LinkLost' || hc.kind === 'Unpaired';
  if (linkDownNow !== shipLinkDown) {
    shipLinkDown = linkDownNow;
    for (const t of tiles.values()) {
      if (t.state === 'live' && shipLinkDown) setTileState(t, 'lost', `○ LAST KNOWN · ${paneName(t.sum)}`);
      else if (t.state === 'lost' && !shipLinkDown && t.ws && t.ws.readyState === 1) setTileState(t, 'live', `● LIVE · ${paneName(t.sum)}`);
    }
  }
  renderCascade(ship);
  // S11 clients bar: who else is on this ship's bridge right now (see renderClients).
  // `clients` + `console_client_id` are the ship's own report, added to /api/ships/:id when
  // the console stopped dropping the `clients`/`whoami` frames it had always received.
  renderClients(
    groupClients({
      clients: ship.clients,
      myClientId: typeof ship.console_client_id === 'number' ? ship.console_client_id : undefined,
      consoleLabels: panes.map((p) => p.console_active_by).filter((x) => x && String(x).trim()),
    }),
  );
  if (controlBuiltFor !== id) {
    armState = new ArmState();
    buildControlPanel(id, ship);
    controlBuiltFor = id;
  }

  const act = activityModel(ship.activity || []);
  const shownAct = act.rows.slice(-VISIBLE_ACTIVITY).reverse();
  const traffic = trafficModel(ship.bus || []);
  const shownBus = traffic.rows.slice(-VISIBLE_BUS).reverse();
  // S14 in the feed too: a headless pane's activity line is an NDJSON event — project it to the
  // same readable line the tiles use (▸ text · ⚙ tool · ↳ tool_result), never raw JSON
  const readable = (text) => {
    const s = String(text || '').trim();
    if (!/^\{"type"\s*:/.test(s)) return s;
    try {
      const out = ndjEventToLines(JSON.parse(s));
      const plain = out.replace(/\x1b\[[0-9;]*m/g, '').replace(/\r?\n$/, '').trim();
      return plain || '·';
    } catch (_) {
      return s;
    }
  };
  const feedsHtml =
    `<div class="feeds">` +
    `<div class="feed"><div class="fh"><span>Activity</span><span>${act.count}</span></div>` +
    `<div class="fb transcript">${shownAct.length ? shownAct.map((r) => `<div class="actrow"><span class="actpane">${esc(r.pane)}</span> ${esc(readable(r.text))}</div>`).join('') : '<div class="feedempty">no activity yet</div>'}</div></div>` +
    `<div class="feed"><div class="fh"><span>Traffic · Bus</span><span>${traffic.count}</span></div>` +
    `<div class="fb">${shownBus.length ? shownBus.map((r) => `<div class="busrow"><b>${esc(r.kind)}</b>${r.from ? ` · ${esc(r.from)}${r.to ? `→${esc(r.to)}` : ''}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</div>`).join('') : '<div class="feedempty">no bus traffic yet</div>'}</div></div>` +
    `</div>`;
  // (a) hash-gated: the feeds rebuild only when their content changed (no scroll jump every 2 s).
  if (feedsHtml !== feedHash) {
    document.getElementById('drillfeeds').innerHTML = feedsHtml;
    document.getElementById('buslog').innerHTML = shownBus.length
      ? shownBus.map((r) => `<div class="busrow"><code>${esc(r.kind)}${r.from ? ` src=${esc(r.from)}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</code></div>`).join('')
      : '<div class="busrow"><code>no bus traffic</code></div>';
    feedHash = feedsHtml;
  }
}

// ---- CONTROL panel (arm-to-type) ----
function buildControlPanel(id, ship) {
  const el = document.getElementById('drillcontrol');
  const scope = ship.scope || 'view';
  if (settings.console.globalReadOnly) {
    el.className = 'ctlpanel viewonly';
    el.textContent = '🔒 GLOBAL READ-ONLY — control is disabled fleet-wide (Settings).';
    return;
  }
  if (scope === 'view') {
    el.className = 'ctlpanel viewonly';
    el.textContent = '🔒 VIEW — this console is paired for VIEW only (no control on this ship).';
    return;
  }
  // control (or xo) scope. SEND needs a target pane, but UNDOCK does not — a ship that has not
  // yet reported its crew panes can still be undocked. So the SEND/target/keys UI is gated on
  // panes while the arm button + the framed UNDOCK control are always present for control scope.
  const panes = ship.crew_panes || [];
  const hasPanes = panes.length > 0;
  const opts = panes.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)} (${esc(roleDisplay(p.role))})</option>`).join('');
  el.className = 'ctlpanel';
  el.innerHTML =
    `<button id="ctlarm" type="button">⌁ Arm control</button>` +
    // UNDOCK — a framed, HIGH-CONSEQUENCE control (DELETE /api/ships/:id -> api_undock), set right
    // beside ARM so it is on the control bar's always-visible first row (the SEND/quick-key rows
    // wrap below it) and reads as the deliberate, destructive sibling of the arm interlock. Gated
    // on the SAME arm as SEND (a click cannot forget a dock unarmed), then a confirm that names the
    // ship + the two irreversible effects. view-scope never reaches here (the early return above),
    // matching the server's control-scope-only refusal.
    `<span class="ctlundock" role="group" aria-label="Undock this ship">` +
    `<button id="ctlundock" type="button" disabled title="Forget this dock and drop the ship's inbox questions">⏏ UNDOCK</button></span>` +
    (hasPanes
      ? `<select id="ctltarget" aria-label="target pane">${opts}</select>` +
        `<input id="ctltext" placeholder="type to send — armed sends a real keystroke…" autocomplete="off" aria-label="text to send" />` +
        `<button id="ctlsend" type="button" disabled>SEND ⏎</button>` +
        `<span class="ctlkeys">` +
        `<button class="ctlkey" data-key="enter" type="button" disabled>⏎</button>` +
        `<button class="ctlkey" data-key="esc" type="button" disabled>esc</button>` +
        `<button class="ctlkey" data-key="C-c" type="button" disabled>C-c</button></span>` +
        // S10 QUICK KEYS (from the old bridge): one raw char into the pty, NO Enter — a real
        // keypress for pickers / y-n prompts, not a pasted line. Same arm gate as SEND.
        `<span class="qk-row" aria-label="quick keys">` +
        ['1', '2', '3', '4', '5', '6', '7', '8', '9', 'y', 'n'].map((ch) => `<button class="qk" data-char="${ch}" type="button" disabled title="send ${ch} (no Enter)">${ch}</button>`).join('') +
        `<button class="qk" data-char=" " type="button" disabled title="send a space (no Enter)">␣</button>` +
        `<button class="qk" data-char="\t" type="button" disabled title="send Tab (no Enter)">⇥</button></span>`
      : `<span class="ctlnopanes">⌁ Send appears once this ship's XO reports its crew panes — undock is available now.</span>`) +
    `<span id="ctlnote"></span>`;

  const targetSel = el.querySelector('#ctltarget');
  const textInp = el.querySelector('#ctltext');
  const armBtn = el.querySelector('#ctlarm');
  const sendBtn = el.querySelector('#ctlsend');
  const undockBtn = el.querySelector('#ctlundock');
  const note = el.querySelector('#ctlnote');
  const keyBtns = [...el.querySelectorAll('.ctlkey')];
  const qkBtns = [...el.querySelectorAll('.qk')];
  const paneRole = (pid) => (panes.find((p) => p.id === pid) || {}).role;
  const setNote = (msg, isErr) => {
    note.textContent = msg || '';
    note.className = isErr ? 'err' : '';
  };
  const armMs = () => Math.max(1, Number(settings.console.armWindowMin) || 5) * 60000;
  const refreshArm = () => {
    const now = Date.now();
    const armed = armState.isArmed(now);
    armBtn.textContent = armed ? armState.label(now) : '⌁ Arm control';
    armBtn.className = armed ? 'armed' : '';
    if (sendBtn) sendBtn.disabled = !armed;
    for (const b of keyBtns) b.disabled = !armed;
    for (const b of qkBtns) b.disabled = !armed;
    undockBtn.disabled = !armed;
    // The ACCOUNTS controls (ACTIVATE / AUTO-MANUAL) live up in the cascade but share THIS arm —
    // track it at the 500 ms cadence so they enable/disable with the same interlock as SEND/UNDOCK.
    for (const b of document.querySelectorAll('#drillcascade .acct-ctl')) b.disabled = !armed;
  };
  const arm = () => {
    armState.arm(Date.now());
    // The Settings "Arm window" is honoured: picker.mjs arms for 5 min; re-base the expiry.
    armState.expiresAt = Date.now() + armMs();
    setNote(`armed — CONTROL for ${Math.round(armMs() / 60000)} min`);
    refreshArm();
  };
  if (window.__ctlTimer) clearInterval(window.__ctlTimer);
  window.__ctlTimer = setInterval(refreshArm, 500);

  armBtn.addEventListener('click', arm);

  // UNDOCK — high-consequence. Armed → confirm (names the ship + effects) → DELETE. On 200 the
  // tile is removed and the drill cleared via the SAME aftermath the poll's 404 path uses
  // (#327), so the operator sees it gone at once rather than on the next 2 s poll; the server has
  // persisted the removal to peers.json so it stays gone across a restart. A 403 (view-scope) or
  // any error is shown inline, the arm is preserved, and the tile is untouched.
  undockBtn.addEventListener('click', async () => {
    if (!armState.isArmed(Date.now())) {
      setNote('arm first (⌁ Arm control)', true);
      return;
    }
    const name = displayName(ship, panes.length);
    if (!window.confirm(undockConfirmMessage(name))) {
      setNote('undock cancelled');
      return;
    }
    undockBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (failed(res)) {
      setNote(`undock refused: ${(res && res.error) || failText(res)}`, true);
      refreshArm();
      return;
    }
    // Gone. Drop this ship's tile + clear the drill (reuse the #327 undock aftermath).
    const rec = wallEls.get(id);
    if (rec && rec.el) rec.el.remove();
    wallEls.delete(id);
    if (window.__ctlTimer) clearInterval(window.__ctlTimer);
    armState.dropOnSwitch();
    selectedShip = null;
    controlBuiltFor = null;
    renderDrillEmpty(wallEls.size ? 'Ship undocked — select another on the Fleet Wall.' : 'No ship docked — dock one to see its XO, crew, live terminal and feeds here.');
  });

  if (targetSel) targetSel.addEventListener('change', () => {
    const r = armState.dropOnSwitch();
    if (r.armDropped) setNote('target changed — arm dropped, re-arm to send');
    refreshArm();
    // the selected TILE follows the control target too (setActivePane only re-dispatches
    // when the select's value differs, so the two never loop)
    if (tiles.has(targetSel.value) && activePane !== targetSel.value) setActivePane(targetSel.value);
  });

  async function send(text, pressEnter) {
    if (!armState.isArmed(Date.now())) {
      setNote('arm first (⌁ Arm control)', true);
      return;
    }
    const paneId = targetSel.value;
    let confirm = false;
    if (paneRole(paneId) === 'controller') {
      confirm = true;
      if (settings.console.xoConfirm && armState.state !== 'xo') {
        armState.armXo(Date.now());
        if (!window.confirm(`Type into the XO of ${displayName(ship, panes.length)}?\n\n"${text}"`)) {
          armState.dropOnSwitch();
          refreshArm();
          setNote('XO send cancelled', true);
          return;
        }
        armState.confirmXo(Date.now());
      }
    }
    sendBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/input`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ pane_id: paneId, text, press_enter: pressEnter, confirm }),
    });
    if (!failed(res)) {
      setNote(`sent to ${paneId}`);
      textInp.value = '';
    } else setNote(`refused: ${(res && res.error) || failText(res)}`, true);
    refreshArm();
  }
  if (sendBtn && textInp) {
    sendBtn.addEventListener('click', () => textInp.value && send(textInp.value, true));
    textInp.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && ev.altKey) {
        ev.preventDefault();
        arm();
      } else if (ev.key === 'Enter') {
        ev.preventDefault();
        if (textInp.value) send(textInp.value, true);
      }
    });
  }
  for (const b of keyBtns) {
    b.addEventListener('click', async () => {
      if (!armState.isArmed(Date.now())) {
        setNote('arm first (⌁ Arm control)', true);
        return;
      }
      const res = await api(`/api/ships/${encodeURIComponent(id)}/control`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ pane_id: targetSel.value, key: b.dataset.key }),
      });
      setNote(!failed(res) ? `sent ${b.dataset.key}` : `refused: ${(res && res.error) || failText(res)}`, failed(res));
    });
  }
  // S10: a quick key is ONE raw character with no Enter (a real keypress for a picker)
  for (const b of qkBtns) b.addEventListener('click', () => send(b.dataset.char, false));
  refreshArm();
}

// ---- LIVE SHIP terminal GRID (restored 2026-09-06 — the original bridge's signature view) ----
// The ship's whole bridge at once: EVERY crew pane (controller + workers) is a live xterm TILE
// with its own WebSocket to `/api/ships/:id/ws?pane=` (the console fans out the ship's per-pane
// screen buffer: a `snap` replay, then live `out` frames). COLS 1|2|3|4 is operator-chosen and
// persisted (settings.termCols); click a tile to SELECT it — ARM CONTROL / SEND retarget to it
// while the grid stays visible; the frame button zooms a tile to focus; the pane dropdown is the focused mode.
// Tiles keep the ship's pty size (cols×rows from the roster) and scale their FONT to the column
// (text shrinks, content never clips) — the bridge viewer's layout rule. Everything is disposed
// on a ship switch (N terminals + N sockets never leak). Mechanics ported from
// bridge/viewer/assets/app.js (per-pane xterm map, per-pane streaming NDJSON decoder, seq dedupe).
function b64ToBytes(b64) {
  const bin = atob(b64 || '');
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
const TERM_FONT = '"SF Mono", Menlo, monospace';
const TERM_PX = 12;
const TERM_MIN_PX = 6; // the smallest legible cell — the tile scales, the font never changes
const MIN_TILE_SCALE = TERM_MIN_PX / TERM_PX; // 0.5 — a tile never shrinks past a 6px cell
// `zoom` scales the layout box (no dead band, nothing clipped); `transform` is the fallback.
const SUPPORTS_ZOOM = typeof CSS !== 'undefined' && !!CSS.supports && CSS.supports('zoom', '0.5');
const tiles = new Map(); // paneId -> {el, termEl, term, ws, sum, state, lastSeq, dec, ndjBuf, ro, closed, retry}
window.__flagTiles = tiles; // read-only debug handle for the measured audit (tools/overflow-audit.mjs --eval)
let tilesShip = null;
let activePane = null;
let zoomPane = null;
// PR-E: the drill-in centre has TWO modes (operator ruled "keep both"). GRID (default) = the
// four-pane tiled grid with Cols/Rows + all controls (the original-bridge capability). FEED = the
// mockup's ONE curated live feed — the XO/controller pane shown full-bleed. A toggle switches them;
// no capability is lost (GRID restores everything). applyTileGrid + the grid ResizeObserver read
// this flag so FEED lays out as a single cell without fighting the grid sizing.
let drillFeed = false;
// Operator item `console-term-scroll-focus-capture`: clicking INTO a term captures the mouse-wheel
// to THAT term's scrollback (no chaining to the surrounding page); clicking OUT returns the wheel
// to the surrounding scroll view. `wheelPane` is the term id that currently owns the wheel (or
// null). RED before this: wheeling any term scrolled the surrounding (panel-b) — the wheel was
// never captured, focused or not, and there was no cue.
let wheelPane = null;
function setWheelFocus(paneId) {
  wheelPane = paneId && tiles.has(paneId) ? paneId : null;
  for (const [pid, t] of tiles) t.el.classList.toggle('wheel-own', pid === wheelPane);
}
// Click anywhere that is NOT inside a live-feed term tile RELEASES the capture, so the wheel goes
// back to the surrounding scroll view. Wired once; the per-tile capture lives in buildShipView.
if (!window.__termWheelWired) {
  document.addEventListener('click', (evt) => {
    if (!(evt.target instanceof Element) || !evt.target.closest('#shiptiles .tile, #simpleview .sagt')) {
      setWheelFocus(null);
    }
  });
  window.__termWheelWired = true;
}
function disposeTile(t) {
  t.closed = true;
  clearTimeout(t.retry);
  try {
    if (t.ro) t.ro.disconnect();
  } catch (_) {
    /* ignore */
  }
  try {
    if (t.ws) t.ws.close();
  } catch (_) {
    /* closing */
  }
  try {
    if (t.term) t.term.dispose();
  } catch (_) {
    /* disposed */
  }
}
/** Tear down EVERY tile (ship switch / no ship) — N terminals + N sockets released. */
function teardownShipTerminal() {
  for (const t of tiles.values()) disposeTile(t);
  tiles.clear();
  if (gridRo) {
    gridRo.disconnect();
    gridRo = null;
  }
  tilesShip = null;
  activePane = null;
  zoomPane = null;
  shipTerm = null;
  shipWs = null;
}
// headless (stream-json) panes: their bytes are NDJSON events, rendered as readable lines
// (ported verbatim from bridge/viewer/assets/app.js ndjEventToLines / writeHeadless).
// (every line is padded with a space either side — see the tile [init] note: xterm's DOM
// renderer glues rows together in textContent, so a marker needs a whitespace boundary)
function ndjEventToLines(v) {
  const t = v.type;
  if (t === 'system' && v.subtype === 'init') {
    const sid = String(v.session_id || '').slice(0, 12);
    return `\x1b[2m [init] session=${sid} model=${v.model || '?'} \x1b[0m\r\n`;
  }
  if (t === 'assistant') {
    const c = v.message && v.message.content;
    let text = '';
    const tools = [];
    if (typeof c === 'string') text = c;
    else if (Array.isArray(c))
      for (const b of c) {
        if (b && b.type === 'text' && typeof b.text === 'string') text += b.text;
        if (b && b.type === 'tool_use' && b.name) tools.push(b.name);
      }
    let out = '';
    if (text.trim()) out += `\x1b[38;5;79m ▸ ${text.trim()} \x1b[0m\r\n`;
    for (const tn of tools) out += `\x1b[2m  ⚙ ${tn} \x1b[0m\r\n`;
    return out;
  }
  if (t === 'user') return `\x1b[2m  ↳ tool_result \x1b[0m\r\n`;
  if (t === 'result') {
    const ok = v.is_error ? '\x1b[31mERROR\x1b[0m' : '\x1b[32mok\x1b[0m';
    const cost = (typeof v.total_cost_usd === 'number' ? v.total_cost_usd : 0).toFixed(4);
    const tail = v.result ? ' — ' + String(v.result).slice(0, 80) : '';
    return ` [result] ${ok} $${cost}${tail} \r\n`;
  }
  return ''; // stream_event / rate_limit_event / other → transcript noise, skip
}
function writeHeadless(t, bytes) {
  // A PER-PANE streaming decoder — a shared one would splice a multi-byte UTF-8 char that
  // straddles a frame boundary on one pane into another pane's stream.
  if (!t.dec) t.dec = new TextDecoder();
  t.ndjBuf = (t.ndjBuf || '') + t.dec.decode(bytes, { stream: true });
  let idx;
  while ((idx = t.ndjBuf.indexOf('\n')) >= 0) {
    const line = t.ndjBuf.slice(0, idx).trim();
    t.ndjBuf = t.ndjBuf.slice(idx + 1);
    if (!line) continue;
    let v;
    try {
      v = JSON.parse(line);
    } catch (_) {
      continue;
    }
    const out = ndjEventToLines(v);
    if (out) t.term.write(out);
  }
}
// S3 FOLLOW-LIVE (the operator's "terms autoscrolled"): while a tile follows, every frame ends
// with scrollToBottom(); scrolling UP in a tile pauses following (history stays readable);
// the tile's ⤓ button (or new output after a snap) resumes it. Per tile, like the old bridge.
function followToLive(t) {
  if (!t.follow || !t.term) return;
  try {
    t.term.scrollToBottom();
  } catch (_) {
    /* disposed */
  }
}
function setFollow(t, on) {
  t.follow = !!on;
  const b = t.el.querySelector('.follow');
  if (b) {
    b.classList.toggle('on', t.follow);
    b.title = t.follow ? 'Following live output (click to pause)' : 'Paused — click to follow live output';
  }
  if (t.follow) followToLive(t);
}
// S4 PAUSE (ported from the bridge): while paused, frames are BUFFERED per tile instead of
// written, so the displayed screen freezes and history can be read without it scrolling; a
// snap collapses a tile's buffer to itself; resume flushes every tile in order.
let outputPaused = false;
function pausedCount() {
  let n = 0;
  for (const t of tiles.values()) n += (t.pending || []).length;
  return n;
}
function updatePauseUI() {
  const b = document.getElementById('pause');
  if (!b) return;
  b.classList.toggle('on', outputPaused);
  b.setAttribute('aria-pressed', outputPaused ? 'true' : 'false');
  // The icon is DRAWN and the label is its own element. It used to be `childNodes[0]`, a bare
  // text node holding a typed U+23F8 — a glyph with ZERO font cover on this Linux box, so the
  // control read as a tofu square. Addressing the label by class also stops the icon span from
  // being clobbered the first time this runs.
  const icn = b.querySelector('.icn');
  if (icn) icn.className = 'icn ' + (outputPaused ? 'icn-play' : 'icn-pause');
  const lab = b.querySelector('.lbl');
  if (lab) lab.textContent = outputPaused ? 'Resume' : 'Pause';
  const badge = document.getElementById('pausebadge');
  if (badge) badge.textContent = outputPaused && pausedCount() ? String(pausedCount()) : '';
}
function setPaused(on) {
  outputPaused = !!on;
  if (!outputPaused) {
    for (const t of tiles.values()) {
      const q = t.pending || [];
      t.pending = [];
      for (const f of q) (f.t === 'snap' ? writeSnap : writeOut)(t, f.b64, f.seq);
    }
  }
  updatePauseUI();
}
function writeSnap(t, b64, seq) {
  t.term.reset();
  if (t.sum.headless) {
    t.ndjBuf = '';
    t.dec = null;
    writeHeadless(t, b64ToBytes(b64));
  } else t.term.write(b64ToBytes(b64));
  t.lastSeq = seq || 0;
  followToLive(t);
}
function writeOut(t, b64, seq) {
  if (seq != null && t.lastSeq != null && seq <= t.lastSeq) return;
  if (t.sum.headless) writeHeadless(t, b64ToBytes(b64));
  else t.term.write(b64ToBytes(b64));
  if (seq != null) t.lastSeq = seq;
  followToLive(t);
}
function applySnap(t, b64, seq) {
  if (outputPaused) {
    t.pending = [{ t: 'snap', b64, seq }]; // a snap supersedes everything buffered before it
    updatePauseUI();
    return;
  }
  writeSnap(t, b64, seq);
}
function applyOut(t, b64, seq) {
  if (outputPaused) {
    (t.pending = t.pending || []).push({ t: 'out', b64, seq });
    updatePauseUI();
    return;
  }
  writeOut(t, b64, seq);
}
/** Fit a tile to its column WITHOUT ever mutating the live terminal's font.
 *
 *  MEASURED 2026-09-06: setting `term.options.fontSize` on a live xterm PERMANENTLY blanks the
 *  DOM renderer's rows at some widths — the buffer still holds every line, but nothing repaints
 *  it (refresh / write / resize-cycle / clearTextureAtlas / re-open all measured ineffective).
 *  That is what turned a narrow tile into a black box. So the pty keeps its cols x rows at a
 *  fixed 12px and the tile is scaled VISUALLY with a CSS transform: the DOM the renderer owns is
 *  never touched, so it can never stop painting. Text also stays in `textContent` at every scale.
 *
 *  S7 FIT WIDTH: A- / A+ set a per-tile scale override; Fit returns to automatic. A pty still
 *  wider than its column at the 6px-equivalent floor scrolls inside the tile (data-scroll="term").
 */
function fitTile(t) {
  if (!t.term || t.closed) return;
  const el = t.term.element; // the .xterm root — its LAYOUT box is unscaled
  if (!el) return;
  const inner = t.termEl.clientWidth - 12; // the well's 6px padding each side
  if (inner <= 0) return;
  // measure at natural size first
  el.style.zoom = '';
  el.style.transform = 'none';
  // `.xterm-screen` is the real content box (cols x cellWidth); the .xterm root just fills its parent
  const screen = el.querySelector('.xterm-screen') || el;
  const naturalW = screen.offsetWidth;
  const naturalH = screen.offsetHeight;
  if (!naturalW) return; // not laid out yet (hidden tile) — the ResizeObserver calls back
  const auto = Math.min(1, inner / naturalW);
  const s = Math.max(MIN_TILE_SCALE, Math.min(2, t.userScale != null ? t.userScale : auto));
  if (SUPPORTS_ZOOM) {
    // `zoom` scales the LAYOUT box too, so the well needs no height compensation and nothing is
    // clipped; a transform would shrink the pixels while leaving a full-size box behind.
    el.style.zoom = s === 1 ? '' : String(s);
    t.termEl.style.height = '';
  } else {
    el.style.transformOrigin = '0 0';
    el.style.transform = s === 1 ? 'none' : `scale(${s})`;
    if (naturalH) t.termEl.style.height = `${Math.round(naturalH * s) + 12}px`;
  }
  followToLive(t);
}
function bumpScale(t, delta) {
  if (!t || !t.term || !t.term.element) return;
  const cur = t.userScale != null ? t.userScale : (() => {
    const st = t.term.element.style;
    if (st.zoom) return Number(st.zoom) || 1;
    const m = /scale\(([\d.]+)\)/.exec(st.transform || '');
    return m ? Number(m[1]) : 1;
  })();
  t.userScale = Math.max(MIN_TILE_SCALE, Math.min(2, Number((cur + delta).toFixed(3))));
  fitTile(t);
}
function fitWidth(t) {
  if (!t) return;
  t.userScale = null; // back to automatic (fit the pty's width to the column)
  fitTile(t);
}
function setTileState(t, state, text) {
  t.state = state;
  const el = t.el.querySelector('.tstate');
  if (el) {
    el.className = `tstate ${state}`;
    el.textContent = text;
  }
  const chip = document.querySelector(`#switcher .swchip[data-sw="${CSS.escape(t.sum.id)}"] .dot`);
  if (chip) chip.className = `dot ${state === 'live' ? 'ok' : state === 'lost' ? 'crit' : 'warn'}`;
  updateShipDot();
}
// S12: the ship's link LED — N panes · M live, coloured by the worst tile state
function updateShipDot() {
  const dot = document.getElementById('shipdot');
  if (!dot) return;
  const all = [...tiles.values()];
  const live = all.filter((t) => t.state === 'live').length;
  const cls = !all.length ? 'dark' : live === all.length ? 'ok' : live ? 'warn' : 'crit';
  dot.className = `link-led ${cls}`;
  dot.innerHTML = `<span class="dot ${cls}"></span><span class="ledtext">${live}/${all.length} LIVE</span>`;
}
function connectTile(id, t) {
  if (t.closed) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/api/ships/${encodeURIComponent(id)}/ws?pane=${encodeURIComponent(t.sum.id)}`;
  setTileState(t, 'connecting', '● connecting…');
  const ws = new WebSocket(url);
  t.ws = ws;
  if (t.sum.id === activePane) shipWs = ws;
  ws.onopen = () => {
    // The socket that just opened is browser -> console. Whether the CONSOLE can still see
    // the SHIP is a different fact, and it is the one the operator reads this badge for: a
    // dark ship's tile would otherwise show a frozen last-known screen tagged green LIVE.
    if (shipLinkDown) setTileState(t, 'lost', `○ LAST KNOWN · ${paneName(t.sum)}`);
    else setTileState(t, 'live', `● LIVE · ${paneName(t.sum)}`);
  };
  ws.onmessage = (ev) => {
    let m;
    try {
      m = JSON.parse(ev.data);
    } catch (_) {
      return;
    }
    if (m.t === 'snap') applySnap(t, m.b64, m.seq);
    else if (m.t === 'out') applyOut(t, m.b64, m.seq);
  };
  ws.onclose = () => {
    if (t.closed || t.ws !== ws) return;
    setTileState(t, 'lost', '○ disconnected');
    // bounded reconnect while the tile lives (a ship blip must not leave a dead tile)
    t.backoff = Math.min(30000, (t.backoff || 1000) * 2);
    t.retry = setTimeout(() => connectTile(id, t), t.backoff);
  };
  ws.onerror = () => setTileState(t, 'lost', '○ error');
}
function setActivePane(paneId) {
  activePane = paneId;
  for (const [pid, t] of tiles) t.el.classList.toggle('sel', pid === paneId);
  const t = tiles.get(paneId);
  shipTerm = t ? t.term : null;
  shipWs = t ? t.ws : null;
  // the ARM CONTROL target follows the selected tile (its change handler drops the arm — a
  // retarget is a new decision, as on the original bridge)
  const sel = document.getElementById('ctltarget');
  if (sel && paneId && sel.value !== paneId) {
    sel.value = paneId;
    sel.dispatchEvent(new Event('change'));
  }
  updateSwitcherActive();
}
function setZoom(paneId) {
  zoomPane = paneId && tiles.has(paneId) ? paneId : null;
  const grid = document.getElementById('shiptiles');
  if (grid) grid.classList.toggle('zoomed', !!zoomPane);
  for (const [pid, t] of tiles) t.el.classList.toggle('zoom', pid === zoomPane);
  const sel = document.getElementById('shippane');
  if (sel && sel.value !== (zoomPane || '')) sel.value = zoomPane || '';
  const zb = document.getElementById('shipzoom');
  // same reason as the pause control: U+26F6 has zero font cover here, so the frame icon is
  // drawn and only the word is text.
  if (zb) zb.innerHTML = zoomPane ? '<span class="icn icn-grid"></span>Grid' : '<span class="icn icn-frame"></span>Zoom';
  if (zoomPane) setActivePane(zoomPane);
  updateSwitcherActive();
  requestAnimationFrame(() => tiles.forEach(fitTile));
}
// the grid never allots a tile less than this (a usable floor); a pty wider than its column at
// the 5px minimum font scrolls horizontally INSIDE the tile (data-scroll="term") rather than
// clipping or overriding the operator's column choice
const MIN_TILE_W = 200;
const TILE_GAP = 10;
let gridRo = null;
/** S1 COLS — the operator's column count for the tile grid. Ported from the original bridge's
 *  `setGridCols` (bridge/viewer/assets/app.js:568): clamp 1..4, light the chosen button, re-lay
 *  the grid. Two console-side additions: the choice PERSISTS (settings.termCols) and the grid
 *  never allots a tile below MIN_TILE_W, so a narrow window shows fewer columns than asked while
 *  the button keeps showing what the operator chose. Call with no argument to re-apply. */
/** The tile grid's SHAPE — both operator choices applied in one pass.
 *  Split out of setGridCols because the row count has to land on the same element on the same
 *  pass: they are one grid, and writing them from two places meant whichever ran second could
 *  re-read a stale value for the other.
 *
 *  THE ROW TRACK IS THE FIX. The grid only ever had grid-template-COLUMNS, so it had one
 *  implicit row and every tile stretched to the full stage height — three tiles under a
 *  four-column choice rendered as three tall strips (274x468 measured in the maximised bridge at
 *  1440x900, taller than wide), which is exactly the render the operator sent. `minmax(0, 1fr)`
 *  rather than a fixed height so the rows divide whatever stage there is: the maximised bridge
 *  hands them a tall one, the inline drill sizes them to content. `gridAutoRows` matches the
 *  explicit track so a fifth tile under a 2x2 choice is the same height as the first four
 *  instead of becoming one stray tall row. */
function applyTileGrid() {
  const grid = document.getElementById('shiptiles');
  const wantedCols = Math.max(1, Math.min(4, Number(settings.console.termCols) || 2));
  let rows = Math.max(1, Math.min(4, Number(settings.console.termRows) || 2));
  if (!grid) return { grid: null, fit: wantedCols, effective: wantedCols, rows };
  // EFFECTIVE columns: the operator's choice, capped by what the grid's width can hold. FEED mode
  // (PR-E) overrides to a single cell — one curated feed, the non-primary tiles are display:none'd
  // in CSS — without disturbing the operator's saved Cols/Rows (restored on the GRID toggle).
  const fit = grid.clientWidth ? Math.max(1, Math.floor((grid.clientWidth + TILE_GAP) / (MIN_TILE_W + TILE_GAP))) : wantedCols;
  const effective = drillFeed ? 1 : Math.max(1, Math.min(wantedCols, fit));
  if (drillFeed) rows = 1;
  grid.style.gridTemplateColumns = `repeat(${effective}, minmax(0, 1fr))`;
  // The stage has a DEFINITE height (index.html `.tiles{height:var(--tile-stage-h,42vh)}`), so the
  // row count can divide it into exactly that many visible rows. Both tracks are set to the SAME
  // pixel height on purpose: `minmax(0,1fr)` explicit rows plus `1fr` auto rows would give the
  // overflow rows no free space left to claim, collapsing tile 5 of a 2x2 choice to zero height.
  // A px value applies equally to the rows that fit and the rows you scroll to.
  // FIX A v2 — in the NORMAL drill-in the stage left a dead band whenever the CASCADE column
  // (roster + ACCOUNTS) is taller than the fixed --tile-stage-h: the term sat short of the send
  // bar (measured 112px in the operator's single-term screenshot). Match the stage to the taller
  // sibling so the term reaches the send bar. Done in JS, not the CSS grid row, because a CSS
  // auto-row that grows to the tiles' content feeds back into the per-tile px heights we set below
  // and blows the stage to 16Mpx; matching a STABLE, cascade-driven height keeps the 2x2 even. The
  // bridge-expanded mode fills via its own flex chain (#572), so its inline height is left alone.
  if (!document.body.classList.contains('bridge-expanded')) {
    const cascade = grid.closest('.drill') ? grid.closest('.drill').querySelector('.cascade') : null;
    const floorPx = Math.round(0.32 * (window.innerHeight || 0)); // the --tile-stage-h,32vh default
    const cascadeH = cascade ? Math.ceil(cascade.getBoundingClientRect().height) : 0;
    grid.style.height = `${Math.max(floorPx, cascadeH)}px`;
  } else {
    grid.style.height = '';
  }
  const stageH = grid.clientHeight;
  const rowH = stageH > 0 ? Math.max(120, Math.floor((stageH - (rows - 1) * TILE_GAP) / rows)) : 0;
  grid.style.gridTemplateRows = rowH ? `repeat(${rows}, ${rowH}px)` : `repeat(${rows}, minmax(0, 1fr))`;
  grid.style.gridAutoRows = rowH ? `${rowH}px` : 'minmax(0, 1fr)';
  return { grid, fit, effective, rows };
}
/** S1 ROWS — the twin of setGridCols. Same clamp, same persistence, same re-apply-on-no-argument
 *  contract, so the two halves of the grid shape are one idiom rather than two. */
function setGridRows(n) {
  if (n != null) {
    const r = settings.setTermRows(n);
    if (r.ok) saveSettings();
  }
  const wanted = Math.max(1, Math.min(4, Number(settings.console.termRows) || 2));
  applyTileGrid();
  for (const b of document.querySelectorAll('#rowsctl button')) {
    b.classList.toggle('on', Number(b.dataset.rows) === wanted);
    b.title = `${b.dataset.rows} row${b.dataset.rows === '1' ? '' : 's'} of tiles`;
  }
  requestAnimationFrame(() => tiles.forEach(fitTile));
}
function setGridCols(n) {
  if (n != null) {
    const r = settings.setTermCols(n);
    if (r.ok) saveSettings();
  }
  const wanted = Math.max(1, Math.min(4, Number(settings.console.termCols) || 2));
  const { grid, fit, effective } = applyTileGrid();
  for (const b of document.querySelectorAll('#colsctl button')) {
    b.classList.toggle('on', Number(b.dataset.cols) === wanted);
    b.title = Number(b.dataset.cols) > fit ? `${b.dataset.cols} columns need a wider window (showing ${effective})` : `${b.dataset.cols} column${b.dataset.cols === '1' ? '' : 's'}`;
  }
  if (grid && !gridRo && 'ResizeObserver' in window) {
    gridRo = new ResizeObserver(() => {
      if (drillFeed) return; // FEED mode owns the layout (single cell) — don't re-impose the grid
      const g = document.getElementById('shiptiles');
      if (!g) return;
      const f = Math.max(1, Math.floor((g.clientWidth + TILE_GAP) / (MIN_TILE_W + TILE_GAP)));
      const eff = Math.max(1, Math.min(Math.max(1, Math.min(4, Number(settings.console.termCols) || 2)), f));
      const want = `repeat(${eff}, minmax(0, 1fr))`;
      if (g.style.gridTemplateColumns !== want) setGridCols();
    });
    gridRo.observe(grid);
  }
  requestAnimationFrame(() => tiles.forEach(fitTile));
}
// PR-E: apply the drill centre mode (GRID default / FEED = one curated XO feed). FEED marks the
// controller/XO tile `.feed-primary`; CSS shows ONLY it (the others display:none) and dims the
// Cols/Rows controls that don't apply. Reuses the SAME live tiles + sockets — no capability is lost,
// and toggling back to GRID restores the operator's saved columns/rows exactly. Re-applied after
// each buildShipView so the chosen mode survives a rebuild (ship change / pane-set change).
function applyDrillMode() {
  const el = document.getElementById('drillship');
  if (!el) return;
  el.classList.toggle('feed-mode', drillFeed);
  // the curated feed is the controller/XO pane; fall back to the first tile so FEED is never blank
  const ctl = (lastShipDetail && (lastShipDetail.crew_panes || []).find((p) => p.role === 'controller')) || null;
  let primaryId = ctl ? ctl.id : null;
  if (!primaryId) { const first = tiles.values().next().value; primaryId = first ? first.sum.id : null; }
  for (const t of tiles.values()) t.el.classList.toggle('feed-primary', t.sum.id === primaryId);
  for (const b of el.querySelectorAll('#drillmodectl button')) {
    b.classList.toggle('on', (b.dataset.drillmode === 'feed') === drillFeed);
    b.setAttribute('aria-selected', ((b.dataset.drillmode === 'feed') === drillFeed) ? 'true' : 'false');
  }
  setGridCols(); // re-lay under the new mode (applyTileGrid is feed-aware); restores Cols on GRID
  requestAnimationFrame(() => tiles.forEach(fitTile));
}
// Delegated: the GRID/FEED toggle survives the drill re-render, and the drill is rebuilt on ship /
// pane-set change. A click sets the mode and re-applies it (no tile teardown — the live sockets stay).
document.addEventListener('click', (ev) => {
  const b = ev.target && ev.target.closest ? ev.target.closest('#drillmodectl button[data-drillmode]') : null;
  if (!b) return;
  ev.preventDefault();
  const want = b.dataset.drillmode === 'feed';
  if (want === drillFeed) return;
  drillFeed = want;
  applyDrillMode();
});
// S9 pane SWITCHER strip: one chip per pane (state dot + label); click selects (and, when
// zoomed or on a phone, focuses) it. S8: ◀ ▶ and the [ / ] keys cycle panes.
function paneOrder() {
  return [...tiles.keys()];
}
function renderSwitcher() {
  const sw = document.getElementById('switcher');
  if (!sw) return;
  sw.innerHTML = paneOrder()
    .map((pid) => {
      const t = tiles.get(pid);
      const label = paneName(t.sum);
      // the controller pane carries an XO tag unless its label already says so
      const tag = t.sum.role === 'controller' && !/^xo$/i.test(label) ? '<span class="ix">XO</span>' : '';
      // data-sw (not data-pane): the tiles are the panes; a chip is a pointer to one
      return `<button type="button" class="swchip chip" data-sw="${esc(pid)}" aria-label="Pane ${esc(label)}"><span class="dot ${t.state === 'live' ? 'ok' : t.state === 'lost' ? 'crit' : 'warn'}"></span>${esc(label)}${tag}</button>`;
    })
    .join('');
  for (const b of sw.querySelectorAll('.swchip')) {
    b.addEventListener('click', () => {
      const pid = b.dataset.sw;
      if (zoomPane || deviceMode(window.innerWidth) === 'phone') setZoom(pid);
      else setActivePane(pid);
    });
  }
  updateSwitcherActive();
}
function updateSwitcherActive() {
  for (const b of document.querySelectorAll('#switcher .swchip')) {
    const on = b.dataset.sw === (zoomPane || activePane);
    b.classList.toggle('on', on);
    if (on) b.setAttribute('aria-current', 'true');
    else b.removeAttribute('aria-current');
  }
}
function cyclePane(dir) {
  const order = paneOrder();
  if (!order.length) return;
  const cur = zoomPane || activePane;
  const i = Math.max(0, order.indexOf(cur));
  const next = order[(i + dir + order.length) % order.length];
  if (zoomPane) setZoom(next);
  else setActivePane(next);
}
// ============ EXPAND THE SHIP BRIDGE TO FILL THE WINDOW ============
// The operator asked for "a little full screen button on the right top of the ship bridge
// window" that expands one ship's bridge to the whole app window. This is a LAYOUT toggle, not
// the browser Fullscreen API: the API needs a user-gesture chain, exits on its own for reasons
// the console cannot see, and would take the page out of the console's own chrome. A class on
// <body> keeps every control inside the panel — COLS, scrollback, ARM CONTROL, the key row —
// mounted and wired, which is the whole point: the expanded bridge must stay USABLE, not just
// bigger. Nothing is re-rendered, so no terminal is torn down by expanding.
const EXPANDED_CLASS = 'bridge-expanded';
function setBridgeExpanded(on) {
  const btn = document.getElementById('drillexpand');
  document.body.classList.toggle(EXPANDED_CLASS, !!on);
  if (btn) {
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.title = on
      ? "Collapse this ship's bridge back into the console (F · Esc)"
      : "Expand this ship's bridge to fill the window (F · Esc to collapse)";
    btn.setAttribute('aria-label', on ? 'Collapse ship bridge' : 'Expand ship bridge to fill the window');
  }
  // The pty tiles size themselves to their box, so the terminals must be told the box changed
  // or the expanded grid renders at the collapsed width until the next resize.
  try {
    window.dispatchEvent(new Event('resize'));
  } catch {
    /* older engines */
  }
}
function toggleBridgeExpanded() {
  setBridgeExpanded(!document.body.classList.contains(EXPANDED_CLASS));
}
{
  const btn = document.getElementById('drillexpand');
  if (btn) btn.addEventListener('click', toggleBridgeExpanded);
}

// ============ RIGHT-COLUMN SPLITTER ============
// Operator: "i think the right hand side panel needs to be resizable". The workspace is a GRID,
// so the thing that has to move is the TRACK. A CSS `resize:` on the aside would resize the aside
// inside a track that stays exactly where it was, which looks like a bug rather than a resize.
// The drag therefore writes a custom property the track is defined in terms of.
const COL_W_KEY = 'flagbridge.colw.v1';
const COL_W = { min: 18, max: 60, default: 38 }; // 38% is the 1.62fr:1fr the layout already used
function applyColW(pct) {
  const v = Math.max(COL_W.min, Math.min(COL_W.max, Number(pct) || COL_W.default));
  document.documentElement.style.setProperty('--col-w', `${v}%`);
  const h = document.getElementById('colresize');
  if (h) h.setAttribute('aria-valuenow', String(Math.round(v)));
  return v;
}
function saveColW(pct) {
  try {
    localStorage.setItem(COL_W_KEY, String(pct)); // the column width is a per-viewer preference
  } catch (_) {
    /* private window or storage blocked — the drag still works for this session */
  }
}
function loadColW() {
  try {
    const raw = localStorage.getItem(COL_W_KEY);
    const v = Number(raw);
    // absent, empty and unparseable all mean "never set", NOT "zero width"
    return raw != null && raw !== '' && Number.isFinite(v) ? v : COL_W.default;
  } catch (_) {
    return COL_W.default;
  }
}
{
  const handle = document.getElementById('colresize');
  const ws = document.querySelector('main.workspace');
  if (handle && ws) {
    let current = applyColW(loadColW());
    handle.setAttribute('aria-valuemin', String(COL_W.min));
    handle.setAttribute('aria-valuemax', String(COL_W.max));
    // The pointer sits ON the boundary, so the right column is whatever lies to its right. Measured
    // against the workspace rather than the window so the rail and padding cannot skew it.
    const widthFromPointer = (clientX) => {
      const r = ws.getBoundingClientRect();
      return r.width ? ((r.right - clientX) / r.width) * 100 : COL_W.default;
    };
    const nudge = (delta) => {
      current = applyColW(current + delta);
      saveColW(current);
    };
    handle.addEventListener('pointerdown', (ev) => { // begin the splitter drag on #colresize
      // capture, so the drag survives the pointer leaving the 12px strip
      ev.preventDefault();
      try { handle.setPointerCapture(ev.pointerId); } catch (_) { /* not all pointers support it */ }
      handle.classList.add('dragging');
      const move = (e) => { current = applyColW(widthFromPointer(e.clientX)); };
      const end = () => {
        handle.classList.remove('dragging');
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', end);
        handle.removeEventListener('pointercancel', end);
        saveColW(current); // once, at the end — not on every move
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', end);
      handle.addEventListener('pointercancel', end);
    });
    // A drag-only control is unusable without a pointer. ← widens the panel, → narrows it, because
    // the handle is on the panel's LEFT edge and that is the direction the edge actually travels.
    handle.addEventListener('keydown', (ev) => {
      const step = ev.shiftKey ? 5 : 1;
      if (ev.key === 'ArrowLeft') { nudge(step); ev.preventDefault(); }
      else if (ev.key === 'ArrowRight') { nudge(-step); ev.preventDefault(); }
      else if (ev.key === 'Home' || ev.key === 'Enter') { current = applyColW(COL_W.default); saveColW(current); ev.preventDefault(); }
    });
    handle.addEventListener('dblclick', () => { current = applyColW(COL_W.default); saveColW(current); });
  }
}

// The tile-mode control is delegated from the document: the wall rebuilds a card's innerHTML on
// any change, so a listener bound to the button would be thrown away on the next poll. Stops the
// click reaching the card, which would otherwise also select the ship.
document.addEventListener('click', (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('[data-tilemode]') : null;
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  setTileMode(tileMode === 'crew' ? 'xo' : 'crew');
});

// ship-plan-header EXPANDER — delegated (the wall rebuilds a card's innerHTML each poll, and the
// SIMPLE band is refreshed each poll, so a per-button listener would be thrown away). Works for
// BOTH views: the band carries data-shipplan-x + data-ship in either. stopPropagation so it does
// not also select the ship / open the drill. Toggles the live band without a re-render (instant),
// and EXPANDED preserves the state through the next poll's rebuild.
document.addEventListener('click', (ev) => {
  const x = ev.target && ev.target.closest ? ev.target.closest('[data-shipplan-x]') : null;
  if (!x) return;
  ev.preventDefault();
  ev.stopPropagation();
  toggleShipPlan(x.dataset.ship, x.closest('[data-shipplan]'));
});
document.body.classList.toggle('tiles-crew', tileMode === 'crew'); // restore the saved mode at boot

// ============ COLLAPSIBLE RIGHT-COLUMN BLOCKS ============
// An explicit ALLOW-LIST of the blocks that may collapse, and the body class each one drives.
// The Fleet Inbox is NOT here: whether it may collapse at all is the operator's call, and it is
// the one block where collapsing has a safety edge (ANSWER ALL lives in its toolbar, so a
// collapsed inbox would leave a live bulk-submit control above hidden cards whose radio :checked
// state survives display:none untouched). Adding it needs that decision AND the guards, not just
// another row in this table.
//
// State is TRANSIENT — nothing is written to storage. Persistence is also the operator's call,
// and a persisted collapse is the one that can hide a question across a reload.
// FOUR regions, ONE mechanism. The operator asked for dock, fleet link, the fleet inbox and the
// ship cards to collapse; each is a different shape in the DOM, so the ALLOW-LIST maps a key to a
// body class and the CSS names that region's real body. Bolting a second idiom onto any one of
// them is how they drift apart.
//
// A collapsed region is also how the operator recovers vertical space on a short window, which is
// why this and the fit-to-window shell are one change rather than two.
// ONE line deliberately: the governing checks grep this as a line, and reflowing it broke a
// check that was GREEN over working code — the same false-VIOLATED shape as an implementation
// proxy. Formatting is not worth a red verdict on finished work.
const COLLAPSIBLE = { dock: 'dock-collapsed', link: 'link-collapsed', inbox: 'inbox-collapsed', shipcards: 'shipcards-collapsed', col: 'col-hidden' };
// Per-viewer, not per-fleet: which panels you keep folded is a preference about YOUR screen.
// Wrapped because storage throws outright in a private window or with site data blocked, and a
// console that will not load because it could not save a chevron is a worse bug than the chevron.
const COLLAPSE_KEY = 'flagbridge.collapsed.v1';
function loadCollapsed() {
  try {
    const raw = localStorage.getItem(COLLAPSE_KEY);
    if (!raw) return {}; // absent AND empty-string both mean "nothing saved", not "collapse all"
    const v = JSON.parse(raw);
    return v && typeof v === 'object' && !Array.isArray(v) ? v : {};
  } catch (_) {
    return {};
  }
}
function saveCollapsed(state) {
  try {
    localStorage.setItem(COLLAPSE_KEY, JSON.stringify(state));
  } catch (_) {
    /* storage unavailable — the toggle still works for this session */
  }
}
function setBlockCollapsed(key, collapsed) {
  const cls = COLLAPSIBLE[key];
  if (!cls) return;
  document.body.classList.toggle(cls, !!collapsed);
  // The whole-column key also marks the ASIDE itself. Every other key folds a body INSIDE a panel,
  // so <body> plus the region's own `.collapsed` says everything; 'col' hides a top-level layout
  // element, and a reader asking "is the right column hidden?" should be able to see that on the
  // column rather than having to know which body class governs it.
  if (key === 'col') {
    const aside = document.getElementById('rightcol');
    if (aside) aside.classList.toggle('col-hidden', !!collapsed);
  }
  for (const b of document.querySelectorAll(`.hcollapse[data-collapse="${key}"]`)) {
    // the control already names its region via aria-controls; mark THAT element collapsed as
    // well, so a region's state is legible from the region rather than only from <body>
    for (const rid of (b.getAttribute('aria-controls') || '').split(/\s+/).filter(Boolean)) {
      const region = document.getElementById(rid);
      if (region) region.classList.toggle('collapsed', !!collapsed);
    }
    b.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    // A control may DECLARE its own wording. The noun-surgery below infers a label by stripping
    // "Collapse the "/" panel" off the previous one, which works for the panel chevrons and
    // mangles anything phrased differently: the command-bar column control starts as "Hide the
    // right panel" and came back as "Expand the Hide the right panel". Inference is fine as the
    // default and wrong as the only option, so a button that knows its own two labels says so.
    const onLbl = b.getAttribute('data-label-on');
    const offLbl = b.getAttribute('data-label-off');
    if (onLbl && offLbl) {
      const lbl = collapsed ? offLbl : onLbl;
      b.setAttribute('aria-label', lbl);
      b.title = lbl;
      continue;
    }
    const what = b.getAttribute('aria-label') || '';
    const noun = what.replace(/^(Collapse|Expand) the /, '').replace(/ panel$/, '');
    b.setAttribute('aria-label', `${collapsed ? 'Expand' : 'Collapse'} the ${noun} panel`);
    b.title = collapsed ? 'Expand this panel' : 'Collapse this panel';
  }
}
// Delegated, so it survives any future re-render of a header without needing to be re-bound.
document.addEventListener('click', (ev) => {
  const btn = ev.target && ev.target.closest ? ev.target.closest('.hcollapse[data-collapse]') : null;
  if (!btn) return;
  const key = btn.getAttribute('data-collapse');
  if (!COLLAPSIBLE[key]) return;
  ev.preventDefault();
  const next = btn.getAttribute('aria-expanded') !== 'false';
  setBlockCollapsed(key, next);
  const st = loadCollapsed();
  st[key] = next;
  saveCollapsed(st);
});
// Restore at boot. Only an explicit `true` collapses — an absent key, a null, an empty string or
// a corrupted blob all read as EXPANDED, so a bad read can never hide a panel the operator did
// not fold. The INBOX is deliberately restorable like the rest: it is a plain fold of a region
// the operator can see the heading of, not a state that can hide an unread question silently,
// because the head keeps its count badge while the body is folded.
{
  // The ship-cards toggle is a section-heading control rather than a panel band, so it says
  // "Hide/Show the ship cards" instead of the generic "Collapse/Expand the ... panel".
  const cards = document.getElementById('shipcards-toggle');
  if (cards) {
    const label = () => {
      const off = cards.getAttribute('aria-expanded') === 'false';
      cards.title = off ? 'Show the ship cards' : 'Hide the ship cards';
      cards.setAttribute('aria-label', cards.title);
    };
    cards.addEventListener('click', () => requestAnimationFrame(label));
    label();
  }
  const saved = loadCollapsed();
  for (const key of Object.keys(COLLAPSIBLE)) {
    // q3: the inbox is NEVER restored collapsed. A persisted fold must not survive a reload and
    // hide questions that arrived while the tab was closed; renderQuestions re-derives the inbox
    // fold from live state each poll (force-open on pending, thin via inbox-empty when empty).
    if (key === 'inbox') continue;
    if (saved[key] === true) setBlockCollapsed(key, true);
  }
}
// keyboard: [ / ] cycle panes, never while typing in a field
document.addEventListener('keydown', (ev) => {
  const typing =
    /^(INPUT|TEXTAREA|SELECT)$/.test((document.activeElement && document.activeElement.tagName) || '') ||
    document.activeElement?.isContentEditable;
  // Esc collapses from anywhere — an expanded panel covers the console, so there has to be a
  // way out that does not depend on finding the button again.
  if (ev.key === 'Escape' && document.body.classList.contains(EXPANDED_CLASS)) {
    ev.preventDefault();
    setBridgeExpanded(false);
    return;
  }
  // `f` only when a ship is actually drilled into, and never while typing into the send box.
  if ((ev.key === 'f' || ev.key === 'F') && !typing && !ev.metaKey && !ev.ctrlKey && !ev.altKey && tiles.size) {
    ev.preventDefault();
    toggleBridgeExpanded();
    return;
  }
  if (!tiles.size) return;
  const tag = (document.activeElement && document.activeElement.tagName) || '';
  if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag) || document.activeElement?.isContentEditable) return;
  if (ev.key === '[') {
    ev.preventDefault();
    cyclePane(-1);
  } else if (ev.key === ']') {
    ev.preventDefault();
    cyclePane(1);
  }
});
function buildShipView(id, ship) {
  teardownShipTerminal();
  const el = document.getElementById('drillship');
  const panes = ship.crew_panes || [];
  if (!panes.length) {
    // (§9.4 item 3) a designed no-panes well — never a 200px black box.
    el.innerHTML = `<div class="term-empty">No panes reported yet — the live bridge appears once this ship's XO reports its crew.</div>`;
    return;
  }
  // controller first, then the crew in roster order
  const ordered = [...panes.filter((p) => p.role === 'controller'), ...panes.filter((p) => p.role !== 'controller')];
  const opts = ordered.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)}</option>`).join('');
  el.innerHTML =
    `<div class="shipbar">` +
    // the section's own title, so the pane grid reads as a delineated region like every other
    // section rather than as controls floating on the panel background
    `<span class="bandtitle">Live feed</span>` +
    // PR-E: the drill centre's GRID (default, the four-pane bridge) / FEED (one curated XO feed)
    // toggle — the operator ruled "keep both". Same segmented idiom as the SIMPLE ALL/XOs toggle.
    `<span class="drillmode-ctl colsel" id="drillmodectl" role="tablist" aria-label="Drill centre mode"><span class="lbl">View</span>` +
    `<button type="button" data-drillmode="grid" title="Four-pane grid — every pane, selectable columns/rows (default)" aria-label="Grid mode">GRID</button>` +
    `<button type="button" data-drillmode="feed" title="One curated live feed — the XO pane, full width" aria-label="Feed mode">FEED</button></span>` +
    `<span class="cols-ctl colsel" id="colsctl"><span class="lbl">Cols</span>${[1, 2, 3, 4].map((n) => `<button type="button" data-cols="${n}" aria-label="${n} column${n === 1 ? '' : 's'}">${n}</button>`).join('')}</span>` +
    // ROWS, immediately beside COLS and built the same way. The operator asked to "select the
    // number of columns AND rows"; a row control anywhere else would read as an unrelated setting.
    `<span class="rows-ctl colsel" id="rowsctl"><span class="lbl">Rows</span>${[1, 2, 3, 4].map((n) => `<button type="button" data-rows="${n}" aria-label="${n} row${n === 1 ? '' : 's'}">${n}</button>`).join('')}</span>` +
    `<select id="shippane" aria-label="focus a pane"><option value="">ALL PANES · GRID</option>${opts}</select>` +
    `<button id="shipprev" type="button" title="Previous pane ([)" aria-label="Previous pane">◀</button>` +
    `<button id="shipnext" type="button" title="Next pane (])" aria-label="Next pane">▶</button>` +
    `<button id="shipzoom" type="button"><span class="icn icn-frame"></span>Zoom</button>` +
    `<span class="font-ctl"><button id="fontminus" type="button" title="Smaller text" aria-label="Smaller text">A−</button><button id="fontplus" type="button" title="Larger text" aria-label="Larger text">A+</button><button id="fitw" type="button" title="Fit the pane's width" aria-label="Fit width">Fit</button></span>` +
    `<button id="followall" type="button" title="Follow live output on every pane" aria-label="Follow live on all panes">⤓ All</button>` +
    `<button id="pause" type="button" title="Pause output (frames buffer; the screen freezes so history can be read)" aria-label="Pause output" aria-pressed="false"><span class="icn icn-pause"></span><span class="lbl">Pause</span><span class="pausebadge" id="pausebadge"></span></button>` +
    `<button id="shipscrollbtn" type="button">⇊ Scrollback</button>` +
    `<span id="shipdot" class="link-led dark"></span></div>` +
    `<div class="clients-bar" id="clients" aria-label="Consoles on this bridge"></div>` +
    `<div class="switcher" id="switcher" role="tablist" aria-label="Panes"></div>` +
    `<div class="drill"><div class="tiles focus-stage" id="shiptiles"></div><div class="cascade" id="drillcascade"></div></div>`;
  const grid = el.querySelector('#shiptiles');
  for (const sum of ordered) {
    const tile = document.createElement('div');
    tile.className = 'well tile';
    tile.dataset.pane = sum.id;
    tile.innerHTML =
      `<div class="wtab-row"><span class="wtab" title="LIVE FEED · ${esc(paneName(sum))}">◤ LIVE FEED · ${esc(paneName(sum))}</span><span class="tstate connecting">● connecting…</span>` +
      `<span class="spacer"></span><button class="follow on" type="button" title="Following live output (click to pause)" aria-label="Follow live output">⤓</button>` +
      `<button class="zoom" type="button" title="Zoom to this pane" aria-label="Zoom to ${esc(paneName(sum))}"><span class="icn icn-frame"></span></button></div>` +
      `<div class="term" data-scroll="term"></div>` +
      `<pre class="scrollback" hidden></pre>`;
    const termEl = tile.querySelector('.term');
    // eslint-disable-next-line no-undef
    const term = new Terminal({ fontFamily: TERM_FONT, fontSize: TERM_PX, scrollback: 5000, disableStdin: true, cursorBlink: false, convertEol: false, allowProposedApi: true });
    grid.appendChild(tile);
    term.open(termEl);
    // the ship's pty size, never re-wrapped (the font scales to the column instead)
    if (sum.cols >= 2 && sum.rows >= 2) term.resize(sum.cols, sum.rows);
    // a headless (stream-json) pane: its metadata as the transcript's own `[init]` line until
    // the stream's first snap replaces it — never an empty black box, never raw JSON
    // (each projected line is padded with a space either side: xterm's DOM renderer glues rows —
    // and its own injected <style> text — together in textContent, so a marker needs a
    // whitespace boundary to be found by any text scan)
    // EVERY tile: its own [init] header until the first snap replaces it — true for any pane
    // (headless or pty) and never a blank black box while the socket is still connecting
    term.write(`\x1b[2m [init] pane=${sum.label || sum.id} model=${sum.model || '?'}${sum.headless ? ' headless' : ''}${sum.headless_state ? ' state=' + sum.headless_state : ''} · awaiting the stream \x1b[0m\r\n`);
    // read-only mirror: xterm's hidden textarea must never open a keyboard / take focus
    const ta = termEl.querySelector('.xterm-helper-textarea');
    if (ta) {
      ta.readOnly = true;
      ta.setAttribute('inputmode', 'none');
      ta.setAttribute('aria-hidden', 'true');
      ta.tabIndex = -1;
    }
    const t = { el: tile, termEl, term, ws: null, sum, state: 'connecting', lastSeq: null, dec: null, ndjBuf: '', ro: null, closed: false, retry: null, backoff: 0, follow: true, userScale: null };
    // A tile click selects it AND captures the mouse-wheel to this term (the operator's ask).
    tile.addEventListener('click', () => {
      setActivePane(sum.id);
      setWheelFocus(sum.id);
    });
    // While THIS term owns the wheel, a wheel over it scrolls its OWN scrollback and never chains
    // to the surrounding page. Capture phase + preventDefault + stopPropagation: we scroll the
    // xterm viewport ourselves so xterm's own handler can't also fire (double-scroll) and the
    // browser's default scroll (which would move the surrounding view) is suppressed. When this
    // term does NOT own the wheel, we do nothing — the surrounding scroll view handles it, which
    // is the click-out behaviour.
    termEl.addEventListener(
      'wheel',
      (evt) => {
        if (wheelPane !== sum.id) return;
        const vp = termEl.querySelector('.xterm-viewport');
        if (vp) vp.scrollTop += evt.deltaY;
        evt.preventDefault();
        evt.stopPropagation();
      },
      { passive: false, capture: true },
    );
    tile.querySelector('.zoom').addEventListener('click', (ev) => {
      ev.stopPropagation();
      setZoom(zoomPane === sum.id ? null : sum.id);
    });
    // S3: ⤓ toggles following; scrolling UP in the tile pauses it (history stays readable)
    tile.querySelector('.follow').addEventListener('click', (ev) => {
      ev.stopPropagation();
      setFollow(t, !t.follow);
    });
    term.onScroll((y) => {
      const atBottom = y >= term.buffer.active.baseY;
      if (!atBottom && t.follow) setFollow(t, false);
    });
    if ('ResizeObserver' in window) {
      t.ro = new ResizeObserver(() => fitTile(t));
      t.ro.observe(termEl);
    }
    tiles.set(sum.id, t);
    connectTile(id, t);
  }
  tilesShip = id;
  setGridCols();
  setGridRows();
  applyDrillMode(); // PR-E: re-assert the GRID/FEED mode after a rebuild (default GRID; keeps FEED if set)
  renderSwitcher();
  setActivePane((ordered[0] || {}).id || null);
  updateShipDot();
  // S8 / S7 / S3 controls
  el.querySelector('#shipprev').addEventListener('click', () => cyclePane(-1));
  el.querySelector('#shipnext').addEventListener('click', () => cyclePane(1));
  const focused = () => tiles.get(zoomPane || activePane);
  el.querySelector('#fontminus').addEventListener('click', () => bumpScale(focused(), -0.1));
  el.querySelector('#fontplus').addEventListener('click', () => bumpScale(focused(), 0.1));
  el.querySelector('#fitw').addEventListener('click', () => fitWidth(focused()));
  el.querySelector('#followall').addEventListener('click', () => tiles.forEach((t) => setFollow(t, true)));
  // S4 pause — a toggle; resuming flushes every tile's buffered frames in order
  el.querySelector('#pause').addEventListener('click', () => setPaused(!outputPaused));
  updatePauseUI();
  // S15 phone: one pane at a time by default (the switcher strip changes it), like the old bridge
  if (deviceMode(window.innerWidth) === 'phone') setZoom((ordered[0] || {}).id || null);
  for (const b of el.querySelectorAll('#colsctl button')) {
    b.addEventListener('click', () => setGridCols(b.dataset.cols));
  }
  for (const b of el.querySelectorAll('#rowsctl button')) {
    b.addEventListener('click', () => setGridRows(b.dataset.rows));
  }
  el.querySelector('#shippane').addEventListener('change', (ev) => setZoom(ev.target.value || null));
  el.querySelector('#shipzoom').addEventListener('click', () => setZoom(zoomPane ? null : activePane));
  // ⇊ Scrollback fills the SELECTED tile's own <pre> (the deeper history, on demand)
  const scrollBtn = el.querySelector('#shipscrollbtn');
  scrollBtn.addEventListener('click', async () => {
    const pane = activePane || (ordered[0] || {}).id || '';
    const t = tiles.get(pane);
    if (!t) return;
    const scrollEl = t.el.querySelector('pre.scrollback');
    scrollBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/scrollback?pane=${encodeURIComponent(pane)}&lines=500`);
    scrollBtn.disabled = false;
    scrollEl.textContent = !failed(res) ? res.text || '(no scrollback)' : `scrollback unavailable: ${(res && res.error) || failText(res)}`;
    scrollEl.hidden = false;
  });
}

// ============ FLEET INBOX — (a) keyed reconcile, (e) answer flow, (C6) display states ============
function cardHash(c) {
  // ageStr is EXCLUDED (it ticks every second) and patched separately.
  return JSON.stringify([c.id, c.callsign, c.severity, c.question, c.context, c.options, c.state, c.stateLabel, answered.has(c.id)]);
}
function isLiveCard(el) {
  if (!el) return false;
  if (el.contains(document.activeElement)) return true;
  if (el.querySelector('input[type="radio"][data-user]:checked')) return true;
  const free = el.querySelector('.qfree');
  return !!(free && free.value.trim());
}
function cardInner(c) {
  const hdr =
    `<div class="qhdr"><span class="ship-tag">${esc(c.callsign || '')}</span>` +
    `<span class="sev ${c.severity === 'high' ? 'high' : 'routine'}">${esc(c.severity)}</span>` +
    `<span>${esc(c.id)}</span><span class="age">${esc(c.ageStr)}</span></div>`;
  const qtext = `<h3 class="qtext">${esc(c.question)}</h3>`;
  // (C6) a non-open question renders its computed display state, not an answerable card.
  const local = answered.get(c.id);
  if (c.state !== 'open' || local) {
    const label = local ? `ANSWERED · ${esc(local.text)} · ${hhmm(local.at)}` : c.state === 'withdrawn' ? `WITHDRAWN · ${esc(c.stateLabel)}` : esc(String(c.stateLabel || c.state).toUpperCase());
    return `${hdr}${qtext}<div class="qstate"><b>${label.split(' · ')[0]}</b>${label.includes(' · ') ? ' · ' + label.split(' · ').slice(1).join(' · ') : ''}</div>`;
  }
  const ctx = c.context ? `<p class="qcontext">${esc(c.context)}</p>` : '';
  let body;
  if (c.hasOptions) {
    const opts = c.options
      .map(
        (o, i) =>
          `<label class="opt qopt"><input type="radio" name="opt-${esc(c.id)}" value="${esc(o.key)}"${i === 0 ? ' checked' : ''}/>` +
          `<span><span class="qoptlabel">${esc(o.label)}${o.recommended ? '<span class="rec">Recommended</span>' : ''}</span>` +
          (o.effect ? `<span class="qeff">${esc(o.effect)}</span>` : '') +
          `</span></label>`,
      )
      .join('');
    body =
      `<div class="qopts">${opts}` +
      `<label class="opt qopt qelse"><input type="radio" name="opt-${esc(c.id)}" value="__free__"/><span class="qoptlabel">✎ Something else…</span></label></div>` +
      `<input class="qfree" data-id="${esc(c.id)}" placeholder="Tell the XO exactly what to do…" hidden />` +
      `<div class="qerr"></div><div class="qopts qact"><button data-id="${esc(c.id)}" type="button">Answer</button><span class="why">↩ sends an ack to the ship’s XO</span></div>`;
  } else {
    body = `<div class="qopts"><input class="qfree" data-id="${esc(c.id)}" placeholder="answer" /></div><div class="qerr"></div><div class="qopts qact"><button data-id="${esc(c.id)}" type="button">Answer</button><span class="why">↩ sends an ack to the ship’s XO</span></div>`;
  }
  return `${hdr}${qtext}${ctx}${body}`;
}
function cardClass(c) {
  const local = answered.get(c.id);
  const st = local ? 'answered' : c.state === 'open' ? '' : c.state.startsWith('answered') ? 'answered' : c.state;
  return `qcard ${c.severity === 'high' ? 'high' : ''} ${st}`.trim();
}
function setErr(el, msg) {
  const e = el.querySelector('.qerr');
  if (e) e.textContent = msg || '';
}
function restoreDraft(el, id) {
  const d = drafts.get(id);
  if (!d) return;
  if (d.optionKey != null) {
    const r = el.querySelector(`input[type="radio"][value="${CSS.escape(String(d.optionKey))}"]`);
    if (r) {
      r.checked = true;
      r.dataset.user = '1';
    }
  }
  const free = el.querySelector('.qfree');
  if (free && d.text) {
    free.value = d.text;
    if (d.optionKey === '__free__' || !el.querySelector('input[type="radio"]')) free.hidden = false;
  }
}
function bindCard(el, c) {
  for (const radio of el.querySelectorAll('input[type="radio"]')) {
    radio.addEventListener('change', () => {
      radio.dataset.user = '1';
      const free = el.querySelector('.qfree');
      const wantFree = radio.value === '__free__' && radio.checked;
      if (free) {
        free.hidden = !wantFree;
        if (wantFree) free.focus();
      }
      drafts.set(c.id, { ...(drafts.get(c.id) || {}), optionKey: radio.value });
    });
  }
  const free = el.querySelector('.qfree');
  if (free) free.addEventListener('input', () => drafts.set(c.id, { ...(drafts.get(c.id) || {}), text: free.value }));
  const btn = el.querySelector('button[data-id]');
  if (btn) btn.addEventListener('click', () => submitAnswer(c, el, btn));
}

// (§5.2 / C3 / C4) pending → ANSWERED or inline error; empty free text blocked; high / GO-bearing
// answers need a second press of the SAME button (CONFIRM · …), no modal.
async function submitAnswer(c, el, btn) {
  const checked = el.querySelector('input[type="radio"]:checked');
  const free = el.querySelector('.qfree');
  let body, label;
  if (c.hasOptions && checked && checked.value !== '__free__') {
    const key = Number(checked.value);
    const opt = c.options.find((o) => Number(o.key) === key);
    label = opt ? opt.label : String(key);
    body = { text: label, option_key: key };
  } else {
    const t = ((free && free.value) || '').trim();
    if (!t) {
      setErr(el, 'Type an answer first (or pick an option).');
      if (free) {
        free.hidden = false;
        free.focus();
      }
      return;
    }
    label = t;
    body = { text: t };
  }
  const q = (lastQuestions.questions || []).find((x) => x.id === c.id) || { severity: c.severity, callsign: c.callsign, question: c.question };
  if (needsConfirm(q, label) && !confirmArmed.has(c.id)) {
    btn.textContent = `CONFIRM · ${label.length > 28 ? label.slice(0, 26) + '…' : label}`;
    btn.classList.add('confirm');
    btn.title = confirmText(q, label);
    setErr(el, '');
    const t = setTimeout(() => {
      confirmArmed.delete(c.id);
      btn.textContent = 'Answer';
      btn.classList.remove('confirm');
    }, 8000);
    confirmArmed.set(c.id, t);
    return;
  }
  clearTimeout(confirmArmed.get(c.id));
  confirmArmed.delete(c.id);
  btn.disabled = true;
  btn.textContent = 'Sending…';
  btn.classList.remove('confirm');
  setErr(el, '');
  const res = await api(`/api/questions/${encodeURIComponent(c.id)}/answer`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!failed(res)) {
    answered.set(c.id, { text: label, at: Date.now() });
    drafts.delete(c.id);
    const rec = cardEls.get(c.id);
    if (rec) {
      rec.el.innerHTML = cardInner(c);
      rec.el.className = cardClass(c);
      rec.hash = cardHash(c);
    }
    schedulePoll(0);
  } else {
    setErr(el, `Couldn't send — ${failText(res)}. Try again.`);
    btn.disabled = false;
    btn.textContent = 'Answer';
  }
}

let lastCards = [];
function renderQuestions(data) {
  lastQuestions = data;
  const r = renderList(data.questions || [], Date.now());
  lastCards = r.cards;
  // OP-15 at the fleet level: /api/questions says whether its badge is the REAL total
  // (`open_badge_known` / `unknown` / `ships_unreadable`). When it is not, the count is a LOWER
  // BOUND and must not be shown as a fact — and the pill must NOT hide, because "I cannot see"
  // is the one state the operator most needs to be told about.
  const badgeKnown = data.open_badge_known !== false && data.unknown !== true;
  const unreadable = Number(data.ships_unreadable ?? data.unreachable ?? 0) || 0;
  // Prefer the SERVER's `open_badge`: it uses each ship's own vouched count, because the set of
  // questions this console has received is only a LOWER BOUND on the fleet's pending total.
  // Counting the received list locally would under-report by exactly the questions we never got —
  // the same "confident number we cannot stand behind" this whole change is about.
  const openCount = typeof data.open_badge === 'number' ? data.open_badge : r.openBadge;
  const badgeText = badgeKnown ? `· ${openCount} open` : `· at least ${openCount} open · ${unreadable || '?'} ship(s) unreadable`;
  const qbadge = document.getElementById('qbadge');
  if (qbadge.textContent !== badgeText) qbadge.textContent = badgeText;
  // P0.1 (8) attention-first on narrow: with open questions — or with an inbox we cannot read —
  // the Inbox precedes the wall.
  document.body.classList.toggle('has-questions', openCount > 0 || !badgeKnown);
  // P2.1 (1): the sweep's ⚑ N INBOX pill — the same count as the heading, hidden only at a
  // count of zero that we can actually stand behind.
  const ip = document.getElementById('inboxpill');
  if (ip) {
    ip.hidden = badgeKnown && openCount === 0;
    ip.classList.toggle('unknown', !badgeKnown);
    ip.title = badgeKnown ? `${openCount} open question(s)` : `at least ${openCount} open — ${unreadable || 'some'} ship(s) unreadable, so the true total is unknown`;
    document.getElementById('inboxcount').textContent = badgeKnown ? String(openCount) : `${openCount}+?`;
  }
  // P2.1 ANSWER ALL shows when at least one open card can be answered in bulk
  const aa = document.getElementById('answerall');
  if (aa) aa.hidden = !r.cards.some((c) => c.state === 'open' && c.hasOptions && !answered.has(c.id));
  // the server's own alert text for these states — it was being discarded unread
  const alerts = Array.isArray(data.alerts) ? data.alerts : [];
  const alertsEl = document.getElementById('qalerts');
  if (alertsEl) {
    const html = alerts
      .map((a) => `<div class="qalert ${a && a.severity === 'high' ? 'high' : ''}"><b>${esc(String((a && a.ship) || 'fleet'))}</b> ${esc(String((a && a.message) || ''))}</div>`)
      .join('');
    if (alertsEl.innerHTML !== html) alertsEl.innerHTML = html;
    alertsEl.hidden = !html;
  }
  // ---- THE ONE PLACE "the inbox has no messages" IS DECIDED ----
  // The operator's rule is "expand the fleet link to fill the available space if there are no
  // inbox messages (inbox takes priority)", so a layout decision now rides on this predicate —
  // which makes spelling it `openCount === 0` the 47-minute incident again, in a new costume.
  // EMPTY here means all four at once: the server VOUCHES the badge is the true total, that
  // total is zero, it is raising no alerts about ships it cannot read, and nothing arrived.
  // Unknown, partial, a lower bound, "reported but not received", and any alert are all NOT
  // empty — in each of those the inbox keeps the space, which is also the right outcome: the
  // block that cannot account for itself is the last one that should shrink.
  // Before the first successful poll the class is simply absent, so the pre-poll state defaults
  // to "not empty" by construction rather than by a flag someone has to remember to clear.
  const inboxEmpty = badgeKnown && openCount === 0 && alerts.length === 0 && r.cards.length === 0;
  document.body.classList.toggle('inbox-empty', inboxEmpty);
  // q3 FORCE-OPEN GUARD (operator: "make sure the question inbox ... is bulletproof, we cant miss
  // questions pending in the fleet"). The instant anything is pending — a known open count OR an
  // inbox we cannot read (unknown) — the panel is forced OPEN, overriding any fold (a manual one
  // or a stale persisted one), and the collapsed state is scrubbed from storage so no reload can
  // restore a fold that hides pending questions. EMPTY stays foldable: inbox-empty (above) is the
  // thin treatment and is untouched here, so a 0-open inbox still reads as its header.
  const inboxPending = openCount > 0 || !badgeKnown;
  if (inboxPending) {
    if (document.body.classList.contains('inbox-collapsed')) setBlockCollapsed('inbox', false);
    const st = loadCollapsed();
    if (st.inbox) { delete st.inbox; saveCollapsed(st); }
  }
  const list = document.getElementById('qlist');

  if (!r.cards.length) {
    cardEls.clear();
    cardOrder = '';
    answered.clear();
    // OP-15, the incident itself: an empty card list is NOT the same as "nothing pending". The
    // console read `{"open_badge":0,"questions":[]}` while a ship it could not reach held a real
    // question, and said "No open questions" — so an empty list may only claim that when the
    // server vouches the badge is the true total. Otherwise say what is actually true: nothing
    // RECEIVED, and N ship(s) we cannot read.
    const empty = !badgeKnown
      ? `<div class="qempty unknown"><span class="qflag">⚑ ?</span>No questions <b>received</b> — but ${unreadable || 'some'} ship(s) cannot be read, so this is <b>not</b> "nothing pending". Check those ships directly.</div>`
      : openCount > 0
        ? // The badge is VOUCHED and non-zero, yet nothing arrived: the ships report questions this
          // console has never received (a ship's replay is best-effort on its own side). Saying
          // "no open questions" here is the 47-minute incident verbatim — the screen would
          // contradict its own heading, and the operator would read the calm sentence.
          `<div class="qempty unknown"><span class="qflag">⚑ !</span><b>${openCount} question(s) reported by ships but NOT received</b> by this console — they cannot be answered from here. Open the ship's own bridge, or re-dock it, to see them.</div>`
        : document.body.classList.contains('no-ships')
        ? '<div class="qempty compact"><span class="qflag">⚑</span>No open questions — questions from docked ships land here.</div>'
        : '<div class="qempty"><span class="qflag">⚑</span>No open questions. When an XO needs a decision it lands here — answer it in place.</div>';
    if (list.innerHTML !== empty) list.innerHTML = empty;
    return;
  }
  const seen = new Set();
  const desired = [];
  let anyLive = false;
  // DIV4: full cards = the first N, plus any overflow card the operator expanded; the rest fold
  // into the "+N MORE" strip. Keyed-reconcile the full set only; the strip is rebuilt each render.
  const fullSet = [];
  const overflow = [];
  r.cards.forEach((c, i) => {
    if (i < MAX_INBOX_CARDS || inboxExpanded.has(String(c.id))) fullSet.push(c);
    else overflow.push(c);
  });
  for (const id of [...inboxExpanded]) if (!r.cards.some((c) => String(c.id) === id)) inboxExpanded.delete(id);
  for (const c of fullSet) {
    const id = String(c.id);
    seen.add(id);
    const hash = cardHash(c);
    let rec = cardEls.get(id);
    if (!rec) {
      const el = document.createElement('article');
      el.dataset.id = id;
      el.innerHTML = cardInner(c);
      el.className = cardClass(c);
      bindCard(el, c);
      restoreDraft(el, id);
      rec = { hash, el };
      cardEls.set(id, rec);
    } else {
      const live = isLiveCard(rec.el);
      if (live) anyLive = true;
      if (rec.hash !== hash) {
        if (!live) {
          rec.el.innerHTML = cardInner(c);
          rec.el.className = cardClass(c);
          bindCard(rec.el, c);
          restoreDraft(rec.el, id);
          rec.hash = hash;
        }
        // live + changed: leave the operator's hands alone; it re-renders once they let go.
      } else {
        const age = rec.el.querySelector('.qhdr .age');
        if (age && age.textContent !== c.ageStr) age.textContent = c.ageStr;
      }
    }
    desired.push(rec.el);
  }
  for (const [id, rec] of cardEls) if (!seen.has(id)) {
    // (§5.2) an answered card is removed once the poll no longer lists it.
    rec.el.remove();
    cardEls.delete(id);
    answered.delete(id);
    drafts.delete(id);
  }
  // DIV4: the "+N MORE" strip for the folded overflow, appended after the full cards.
  if (overflow.length) desired.push(buildQmore(overflow));
  const order = desired.map((n) => n.dataset.id || n.dataset.qmore || '').join('|');
  if ((order !== cardOrder && !anyLive) || !list.querySelector('.qcard')) {
    list.replaceChildren(...desired);
    cardOrder = order;
  }
}
// DIV4: the compact "+N MORE" strip — one clickable line per folded question (ship · sev · id ·
// question · age). Rebuilt each render; its `data-qmore` signature makes the reconcile re-append it
// when the overflow set changes. Clicking a row expands that question into a full card.
function buildQmore(cards) {
  const el = document.createElement('div');
  el.className = 'qmore';
  el.dataset.qmore = `${cards.length}:${cards.map((c) => c.id).join(',')}`;
  const rows = cards.map((c) => {
    const high = String(c.severity || '').toLowerCase() === 'high';
    const sevLabel = c.severity ? c.severity[0].toUpperCase() + c.severity.slice(1) : 'Routine';
    return `<button type="button" class="qm-row" title="Expand this question" data-qexpand="${esc(String(c.id))}">` +
      `<span class="shiptag">${esc(c.callsign || '—')}</span>` +
      `<span class="sev${high ? ' high' : ''}">${esc(sevLabel)}</span>` +
      `<span class="qm-q" title="${esc(String(c.id) + ' · ' + (c.question || ''))}">${esc(String(c.id))} · ${esc(c.question || '')}</span>` +
      `<span class="age tnum">${esc(c.ageStr || '')}</span></button>`;
  }).join('');
  el.innerHTML = `<div class="qm-h">+${cards.length} more</div>${rows}`;
  el.addEventListener('click', (ev) => {
    const b = ev.target.closest && ev.target.closest('[data-qexpand]');
    if (!b) return;
    inboxExpanded.add(b.dataset.qexpand);
    cardOrder = ''; // force the reconcile to rebuild so the expanded card renders as a full card
    renderQuestions(lastQuestions);
  });
  return el;
}

// ============ SETTINGS modal ============
function buildSettingsPanel() {
  const c = settings.console;
  const el = document.getElementById('settingsbody');
  const THEME_LABELS = { lcars: 'LCARS · Star Trek (default)', crt: 'CRT green', light: 'Light', dark: 'Dark', graphite: 'Graphite · orange' };
  const themeOpts = THEMES.map((t) => `<option value="${t}"${t === c.theme ? ' selected' : ''}>${THEME_LABELS[t] || t}</option>`).join('');
  el.innerHTML =
    `<div class="row"><label for="setTheme">Theme</label><select id="setTheme">${themeOpts}</select></div>` +
    `<div class="row"><label for="setArm">Arm window (min)</label><input id="setArm" type="number" min="${ARM_WINDOW_MIN.min}" max="${ARM_WINDOW_MIN.max}" value="${c.armWindowMin}" /></div>` +
    `<div class="row"><label><input id="setReadOnly" type="checkbox"${c.globalReadOnly ? ' checked' : ''}/> Global read-only (disable all control)</label></div>` +
    `<div class="row"><label><input id="setXoConfirm" type="checkbox"${c.xoConfirm ? ' checked' : ''}/> Require XO second-arm confirm</label></div>` +
    `<div class="row"><label><input id="setMotion" type="checkbox"${c.reducedMotion ? ' checked' : ''}/> Reduced motion</label></div>` +
    `<div class="row"><label><input id="setHeartbeat" type="checkbox"${c.heartbeat ? ' checked' : ''}/> [FLAG] heartbeat</label></div>` +
    `<div class="row" id="setNote"></div>`;
  const note = el.querySelector('#setNote');
  // (C5) a settings change re-renders the control bar LIVE (not on the next drill render).
  const rerenderControl = () => {
    if (selectedShip && lastShipDetail) {
      controlBuiltFor = null;
      buildControlPanel(selectedShip, lastShipDetail);
      controlBuiltFor = selectedShip;
    }
  };
  const commit = (msg) => {
    saveSettings();
    applySettings();
    rerenderControl();
    if (msg) note.textContent = msg;
  };
  el.querySelector('#setTheme').addEventListener('change', (e) => {
    settings.setTheme(e.target.value);
    commit(`theme → ${e.target.value}`);
  });
  el.querySelector('#setArm').addEventListener('change', (e) => {
    const r = settings.setArmWindow(e.target.value);
    if (!r.ok) {
      note.textContent = r.reason;
      e.target.value = settings.console.armWindowMin;
    } else commit(`arm window → ${settings.console.armWindowMin} min`);
  });
  for (const [sel, key] of [
    ['#setReadOnly', 'globalReadOnly'],
    ['#setXoConfirm', 'xoConfirm'],
    ['#setMotion', 'reducedMotion'],
    ['#setHeartbeat', 'heartbeat'],
  ]) {
    el.querySelector(sel).addEventListener('change', () => {
      settings.toggle(key);
      commit();
    });
  }
}
let lastFocus = null;
function openSettings() {
  lastFocus = document.activeElement;
  const v = document.getElementById('settingsview');
  v.hidden = false;
  const first = v.querySelector('select, input, button');
  if (first) first.focus();
}
function closeSettings() {
  const v = document.getElementById('settingsview');
  if (v.hidden) return;
  v.hidden = true;
  if (lastFocus && lastFocus.focus) lastFocus.focus();
}

// ============ DOCK ============
const dock = new DockFlow();
const toHex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
const dockCode = document.getElementById('dockcode');
const dockNick = document.getElementById('docknick');
const dockPreview = document.getElementById('dockpreview');
const dockEndpoint = document.getElementById('dockendpoint');
const dockMeta = document.getElementById('dockmeta');
const dockMsg = document.getElementById('dockmsg');
const dockBtn = document.getElementById('dockbtn');
// P2 registration: VERIFY → DOCK as VISIBLE progress. States: idle → verifying… → verified (the
// endpoint shown) → docking… → docked ✓, with inline errors on the field. #dockprog lights the
// current step and ticks the done ones; #dockmsg is the live status line (role=status).
const dockProg = document.getElementById('dockprog');
let dockPhase = 'idle';
// `error` = the CODE failed (decode / empty); `dockfail` = the DOCK step failed (the code was fine)
const DOCK_STEP = { idle: 'code', verifying: 'code', verified: 'verify', docking: 'dock', docked: 'dock', error: 'code', dockfail: 'dock' };
function setDockProgress(state, errored) {
  const steps = ['code', 'verify', 'dock'];
  const cur = steps.indexOf(DOCK_STEP[state] || 'code');
  // steps BEFORE the current one are done: verified → code ✓; docking / dockfail → code ✓ verify ✓
  const doneUpTo = state === 'docked' ? 3 : state === 'docking' || state === 'dockfail' ? 2 : state === 'verified' ? 1 : 0;
  if (!dockProg) return;
  for (const li of dockProg.querySelectorAll('li')) {
    const i = steps.indexOf(li.dataset.step);
    li.className = state === 'docked' ? 'done' : i < doneUpTo ? 'done' : i === cur ? (errored ? 'err' : 'on') : '';
  }
}
function setDockMsg(text, kind) {
  dockMsg.textContent = text || '';
  dockMsg.className = kind || '';
}
let dockedTimer = null;
// DIV3: after VERIFY we never leave the FULL credential-bearing code on screen — the input shows a
// truncated read-only nk1…xxxx and the real code is stashed in `dockCode.dataset.full`. `dock.decoded`
// holds the decode the DOCK submit uses, so truncating the input is safe. `codeInput()` is the ONE
// place that reads the real code (stashed-or-typed), so every consumer sees the full string.
const truncCode = (c) => (c && c.length > 16 ? `${c.slice(0, 7)}…${c.slice(-4)}` : c || '');
const codeInput = () => (dockCode.dataset.full || dockCode.value).trim();
function restoreFullCode() {
  if (dockCode.dataset.full) { dockCode.value = dockCode.dataset.full; delete dockCode.dataset.full; }
  dockCode.classList.remove('codetrunc');
  dockCode.removeAttribute('title');
}
function setDockPhase(phase, msg) {
  dockPhase = phase;
  clearTimeout(dockedTimer); // a previous DOCKED ✓ countdown never cuts a newer state short
  // DIV3: only the verified/docking/dockfail states keep the truncated code; leaving to idle/error
  // restores it editable, docked clears it (a fresh code for the next dock).
  if (dockCode.dataset.full) {
    if (phase === 'idle' || phase === 'error') restoreFullCode();
    else if (phase === 'docked') { dockCode.value = ''; delete dockCode.dataset.full; dockCode.classList.remove('codetrunc'); dockCode.removeAttribute('title'); }
  }
  const has = codeInput() !== '';
  const inFlight = phase === 'verifying' || phase === 'docking';
  // the fields are read-only while a verify/dock is in flight, so a paste mid-flight can't be
  // erased by the success reset or blamed by a failure
  dockCode.readOnly = inFlight;
  dockNick.readOnly = inFlight;
  dockCode.removeAttribute('aria-invalid');
  dockBtn.classList.remove('go');
  switch (phase) {
    case 'verifying':
      dockBtn.textContent = 'VERIFYING…';
      dockBtn.disabled = true;
      dockPreview.hidden = true;
      setDockMsg('Checking the docking code…');
      break;
    case 'verified': {
      // the mockup's "✓ VERIFIED — DOCK RIPLEY": name the ship the code identifies
      const who = (dockNick.value || (dock.preview && dock.preview.callsign) || '').trim();
      dockBtn.textContent = `✓ VERIFIED — DOCK${who ? ' ' + who.toUpperCase() : ''}`;
      dockBtn.disabled = false;
      dockBtn.classList.add('go');
      dockPreview.hidden = false;
      setDockMsg(msg || 'Verified — check the endpoint, then press DOCK.', 'ok');
      // DIV3: stash the full code + show it truncated (nk1…xxxx), read-only; click to re-edit.
      if (!dockCode.dataset.full) dockCode.dataset.full = dockCode.value.trim();
      dockCode.value = truncCode(dockCode.dataset.full);
      dockCode.classList.add('codetrunc');
      dockCode.title = 'Click to edit the docking code';
      break;
    }
    case 'docking':
      dockBtn.textContent = 'DOCKING…';
      dockBtn.disabled = true;
      dockPreview.hidden = false;
      setDockMsg('Docking — pairing this console with the ship…');
      break;
    case 'docked':
      dockBtn.textContent = 'DOCKED ✓';
      dockBtn.disabled = true;
      dockPreview.hidden = true;
      setDockMsg(msg, 'ok');
      dockedTimer = setTimeout(() => {
        if (dockPhase === 'docked') setDockPhase('idle');
      }, 8000);
      break;
    case 'dockfail':
      // the CODE was fine — the DOCK step failed: keep the preview (and any endpoint the operator
      // edited), keep ⚓ DOCK live for a direct retry, mark the DOCK step, not the code field
      dockBtn.textContent = '⚓ DOCK';
      dockBtn.disabled = false;
      dockBtn.classList.add('go');
      dockPreview.hidden = false;
      setDockMsg(msg, 'err');
      break;
    case 'error':
      dockBtn.textContent = 'VERIFY';
      dockBtn.disabled = !has;
      dockPreview.hidden = true;
      dockCode.setAttribute('aria-invalid', 'true');
      setDockMsg(msg, 'err');
      break;
    default: // idle
      dockBtn.textContent = 'VERIFY';
      dockBtn.disabled = !has;
      dockPreview.hidden = true;
      setDockMsg(has ? 'Press VERIFY to decode the code.' : '');
  }
  // DIV3: a stashed (truncated) code is read-only whatever the phase set above.
  if (dockCode.dataset.full) dockCode.readOnly = true;
  setDockProgress(phase, phase === 'error' || phase === 'dockfail');
}
dockCode.addEventListener('input', () => {
  restoreFullCode(); // typing a new code drops any stashed/truncated one
  if (dockPhase !== 'idle') dock.reset();
  setDockPhase('idle');
});
// DIV3: clicking the truncated read-only code restores it editable so the operator can change it.
dockCode.addEventListener('click', () => {
  if (dockCode.dataset.full) {
    restoreFullCode();
    if (dockPhase !== 'idle') dock.reset();
    setDockPhase('idle');
    dockCode.focus();
    dockCode.select();
  }
});
document.getElementById('dockform').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (dockPhase === 'idle' || dockPhase === 'error') {
    if (!codeInput()) {
      setDockPhase('error', 'Paste a docking code first.');
      dockCode.focus();
      return;
    }
    setDockPhase('verifying');
    // decoding is synchronous; yield a frame so the VERIFYING… state is actually painted
    await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 120)));
    const r = dock.paste(codeInput());
    if (r.state === 'preview') {
      dockEndpoint.value = r.preview.endpoint;
      // DIV1: scope · endpoint · pin, in that order, with the "pin" label the mockup shows (the pin
      // fingerprint phrase was rendered bare — no label — and after the endpoint/scope).
      dockMeta.innerHTML = `<span>scope <b>${esc(r.preview.scopeHint)}</b></span> · <span>endpoint <b>${esc(r.preview.endpoint)}</b></span> · <span>pin <b>${esc(r.preview.phrase)}</b></span>`;
      setDockPhase('verified');
    } else {
      dock.reset();
      setDockPhase('error', `Couldn't verify — ${r.error || 'that is not a docking code'}. Paste the code exactly as the ship printed it.`);
      dockCode.focus();
    }
    return;
  }
  if (dockPhase === 'dockfail') {
    // retry DOCK directly: re-decode silently to bring DockFlow back to `preview` WITHOUT
    // touching the endpoint field (an operator override survives the retry)
    const r = dock.paste(codeInput());
    if (r.state !== 'preview') {
      setDockPhase('error', `Couldn't verify — ${r.error || 'that is not a docking code'}.`);
      return;
    }
    dockPhase = 'verified';
  }
  if (dockPhase !== 'verified' || dock.state !== 'preview') {
    setDockPhase('idle');
    return;
  }
  const f = dock.decoded.fields;
  const endpoint = dockEndpoint.value.trim() || f.endpoint;
  dock.confirmPair();
  setDockPhase('docking');
  const res = await api('/api/dock', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ endpoint, cred_hex: toHex(f.cred), pin: Array.from(f.pin), nickname: dockNick.value || null }),
  });
  const ok = !failed(res);
  dock.onPairResult(ok ? { ok: true } : { ok: false, error: (res && res.error) || failText(res) });
  if (ok) {
    ev.target.reset();
    dock.reset();
    setDockPhase('docked', `✓ Docked${res && res.instance_id ? ` · ${res.instance_id}` : ''} — the ship appears on the wall within ~10 s.`);
    setTimeout(() => {
      if (dockPhase === 'docked') setDockPhase('idle');
    }, 8000);
  } else {
    // the DOCK step failed (the code was fine): DOCK stays live for a direct retry
    setDockPhase('dockfail', `Couldn't dock — ${dock.error || failText(res)}. Press DOCK to try again, or edit the code and VERIFY.`);
  }
  schedulePoll(0);
});
setDockPhase('idle');

// ============ (§3.4 / I4) rail: current-section observer + smooth, reduced-motion-aware scroll ============
// Operator bug 2026-09-06: with a near-empty fleet the page does not scroll, so the pills'
// scrollIntoView was a silent no-op and the IntersectionObserver never marked a current section
// — the rail looked inert. A pill click must NEVER be silent: it sets `.sel` + aria-current
// synchronously, reveals the target (a 1.2 s outline + programmatic focus, so it registers even
// when nothing can scroll), still smooth-scrolls when the page is tall, and mirrors the hash.
// `.sel` also syncs to location.hash on load and on hashchange (a refresh at #dockview shows DOCK).
const RAIL_ORDER = ['fleetview', 'questionsview', 'drillview', 'dockview'];

// ============ THE RAIL IS THE SHIP SWITCHER ============
// Operator 2026-09-07: "replace them with each ship that is docked (with the Home at the top showing
// all ships in the overview panel). at least this gives a good quick way to see a ships bridge. You
// could also all a red circle with the number of unread questions against the side bar items."
//
// Built from the SAME ranked fleet the wall draws, so a ship docking or leaving moves the rail with
// it. The structure is rebuilt only when the ship SET changes and the badges are refreshed every
// poll: re-rendering the whole rail on a 2s cadence would throw away keyboard focus mid-tab and
// restart the pill transitions twice a second for a number that usually has not moved.
// ============ THE WALL ENDS ON A CARD BOUNDARY ============
// The XO opened the deployed console against the mockup and found RIPLEY and LAMBERT sliced
// horizontally through the DoD row. The page fits the viewport — worker-5's gate measures 0px
// document overflow at every LCARS width and is right — but it fits by giving the wall a fixed
// slice, and a percentage cap lands wherever it lands. Where it landed was through a card.
//
// A half-drawn ship card is worse than a scrollbar: it reads as a rendering fault rather than as
// more content. So the height is chosen from the RENDERED row boundaries, which is not something
// CSS can express — rows vary with card content and with the NEEDS YOU / RUNNING / DARK labels
// between them.
//
// The floor is one whole row. If the space cannot hold even that, the wall takes a row anyway and
// the drill gives up the height (its body scrolls); showing one whole card beats showing two
// severed ones, which is the invariant this exists to keep.
// The DRILL's floor, not the wall's share. A percentage is arbitrary and lands wherever the
// content happens to fall; what actually has to be protected is that the ship bridge below keeps
// enough height for its band, its LIVE FEED bar and a row of tiles. The wall then takes whole rows
// out of whatever is left, so a taller screen shows more ships and a short one still shows whole
// ones. Measured at 1440x1050: the column is 922px, so the wall may take 486 — enough for the
// NEEDS YOU and RUNNING groups (5 of 6 ships) — and the drill keeps 380.
const DRILL_MIN_H = 380;
const COL_GAP = 18;
function fitWallToWholeRows() {
  const host = document.getElementById('shipcards');
  const wall = document.getElementById('wall');
  const panel = document.getElementById('fleetview');
  if (!host || !wall || !panel || host.classList.contains('collapsed')) return;
  host.style.maxHeight = ''; // measure the UNCLAMPED layout, never last pass's answer
  host.style.minHeight = '';
  const cards = [...wall.querySelectorAll('.ship')];
  if (!cards.length) return;
  const cs = getComputedStyle(host);
  const padB = parseFloat(cs.paddingBottom) || 0;
  // Row bottoms in the host's own scroll space: rect-relative plus scrollTop, which is the same
  // space clientHeight is measured in. box-sizing is border-box here, so a maxHeight of
  // `rowBottom + paddingBottom` puts the fold exactly on the row's lower padding edge — verified
  // in-page: setting 240 for a row ending at 240 gives 0px of card overflow.
  const bottoms = [...new Set(cards.map((c) => Math.ceil(c.getBoundingClientRect().bottom - host.getBoundingClientRect().top + host.scrollTop)))].sort((a, b) => a - b);
  const headH = panel.querySelector('.panel-h') ? panel.querySelector('.panel-h').offsetHeight : 0;
  const col = panel.parentElement;
  // The share only exists where there IS a flex column. Below 1181 `.col{display:contents}`
  // dissolves it and clientHeight reads 0 — an earlier version RETURNED there, which is why the
  // 900px case stayed cut by 160px while the wide ones were fixed. No column simply means no
  // share to enforce, not "skip the invariant".
  const share = col && col.clientHeight ? col.clientHeight - headH - DRILL_MIN_H - COL_GAP : Infinity;
  // and what the layout itself offers, unclamped: if it is not constraining us, only the share is
  const avail = Math.min(share, host.clientHeight || Infinity);
  const fit = bottoms.filter((b) => b + padB <= avail).pop();
  // PINNED, not capped. A max-height cannot create space: below 1181 the layout squeezed the wall
  // to 55px — a third of one card — and a cap of 230 changed nothing, so DALLAS and KANE stayed
  // sliced by 160px while the wide widths were already clean. Setting min and max to the same
  // boundary makes the fold land ON a row edge whatever the layout wanted, which is the invariant:
  // whole cards or none.
  const px = `${(fit == null ? bottoms[0] : fit) + padB}px`;
  host.style.maxHeight = px;
  host.style.minHeight = px;
}
// A single rAF after render is too early: card heights settle as the meters and metrics lay out,
// and a boundary computed from the intermediate layout missed by 2px — enough to slice a card.
// Observing the wall re-runs it whenever the grid's own size changes. Clamping the HOST does not
// change #wall's height, so this cannot feed itself.
if ('ResizeObserver' in window) {
  const wallEl = document.getElementById('wall');
  if (wallEl) new ResizeObserver(() => fitWallToWholeRows()).observe(wallEl);
}
window.addEventListener('resize', () => requestAnimationFrame(fitWallToWholeRows));

let railShipSig = '';
// HOME is a NAVIGATION state, not a selection state, and it has to be tracked separately because
// the console AUTO-PICKS a ship whenever none is chosen (app.js:621) so the drill always has
// something to show. A first attempt had HOME clear `selectedShip`; the very next poll picked a
// ship again and the rail highlight jumped off HOME on its own. `railView` is 'home' or a ship id:
// while it is a ship it simply FOLLOWS whatever is drilled, so clicking a wall card moves the rail
// too, and only an explicit HOME click parks it.
let railView = 'home';
// ============ THE RAIL IS MODE NAVIGATION ============
// Operator 2026-09-07: a ship entry "should show that ship full screen"; HOME shows "the current
// view with all ships shown"; and a SIMPLE view of every ship and agent "without anything else on
// the screen". Three modes on body[data-view], one at a time.
//
// HOME RESTORES, IT DOES NOT RELOAD. Nothing here touches the collapse state, the selected ship or
// the scroll position — leaving a mode only changes which regions are laid out, so coming back is
// the overview the operator already had rather than a fresh default. That is why the mode lives on
// <body> and not in a re-render: a rebuild would discard exactly the state they expect to find.
function setView(view) {
  const v = ['home', 'ship', 'simple', 'console'].includes(view) ? view : 'console';
  const prev = document.body.dataset.view;
  document.body.dataset.view = v;
  const simple = document.getElementById('simpleview');
  if (simple) simple.hidden = v !== 'simple';
  const chome = document.getElementById('consolehome');
  if (chome) chome.hidden = v !== 'console';
  // Leaving a STREAMING view (simple OR console) tears down its live sockets first — nothing streams
  // off-screen, and only one view holds the shared zoomStream at a time.
  if (prev !== v) {
    unmountSimpleStreams();
    unmountZoomStream();
    if (v !== 'console' && consoleCapture) consoleCapture.off(); // leaving console-home turns CAPTURE OFF
    if (prev === 'simple') simpleZoom = null; // re-entering SIMPLE starts on the grid (chosen mode kept)
  }
  if (v === 'simple') renderSimple(lastRanked || []);
  else if (v === 'console') renderConsoleHome(lastRanked || []);
  if (lastRanked) renderRail(lastRanked);
  // the wall's whole-card boundary is measured from a rendered layout, so it has to be recomputed
  // when the layout changes underneath it
  if (v === 'home') requestAnimationFrame(fitWallToWholeRows);
}
// SIMPLE has no rail, so its non-content controls — the banner's ◂ HOME, ◂ BACK, the ALL/XOs toggle
// and click-a-term-to-zoom — plus Esc are the only navigation. All delegated because the banner and
// grid are (re)rendered with the view.
document.addEventListener('click', (ev) => {
  const t = ev.target;
  if (!t || !t.closest) return;
  // ◂ HOME — leave SIMPLE entirely.
  if (t.closest('#simplehome')) { ev.preventDefault(); setView('home'); return; }
  // ◂ BACK — leave ZOOM back to the grid it came from.
  if (t.closest('#simplezback')) { ev.preventDefault(); leaveSimpleZoom(); return; }
  // ALL <-> XOs mode toggle.
  const modeBtn = t.closest('#simpleview [data-smode]');
  if (modeBtn) {
    ev.preventDefault();
    const m = modeBtn.dataset.smode;
    if (['all', 'xos'].includes(m) && m !== simpleMode) {
      simpleMode = m;
      simpleSig = ''; // force a rebuild in the new mode
      renderSimple(lastRanked || []);
    }
    return;
  }
  // Click a term to ZOOM it (only from a grid mode; the zoomed view has its own controls).
  if (!simpleZoom) {
    const tile = t.closest('#simpleview .sagt[data-pane]');
    if (tile) {
      ev.preventDefault();
      const nameEl = tile.querySelector('.sagt-n');
      enterSimpleZoom(
        tile.dataset.ship,
        tile.dataset.pane,
        tile.dataset.headless === '1',
        tile.dataset.xo === '1',
        nameEl ? nameEl.textContent.replace(/^XO · /, '') : tile.dataset.pane,
        tile.dataset.pty === '1',
        Number(tile.dataset.cols) || 0,
        Number(tile.dataset.rows) || 0,
      );
    }
  }
});
document.addEventListener('keydown', (ev) => {
  if (ev.key !== 'Escape' || document.body.dataset.view !== 'simple') return;
  // Never hijack Esc while the operator is typing into the ZOOM input (they may want to send it).
  if (ev.target && /^(input|textarea)$/i.test(ev.target.tagName)) return;
  ev.preventDefault();
  if (simpleZoom) leaveSimpleZoom(); // ZOOM → back to the grid first
  else setView('home');
});
/** ALL SHIPS AND ALL AGENTS, in one panel. The agents are the half a ship list omits, and they are
 *  already on the card: `crew_tiles.panes` has shipped since #477. Rendered flat — one row per
 *  ship, its agents inline — because "just minimal decorations" rules out the card, the band and
 *  the meter, not merely the other panels. */
// ============ THE SIMPLE VIEW — a live tiled fleet-glance ============
// Operator 2026-09-07, across several clarifications: a full-bleed grid of one tile PER SHIP, each
// holding a sub-tile PER AGENT (XO + crew) whose terminal text scrolls live, at a tiny scalable
// font, with all the console chrome removed except ONE thin banner (NOSTROMO + a minimal per-account
// 5h/weekly usage bar) that also carries the way back to HOME.
//
// This reuses the console's existing per-pane stream seam — `/api/ships/:id/ws?pane=<pane_id>`
// carrying {t:'snap'|'out', b64} — the same one the drill-in tiles consume. It does NOT spin up an
// xterm per sub-tile (a whole fleet of them would be N x M terminals); each sub-tile is a light
// <pre> that appends the decoded, ANSI-stripped tail, which is what "text scrolling up" at a very
// small size wants. Headless panes decode through the same ndjEventToLines() the drill-in uses.
//
// PER-ACCOUNT USAGE is shown PER-SHIP, not as a fleet aggregate, and is WIRED end-to-end:
// each ship tile's banner draws its own 5h/weekly bars from `ship.usage` on `/api/fleet`
// (server.rs `ShipState.usage` -> serialized on the fleet card; read by `shipUsage` /
// `shipUsageHtml` below). There is deliberately NO fleet-aggregate usage banner — the top
// banner carries no usage (index.html: "the ONE banner: NOSTROMO + return to HOME. No usage
// here."), and the operator asked for per-ship usage, which ships. (An earlier note here
// described a `window.__fleetUsage` fleet-aggregate feed + placeholder that was never built
// and is not a requirement; removed so the source no longer claims an unwired placeholder.)
const stripAnsi = (x) =>
  String(x)
    .replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, '')
    .replace(/\x1b[\]P][^\x07\x1b]*(?:\x07|\x1b\\)?/g, '')
    .replace(/[\x00-\x08\x0b\x0c\x0e-\x1f]/g, '');
const SIMPLE_TAIL = 60; // lines kept per sub-tile — the visible scrollback of the glance

// OP-5.13: COLOUR-code the SIMPLE/XOs tile text like Claude Code. The per-pane ws carries the RAW
// pty bytes WITH ANSI (nothing strips them server-side — screen.rs/bridge_adapter/adapter — which
// is why the SHIP drill-in xterm already renders colour); the SIMPLE `<pre>` used to stripAnsi it
// to monochrome. `ansiRenderTail` renders the last `n` lines of the raw buffer as HTML, applying
// SGR foreground colour + bold and DROPPING every non-SGR escape (cursor moves, erases, OSC, the
// `ESC[>4;2m` modifyOtherKeys handshake) and stray control bytes — so a `<pre>` shows colour
// without an xterm per sub-tile (the operator's constraint: a whole fleet of xterms is too heavy).
// Standard xterm 16-colour palette (indices 0-7 normal, 8-15 bright); 256 + truecolor supported.
const ANSI16 = [
  '#1a1a1a', '#e05561', '#8cc265', '#d5b06b', '#5a86e0', '#c162de', '#4bb5c1', '#a6accd',
  '#5c6370', '#ff7b86', '#a9e08a', '#f2cb84', '#7aa2f7', '#d99ae8', '#77d3de', '#e6e9f0',
];
function ansi256(k) {
  if (k < 16) return ANSI16[k];
  if (k < 232) { k -= 16; const r = Math.floor(k / 36), g = Math.floor((k % 36) / 6), b = k % 6; const c = (v) => (v ? 55 + v * 40 : 0); return `rgb(${c(r)},${c(g)},${c(b)})`; }
  const v = 8 + (k - 232) * 10; return `rgb(${v},${v},${v})`;
}
const escHtml = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
// Kept as a named export point so a check can assert colour spans are produced from ANSI input.
function ansiRenderTail(raw, n) {
  let fg = null, bold = false;
  const lines = [[]]; // each line = array of { t, fg, bold } runs
  const pushText = (txt) => {
    const parts = txt.split('\n');
    for (let i = 0; i < parts.length; i++) {
      if (i > 0) lines.push([]);
      const seg = parts[i].replace(/[\x00-\x08\x0b-\x1f]/g, ''); // drop stray control bytes (incl \r), keep \t
      if (seg) lines[lines.length - 1].push({ t: seg, fg, bold });
    }
  };
  const applySgr = (params) => {
    const codes = params === '' ? [0] : params.split(';').map((x) => parseInt(x, 10) || 0);
    for (let i = 0; i < codes.length; i++) {
      const c = codes[i];
      if (c === 0) { fg = null; bold = false; }
      else if (c === 1) bold = true;
      else if (c === 22) bold = false;
      else if (c >= 30 && c <= 37) fg = ANSI16[c - 30];
      else if (c === 39) fg = null;
      else if (c >= 90 && c <= 97) fg = ANSI16[8 + (c - 90)];
      else if (c === 38) {
        const mode = codes[i + 1];
        if (mode === 5) { fg = ansi256(codes[i + 2] || 0); i += 2; }
        else if (mode === 2) { fg = `rgb(${codes[i + 2] || 0},${codes[i + 3] || 0},${codes[i + 4] || 0})`; i += 4; }
      }
      // background (40-49 / 100-107) is intentionally ignored for the glance tiles
    }
  };
  // SGR (…m) is applied; any other CSI / OSC / DCS escape is consumed and dropped.
  const re = /\x1b\[([0-9;]*)m|\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[\]P^_][^\x07\x1b]*(?:\x07|\x1b\\)?/g;
  let last = 0, m;
  while ((m = re.exec(raw))) {
    if (m.index > last) pushText(raw.slice(last, m.index));
    last = re.lastIndex;
    if (m[1] !== undefined) applySgr(m[1]);
  }
  if (last < raw.length) pushText(raw.slice(last));
  return lines.slice(-n).map((line) => line.map((run) => {
    const style = [];
    if (run.fg) style.push('color:' + run.fg);
    if (run.bold) style.push('font-weight:700');
    const txt = escHtml(run.t);
    return style.length ? `<span style="${style.join(';')}">${txt}</span>` : txt;
  }).join('')).join('\n');
}
// ============ PTY panes render through XTERM, not a cursor-blind <pre> (the REAL storm fix) ============
// ROOT CAUSE (byte-grounded, worker-6 capture 2026-09-07 — DIRECTIVE #2): the XO/controller pane is a
// FULLSCREEN-TUI pty whose spinner + status line redraw IN PLACE via cursor-up / carriage-return
// (1746 sync frames, 657 "thinking" reprints, 3494 cursor-ups, 240 OSC title-sets in ~10 s). A
// `<pre>` fed by stripAnsi/ansiRenderTail is CURSOR-BLIND — it drops the cursor moves and APPENDS
// every reprinted line, so the tile floods = the on-open "scroll storm". An xterm interprets the
// cursor moves and OVERWRITES in place (exactly like the drill-in), so the spinner stays stable.
// So: PTY panes (headless===false) render through xterm here too; headless CREW panes (clean event
// lines, no cursor redraws) keep the cheap coloured <pre> path — one emulator only per PTY pane.
const SIMPLE_XTERM_COLS = 120, SIMPLE_XTERM_ROWS = 32; // fallback pty size when the pane hasn't reported one
function makeSimpleTerm(container, cols, rows, scrollback) {
  // eslint-disable-next-line no-undef
  const term = new Terminal({ fontFamily: TERM_FONT, fontSize: TERM_PX, scrollback: scrollback || 1000, disableStdin: true, cursorBlink: false, convertEol: false, allowProposedApi: true });
  term.open(container);
  term.resize(cols >= 2 ? cols : SIMPLE_XTERM_COLS, rows >= 2 ? rows : SIMPLE_XTERM_ROWS);
  // read-only mirror: xterm's hidden textarea must never open a keyboard / take focus
  const ta = container.querySelector('.xterm-helper-textarea');
  if (ta) { ta.readOnly = true; ta.tabIndex = -1; ta.setAttribute('aria-hidden', 'true'); ta.setAttribute('inputmode', 'none'); }
  // Term scroll-focus capture (operator item), SIMPLE variant: a SIMPLE term is either the zoomed
  // term the operator explicitly focused, or one glance tile among a fitted grid that does not
  // itself scroll — so a wheel over it scrolls its OWN scrollback and never chains to the page.
  // Same capture-phase + preventDefault + stopPropagation as the drill-in tiles.
  container.addEventListener(
    'wheel',
    (evt) => {
      const vp = container.querySelector('.xterm-viewport');
      if (vp) vp.scrollTop += evt.deltaY;
      evt.preventDefault();
      evt.stopPropagation();
    },
    { passive: false, capture: true },
  );
  return term;
}
// Fit a mirrored pty (cols x rows) into the container by scaling the whole element (never the live
// font — a font change blanks xterm's DOM renderer; see fitTile). Two modes:
//   default ('contain'): fit BOTH dimensions (cap 1x) so the whole screen shows — used by the ZOOM
//     view and the console home, where the operator wants the entire screen visible.
//   fillWidth=true: fit the WIDTH and anchor to the BOTTOM — used by the SIMPLE GRID glance tiles so
//     a controller pty uses the FULL tile width like the headless-worker <pre> tiles do (operator
//     2026-09-09: the controller rendered "weirdly narrow" because contain-fit is height-bound for a
//     tall pty in a wide tile, leaving a big right-hand gap). Anchoring bottom-left keeps the live
//     status line / spinner + newest output visible; the older top rows clip off the top, which is
//     exactly what a glance wants. Verified: contain filled ~72% of a wide tile, fillWidth 100%.
function fitSimpleTerm(term, container, fillWidth) {
  if (!term || !term.element || !container) return;
  const el = term.element;
  // reset every style either branch may set, so switching modes / re-fitting never leaves residue
  el.style.zoom = '';
  el.style.transform = 'none';
  el.style.transformOrigin = '';
  el.style.position = '';
  el.style.left = '';
  el.style.top = '';
  el.style.bottom = '';
  const screen = el.querySelector('.xterm-screen') || el;
  const nW = screen.offsetWidth, nH = screen.offsetHeight;
  const iW = container.clientWidth, iH = container.clientHeight;
  if (!nW || !nH || iW <= 0 || iH <= 0) return; // not laid out yet — the ResizeObserver calls back
  if (fillWidth) {
    // Fit the WIDTH but NEVER scale UP past the natural font (cap 1x): scaling a fixed-cols pty up
    // to fill a big single-pane tile blew the text up huge (operator 2026-09-09 "ridiculous"). So a
    // pty WIDER than the tile scales down to fit the width (fills it, no horizontal clip); a pty
    // NARROWER than the tile stays at natural 12px (readable, a right-hand gap it cannot fill without
    // blowing up — the honest limit of its column count). Height is ignored (bottom-anchored, top
    // clips) so a tall pty is never scaled DOWN by height into the tiny/narrow look it started as.
    const s = Math.max(0.06, Math.min(1, iW / nW));
    el.style.transformOrigin = 'bottom left';
    el.style.transform = s === 1 ? 'none' : `scale(${s})`;
    // pin the element to the tile bottom so the newest rows + spinner sit at the bottom and the top
    // overflow clips (the tile is position:relative + overflow:hidden)
    el.style.position = 'absolute';
    el.style.left = '0';
    el.style.bottom = '0';
    el.style.top = 'auto';
    return;
  }
  const s = Math.max(0.06, Math.min(1, Math.min(iW / nW, iH / nH)));
  if (SUPPORTS_ZOOM) { el.style.zoom = s === 1 ? '' : String(s); }
  else { el.style.transformOrigin = '0 0'; el.style.transform = s === 1 ? 'none' : `scale(${s})`; }
}
let simpleSockets = [];
let simpleSig = '';
// OP-5.12: THREE SIMPLE modes on one view (operator 2026-09-07). The banner toggles the two GRID
// modes ALL<->XOs; clicking any term enters the third mode, ZOOM; a BACK control returns to the
// grid it came from. `simpleMode` is the grid mode; `simpleZoom` is the zoomed term (or null);
// `simplePrevMode` is the grid to restore from ZOOM. State lives on module vars (not the DOM) so
// the 2 s poll's re-render preserves the operator's chosen mode and never tears a live term down.
let simpleMode = 'all'; // 'all' (every term) | 'xos' (one XO per ship)
let simpleZoom = null; // { ship, pane, headless, isXo, label } while a term fills the view, else null
let simplePrevMode = 'all'; // the grid mode a ZOOM returns to
let zoomStream = null; // the single dedicated ws + buffer for the zoomed term
const zoomArm = new ArmState(); // a LOCAL arm state for ZOOM's interactive XO input — never the drill-in's
function unmountSimpleStreams() {
  for (const st of simpleSockets) {
    st.closed = true;
    clearTimeout(st.retry);
    clearTimeout(st.rt);
    try { if (st.ws) st.ws.close(); } catch (_) { /* already gone */ }
    try { if (st.ro) st.ro.disconnect(); } catch (_) { /* gone */ }
    try { if (st.term) st.term.dispose(); } catch (_) { /* disposed — mirror the drill-in teardown */ }
  }
  simpleSockets = [];
}
// Decode one frame's bytes to plain text: NDJSON events (headless) through the same projection the
// drill-in uses, or raw pty bytes.
function decodeSimple(st, bytes) {
  if (!st.headless) return new TextDecoder().decode(bytes);
  let out = '';
  const txt = new TextDecoder().decode(bytes);
  for (const line of txt.split('\n')) {
    const t = line.trim();
    if (!t) continue;
    try { out += ndjEventToLines(JSON.parse(t)); } catch (_) { /* partial frame */ }
  }
  return out;
}
// A SIMPLE sub-tile is a GLANCE, not a scrollable terminal — the operator cannot scroll it, so the
// only thing that matters is that it shows the NEWEST lines. So a render always JUMPS to the tail.
const SIMPLE_SETTLE_MS = 160; // render this long AFTER out frames pause (low-rate live output scrolls naturally)
const SIMPLE_MAX_MS = 800; // but never wait longer than this during a sustained burst — jump to the tail
function flushSimple(st) {
  st.rt = null;
  st.pendSince = 0;
  if (!st.pre) return;
  // OP-5.13: render the tail in COLOUR (ANSI SGR -> HTML spans) instead of monochrome text.
  st.pre.innerHTML = ansiRenderTail(st.buf, SIMPLE_TAIL);
  st.pre.scrollTop = st.pre.scrollHeight; // newest at the bottom
}
// A live delta. THE STORM FIX (proved with bin/flagbridge-simple-storm.mjs): the historical
// backlog reaches a tile as `out` frames delivered OVER TIME — a reconnect backfill replayed as
// out (bridge_adapter send_initial), or a genuinely active pane; server.rs streams it as live
// `out` after the one on-connect `snap`. The old LEADING-edge 120 ms throttle re-rendered the tail
// on EVERY such frame, so the tile visibly scrolled through hundreds of historical lines on open —
// the "buffer storm". A `<pre>` that only ever shows the tail should not animate that: use a
// TRAILING debounce (render once output pauses) with a MAX-WAIT cap (so a never-pausing stream
// still refreshes a couple of times a second). A burst — backfill OR live — thus collapses to a
// few jump-to-tail renders on the newest lines instead of an animated scroll. #525 handled the
// single `snap` (tail once); this handles the `out` stream, which was the real cause.
function appendSimple(st, text) {
  if (!text) return;
  st.buf = (st.buf + text).slice(-8000); // keep RAW bytes incl. ANSI; ansiRenderTail colours at flush
  const now = Date.now();
  if (!st.pendSince) st.pendSince = now;
  const wait = Math.max(0, Math.min(SIMPLE_SETTLE_MS, SIMPLE_MAX_MS - (now - st.pendSince)));
  clearTimeout(st.rt);
  st.rt = setTimeout(() => flushSimple(st), wait);
}
function openSimpleSocket(st) {
  if (st.closed) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/api/ships/${encodeURIComponent(st.ship)}/ws?pane=${encodeURIComponent(st.pane)}`;
  const ws = new WebSocket(url);
  st.ws = ws;
  ws.onmessage = (ev) => {
    let m;
    try { m = JSON.parse(ev.data); } catch (_) { return; }
    const bytes = b64ToBytes(m.b64);
    if (st.term) {
      // PTY pane: write the RAW pty bytes to the emulator, which interprets the cursor moves and
      // OVERWRITES the spinner/status region in place (no flood). Seq-dedupe out like the drill-in.
      if (m.t === 'snap') { st.term.reset(); st.term.write(bytes); st.lastSeq = m.seq || 0; requestAnimationFrame(() => fitSimpleTerm(st.term, st.container, st.fillWidth)); }
      else if (m.t === 'out') { if (m.seq != null && st.lastSeq != null && m.seq <= st.lastSeq) return; st.term.write(bytes); if (m.seq != null) st.lastSeq = m.seq; }
      return;
    }
    if (m.t === 'snap') {
      // HEADLESS pane, cheap <pre>. Operator: opening a tile "scrolled text for a long time like it
      // had to fill the buffer ... pointless as you cant scroll any of the terms anyway." So a snap
      // is shown as its TAIL, once, not animated through. (Crew emit clean event lines with no
      // cursor redraws, so a <pre> renders them correctly and far more cheaply than an emulator.)
      st.buf = decodeSimple(st, bytes).slice(-8000); // keep RAW (with ANSI) for colour rendering
      clearTimeout(st.rt);
      flushSimple(st);
    } else if (m.t === 'out') {
      appendSimple(st, decodeSimple(st, bytes));
    }
  };
  ws.onclose = () => {
    if (st.closed || st.ws !== ws) return;
    st.backoff = Math.min(15000, (st.backoff || 800) * 2);
    st.retry = setTimeout(() => openSimpleSocket(st), st.backoff);
  };
  ws.onerror = () => { /* onclose handles the retry */ };
}
function mountSimpleStreams() {
  unmountSimpleStreams();
  for (const el of document.querySelectorAll('#simpleview .sagt[data-pane]')) {
    const host = el.querySelector('.sagt-term');
    if (!host) continue;
    const isPty = el.dataset.pty === '1'; // PTY (controller) -> xterm; headless (crew) -> <pre>
    const st = {
      ship: el.dataset.ship, pane: el.dataset.pane, headless: el.dataset.headless === '1',
      buf: '', closed: false, backoff: 800,
    };
    if (isPty) {
      st.container = host;
      st.fillWidth = true; // SIMPLE GRID glance tile: fill the tile width like the worker <pre> tiles
      st.term = makeSimpleTerm(host, Number(el.dataset.cols) || 0, Number(el.dataset.rows) || 0, 1000);
      st.lastSeq = null;
      fitSimpleTerm(st.term, host, true);
      if ('ResizeObserver' in window) { st.ro = new ResizeObserver(() => fitSimpleTerm(st.term, host, true)); st.ro.observe(host); }
    } else {
      st.pre = host;
    }
    el.setAttribute('data-ws-open', '1'); // the binding is the structural proof the check reads
    simpleSockets.push(st);
    openSimpleSocket(st);
  }
}

// ============ MODE 2 · ZOOM — one term filling the SIMPLE content area ============
// Operator 2026-09-07: clicking a term ZOOMS it to fill the view; an XO term is INTERACTIVE (send
// commands via the console's arm-control path), a crew term is read-only but SCROLLABLE. The zoom
// is ONE dedicated <pre> (not a fleet of them), so it can be a genuine scroll-back window: the same
// per-pane `/api/ships/:id/ws?pane=` stream, coloured through the SAME ansiRenderTail as the tiles,
// but scrollable (overflow:auto) with a deep buffer and auto-pin-to-live that yields the moment the
// operator scrolls up. Interactivity reuses the proven `/input` + `/control` endpoints + a LOCAL
// ArmState, so a zoom-arm never leaks into the drill-in control panel.
const ZOOM_TAIL = 4000; // lines the scrollable zoom keeps — a real read-back window, not a glance
const ZOOM_BUF_CAP = 200000; // chars retained (bounded so an innerHTML re-render stays cheap)
function unmountZoomStream() {
  if (!zoomStream) return;
  zoomStream.closed = true;
  clearTimeout(zoomStream.retry);
  clearTimeout(zoomStream.rt);
  try { if (zoomStream.ws) zoomStream.ws.close(); } catch (_) { /* already gone */ }
  try { if (zoomStream.ro) zoomStream.ro.disconnect(); } catch (_) { /* gone */ }
  try { if (zoomStream.term) zoomStream.term.dispose(); } catch (_) { /* disposed */ }
  zoomStream = null;
}
function flushZoom(st) {
  st.rt = null;
  st.pendSince = 0;
  if (!st.pre) return;
  // Auto-pin to the newest output ONLY while the operator is already at the bottom — scrolling up
  // to read history must not be yanked back down (that is the whole point of a SCROLLABLE zoom).
  const atBottom = st.pre.scrollTop + st.pre.clientHeight >= st.pre.scrollHeight - 4;
  st.pre.innerHTML = ansiRenderTail(st.buf, ZOOM_TAIL);
  if (st.follow && atBottom) st.pre.scrollTop = st.pre.scrollHeight;
}
function appendZoom(st, text) {
  if (!text) return;
  st.buf = (st.buf + text).slice(-ZOOM_BUF_CAP); // keep RAW (with ANSI) for colour rendering
  const now = Date.now();
  if (!st.pendSince) st.pendSince = now;
  const wait = Math.max(0, Math.min(SIMPLE_SETTLE_MS, SIMPLE_MAX_MS - (now - st.pendSince)));
  clearTimeout(st.rt);
  st.rt = setTimeout(() => flushZoom(st), wait);
}
function openZoomSocket(st) {
  if (st.closed) return;
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/api/ships/${encodeURIComponent(st.ship)}/ws?pane=${encodeURIComponent(st.pane)}`;
  const ws = new WebSocket(url);
  st.ws = ws;
  ws.onmessage = (ev) => {
    let m;
    try { m = JSON.parse(ev.data); } catch (_) { return; }
    const bytes = b64ToBytes(m.b64);
    if (st.term) {
      // PTY (XO) zoom: the emulator interprets the cursor redraws — the spinner overwrites in place;
      // xterm's own viewport scrollback makes it scrollable natively.
      if (m.t === 'snap') {
        // DEFECT-1 (console home): an EMPTY snap — an idle pane whose server-side tail is empty —
        // must NOT reset the term, or the viewport goes solid-black with nothing to bring it back
        // (an idle XO then emits no `out` to repaint). Keep whatever is shown (the scrollback
        // prefetch / the placeholder) and only reset+repaint when the snap actually carries bytes.
        if (bytes && bytes.length) { st.term.reset(); st.term.write(bytes); st.painted = true; }
        st.lastSeq = m.seq || 0;
        requestAnimationFrame(() => fitSimpleTerm(st.term, st.container));
      } else if (m.t === 'out') { if (m.seq != null && st.lastSeq != null && m.seq <= st.lastSeq) return; st.term.write(bytes); st.painted = true; if (m.seq != null) st.lastSeq = m.seq; }
      return;
    }
    if (m.t === 'snap') {
      // DEFECT-1 (headless XO): an EMPTY snap must not blank the pane — keep the placeholder / prior
      // transcript. Only replace the buffer when the snapshot actually decodes to something.
      const dec = decodeSimple(st, bytes);
      if (dec) { st.buf = dec.slice(-ZOOM_BUF_CAP); st.painted = true; clearTimeout(st.rt); flushZoom(st); }
    } else if (m.t === 'out') {
      const dec = decodeSimple(st, bytes);
      if (dec) { if (!st.painted) { st.buf = ''; } st.painted = true; appendZoom(st, dec); } // first real output clears the placeholder
    }
  };
  ws.onclose = () => {
    if (st.closed || st.ws !== ws) return;
    st.backoff = Math.min(15000, (st.backoff || 800) * 2);
    st.retry = setTimeout(() => openZoomSocket(st), st.backoff);
  };
  ws.onerror = () => { /* onclose handles the retry */ };
}
// Enter ZOOM on one term. Remembers the grid it came from (BACK returns there) and tears down the
// grid's many sockets first (only the zoomed term streams while zoomed).
function enterSimpleZoom(ship, pane, headless, isXo, label, isPty, cols, rows) {
  if (!ship || !pane) return;
  simplePrevMode = ['all', 'xos'].includes(simpleMode) ? simpleMode : 'all';
  simpleZoom = { ship, pane, headless: !!headless, isXo: !!isXo, label: label || pane, isPty: !!isPty, cols: cols || 0, rows: rows || 0 };
  unmountSimpleStreams();
  renderSimple(lastRanked || []);
}
// Leave ZOOM back to the grid it came from.
function leaveSimpleZoom() {
  unmountZoomStream();
  zoomArm.dropOnSwitch();
  simpleZoom = null;
  simpleMode = ['all', 'xos'].includes(simplePrevMode) ? simplePrevMode : 'all';
  simpleSig = ''; // force a grid rebuild (the DOM currently holds the zoom, not the grid)
  renderSimple(lastRanked || []);
}
// ============ THE CONSOLE HOME — the DEFAULT landing view (operator 2026-09-08) ============
// Realizes reports/orchestrator/renders/simple-view-2026-09-08/proposed-home-mockup.html: the ZOOMED
// SINGLE TERM as the console's landing surface. One large live terminal (the active XO by default),
// a thin NOSTROMO banner with a ship/XO switcher + minimal 5h/wk usage + the way to the fleet wall
// (◂ HOME) and the belayed 3-mode glance (▤ GLANCE). The XO term is INTERACTIVE with keystroke
// PASSTHROUGH — NO per-message arm (operator-ruled): click the term and type, and each keystroke
// goes straight to the XO. A single confirm fires on the first keystroke (option 1, approved); once
// given, every keystroke flows and each write renews the broker's 60 s console driver-lease. Every
// write also carries confirm:true so the server-side xo-confirm is satisfied too (defense in depth).
// The existing views — home (wall), ship (drill), simple (3-mode glance) — are UNTOUCHED and stay
// reachable (HOME + GLANCE here, the rail elsewhere). The zoom stream machinery (zoomStream /
// openZoomSocket / makeSimpleTerm) is shared with the SIMPLE zoom; only one view streams at a time.
let consoleSel = null; // { ship, pane } the home is showing; null = auto-pick the top-ranked XO
let consoleScope = 'view'; // the shown ship's console scope (set by buildConsolePassthrough)
let consoleCapture = null; // { off } for the active console-home CAPTURE → XO toggle, or null — lets a
// re-mount (XO switch) or leaving console-home turn the sticky capture OFF (brief requirement 1).
let consoleAcctOpen = false; // the ACCOUNTS drawer's open state (persists across the 2 s poll)
// MODEL + EFFORT choices for the console home (operator: "change the MODEL and the EFFORT from the
// console"). Sent as `/model <arg>` / `/effort <arg>` slash-commands over the SAME passthrough — no
// new seam. The model display→arg map MIRRORS the fleet's canonical one (term _knownModelIds /
// broker model_relay): `/model claude-opus-4-8` is live-confirmed (headless_worker.dart). A
// bare-family `/model` arg (opus/…) is always valid too. EFFORT: every pane (XO + crew) gets its
// effort from the LAUNCH flag `--effort <level>` (OBSERVER_TERM_EFFORT, default
// xhigh), NOT from an injected slash-command; the old session-only effort mode is no longer
// offered (operator directive). So xhigh is listed FIRST, marked as the fleet default; picking a
// level here still sends a live `/effort <level>` change to the shown XO — and, because the XO is an
// interactive session, claude also saves that level as the login's default in settings.json. "fleet
// default" is the harness default; a ship that sets OBSERVER_TERM_EFFORT runs at that instead.
// The <select> opens on
// the disabled "EFFORT" placeholder (nothing pre-selected or auto-sent): list order is display-only.
const CONSOLE_MODEL_CHOICES = [
  { label: 'Opus 4.8', arg: 'claude-opus-4-8' },
  { label: 'Opus 5', arg: 'claude-opus-5' },
  { label: 'Sonnet 5', arg: 'claude-sonnet-5' },
  { label: 'Haiku 4.5', arg: 'claude-haiku-4-5-20251001' },
  { label: 'Fable 5', arg: 'claude-fable-5' },
  { label: 'default (account)', arg: 'default' },
];
const CONSOLE_EFFORT_CHOICES = [
  { label: 'xhigh (fleet default)', arg: 'xhigh' },
  { label: 'max', arg: 'max' },
  { label: 'high', arg: 'high' },
  { label: 'medium', arg: 'medium' },
  { label: 'low', arg: 'low' },
];
// Every XO/controller pane across the ranked fleet, in rank order — the switcher walks this list.
// The operator's custom CONSOLE card order (drag-to-reorder, persisted; operator 2026-09-09). A
// list of ship instance_ids. Ships not in it keep their attention-rank position AFTER the ordered
// ones — a newly-docked ship appears at the end until the operator places it. Applied inside
// consoleXoList so the card strip, the ‹ › cycle and the resolve-fallback all follow the order.
const CONSOLE_ORDER_KEY = 'flagbridge.console.order.v1';
function loadConsoleOrder() {
  try { const v = JSON.parse(localStorage.getItem(CONSOLE_ORDER_KEY) || '[]'); return Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []; }
  catch (e) { return []; }
}
function saveConsoleOrder(ids) {
  try { localStorage.setItem(CONSOLE_ORDER_KEY, JSON.stringify(ids)); } catch (e) { /* private mode: the order is a convenience, not load-bearing */ }
}
function orderConsoleXos(list) {
  const order = loadConsoleOrder();
  if (!order.length) return list;
  const pos = new Map(order.map((id, i) => [id, i]));
  const rank = (x) => (pos.has(x.ship) ? pos.get(x.ship) : Infinity);
  // Array.sort is stable in V8, so unknown ships (Infinity, NaN diff → 0) keep their rank order.
  return [...list].sort((a, b) => rank(a) - rank(b));
}
function consoleXoList(ranked) {
  const out = [];
  for (const s of ranked || []) {
    const ct = s.crew_tiles || {};
    const panes = Array.isArray(ct.panes) ? ct.panes : [];
    const xo = panes.find((p) => p.id === ct.xo_pane_id) || panes.find((p) => p.role === 'controller');
    if (xo) out.push({ ship: s.instance_id, shipLabel: shipLabel(s), pane: xo.id, label: paneName(xo), headless: !!xo.headless, isPty: xo.headless === false, cols: xo.cols || 0, rows: xo.rows || 0, s, p: xo });
  }
  return orderConsoleXos(out);
}
// Resolve the selected home term to a concrete XO descriptor (falls back to the first, then by ship).
function consoleResolve(ranked) {
  const xos = consoleXoList(ranked);
  if (!xos.length) return null;
  if (consoleSel) {
    const exact = xos.find((x) => x.ship === consoleSel.ship && x.pane === consoleSel.pane);
    if (exact) return exact;
    const byShip = xos.find((x) => x.ship === consoleSel.ship); // XO pane id may have changed on reconnect
    if (byShip) return byShip;
  }
  return xos[0];
}
function consoleHomeHtml(ranked, z) {
  const xos = consoleXoList(ranked);
  const s = (ranked || []).find((x) => x.instance_id === z.ship); // the shown console's ship, for its PLAN band
  const isPty = z.isPty;
  const termEl = isPty
    ? `<div class="szoom-term szoom-xterm" data-pty="1" tabindex="0" aria-label="${esc(z.label)} live terminal — type to drive the XO"></div>`
    : `<pre class="szoom-term" tabindex="0" aria-label="${esc(z.label)} live output — scrollable"></pre>`;
  return (
    `<div class="chome-banner">` +
      `<span class="chome-brand"><span class="chome-mark" aria-hidden="true"></span>NOSTROMO</span>` +
      // The ‹ › switch pill is now the SECONDARY (keyboard/edge) affordance — the operator preferred
      // the CARD STRIP below as the primary switcher. Kept compact: current XO + a cycle arrow pair.
      `<button class="chome-switch" id="chomeswitch" type="button" title="Cycle XO (the card strip below is the primary switcher)"${xos.length < 2 ? ' disabled' : ''}>` +
        `<span class="dot"></span><b>${esc(z.shipLabel)} · XO</b>` +
        (xos.length > 1 ? `<span class="chev">◂ ▸</span>` : '') +
      `</button>` +
      `<span class="chome-spacer"></span>` +
      `<button class="chome-usage" id="chomeaccts" type="button" aria-haspopup="true" aria-expanded="false" title="Accounts — per-account 5h/weekly usage + swap the active account">` +
        `<span class="chome-usagebars" id="chomeusage"></span><span class="chome-acctcaret" aria-hidden="true"></span></button>` +
      `<div class="chome-acctdrawer" id="chomeacctdrawer" hidden></div>` +
      `<button class="chome-glance" id="chomeglance" type="button" title="The 3-mode ALL / XOs / ZOOM glance (belayed from the landing)">▤ GLANCE</button>` +
      `<button class="chome-homebtn" id="chomehome" type="button" title="The fleet wall — every ship in the overview">◂ HOME</button>` +
    `</div>` +
    // DEFECT-2: the PRIMARY XO switcher — a thin horizontal strip of small cards, one per docked
    // ship's XO (consoleXoList, rank order). Click a card to switch the term to that XO. The active
    // card is XO-cyan bordered. Scrolls horizontally when it overflows (cards stay legible).
    `<div class="chome-cards" id="chomecards" role="tablist" aria-label="Switch XO"></div>` +
    // A per-console PLAN band at the top of the SHOWN console — the same tested band the SIMPLE view
    // puts atop each ship box (shipPlanBandHtml → missionModel; untrusted plan text escaped there;
    // the expander is document-delegated so it works here for free). It summarises what THIS console's
    // XO is doing and switches with the card strip; refreshed each poll in updateConsoleBanner so
    // plan.summary stays live and the EXPANDED set preserves an open expander across the refresh.
    `<div class="chome-planwrap" id="chomeplan">${shipPlanBandHtml(s, { variant: 'console' })}</div>` +
    `<div class="szoom chome-stage" data-ship="${esc(z.ship)}" data-pane="${esc(z.pane)}" data-headless="${z.headless ? 1 : 0}"${isPty ? ' data-pty="1"' : ''} data-xo="1">` +
      `<div class="chome-ttitle"><span class="k">XO · ${esc(z.shipLabel)}${z.label ? ' · ' + esc(z.label) : ''}</span><span class="sub" id="chomesub">interactive — toggle CAPTURE → XO below to type into the live XO</span><span class="live" id="chomelive"></span></div>` +
      termEl +
      `<div class="szoom-ctl chome-ctl" id="chomectl"></div>` +
    `</div>`
  );
}
function updateConsoleBanner(ranked, z) {
  const u = document.getElementById('chomeusage');
  const s = (ranked || []).find((x) => x.instance_id === z.ship);
  if (u && s) u.innerHTML = shipUsageHtml(s);
  const live = document.getElementById('chomelive');
  if (live) {
    const cur = (consoleXoList(ranked).find((x) => x.ship === z.ship && x.pane === z.pane) || z);
    const ok = !cur.p || cur.p.connected !== false;
    const host = (s && s.login_host) ? ` · ${s.login_host}` : '';
    live.textContent = (ok ? '● LIVE' : '○ offline') + host;
    live.className = 'live' + (ok ? '' : ' off');
  }
  if (consoleAcctOpen) renderConsoleAccounts(z); // keep the open ACCOUNTS drawer fresh each poll
  // Refresh the per-console PLAN band each poll (mirrors updateSimpleUsage). shipPlanBandHtml reads
  // EXPANDED, so an open expander stays open across the refresh; the band is not part of the term
  // stage, so this never touches the live terminal.
  const plan = document.getElementById('chomeplan');
  if (plan && s) plan.innerHTML = shipPlanBandHtml(s, { variant: 'console' });
  renderConsoleCards(ranked, z); // DEFECT-2: refresh the XO card strip (add/remove ships, move highlight)
}
// DEFECT-2: the PRIMARY XO switcher — a thin strip of small cards, one per docked ship's XO. Poll-safe
// (rebuilt only when the XO set / active / liveness changes). Clicking a card switches the term (the
// delegated handler sets consoleSel + re-mounts). The active card carries the XO-cyan border.
function renderConsoleCards(ranked, z) {
  const host = document.getElementById('chomecards');
  if (!host) return;
  const xos = consoleXoList(ranked);
  const sig = xos.map((x) => `${x.ship}~${x.pane}~${x.shipLabel}~${!x.p || x.p.connected !== false ? 1 : 0}`).join('|') + `|@${z.ship}~${z.pane}`;
  if (host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = xos
    .map((x) => {
      const active = x.ship === z.ship && x.pane === z.pane;
      const liveOk = !x.p || x.p.connected !== false;
      return (
        `<button class="chome-card${active ? ' active' : ''}" type="button" role="tab" draggable="true" aria-selected="${active ? 'true' : 'false'}" data-ship="${esc(x.ship)}" data-pane="${esc(x.pane)}" title="Show ${esc(x.shipLabel)}'s XO — drag to reorder">` +
        `<span class="dot ${liveOk ? 'ok' : 'dark'}"></span><b class="cn">${esc(x.shipLabel)}</b><span class="xo">XO</span></button>`
      );
    })
    .join('');
}
// The console-home ACCOUNTS drawer (addendum, operator 2026-09-08) — reuses accountsCascadeHtml (the
// drill-in panel) for the CURRENT ship, wired to the SAME /api/ships/:id/usage/{swap,autoswap}
// endpoints (PR1/PR2). Honors /account-usage: tokens NEVER cross the wire (labels + %/resets only),
// the ship's broker does the mkdir-locked hot-swap, manual swap is the default, and the AUTO-reverts-
// on-restart caveat is shown. Controls are live when consoleScope is control/xo; each is confirmed
// (the console home is no-arm, and an account swap is a deliberate confirmed action, not a keystroke).
function renderConsoleAccounts(z) {
  const drawer = document.getElementById('chomeacctdrawer');
  const btn = document.getElementById('chomeaccts');
  if (!drawer) return;
  drawer.hidden = !consoleAcctOpen;
  if (btn) btn.setAttribute('aria-expanded', consoleAcctOpen ? 'true' : 'false');
  if (!consoleAcctOpen) return;
  const s = (lastRanked || []).find((x) => x.instance_id === z.ship);
  const usage = (s && s.usage) || null;
  const canControl = !settings.console.globalReadOnly && (consoleScope === 'control' || consoleScope === 'xo');
  drawer.innerHTML = accountsCascadeHtml(usage, { canControl, armed: true }) + `<div class="chome-acctnote" id="chomeacctnote"></div>`;
}
// The ACCOUNTS controls INSIDE the console home. The drill-in's onAccountControlClick keys on
// selectedShip/lastShipDetail — a different ship — so it is made to IGNORE #consolehome clicks and
// this scoped handler drives the SHOWN ship instead. No credential ever leaves the browser: ACTIVATE
// sends only the label the operator confirmed; the ship's broker performs the local hot-swap.
async function onConsoleAccountControlClick(e) {
  if (!e.target.closest || !e.target.closest('#consolehome')) return;
  const actBtn = e.target.closest('[data-usage-activate]');
  const swBtn = e.target.closest('[data-usage-autoswap]');
  if (!actBtn && !swBtn) return;
  const z = consoleResolve(lastRanked || []);
  if (!z) return;
  const note = document.getElementById('chomeacctnote');
  const setMsg = (m, isErr) => { if (note) { note.textContent = m; note.className = isErr ? 'err' : ''; } };
  const canControl = !settings.console.globalReadOnly && (consoleScope === 'control' || consoleScope === 'xo');
  if (!canControl) { setMsg('view-scope: this console cannot control this ship', true); return; }
  if (actBtn) {
    const label = actBtn.dataset.usageActivate;
    if (!window.confirm(`Activate "${label}" on ${z.shipLabel}?\n\nThe ship switches its active Claude login to this account; in-flight work continues on the new account. No credential leaves your browser — only the label is sent, and the ship's broker does the local hot-swap.`)) { setMsg('activate cancelled'); return; }
    actBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/usage/swap`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ label }) });
    if (failed(res)) { setMsg(`activate refused: ${(res && res.error) || failText(res)}`, true); actBtn.disabled = false; return; }
    setMsg(`✓ activating "${label}" — the panel updates on the next poll`);
  } else {
    const enable = swBtn.dataset.usageAutoswap === '1';
    const msg = enable
      ? `Turn auto-swap ON for ${z.shipLabel}?\n\nThe ship swaps accounts automatically when one nears its cap.\nNote: this reverts to MANUAL if the ship's broker restarts.`
      : `Turn auto-swap OFF (MANUAL) for ${z.shipLabel}?\n\nAccounts change only when you ACTIVATE one.`;
    if (!window.confirm(msg)) { setMsg('auto-swap change cancelled'); return; }
    swBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/usage/autoswap`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ enabled: enable }) });
    if (failed(res)) { setMsg(`auto-swap refused: ${(res && res.error) || failText(res)}`, true); swBtn.disabled = false; return; }
    setMsg(`✓ auto-swap ${enable ? 'ON' : 'OFF'} — the panel updates on the next poll`);
  }
}
document.addEventListener('click', onConsoleAccountControlClick);
// Poll-SAFE: rebuild only when the selected (ship,pane) changes — otherwise just refresh the banner,
// so the 2 s poll never tears the live term down (mirrors renderSimpleZoom's mount guard).
function renderConsoleHome(ranked) {
  const host = document.getElementById('consolehome');
  if (!host) return;
  const z = consoleResolve(ranked);
  if (!z) {
    unmountZoomStream();
    if (!host.querySelector('.chome-empty')) {
      host.innerHTML =
        `<div class="chome-banner"><span class="chome-brand"><span class="chome-mark" aria-hidden="true"></span>NOSTROMO</span>` +
        `<span class="chome-spacer"></span>` +
        `<button class="chome-homebtn" id="chomehome" type="button" title="The fleet wall">◂ HOME</button></div>` +
        `<div class="chome-empty">No XO connected on any docked ship yet. The console home shows the XO terminal — <button class="chome-inline" id="chomeglance" type="button">open the GLANCE</button> to see all agents.</div>`;
    }
    return;
  }
  const cur = host.querySelector('.szoom');
  if (cur && cur.dataset.ship === z.ship && cur.dataset.pane === z.pane) { updateConsoleBanner(ranked, z); return; }
  unmountZoomStream();
  consoleScope = 'view'; // unknown until buildConsolePassthrough re-fetches — never show control buttons for the wrong ship
  host.innerHTML = consoleHomeHtml(ranked, z);
  mountConsoleTerm(host, z);
  updateConsoleBanner(ranked, z);
}
function mountConsoleTerm(host, z) {
  const termHost = host.querySelector('.szoom-term');
  const st = { ship: z.ship, pane: z.pane, headless: z.headless, closed: false, backoff: 800, follow: true, painted: false };
  if (z.isPty) {
    st.container = termHost;
    st.term = makeSimpleTerm(termHost, z.cols, z.rows, 8000); // deep scrollback for the focused home term
    st.lastSeq = null;
    // DEFECT-1: never a pure-black viewport. Paint a placeholder immediately, then PREFETCH the XO's
    // scrollback so its recent screen shows on mount even when the live snap-on-connect is empty (an
    // idle XO with an empty server-side tail). A real snap/out later replaces it (openZoomSocket).
    st.term.write(`\x1b[2m● LIVE · ${z.label || z.pane} — loading the XO's screen…\x1b[0m\r\n`);
    fitSimpleTerm(st.term, termHost);
    if ('ResizeObserver' in window) { st.ro = new ResizeObserver(() => fitSimpleTerm(st.term, termHost)); st.ro.observe(termHost); }
    prefetchConsoleScreen(st, z);
    // one delayed refit for the 0-height-at-mount case (flex layout not settled on the first frame)
    setTimeout(() => { if (zoomStream === st) fitSimpleTerm(st.term, termHost); }, 260);
  } else {
    st.pre = termHost;
    // DEFECT-1 (headless XO): a placeholder so an idle headless XO with an empty snap is never blank;
    // the first real `out` transcript frame clears it (openZoomSocket). Scrollback is empty for
    // headless by design (ring_text never fills), so there is no prefetch — the out stream paints it.
    st.buf = `\x1b[2m● LIVE · ${z.label || z.pane} — awaiting the XO transcript…\x1b[0m\n`;
    flushZoom(st);
    termHost.addEventListener('scroll', () => { st.follow = termHost.scrollTop + termHost.clientHeight >= termHost.scrollHeight - 4; });
  }
  zoomStream = st;
  openZoomSocket(st);
  buildConsolePassthrough(host.querySelector('#chomectl'), z, termHost);
}
// DEFECT-1 scrollback prefetch: fetch the pane's recent scrollback over REST and paint it on mount,
// so a PTY XO shows its current screen immediately even if the live snap is empty. Guarded so it
// never clobbers real live content (skips if a snap/out already painted). Headless panes are skipped
// — their /scrollback is empty by design (ring_text never fills; see the crew-tile caveat), and the
// pre/decodeSimple path + the placeholder already cover them.
async function prefetchConsoleScreen(st, z) {
  if (!st || !st.term || st.headless) return;
  const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/scrollback?pane=${encodeURIComponent(z.pane)}&lines=400`);
  if (!st.term || st.closed || zoomStream !== st) return; // switched away / torn down while awaiting
  if (st.painted) return; // a live snap/out already painted the real screen — don't overwrite it
  const text = (!failed(res) && res && typeof res.text === 'string') ? res.text : '';
  if (!text.trim()) return; // nothing to prefill (idle with empty ring) — the placeholder stays
  st.term.reset();
  st.term.write(text.replace(/\r?\n/g, '\r\n')); // xterm needs CRLF (convertEol:false)
  st.prefilled = true;
  if (st.container) requestAnimationFrame(() => fitSimpleTerm(st.term, st.container));
}
// The NO-ARM interactive path — the operator's "click the term, keystrokes go straight to the XO"
// ruling. A single confirm fires on the FIRST keystroke (once per mount); once given, keystrokes
// flow. `armedOnce` is true after the confirm, or 'declined' after a cancel (muted until a fresh
// click re-prompts). Scope is confirmed against /api/ships/:id; a VIEW-only credential shows the
// read-only note instead of the input row.
async function buildConsolePassthrough(el, z, termEl) {
  if (!el) return;
  // A prior mount's sticky CAPTURE → XO toggle is turned OFF here (removes its document listener) so
  // switching XO / re-mounting never leaves a stray capture live against the old pane's transport.
  if (consoleCapture) { consoleCapture.off(); consoleCapture = null; }
  el.className = 'szoom-ctl chome-ctl';
  el.innerHTML = '<span class="szoom-note">checking control scope…</span>';
  const ship = await api(`/api/ships/${encodeURIComponent(z.ship)}`);
  if (!zoomStream || zoomStream.ship !== z.ship || zoomStream.pane !== z.pane) return; // switched away while awaiting
  if (failed(ship)) { el.className = 'szoom-ctl chome-ctl viewonly'; el.innerHTML = `🔒 control unavailable: ${esc((ship && ship.error) || failText(ship))}`; consoleScope = 'view'; renderConsoleAccounts(z); return; }
  const scope = ship.scope || 'view';
  consoleScope = scope; // the ACCOUNTS drawer's controls gate on this (control/xo → live, else display-only)
  renderConsoleAccounts(z); // scope is now known — (re)render the accounts drawer live-or-read-only
  if (scope === 'view') {
    el.className = 'szoom-ctl chome-ctl viewonly';
    el.innerHTML = '🔒 VIEW — this console is paired for VIEW only (no control on this ship). Scroll the term to read back.';
    return;
  }
  const curModel = (z.p && z.p.model) || '';
  const modelOpts = `<option value="" disabled${curModel ? ' selected' : ''}>MODEL${curModel ? ': ' + esc(curModel) : ''}</option>` +
    CONSOLE_MODEL_CHOICES.map((c) => `<option value="${esc(c.arg)}">${esc(c.label)}</option>`).join('');
  const effortOpts = `<option value="" disabled selected>EFFORT</option>` +
    CONSOLE_EFFORT_CHOICES.map((c) => `<option value="${esc(c.arg)}">${esc(c.label)}</option>`).join('');
  el.className = 'szoom-ctl chome-ctl';
  el.innerHTML =
    // The sticky CAPTURE → XO toggle — the single reliable keystroke path (replaces click-to-focus).
    `<button id="chomecapture" type="button" class="chome-capture" aria-pressed="false" title="Capture keystrokes and send them straight to the XO">CAPTURE → XO</button>` +
    `<span id="chomehint" class="chome-hint"></span>` +
    `<select id="chomemodel" class="chome-sel" aria-label="change the XO model" title="change the XO's model (/model)">${modelOpts}</select>` +
    `<select id="chomeeffort" class="chome-sel" aria-label="change the XO effort" title="change the XO's effort (/effort)">${effortOpts}</select>` +
    `<input id="chometext" placeholder="…or type a line here + SEND ⏎" autocomplete="off" aria-label="text to send to the XO" />` +
    `<button id="chomesend" type="button">SEND ⏎</button>` +
    `<span class="szkeys">` +
    `<button class="szkey" data-key="enter" type="button">⏎</button>` +
    `<button class="szkey" data-key="esc" type="button">esc</button>` +
    `<button class="szkey" data-key="C-c" type="button">C-c</button></span>` +
    `<span id="chomenote"></span>` +
    // UX-honesty recovery: a refused operator is never stranded at a bare corner "refused"
    // while the hint promises typing works. This inline row offers the two real recoveries —
    // ⌁ re-enable XO typing (the second-arm confirm, without a modal that can be dismissed to
    // a dead end) and reload (fetch the current app.js if a stale cached build is the cause).
    `<span id="chomerecover" class="chome-recover" hidden>` +
    `<button id="chomearm" type="button" class="chome-fix">⌁ enable XO typing</button>` +
    `<button id="chomereload" type="button" class="chome-fix" title="reload the console to fetch the latest build">reload</button></span>`;
  const note = el.querySelector('#chomenote');
  const hint = el.querySelector('#chomehint');
  const recover = el.querySelector('#chomerecover');
  const armBtn = el.querySelector('#chomearm');
  const reloadBtn = el.querySelector('#chomereload');
  const textInp = el.querySelector('#chometext');
  const sendBtn = el.querySelector('#chomesend');
  const captureBtn = el.querySelector('#chomecapture');
  const setNote = (m, e) => { note.textContent = m || ''; note.className = e ? 'err' : ''; };
  let armedOnce = false; // true after the one-time confirm; 'declined' after a cancel until re-click
  let capturing = false; // the sticky CAPTURE → XO toggle: while true a document keydown capture is live
  let captureHandler = null; // the installed document keydown capture listener (capture phase), or null
  // typing is enabled when either the console does not require the second-arm confirm, or it has been
  // armed this session (turning CAPTURE on arms it) — the hint MUST reflect the real state.
  const typingEnabled = () => !settings.console.xoConfirm || armedOnce === true;
  function refreshHint() {
    recover.hidden = true;
    if (capturing) { hint.textContent = '▸ CAPTURING → XO'; hint.classList.remove('muted'); }
    else { hint.textContent = '▸ read-only — click CAPTURE → XO to type (scroll / select / copy work)'; hint.classList.add('muted'); }
  }
  function arm() { armedOnce = true; setNote('typing → XO'); refreshHint(); }
  // A refusal presents a VISIBLE recovery, not a dead-end corner note. xo-confirm-required →
  // offer to re-arm; anything else (a likely stale cached build, or a closed control window) →
  // offer reload. The bare reason is still shown so the operator knows why.
  function onRefused(res) {
    const reason = (res && res.error) || failText(res);
    setNote(`refused: ${reason}`, true);
    recover.hidden = false;
    const confirmish = /xo-confirm/.test(String(reason));
    armBtn.hidden = !confirmish && typingEnabled();
    reloadBtn.hidden = false; // reload is always a valid recovery for a stale build
  }
  if (armBtn) armBtn.addEventListener('click', () => { setCapture(true); });
  if (reloadBtn) reloadBtn.addEventListener('click', () => { location.reload(); });
  refreshHint();
  function ensureConfirm() {
    if (typingEnabled()) return true;
    if (armedOnce === 'declined') { refreshHint(); return false; } // stay muted until a fresh click re-prompts
    if (window.confirm(`Type into the XO of ${z.shipLabel}?\n\nKeystrokes on this terminal go straight to the XO's live session until you leave the console home.`)) { arm(); return true; }
    armedOnce = 'declined'; setNote('XO typing cancelled — toggle CAPTURE → XO to enable', true); refreshHint(); return false;
  }
  async function send(text, pressEnter) {
    if (!ensureConfirm()) return;
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/input`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ pane_id: z.pane, text, press_enter: pressEnter, confirm: true }) });
    if (failed(res)) onRefused(res); else if (pressEnter) setNote('sent ⏎');
  }
  async function sendKey(key) {
    if (!ensureConfirm()) return;
    // Parity with send(): a named key into the XO carries the operator's confirm too, or the
    // ship's XO-confirm gate refuses it where a char would succeed.
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/control`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ pane_id: z.pane, key, confirm: true }) });
    if (failed(res)) onRefused(res); else setNote(`sent ${key}`);
  }
  sendBtn.addEventListener('click', () => { if (textInp.value) { send(textInp.value, true); textInp.value = ''; } });
  textInp.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); if (textInp.value) { send(textInp.value, true); textInp.value = ''; } } });
  for (const b of el.querySelectorAll('.szkey')) b.addEventListener('click', () => sendKey(b.dataset.key));
  // CHANGE MODEL / EFFORT from the console (operator ask). A slash-command is typed WITHOUT a glued
  // Enter, then submitted by a SEPARATE /control enter ~220 ms later — the proven autocomplete-safe
  // pattern (a glued CR is swallowed by Claude Code's slash-command autocomplete; see CLAUDE.md).
  async function sendCommand(text) {
    if (!ensureConfirm()) return;
    await send(text, false);
    setTimeout(() => sendKey('enter'), 220);
    setNote(`→ ${text}`);
  }
  const modelSel = el.querySelector('#chomemodel');
  const effortSel = el.querySelector('#chomeeffort');
  if (modelSel) modelSel.addEventListener('change', () => { const a = modelSel.value; if (a) sendCommand(`/model ${a}`); });
  if (effortSel) effortSel.addEventListener('change', () => { const a = effortSel.value; if (a) { sendCommand(`/effort ${a}`); effortSel.selectedIndex = 0; } });
  // ── CAPTURE → XO — the single reliable keystroke path (replaces the old click-to-focus keydown on
  // the term div, which only fired while the term div held focus; xterm's hidden helper-textarea
  // steals that focus, so keys were silently lost). While the sticky toggle is ON, a DOCUMENT-level
  // keydown capture listener routes keys to the XO regardless of focus and preventDefault-s each
  // captured key so the page never acts on it. Genuine editable targets (the SEND box, the MODEL /
  // EFFORT selects) are passed THROUGH so they keep working; xterm's read-only helper-textarea is
  // NOT — that is exactly what we capture from. Turning the toggle OFF removes the listener entirely,
  // restoring the term's native scroll / select / copy.
  const NAMED_KEY = { Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc', ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Home: 'home', End: 'end' };
  // Ctrl+<letter> readline editing. Ctrl-W/R/L are DELIBERATELY absent — the browser reserves them
  // (close tab / reload / omnibox) and keydown often cannot preventDefault them; Ctrl-A/E/K/U are
  // page-level and cancel cleanly. Ctrl-C/D are the interrupt/eof.
  const CTRL_KEY = { c: 'C-c', d: 'C-d', a: 'c-a', e: 'c-e', k: 'c-k', u: 'c-u' };
  // A genuine editable we must NOT capture from — the SEND box, the MODEL/EFFORT selects, any input /
  // textarea / contenteditable. xterm's hidden helper-textarea is explicitly EXCLUDED: it is read-only
  // (disableStdin) and is precisely the element we want to capture from when the term holds focus.
  function isRealEditable(t) {
    if (!t || !t.tagName) return false;
    if (t.classList && t.classList.contains('xterm-helper-textarea')) return false;
    const tag = t.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || t.isContentEditable === true;
  }
  // Map one keydown to the XO. Shift+Enter → newline (LF); Alt/Option+Enter → ESC+CR (a newline that
  // does NOT submit). Ctrl-C/D + readline editing → the control keys. Other modified combos are left
  // to the browser. A printable char → send(char,false); a named/editing key → sendKey().
  function keyToXo(ev) {
    if (ev.key === 'Enter' && ev.shiftKey && !ev.ctrlKey && !ev.metaKey && !ev.altKey) { ev.preventDefault(); sendKey('newline'); return; }
    if (ev.key === 'Enter' && ev.altKey && !ev.ctrlKey && !ev.metaKey) { ev.preventDefault(); sendKey('alt-enter'); return; }
    if (ev.ctrlKey && !ev.metaKey && !ev.altKey) { const c = CTRL_KEY[ev.key.toLowerCase()]; if (c) { ev.preventDefault(); sendKey(c); return; } }
    if (ev.ctrlKey || ev.metaKey || ev.altKey) return; // leave other modified combos to the browser
    if (NAMED_KEY[ev.key]) { ev.preventDefault(); sendKey(NAMED_KEY[ev.key]); return; }
    if (ev.key.length === 1) { ev.preventDefault(); send(ev.key, false); return; }
  }
  function onDocKeydown(ev) {
    if (!capturing) return;
    if (document.body.dataset.view !== 'console') return; // self-guard: view left console-home
    if (!termEl || !termEl.isConnected) return;           // self-guard: this term was unmounted
    if (isRealEditable(ev.target)) return;                // let the SEND box / selects keep working
    keyToXo(ev);
  }
  // Turn the sticky CAPTURE → XO toggle on/off. ON is the deliberate second-arm confirm (armedOnce),
  // installs the document capture listener, glows the button, frames the term LIVE CAPTURE, and makes
  // the hint say so. OFF removes the listener and restores the read-only term.
  function setCapture(on) {
    capturing = !!on;
    if (capturing) {
      armedOnce = true; // turning CAPTURE on IS the explicit XO-typing confirm (one deliberate act)
      if (!captureHandler) { captureHandler = onDocKeydown; document.addEventListener('keydown', captureHandler, true); }
      if (termEl) termEl.classList.add('capturing');
      try { if (termEl && termEl.focus) termEl.focus(); } catch (e) { /* focus is a nicety; capture is document-level */ }
    } else {
      if (captureHandler) { document.removeEventListener('keydown', captureHandler, true); captureHandler = null; }
      if (termEl) termEl.classList.remove('capturing');
    }
    if (captureBtn) {
      captureBtn.classList.toggle('on', capturing);
      captureBtn.setAttribute('aria-pressed', capturing ? 'true' : 'false');
      captureBtn.textContent = capturing ? 'CAPTURING → XO ●' : 'CAPTURE → XO';
      captureBtn.title = capturing ? 'Keystrokes are going to the XO — click to stop capturing' : 'Capture keystrokes and send them straight to the XO';
    }
    refreshHint();
  }
  if (captureBtn) captureBtn.addEventListener('click', () => setCapture(!capturing));
  // Publish this passthrough's capture control so a re-mount (XO switch) or leaving console-home can
  // turn it OFF — the toggle survives the 2 s poll but NOT a context change (brief requirement 1).
  consoleCapture = { off: () => setCapture(false) };
}
// The console-home banner controls (HOME → fleet wall, GLANCE → the 3-mode glance, switch → next XO).
// Delegated because the banner is re-rendered whenever the shown term changes.
function consoleCycle() {
  const xos = consoleXoList(lastRanked || []);
  if (xos.length < 2) return;
  const z = consoleResolve(lastRanked || []);
  const i = xos.findIndex((x) => x.ship === z.ship && x.pane === z.pane);
  const next = xos[(i + 1) % xos.length];
  consoleSel = { ship: next.ship, pane: next.pane };
  renderConsoleHome(lastRanked || []);
}
document.addEventListener('click', (ev) => {
  const t = ev.target;
  if (!t || !t.closest || document.body.dataset.view !== 'console') return;
  if (t.closest('#chomehome')) { ev.preventDefault(); setView('home'); return; }
  if (t.closest('#chomeglance')) { ev.preventDefault(); setView('simple'); return; }
  if (t.closest('#chomeswitch')) { ev.preventDefault(); consoleCycle(); return; }
  if (t.closest('#chomeaccts')) { ev.preventDefault(); consoleAcctOpen = !consoleAcctOpen; renderConsoleAccounts(consoleResolve(lastRanked || [])); return; }
  // DEFECT-2: click an XO card → make it the shown XO (set consoleSel + re-mount the home term).
  const card = t.closest('.chome-card[data-ship]');
  if (card) {
    ev.preventDefault();
    if (consoleSel && consoleSel.ship === card.dataset.ship && consoleSel.pane === card.dataset.pane) return; // already shown
    consoleSel = { ship: card.dataset.ship, pane: card.dataset.pane };
    renderConsoleHome(lastRanked || []);
    return;
  }
});
// DRAG-REORDER the XO card strip (operator 2026-09-09). HTML5 drag-and-drop: drag a card onto
// another to place it before/after (by which half the cursor is over); the new order persists
// (saveConsoleOrder) and drives the strip, the ‹ › cycle and the resolve-fallback via
// orderConsoleXos. A plain click still switches the XO — a click that does not move never starts a
// drag, so the two interactions coexist. Delegated so the listeners survive the strip's per-poll
// rebuild. Mouse-only (HTML5 DnD is not keyboard-driven); a fine default for this operator console.
let consoleDragShip = null;
function clearConsoleDropMarks(host) {
  for (const c of (host || document).querySelectorAll('#chomecards .chome-card.dragging,#chomecards .chome-card.dropinto')) c.classList.remove('dragging', 'dropinto');
}
document.addEventListener('dragstart', (ev) => {
  const card = ev.target && ev.target.closest ? ev.target.closest('#chomecards .chome-card[data-ship]') : null;
  if (!card) return;
  consoleDragShip = card.dataset.ship;
  card.classList.add('dragging');
  if (ev.dataTransfer) { ev.dataTransfer.effectAllowed = 'move'; try { ev.dataTransfer.setData('text/plain', consoleDragShip); } catch (e) { /* some engines require a payload to start a drag */ } }
});
document.addEventListener('dragend', () => { consoleDragShip = null; clearConsoleDropMarks(); });
document.addEventListener('dragover', (ev) => {
  if (!consoleDragShip) return;
  const host = ev.target && ev.target.closest ? ev.target.closest('#chomecards') : null;
  if (!host) return;
  ev.preventDefault(); // REQUIRED so the strip is a valid drop target
  if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
  const over = ev.target.closest('.chome-card[data-ship]');
  for (const c of host.querySelectorAll('.chome-card.dropinto')) if (c !== over) c.classList.remove('dropinto');
  if (over && over.dataset.ship !== consoleDragShip) over.classList.add('dropinto');
});
document.addEventListener('drop', (ev) => {
  if (!consoleDragShip) return;
  const host = ev.target && ev.target.closest ? ev.target.closest('#chomecards') : null;
  const dragged = consoleDragShip;
  consoleDragShip = null;
  if (!host) { clearConsoleDropMarks(); return; }
  ev.preventDefault();
  const ids = [...host.querySelectorAll('.chome-card[data-ship]')].map((c) => c.dataset.ship);
  const from = ids.indexOf(dragged);
  if (from < 0) { clearConsoleDropMarks(host); return; }
  ids.splice(from, 1);
  const over = ev.target.closest('.chome-card[data-ship]');
  let to = ids.length; // default: dropped past the last card → append
  if (over && over.dataset.ship !== dragged) {
    const oi = ids.indexOf(over.dataset.ship);
    if (oi >= 0) { const r = over.getBoundingClientRect(); to = ev.clientX > r.left + r.width / 2 ? oi + 1 : oi; }
  }
  ids.splice(Math.max(0, Math.min(ids.length, to)), 0, dragged);
  saveConsoleOrder(ids);
  clearConsoleDropMarks(host);
  renderConsoleCards(lastRanked || [], consoleResolve(lastRanked || []) || {});
});
// The interactive XO input row — the SAME contract as the drill-in control panel (`/input` +
// `/control`, arm gate, XO second-arm confirm), scoped to this one XO pane. Scope is confirmed
// against `/api/ships/:id`; a VIEW-only credential renders the lock note instead of the row.
async function buildZoomControl(el, z) {
  if (!el) return;
  el.className = 'szoom-ctl';
  el.innerHTML = '<span class="szoom-note">checking control scope…</span>';
  const ship = await api(`/api/ships/${encodeURIComponent(z.ship)}`);
  if (!simpleZoom || simpleZoom.ship !== z.ship || simpleZoom.pane !== z.pane) return; // zoom moved while awaiting
  if (failed(ship)) {
    el.className = 'szoom-ctl viewonly';
    el.innerHTML = `🔒 control unavailable: ${esc((ship && ship.error) || failText(ship))}`;
    return;
  }
  const scope = ship.scope || 'view';
  if (scope === 'view') {
    el.className = 'szoom-ctl viewonly';
    el.innerHTML = '🔒 VIEW — this console is paired for VIEW only (no control on this ship).';
    return;
  }
  el.className = 'szoom-ctl';
  el.innerHTML =
    `<button id="szarm" type="button">⌁ Arm control</button>` +
    `<input id="sztext" placeholder="armed: click the tile & type into the XO — or type here + SEND ⏎" autocomplete="off" aria-label="text to send to the XO" />` +
    `<button id="szsend" type="button" disabled>SEND ⏎</button>` +
    `<span class="szkeys">` +
    `<button class="szkey" data-key="enter" type="button" disabled>⏎</button>` +
    `<button class="szkey" data-key="esc" type="button" disabled>esc</button>` +
    `<button class="szkey" data-key="C-c" type="button" disabled>C-c</button></span>` +
    `<span id="sznote"></span>`;
  const textInp = el.querySelector('#sztext');
  const armBtn = el.querySelector('#szarm');
  const sendBtn = el.querySelector('#szsend');
  const note = el.querySelector('#sznote');
  const keyBtns = [...el.querySelectorAll('.szkey')];
  const setNote = (msg, isErr) => { note.textContent = msg || ''; note.className = isErr ? 'err' : ''; };
  const armMs = () => Math.max(1, Number(settings.console.armWindowMin) || 5) * 60000;
  const zoomTermEl = () => el.closest('.szoom') && el.closest('.szoom').querySelector('.szoom-term');
  const refreshArm = () => {
    const now = Date.now();
    const armed = zoomArm.isArmed(now);
    armBtn.textContent = armed ? zoomArm.label(now) : '⌁ Arm control';
    armBtn.className = armed ? 'armed' : '';
    sendBtn.disabled = !armed;
    for (const b of keyBtns) b.disabled = !armed;
    // The tile becomes a live keyboard target when armed — a visual cue so the operator knows a
    // keystroke on the tile goes to the XO, not the browser.
    const t = zoomTermEl();
    if (t) t.classList.toggle('typing', armed);
  };
  const arm = () => {
    zoomArm.arm(Date.now());
    zoomArm.expiresAt = Date.now() + armMs();
    setNote(`armed — CONTROL for ${Math.round(armMs() / 60000)} min`);
    refreshArm();
  };
  if (window.__szTimer) clearInterval(window.__szTimer);
  window.__szTimer = setInterval(refreshArm, 500);
  armBtn.addEventListener('click', arm);
  // The ONE-TIME XO second-arm confirm (option 1): the FIRST send/keystroke into the XO after
  // arming fires a single window.confirm; once confirmed, keystrokes flow until the arm expires.
  // Returns false if the operator cancels. Honours the operator's xoConfirm setting.
  function ensureXoConfirm() {
    if (!settings.console.xoConfirm || zoomArm.state === 'xo') return true;
    zoomArm.armXo(Date.now());
    if (!window.confirm(`Type into the XO of ${esc(z.label)}?\n\nYour keystrokes go straight to the XO's terminal until the control arm expires.`)) {
      zoomArm.dropOnSwitch();
      refreshArm();
      setNote('XO typing cancelled', true);
      return false;
    }
    zoomArm.confirmXo(Date.now());
    return true;
  }
  // A text send (the box, or one printable char from the tile). `confirm:true` also satisfies the
  // server-side xo-confirm on send_input (defense in depth beside the client one-time gate).
  async function send(text, pressEnter) {
    if (!zoomArm.isArmed(Date.now())) { setNote('arm first (⌁ Arm control)', true); return; }
    if (!ensureXoConfirm()) return;
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/input`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ pane_id: z.pane, text, press_enter: pressEnter, confirm: true }),
    });
    if (failed(res)) setNote(`refused: ${(res && res.error) || failText(res)}`, true);
    else setNote(pressEnter ? 'sent to XO ⏎' : 'typing → XO');
    refreshArm();
  }
  // A named/editing key (Enter/Backspace/Tab/Esc/arrows/C-c/C-d) — the console maps each to a fixed
  // byte sequence server-side; the console never emits a raw escape.
  async function sendKey(key) {
    if (!zoomArm.isArmed(Date.now())) { setNote('arm first (⌁ Arm control)', true); return; }
    if (!ensureXoConfirm()) return;
    const res = await api(`/api/ships/${encodeURIComponent(z.ship)}/control`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ pane_id: z.pane, key }),
    });
    setNote(!failed(res) ? `sent ${key}` : `refused: ${(res && res.error) || failText(res)}`, failed(res));
    refreshArm();
  }
  sendBtn.addEventListener('click', () => { if (textInp.value) { send(textInp.value, true); textInp.value = ''; } });
  textInp.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && ev.altKey) { ev.preventDefault(); arm(); }
    else if (ev.key === 'Enter') { ev.preventDefault(); if (textInp.value) { send(textInp.value, true); textInp.value = ''; } }
  });
  for (const b of keyBtns) b.addEventListener('click', () => sendKey(b.dataset.key));

  // TYPE DIRECTLY INTO THE TILE — the operator's ask. The zoomed XO term is a display-only
  // (disableStdin) xterm, so capture keystrokes at the DOM keydown level on the tile and route them
  // through the SAME arm + one-time-confirm + send-input path as the box: a printable char ->
  // send(char, false); a named/editing key -> sendKey(); Ctrl-C / Ctrl-D -> the control keys. When
  // unarmed the tile keeps its normal scroll/navigate behaviour (we do not preventDefault).
  const NAMED_KEY = {
    Enter: 'enter', Backspace: 'backspace', Tab: 'tab', Escape: 'esc',
    ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
  };
  const termEl = zoomTermEl();
  if (termEl) {
    termEl.addEventListener('keydown', (ev) => {
      if (!zoomArm.isArmed(Date.now())) return; // unarmed → let the key scroll/navigate as normal
      if (ev.ctrlKey && !ev.metaKey && !ev.altKey && /^[cdCD]$/.test(ev.key)) {
        ev.preventDefault();
        sendKey(/[cC]/.test(ev.key) ? 'C-c' : 'C-d');
        return;
      }
      if (ev.ctrlKey || ev.metaKey || ev.altKey) return; // leave other modified combos to the browser
      if (NAMED_KEY[ev.key]) { ev.preventDefault(); sendKey(NAMED_KEY[ev.key]); return; }
      if (ev.key.length === 1) { ev.preventDefault(); send(ev.key, false); return; }
      // F-keys, Home/End, PageUp/Down … are unsupported — leave them to the browser (scroll)
    });
    // Arming focuses the tile so keystrokes land immediately, and clicking the tile keeps focus.
    armBtn.addEventListener('click', () => termEl.focus());
  }
  refreshArm();
}
// PER-SHIP usage, on the ship tile's own banner (operator: usage belongs to each ship, not the
// top title bar). flagbridge's `/api/usage` -> UsageView is already per-ship; the fields consumed
// here are the ACTIVE account's `five_hour`/`seven_day` utilization on the ship object (with a
// fallback to the legacy `five_hour_pct`/`weekly_pct`). This is WIRED; a ship that has not yet
// reported usage renders the honest EMPTY bar ("5h —"), never a fabricated value — not a
// placeholder awaiting a feed.
function shipUsage(s) {
  const u = (s && s.usage) || s || {};
  const n = (x) => (typeof x === 'number' ? x : null);
  // Prefer the ACTIVE account's derived windows. The bridge's /api/usage serves per-account
  // data and NEVER emits the legacy top-level five_hour_pct/weekly_pct, so without this the
  // per-tile bar was permanently empty; the ACCOUNTS panel data now lights it up too. Fall
  // back to the legacy fields if a ship ever supplies them.
  const accts = Array.isArray(u.accounts) ? u.accounts : [];
  let active = null;
  for (const a of accts) if (a && a.is_active) active = a;
  if (active) {
    const w = (x) => (x && typeof x.utilization === 'number' ? Math.round(x.utilization) : null);
    return { five: w(active.five_hour), week: w(active.seven_day) };
  }
  return { five: n(u.five_hour_pct), week: n(u.weekly_pct) };
}
function shipUsageHtml(s) {
  const { five, week } = shipUsage(s);
  const bar = (pct, cls, lab) => {
    if (pct == null) return `<span class="ubar ${cls} none" title="${lab} —"><b>${lab}</b><span class="utrack"><i></i></span></span>`;
    const v = Math.max(0, Math.min(100, Math.round(pct)));
    return `<span class="ubar ${cls}${v >= 90 ? ' hot' : ''}" title="${lab} ${v}%"><b>${lab}</b><span class="utrack"><i style="width:${v}%"></i></span></span>`;
  };
  return `<span class="suse">${bar(five, 'u5h', '5h')}${bar(week, 'uweek', 'wk')}</span>`;
}
function updateSimpleUsage(ranked) {
  for (const s of ranked || []) {
    const sel = (window.CSS && CSS.escape) ? CSS.escape(s.instance_id) : s.instance_id;
    const cap = document.querySelector(`#simpleview .sship[data-simple-ship="${sel}"] .suse-wrap`);
    if (cap) cap.innerHTML = shipUsageHtml(s);
    // ship-plan-header: refresh the band text each poll; shipPlanBandHtml reads EXPANDED so an
    // open expander stays open across the refresh.
    const pw = document.querySelector(`#simpleview .sship[data-simple-ship="${sel}"] .sship-planwrap`);
    if (pw) pw.innerHTML = shipPlanBandHtml(s, { variant: 'simple' });
  }
}
// The banner's MODE TOGGLE — ALL <-> XOs (operator: "toggle 1<->3 in the title bar"). Shown in both
// grid modes; ZOOM replaces it with ◂ BACK. Made deliberately prominent — this is the control the
// operator was looking for and could not see.
function simpleModeToggle() {
  const btn = (m, lab, help) =>
    `<button type="button" class="stog${simpleMode === m ? ' on' : ''}" data-smode="${m}" aria-pressed="${simpleMode === m ? 'true' : 'false'}" title="${help}">${lab}</button>`;
  return `<div class="stoggle" role="group" aria-label="SIMPLE view mode">${btn('all', 'ALL', 'Every term of every ship')}${btn('xos', 'XOs', 'One tile per ship — just its XO')}</div>`;
}
// One agent sub-tile (shared by MODE 1 ALL and MODE 3 XOs). The XO (controller) gets a DISTINCT cyan
// border so it stands out from the grey crew border and the yellow ship border. Clicking any
// sub-tile enters MODE 2 (ZOOM).
function simpleAgentTile(s, p, xoId) {
  const stt = p.paused ? 'warn' : p.connected === false ? 'dark' : p.ready ? 'ok' : 'warn';
  const isXo = p.role === 'controller' || (xoId && p.id === xoId);
  // A PTY pane (controller, NOT headless) renders through xterm — it redraws its spinner/status in
  // place, which a cursor-blind <pre> would flood. Headless crew stay on the cheap coloured <pre>.
  const isPty = p.headless === false;
  const term = isPty
    ? `<div class="sagt-term sagt-xterm" data-pty="1" aria-label="${esc(paneName(p))} live terminal"></div>`
    : `<pre class="sagt-term" aria-label="${esc(paneName(p))} live output"></pre>`;
  return `<div class="sagt${isXo ? ' xo' : ''}" data-simple-agent data-ship="${esc(s.instance_id)}" data-pane="${esc(p.id)}" data-headless="${p.headless ? 1 : 0}"${isPty ? ' data-pty="1"' : ''}${isXo ? ' data-xo="1"' : ''} data-cols="${p.cols || 0}" data-rows="${p.rows || 0}" title="click to zoom${isXo ? ' — the XO is interactive' : ' (read-only)'}">` +
    `<div class="sagt-cap"><span class="dot ${stt}"></span><span class="sagt-n" title="${esc(paneName(p))}">${isXo ? 'XO · ' : ''}${esc(paneName(p))}</span></div>` +
    `${term}</div>`;
}
// SIMPLE view = a mode DISPATCHER. ZOOM is guarded so the 2 s poll never tears its live term down;
// the two GRID modes share a signature guard so a same-set poll only refreshes the cheap usage bars.
function renderSimple(ranked) {
  const host = document.getElementById('simpleview');
  if (!host) return;
  if (simpleZoom) { renderSimpleZoom(host); return; }
  renderSimpleGrid(host, ranked);
}
// MODE 1 (ALL) + MODE 3 (XOs) — the tiled grid. Rebuilt only when the mode OR the ship/pane SET
// changes (a signature); otherwise the poll just refreshes usage bars, so live tiles are not torn
// down and reconnected every 2 s.
function renderSimpleGrid(host, ranked) {
  const xos = simpleMode === 'xos';
  // ORDER-INDEPENDENT SIGNATURE — THE STORM ROOT CAUSE (proved from actual data, DIRECTIVE #2).
  // The sig decides whether to REBUILD the whole view (tearing down + reconnecting every live tile);
  // it must therefore change only when the SET of ships / panes changes, NOT when their ORDER does.
  // The roster order is non-deterministic — the ship broker's `/api/panes` iterates a DashMap
  // (`registry.list_with_role`, no sort, vs `active_controller` which DOES sort) — and it reorders
  // on any pane reconnect or broker restart (a new hash seed). An order-DEPENDENT sig flapped on
  // every such reorder, forcing a full teardown+remount; each remount replays the pane's `snap`, so
  // every tile re-filled from scratch = the on-open "scroll storm" the operator reported. The
  // appendSimple out-frame debounce (#543) cannot touch it — a remount is a fresh mount, not an out
  // burst. Sorting the per-pane tokens (and the per-ship entries) makes a pure reorder a NO-OP; only
  // a genuine add/remove/headless-flip rebuilds. Verified: the broker /panes order is stable per
  // call, but the served sig is order-dependent and reconnect/restart reorders it. (A matching
  // broker-side `list_with_role` sort is the source-side hardening; this console fix is effective
  // immediately and independent of which broker version each ship runs.)
  const sig = `mode:${simpleMode}|` + ranked.map((s) => {
    const panes = (s.crew_tiles && s.crew_tiles.panes) || [];
    const toks = panes.map((p) => `${p.id}~${p.headless ? 1 : 0}`).sort();
    return `${s.instance_id}:${toks.join(',')}`;
  }).sort().join('|');
  if (sig === simpleSig && host.querySelector('.sfleet')) { updateSimpleUsage(ranked); return; }
  simpleSig = sig;

  const cols = Math.max(1, Math.ceil(Math.sqrt(ranked.length || 1)));
  const ships = ranked.length
    ? ranked.map((s) => {
        const panes = (s.crew_tiles && Array.isArray(s.crew_tiles.panes)) ? s.crew_tiles.panes : [];
        const xoId = (s.crew_tiles && s.crew_tiles.xo_pane_id) || null;
        // MODE 3 (XOs): one tile per ship, ONLY its XO pane. MODE 1 (ALL): every term, XO first.
        let ordered;
        if (xos) {
          const xo = panes.find((p) => p.id === xoId) || panes.find((p) => p.role === 'controller') || null;
          ordered = xo ? [xo] : [];
        } else {
          ordered = [...panes.filter((p) => p.role === 'controller'), ...panes.filter((p) => p.role !== 'controller')];
        }
        const acols = Math.max(1, Math.ceil(Math.sqrt(ordered.length || 1)));
        const subs = ordered.length
          ? ordered.map((p) => simpleAgentTile(s, p, xoId)).join('')
          : `<div class="sagt-none">${xos ? 'no XO connected' : 'no agents'}</div>`;
        return `<div class="sship" data-simple-ship="${esc(s.instance_id)}">` +
          `<div class="sship-cap"><span class="sship-n" title="${esc(shipLabel(s))}">${esc(shipLabel(s))}</span>` +
          `<span class="suse-wrap">${shipUsageHtml(s)}</span></div>` +
          `<div class="sship-planwrap">${shipPlanBandHtml(s, { variant: 'simple' })}</div>` +
          `<div class="sship-grid" style="--acols:${acols}">${subs}</div></div>`;
      }).join('')
    : '<div class="sfleet-empty">No ships docked.</div>';

  host.innerHTML =
    `<div class="sbanner">` +
      `<button class="sback" type="button" id="simplehome" title="Back to HOME (Esc)" aria-label="Back to HOME">◂ HOME</button>` +
      `<span class="sbrand">NOSTROMO</span>` +
      simpleModeToggle() +
    `</div>` +
    `<div class="sfleet" style="--scols:${cols}">${ships}</div>`;
  mountSimpleStreams();
}
// MODE 2 (ZOOM) — one term filling the content area, built ONCE per (ship,pane) so a data poll never
// disturbs the live stream. The banner carries ◂ BACK (to the grid) beside ◂ HOME; an XO term gets
// the interactive input row, a crew term the read-only note. Both are SCROLLABLE.
function renderSimpleZoom(host) {
  const z = simpleZoom;
  const cur = host.querySelector('.szoom');
  if (cur && cur.dataset.ship === z.ship && cur.dataset.pane === z.pane) return; // already mounted for this term
  unmountZoomStream();
  // The XO/controller is a PTY -> xterm (interprets the cursor redraws, stable spinner); a headless
  // crew term keeps the scrollable coloured <pre>.
  const isPty = z.isPty;
  const termEl = isPty
    ? `<div class="szoom-term szoom-xterm" data-pty="1" tabindex="0" aria-label="${esc(z.label)} live terminal — scrollable"></div>`
    : `<pre class="szoom-term" tabindex="0" aria-label="${esc(z.label)} live output — scrollable"></pre>`;
  host.innerHTML =
    `<div class="sbanner">` +
      `<button class="sback" type="button" id="simplehome" title="Back to HOME (Esc twice)" aria-label="Back to HOME">◂ HOME</button>` +
      `<span class="sbrand">NOSTROMO</span>` +
      `<button class="sback szback" type="button" id="simplezback" title="Back to the grid (Esc)" aria-label="Back to the grid">◂ BACK</button>` +
      `<span class="szoom-title${z.isXo ? ' xo' : ''}" title="${esc((z.isXo ? 'XO · ' : 'CREW · ') + z.label + (z.isXo ? ' · interactive' : ' · read-only'))}">${z.isXo ? 'XO · ' : 'CREW · '}${esc(z.label)}${z.isXo ? ' · interactive' : ' · read-only'}</span>` +
    `</div>` +
    `<div class="szoom" data-ship="${esc(z.ship)}" data-pane="${esc(z.pane)}" data-headless="${z.headless ? 1 : 0}"${isPty ? ' data-pty="1"' : ''}${z.isXo ? ' data-xo="1"' : ''}>` +
      termEl +
      (z.isXo ? `<div class="szoom-ctl" id="szoomctl"></div>` : `<div class="szoom-ro">🔒 read-only crew term — scroll to read back. Only the XO is interactive.</div>`) +
    `</div>`;
  const termHost = host.querySelector('.szoom-term');
  const st = { ship: z.ship, pane: z.pane, headless: z.headless, closed: false, backoff: 800, follow: true };
  if (isPty) {
    st.container = termHost;
    st.term = makeSimpleTerm(termHost, z.cols, z.rows, 8000); // deeper scrollback for the focused zoom
    st.lastSeq = null;
    fitSimpleTerm(st.term, termHost);
    if ('ResizeObserver' in window) { st.ro = new ResizeObserver(() => fitSimpleTerm(st.term, termHost)); st.ro.observe(termHost); }
  } else {
    st.pre = termHost;
    st.buf = '';
    termHost.addEventListener('scroll', () => { st.follow = termHost.scrollTop + termHost.clientHeight >= termHost.scrollHeight - 4; });
  }
  zoomStream = st;
  openZoomSocket(st);
  if (z.isXo) buildZoomControl(host.querySelector('#szoomctl'), z);
}
function renderRail(ranked) {
  const host = document.getElementById('railships');
  if (!host) return;
  if (railView !== 'home') railView = selectedShip; // follow the drill unless parked on HOME
  const sig = ranked.map((s) => `${s.instance_id}~${shipLabel(s)}`).join('|');
  if (sig !== railShipSig) {
    railShipSig = sig;
    host.innerHTML =
      `<button class="lc-pill" id="railconsole" type="button" aria-label="Console — the XO terminal, the landing view">CONSOLE <span class="ix">00</span></button>` +
      `<button class="lc-pill" id="railhome" type="button" aria-label="Home — every ship in the overview">HOME <span class="ix">01</span></button>` +
      // directly under HOME, which the operator stated as a position rather than a preference
      `<button class="lc-pill" id="railsimple" type="button" aria-label="Simple view — every ship and agent in one panel">SIMPLE <span class="ix">02</span></button>` +
      ranked
        .map(
          (s) =>
            `<button class="lc-pill railship" type="button" data-ship="${esc(s.instance_id)}" ` +
            `aria-label="Open ${esc(shipLabel(s))}'s bridge"><span class="rn" title="${esc(shipLabel(s))}">${esc(shipLabel(s))}</span>` +
            `<b class="railbadge" hidden>0</b></button>`,
        )
        .join('');
  }
  for (const b of host.querySelectorAll('.railship')) {
    const s = ranked.find((x) => x.instance_id === b.dataset.ship);
    const railBadgeEl = b.querySelector('.railbadge');
    // THIS ship's open questions, never the fleet total. `null` means the console cannot READ this
    // ship's inbox, which is not zero — it shows ? rather than a confident number, the same
    // distinction the wall card and the sweep pill already keep.
    const open = s && typeof s.openQuestions === 'number' ? s.openQuestions : null;
    const unknown = !!s && inboxUnknown(s);
    railBadgeEl.textContent = open == null || unknown ? '?' : open;
    railBadgeEl.hidden = !unknown && !(open > 0);
    railBadgeEl.title = unknown || open == null ? 'open question count unknown' : `${open} open question(s)`;
    b.classList.toggle('sel', b.dataset.ship === railView && document.body.dataset.view === 'ship');
  }
  const view = document.body.dataset.view || 'console';
  const consolePill = document.getElementById('railconsole');
  if (consolePill) consolePill.classList.toggle('sel', view === 'console');
  const home = document.getElementById('railhome');
  if (home) home.classList.toggle('sel', view === 'home');
  const simple = document.getElementById('railsimple');
  if (simple) simple.classList.toggle('sel', view === 'simple');
}
// Delegated: #railships is replaced whenever the fleet changes, so a bound listener would not survive.
document.addEventListener('click', (ev) => {
  const t = ev.target && ev.target.closest ? ev.target.closest('#railconsole, #railhome, #railsimple, #lcars-rail .railship') : null;
  if (!t) return;
  ev.preventDefault();
  if (t.id === 'railconsole') {
    setView('console'); // back to the landing — the XO terminal
    return;
  }
  if (t.id === 'railsimple') {
    setView('simple');
    return;
  }
  if (t.id === 'railhome') {
    // HOME shows the OVERVIEW — "the Home at the top showing all ships in the overview panel". The
    // drill keeps whatever ship it had; clearing it would only be undone by the next auto-pick.
    railView = 'home';
    setView('home'); // restores — the collapse state and the selection are untouched
    if (railGo) railGo('#fleetview', true);
    return;
  }
  // a ship entry SELECTS that ship's bridge — the point of the change, not another scroll
  railView = t.dataset.ship;
  selectShip(t.dataset.ship);
  setView('ship'); // that ship, full screen — the other views are not laid out at all
});
const REVEAL_MS = 1200;
let railPickUntil = 0;
let railGo = null; // set by initRail; the sweep's ⚑ INBOX pill reuses it
function initRail() {
  const pills = [...document.querySelectorAll('#lcars-rail a.lc-pill')];
  const setSel = (hash) => {
    for (const p of pills) {
      const on = p.getAttribute('href') === hash;
      p.classList.toggle('sel', on);
      if (on) p.setAttribute('aria-current', 'true');
      else p.removeAttribute('aria-current');
    }
  };
  const reveal = (t) => {
    if (!t.hasAttribute('tabindex')) t.setAttribute('tabindex', '-1');
    for (const el of document.querySelectorAll('.reveal')) el.classList.remove('reveal');
    t.classList.add('reveal');
    clearTimeout(t._revealT);
    t._revealT = setTimeout(() => t.classList.remove('reveal'), REVEAL_MS);
    try {
      t.focus({ preventScroll: true });
    } catch (_) {
      /* focus is best-effort */
    }
  };
  const go = (hash, fromClick) => {
    const t = hash && document.querySelector(hash);
    if (!t) return;
    setSel(hash);
    railPickUntil = Date.now() + REVEAL_MS; // the observer must not fight the click
    t.scrollIntoView({ block: 'start', behavior: reducedMotion() ? 'auto' : 'smooth' });
    reveal(t);
    if (fromClick && location.hash !== hash) history.replaceState(null, '', hash);
  };
  railGo = go;
  for (const p of pills) {
    p.addEventListener('click', (ev) => {
      ev.preventDefault();
      go(p.getAttribute('href'), true);
    });
  }
  const syncHash = (revealIt) => {
    const h = location.hash;
    if (h && pills.some((p) => p.getAttribute('href') === h)) {
      setSel(h);
      if (revealIt) go(h, false);
    } else setSel('#fleetview');
  };
  syncHash(false);
  window.addEventListener('hashchange', () => syncHash(true));
  // With the section anchors gone the spy has nothing to light — railGo still works (the sweep's
  // INBOX pill uses it), so the rest of initRail stays.
  if (!pills.length) return;
  if (!('IntersectionObserver' in window)) return;
  // scroll-spy for the tall case: the FIRST in-view section in reading order is current
  const inView = new Set();
  const io = new IntersectionObserver(
    (entries) => {
      for (const en of entries) {
        if (en.isIntersecting) inView.add(en.target.id);
        else inView.delete(en.target.id);
      }
      if (Date.now() < railPickUntil) return;
      const first = RAIL_ORDER.find((id) => inView.has(id));
      if (first) setSel(`#${first}`);
    },
    { rootMargin: '-40% 0px -55% 0px' },
  );
  for (const id of RAIL_ORDER) {
    const el = document.getElementById(id);
    if (el) io.observe(el);
  }
}

// ============ wiring ============
async function doLogout(ev) {
  if (ev) ev.preventDefault();
  await fetch('/logout', { method: 'POST' });
  location.href = '/login';
}
document.getElementById('logout').addEventListener('click', doLogout);
// P2.1 (1) sweep pills: ◱ THEME cycles + persists; ⚑ INBOX jumps to the Inbox (via the rail's go)
document.getElementById('themetoggle').addEventListener('click', cycleTheme);
document.getElementById('inboxpill').addEventListener('click', (ev) => {
  if (railGo) {
    ev.preventDefault();
    railGo('#questionsview', true);
  }
});
// P2.1 ANSWER ALL: every open card's selected option in one go — the same second-press
// CONFIRM rule as a single high / GO-bearing answer (no modal); free-text cards without text skip.
let answerAllTimer = null;
document.getElementById('answerall').addEventListener('click', async () => {
  const btn = document.getElementById('answerall');
  const targets = [];
  for (const c of lastCards) {
    if (c.state !== 'open' || answered.has(c.id)) continue;
    const rec = cardEls.get(String(c.id));
    if (!rec) continue;
    const el = rec.el;
    const b = el.querySelector('button[data-id]');
    if (!b || b.disabled) continue;
    const checked = el.querySelector('input[type="radio"]:checked');
    let label;
    if (c.hasOptions && checked && checked.value !== '__free__') {
      const opt = c.options.find((o) => Number(o.key) === Number(checked.value));
      label = opt ? opt.label : String(checked.value);
    } else {
      const free = el.querySelector('.qfree');
      label = ((free && free.value) || '').trim();
      if (!label) continue; // nothing typed — never send an empty answer
    }
    const q = (lastQuestions.questions || []).find((x) => x.id === c.id) || c;
    targets.push({ c, el, b, needs: needsConfirm(q, label) });
  }
  if (!targets.length) return;
  if (targets.some((t) => t.needs) && !answerAllTimer) {
    btn.textContent = `CONFIRM · answer ${targets.length}`;
    btn.classList.add('confirm');
    answerAllTimer = setTimeout(() => {
      answerAllTimer = null;
      btn.textContent = 'Answer all ▸';
      btn.classList.remove('confirm');
    }, 8000);
    return;
  }
  clearTimeout(answerAllTimer);
  answerAllTimer = null;
  btn.textContent = 'Answer all ▸';
  btn.classList.remove('confirm');
  btn.disabled = true;
  for (const t of targets) {
    confirmArmed.set(t.c.id, 0); // the bulk CONFIRM covered it — submitAnswer sends straight away
    await submitAnswer(t.c, t.el, t.b);
  }
  btn.disabled = false;
});
buildSettingsPanel();
document.getElementById('settingsbtn').addEventListener('click', openSettings);
document.getElementById('railsettings').addEventListener('click', openSettings);
document.getElementById('raillogout').addEventListener('click', doLogout);
document.getElementById('settingsclose').addEventListener('click', closeSettings);
document.getElementById('settingsview').addEventListener('click', (ev) => {
  if (ev.target.id === 'settingsview') closeSettings();
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') closeSettings();
});
function applyDevice() {
  document.body.dataset.device = deviceMode(window.innerWidth);
}

// ---- (C2) polling: in-flight guard, backoff to ~15 s while failing, immediate retry on
// online / visible, paused while hidden. The 2 s cadence is unchanged when healthy.
let pollTimer = null;
let inFlight = false;
function nextDelay() {
  return link.failures ? Math.min(POLL_MAX_MS, POLL_MS * 2 ** Math.min(link.failures, 3)) : POLL_MS;
}
function schedulePoll(ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, ms == null ? nextDelay() : ms);
}
async function poll() {
  if (inFlight) return;
  if (document.hidden) return; // paused while hidden; visibilitychange resumes
  inFlight = true;
  try {
    const f = await api('/api/fleet');
    if (failed(f)) throw new Error((f && f.error) || 'fleet unavailable');
    const q = await api('/api/questions');
    if (failed(q)) throw new Error((q && q.error) || 'questions unavailable');
    markLinkOk();
    renderFleet(f);
    renderQuestions(q);
    if (selectedShip) await selectShip(selectedShip);
  } catch (e) {
    markLinkFail(String((e && e.message) || e));
  } finally {
    inFlight = false;
    schedulePoll();
  }
}
window.addEventListener('online', () => schedulePoll(0));
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) schedulePoll(0);
});
setInterval(() => {
  renderLink();
}, 1000);

applySettings();
setView('console'); // the console home (zoomed XO term) is the landing view (operator 2026-09-08)
applyDevice();
window.addEventListener('resize', applyDevice);
initRail();
renderLink();
poll();
