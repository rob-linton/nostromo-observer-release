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
import { activityModel, trafficModel } from './activity.mjs';
import { ArmState } from './picker.mjs';
import { SettingsModel, THEMES, ARM_WINDOW_MIN } from './settings.mjs';
import { deviceMode } from './phone.mjs';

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
// (a) keyed reconcile state
const wallEls = new Map(); // instance_id -> {hash, el}
let wallOrder = '';
const cardEls = new Map(); // question id -> {hash, el}
let cardOrder = '';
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
function applySettings() {
  const c = settings.console;
  // LCARS is the default (operator order 2026-09-06); an unknown persisted value falls back to it.
  document.documentElement.dataset.theme = THEMES.includes(c.theme) ? c.theme : 'lcars';
  document.body.classList.toggle('reduced-motion', !!c.reducedMotion);
  document.body.classList.toggle('read-only', !!c.globalReadOnly);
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
  pill.className = `pill-btn ${st}`;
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
    openQuestions: s.open_questions || 0,
    health: { kind: hc.kind, brokerOffline: !!s.broker_offline },
    summaryStale: hc.kind === 'Degraded',
    summaryAgeMs: typeof s.summary_age_ms === 'number' ? s.summary_age_ms : undefined,
    alerts: [],
    identified: isIdentified(s),
    _hc: hc,
  };
}
const groupOf = (s) => (s._hc.card === 'dark' ? 'dark' : s.openQuestions > 0 ? 'needs' : 'running');
const GROUPS = [
  ['needs', 'NEEDS YOU'],
  ['running', 'RUNNING'],
  ['dark', 'DARK'],
];

function shipCardHtml(s) {
  const hc = s._hc;
  const dark = hc.card === 'dark';
  const pill = planPill(s.plan, dark);
  const { dod, steps, pct } = planProgress(s);
  const missionPlain = s.identified ? (s.plan ? s.plan.name || 'NO PLAN LOADED' : 'awaiting a MASTER_PLAN') : 'awaiting first XO report';
  const q = s.openQuestions;
  const dodTxt = dod ? `${dod.done ?? 0}/${dod.total ?? 0}` : '—';
  const stepsTxt = steps ? fmtBar(progressBar(steps.shipped ?? steps.done, steps.total)) : '—';
  // P2 overrun sweep: the mission is a 2-line clamp WITH the full text as its title; the footer
  // text sits in a .fmeta span (min-width:0 + overflow-wrap) so a long login@host wraps in-card.
  return (
    `<div class="top"><span class="dot ${hc.dot}"></span><span class="call" title="${esc(displayName(s))}">${esc(displayName(s))}</span>` +
    `<span class="xo">XO ${esc(s.xo || '—')}</span>${q ? `<span class="qbadge">⚑ ${q}</span>` : ''}</div>` +
    `<div class="mission" title="${esc(missionPlain)}">${esc(missionPlain)}</div>` +
    `<div class="staterow"><span class="plan-pill ${pill.cls}">${esc(pill.label)}</span>` +
    `<span class="dodbar"><i style="width:${pct}%"></i></span><span class="tnum dodtxt">${esc(dodTxt)}</span></div>` +
    `<div class="metrics"><span>steps <b class="tnum">${esc(stepsTxt)}</b></span><span>crew <b class="tnum">${s.crew || 0}</b></span></div>` +
    `<div class="foot"><span class="dot ${hc.dot}" style="width:6px;height:6px"></span><span class="fmeta">${s.identified ? esc(hc.label) : '<span class="notrep">XO not reported yet</span>'} · ${esc(s.login_host || s.endpoint || '')}</span></div>`
  );
}
function shipCardHash(s) {
  return JSON.stringify([s._hc.card, s.xo, s.openQuestions, s.plan, s.dod, s.steps, s.crew, s.login_host, s.endpoint, s.identified, s.callsign, s.nickname]);
}

// The REAL ship-side docking-code command (ux-spec §4.1 — never invented): DEPLOY.md:274-275
// + ARCHITECTURE.md:114-115 name `bin/nostromo-dock.sh mint` (usage at bin/nostromo-dock.sh:5),
// the shell fallback for the XO window's DOCKING panel; both hit the broker mint
// `POST /pairing/keys` → `pairing_mint` (broker/src/routes.rs:406) → nostromo_wire::encode.
const DOCK_CMD = 'bin/nostromo-dock.sh mint';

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
    `<div class="cmdblock"><code class="cmd" id="dockcmd" data-scroll="x">${esc(DOCK_CMD)}</code><button class="copy" id="copycmd" type="button" aria-label="Copy the docking command">Copy</button></div>` +
    `<span class="sd">Run it in the ship's repo — or use the XO window's DOCKING panel. Either prints a one-time code that identifies the ship and how to reach it.</span></div></li>` +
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
  controlBuiltFor = null;
  lastShipDetail = null;
  crewHash = subHash = feedHash = '';
  document.getElementById('drilldot').className = 'dot dark';
  document.getElementById('drilltitle').textContent = 'SHIP · NONE SELECTED';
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
  const withQ = pool.filter((s) => s.openQuestions > 0);
  return ((withQ[0] || pool[0]) || {}).instance_id || null;
}

function renderFleet(data) {
  const ranked = rankFleet((data.ships || []).map(toRankShape));

  let online = 0,
    stale = 0,
    dark = 0,
    openq = 0;
  for (const s of ranked) {
    if (s._hc.card === 'online') online++;
    else if (s._hc.card === 'stale') stale++;
    else dark++;
    openq += s.openQuestions;
  }
  document.getElementById('fleetchips').innerHTML = ranked.length
    ? `<span class="chip"><span class="dot ok"></span><b class="tnum">${ranked.length}</b> <span class="lbl">ships</span></span>` +
      `<span class="chip"><span class="dot ok"></span><b class="tnum">${online}</b> <span class="lbl">online</span></span>` +
      `<span class="chip"><span class="dot warn"></span><b class="tnum">${stale}</b> <span class="lbl">stale</span></span>` +
      `<span class="chip"><span class="dot dark"></span><b class="tnum">${dark}</b> <span class="lbl">dark</span></span>` +
      (openq ? `<span class="chip"><span class="qbadge">⚑ ${openq}</span> <span class="lbl">open</span></span>` : '')
    : `<span class="chip"><span class="dot dark"></span><b>NO SHIPS DOCKED</b></span>`;
  document.getElementById('wallcount').textContent = `· ${ranked.length} ship${ranked.length === 1 ? '' : 's'}`;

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
        const el = document.createElement('button');
        el.className = 'ship';
        el.dataset.ship = id;
        el.type = 'button';
        el.addEventListener('click', () => selectShip(id));
        rec = { hash: '', el };
        wallEls.set(id, rec);
      }
      if (rec.hash !== hash) {
        rec.el.innerHTML = shipCardHtml(s);
        rec.hash = hash;
      }
      rec.el.className = `ship ${s._hc.card}${s.identified ? '' : ' unid'}${id === selectedShip ? ' sel' : ''}`;
      rec.el.setAttribute('aria-pressed', id === selectedShip ? 'true' : 'false');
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

  document.getElementById('rosterlist').innerHTML = ranked
    .map((s) => `<li><span class="dot ${s._hc.dot}"></span><span class="rname">${esc(displayName(s))}</span><span class="rmeta">${esc(s._hc.label)} · ${esc(s.xo || '')}</span></li>`)
    .join('');

  if (!selectedShip || !ranked.some((s) => s.instance_id === selectedShip)) {
    const pick = pickAutoSelect(ranked);
    if (pick) selectShip(pick);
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
    c.setAttribute('aria-pressed', on ? 'true' : 'false');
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
  const pill = planPill(ship.summary && ship.summary.plan ? { state: ship.summary.plan.state || '' } : null, hc.card === 'dark');
  document.getElementById('drilldot').className = `dot ${hc.dot}`;
  document.getElementById('drilltitle').textContent = displayName(ship, panes.length);
  const subHtml = !identified
    ? `<span class="notrep">awaiting first XO report</span><span>${esc(ship.health || '')} · ${esc(ship.login_host || ship.endpoint || '')}</span>`
    : m.loaded
      ? `<span class="plan-pill ${pill.cls}">${esc(pill.label)}</span>` +
        (m.sha ? `<span>${esc(String(m.sha).slice(0, 8))}</span>` : '') +
        `<span>DoD <b>${esc(fmtBar(m.dod))}</b></span><span>steps <b>${esc(fmtBar(m.steps))}</b></span>` +
        `<span style="color:var(--ok)">● ${esc(m.freshness ?? 'fresh')}</span>`
      : `<span class="plan-pill none">No plan loaded</span><span>${esc(m.notice || '')}</span><span>${esc(ship.health || '')} · XO ${esc(ship.xo || '')}</span>`;
  if (subHtml !== subHash) {
    document.getElementById('drillsub').innerHTML = subHtml;
    subHash = subHtml;
  }

  const crewHtml =
    `<div class="crew-row">` +
    (panes
      .map((p) => {
        const st = p.paused ? 'warn' : p.connected === false ? 'dark' : p.ready ? 'ok' : 'warn';
        const what = p.topic || roleDisplay(p.role);
        return `<div class="crew"><span class="dot ${st}" style="width:7px;height:7px"></span><span class="cname">${esc(p.label || p.id || '')}</span><span class="cwhat" title="${esc(what)}">${esc(what)}</span>${p.model ? `<span class="cmodel">${esc(p.model)}</span>` : ''}</div>`;
      })
      .join('') || '<span class="feedempty">no crew reported yet — the roster fills in with the XO\'s first report</span>') +
    `</div>`;
  if (crewHtml !== crewHash) {
    document.getElementById('drillcrew').innerHTML = crewHtml;
    crewHash = crewHtml;
  }

  if (shipViewFor !== id || (panes.length && !document.getElementById('shipterm'))) {
    buildShipView(id, ship);
    shipViewFor = id;
  }
  if (controlBuiltFor !== id) {
    armState = new ArmState();
    buildControlPanel(id, ship);
    controlBuiltFor = id;
  }

  const act = activityModel(ship.activity || []);
  const shownAct = act.rows.slice(-VISIBLE_ACTIVITY).reverse();
  const traffic = trafficModel(ship.bus || []);
  const shownBus = traffic.rows.slice(-VISIBLE_BUS).reverse();
  const feedsHtml =
    `<div class="feeds">` +
    `<div class="feed"><div class="fh"><span>Activity</span><span>${act.count}</span></div>` +
    `<div class="fb">${shownAct.length ? shownAct.map((r) => `<div class="actrow"><span class="actpane">${esc(r.pane)}</span> ${esc(r.text)}</div>`).join('') : '<div class="feedempty">no activity yet</div>'}</div></div>` +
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
  const panes = ship.crew_panes || [];
  if (!panes.length) {
    el.className = 'ctlpanel viewonly';
    el.textContent = '⌁ Control appears once this ship\'s XO reports its crew panes.';
    return;
  }
  const opts = panes.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)} (${esc(roleDisplay(p.role))})</option>`).join('');
  el.className = 'ctlpanel';
  el.innerHTML =
    `<button id="ctlarm" type="button">⌁ Arm control</button>` +
    `<select id="ctltarget" aria-label="target pane">${opts}</select>` +
    `<input id="ctltext" placeholder="type to send — armed sends a real keystroke…" autocomplete="off" aria-label="text to send" />` +
    `<button id="ctlsend" type="button" disabled>SEND ⏎</button>` +
    `<span class="ctlkeys">` +
    `<button class="ctlkey" data-key="enter" type="button" disabled>⏎</button>` +
    `<button class="ctlkey" data-key="esc" type="button" disabled>esc</button>` +
    `<button class="ctlkey" data-key="C-c" type="button" disabled>C-c</button></span>` +
    `<span id="ctlnote"></span>`;

  const targetSel = el.querySelector('#ctltarget');
  const textInp = el.querySelector('#ctltext');
  const armBtn = el.querySelector('#ctlarm');
  const sendBtn = el.querySelector('#ctlsend');
  const note = el.querySelector('#ctlnote');
  const keyBtns = [...el.querySelectorAll('.ctlkey')];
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
    sendBtn.disabled = !armed;
    for (const b of keyBtns) b.disabled = !armed;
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
  targetSel.addEventListener('change', () => {
    const r = armState.dropOnSwitch();
    if (r.armDropped) setNote('target changed — arm dropped, re-arm to send');
    refreshArm();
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
  refreshArm();
}

// ---- LIVE SHIP terminal ----
function b64ToBytes(b64) {
  const bin = atob(b64 || '');
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i);
  return out;
}
function teardownShipTerminal() {
  if (shipWs) {
    try {
      shipWs.close();
    } catch (_) {
      /* closing */
    }
    shipWs = null;
  }
  if (shipTerm) {
    try {
      shipTerm.dispose();
    } catch (_) {
      /* disposed */
    }
    shipTerm = null;
  }
}
// P2 overrun sweep: xterm's default 80 columns made the well ~594px wide — the min-content that
// grew the whole page at ≤700px. The LOCAL view is re-fit to the well's width (the ship's pty
// keeps its own size; long lines wrap in this view instead of widening the page).
const TERM_FONT = '"SF Mono", Menlo, monospace';
const TERM_PX = 12;
let termCellW = 0;
function measureTermCell() {
  if (termCellW) return termCellW;
  const c = document.createElement('canvas').getContext('2d');
  c.font = `${TERM_PX}px ${TERM_FONT}`;
  termCellW = c.measureText('W').width || 7.2;
  return termCellW;
}
function fitShipTerm(termEl) {
  if (!shipTerm || !termEl) return;
  const inner = termEl.clientWidth - 12; // the well's 6px padding each side
  if (inner <= 0) return;
  const cols = Math.max(20, Math.floor(inner / measureTermCell()));
  if (cols !== shipTerm.cols) shipTerm.resize(cols, shipTerm.rows || 24);
}
let termRo = null;
function watchShipTerm(termEl) {
  if (termRo) termRo.disconnect();
  if (!('ResizeObserver' in window)) return;
  termRo = new ResizeObserver(() => fitShipTerm(termEl));
  termRo.observe(termEl);
}
function connectShipTerminal(id, paneId, termEl, dotEl) {
  teardownShipTerminal();
  termEl.innerHTML = '';
  // eslint-disable-next-line no-undef
  shipTerm = new Terminal({ fontFamily: TERM_FONT, fontSize: TERM_PX, scrollback: 5000, disableStdin: true, cursorBlink: false, convertEol: false, allowProposedApi: true });
  shipTerm.open(termEl);
  fitShipTerm(termEl);
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/api/ships/${encodeURIComponent(id)}/ws?pane=${encodeURIComponent(paneId)}`;
  dotEl.textContent = '● connecting…';
  const ws = new WebSocket(url);
  shipWs = ws;
  ws.onopen = () => (dotEl.textContent = `● LIVE · ${paneId}`);
  ws.onmessage = (ev) => {
    let m;
    try {
      m = JSON.parse(ev.data);
    } catch (_) {
      return;
    }
    if ((m.t === 'snap' || m.t === 'out') && shipTerm) shipTerm.write(b64ToBytes(m.b64));
  };
  ws.onclose = () => shipWs === ws && (dotEl.textContent = '○ disconnected');
  ws.onerror = () => (dotEl.textContent = '○ error');
}
function buildShipView(id, ship) {
  teardownShipTerminal();
  const el = document.getElementById('drillship');
  const panes = ship.crew_panes || [];
  if (!panes.length) {
    // (§9.4 item 3) a designed no-panes well — never a 200px black box.
    el.innerHTML = `<div class="term-empty">No panes reported yet — the live terminal appears once this ship's XO reports its crew.</div>`;
    return;
  }
  const def = (panes.find((p) => p.role === 'controller') || panes[0] || {}).id || '';
  const opts = panes.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)}</option>`).join('');
  el.innerHTML =
    `<div class="shipbar"><span id="shipdot"></span><select id="shippane" aria-label="pane">${opts}</select>` +
    `<button id="shipscrollbtn" type="button" style="margin-left:auto">⇊ Scrollback</button></div>` +
    `<div id="shipterm"></div><pre id="shipscroll"></pre>`;
  const paneSel = el.querySelector('#shippane');
  const termEl = el.querySelector('#shipterm');
  const dotEl = el.querySelector('#shipdot');
  const scrollBtn = el.querySelector('#shipscrollbtn');
  const scrollEl = el.querySelector('#shipscroll');
  paneSel.value = def;
  connectShipTerminal(id, def, termEl, dotEl);
  watchShipTerm(termEl);
  paneSel.addEventListener('change', () => {
    scrollEl.style.display = 'none';
    connectShipTerminal(id, paneSel.value, termEl, dotEl);
  });
  scrollBtn.addEventListener('click', async () => {
    scrollBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/scrollback?pane=${encodeURIComponent(paneSel.value)}&lines=500`);
    scrollBtn.disabled = false;
    scrollEl.textContent = !failed(res) ? res.text || '(no scrollback)' : `scrollback unavailable: ${(res && res.error) || failText(res)}`;
    scrollEl.style.display = 'block';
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
      `<div class="qerr"></div><div class="qopts"><button data-id="${esc(c.id)}" type="button">Answer</button></div>`;
  } else {
    body = `<div class="qopts"><input class="qfree" data-id="${esc(c.id)}" placeholder="answer" /></div><div class="qerr"></div><div class="qopts"><button data-id="${esc(c.id)}" type="button">Answer</button></div>`;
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

function renderQuestions(data) {
  lastQuestions = data;
  const r = renderList(data.questions || [], Date.now());
  document.getElementById('qbadge').textContent = `· ${r.openBadge} open`;
  // P0.1 (8) attention-first on narrow: with open questions the Inbox precedes the wall.
  document.body.classList.toggle('has-questions', r.openBadge > 0);
  const list = document.getElementById('qlist');

  if (!r.cards.length) {
    cardEls.clear();
    cardOrder = '';
    answered.clear();
    // first run (no ships): a compact single-line row so the registration hero is the focus
    const empty = document.body.classList.contains('no-ships')
      ? '<div class="qempty compact"><span class="qflag">⚑</span>No open questions — questions from docked ships land here.</div>'
      : '<div class="qempty"><span class="qflag">⚑</span>No open questions. When an XO needs a decision it lands here — answer it in place.</div>';
    if (list.innerHTML !== empty) list.innerHTML = empty;
    return;
  }
  const seen = new Set();
  const desired = [];
  let anyLive = false;
  for (const c of r.cards) {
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
  const order = desired.map((n) => n.dataset.id).join('|');
  if ((order !== cardOrder && !anyLive) || !list.querySelector('.qcard')) {
    list.replaceChildren(...desired);
    cardOrder = order;
  }
}

// ============ SETTINGS modal ============
function buildSettingsPanel() {
  const c = settings.console;
  const el = document.getElementById('settingsbody');
  const THEME_LABELS = { lcars: 'LCARS · Star Trek (default)', crt: 'CRT green', light: 'Light', dark: 'Dark' };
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
function setDockPhase(phase, msg) {
  dockPhase = phase;
  clearTimeout(dockedTimer); // a previous DOCKED ✓ countdown never cuts a newer state short
  const has = dockCode.value.trim() !== '';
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
    case 'verified':
      dockBtn.textContent = '⚓ DOCK';
      dockBtn.disabled = false;
      dockBtn.classList.add('go');
      dockPreview.hidden = false;
      setDockMsg(msg || 'Verified — check the endpoint, then press DOCK.', 'ok');
      break;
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
  setDockProgress(phase, phase === 'error' || phase === 'dockfail');
}
dockCode.addEventListener('input', () => {
  if (dockPhase !== 'idle') dock.reset();
  setDockPhase('idle');
});
document.getElementById('dockform').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (dockPhase === 'idle' || dockPhase === 'error') {
    if (!dockCode.value.trim()) {
      setDockPhase('error', 'Paste a docking code first.');
      dockCode.focus();
      return;
    }
    setDockPhase('verifying');
    // decoding is synchronous; yield a frame so the VERIFYING… state is actually painted
    await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 120)));
    const r = dock.paste(dockCode.value.trim());
    if (r.state === 'preview') {
      dockEndpoint.value = r.preview.endpoint;
      dockMeta.textContent = `endpoint ${r.preview.endpoint} · scope ${r.preview.scopeHint} · ${r.preview.phrase}`;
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
    const r = dock.paste(dockCode.value.trim());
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
const REVEAL_MS = 1200;
let railPickUntil = 0;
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
setInterval(renderLink, 1000);

applySettings();
applyDevice();
window.addEventListener('resize', applyDevice);
initRail();
renderLink();
poll();
