// app.js — the Flag Bridge console: ONE unified full-bleed dashboard (OP-6, matching the
// validated mockup). The FLEET WALL (ship cards) + the DRILL-IN panel are both always visible
// in the left column; the FLEET INBOX + DOCK + ROSTER fill the right aside; SETTINGS is a
// dismissable modal (never pinned to the page). Keyed to the real /api/fleet, /api/questions,
// /api/ships/:id data. All colour comes from the [data-theme] token seam (crt/lcars/light/dark).

import { rankFleet } from './ranking.mjs';
import { renderList } from './questions.mjs';
import { DockFlow } from './dock.mjs';
import { missionModel, progressBar } from './mission.mjs';
import { activityModel, trafficModel } from './activity.mjs';
import { ArmState } from './picker.mjs';
import { SettingsModel, THEMES, ARM_WINDOW_MIN } from './settings.mjs';
import { deviceMode } from './phone.mjs';

const VISIBLE_ACTIVITY = 40;
const VISIBLE_BUS = 25;

const esc = (s) =>
  String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const fmtBar = (pb) => (pb && typeof pb === 'object' ? `${pb.done ?? '?'}/${pb.total ?? '?'}` : String(pb ?? '—'));

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (r.status === 401) {
    location.href = '/login';
    return null;
  }
  return r.json().catch(() => null);
}

const shipLabel = (s) => s.callsign || s.nickname || s.endpoint || s.instance_id || '—';
const roleDisplay = (r) => (r === 'controller' ? 'XO' : r === 'worker' ? 'Crew' : r || '');

// health string → card state + dot class.
function healthClass(health) {
  const h = String(health || '').toLowerCase();
  if (h === 'online') return { card: 'online', dot: 'ok', label: 'fresh' };
  if (h === 'degraded') return { card: 'stale', dot: 'warn', label: 'STALE' };
  return { card: 'dark', dot: 'dark', label: 'DARK' };
}
// plan.state → plan-pill class + label.
function planPill(plan, dark) {
  if (dark) return { cls: 'dark', label: 'Dark' };
  const st = String((plan && plan.state) || '').toUpperCase();
  if (st === 'IN_FLIGHT') return { cls: 'flight', label: 'In Flight' };
  if (st === 'COMPLETE') return { cls: 'done', label: 'Complete' };
  if (st === 'NONE' || st === '') return { cls: 'none', label: plan ? 'None' : 'No plan' };
  return { cls: 'none', label: st };
}

let lastQuestions = { questions: [] };
let lastFleet = { ships: [] };
let selectedShip = null; // instance_id currently shown in the drill-in
let armState = new ArmState();
let controlBuiltFor = null;
let shipTerm = null;
let shipWs = null;
let shipViewFor = null;

// ---- SETTINGS (settings.mjs) — persisted; applied as the [data-theme] attr + body classes ----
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
  document.documentElement.dataset.theme = THEMES.includes(c.theme) ? c.theme : 'crt';
  document.body.classList.toggle('reduced-motion', !!c.reducedMotion);
  document.body.classList.toggle('read-only', !!c.globalReadOnly);
}

// ============ FLEET WALL + chips + roster ============
function planProgress(s) {
  // /api/fleet is enriched with dod/steps (from the summary); tolerate their absence.
  const dod = s.dod && typeof s.dod === 'object' ? s.dod : null;
  const steps = s.steps && typeof s.steps === 'object' ? s.steps : null;
  const pct = dod && dod.total ? Math.round((100 * (dod.done || 0)) / dod.total) : 0;
  return { dod, steps, pct };
}

function shipCardHtml(s, i) {
  const hc = healthClass(s.health);
  const dark = hc.card === 'dark';
  const pill = planPill(s.plan, dark);
  const { dod, steps, pct } = planProgress(s);
  const mission = s.plan ? esc(s.plan.name || 'NO PLAN LOADED') : '— not reported —';
  const q = s.open_questions || 0;
  const dodTxt = dod ? `${dod.done ?? 0}/${dod.total ?? 0}` : '—';
  const stepsTxt = steps ? fmtBar(progressBar(steps.shipped ?? steps.done, steps.total)) : '—';
  const sel = s.instance_id === selectedShip ? ' sel' : '';
  return (
    `<button class="ship ${hc.card}${sel}" data-ship="${esc(s.instance_id || '')}">` +
    `<div class="top"><span class="dot ${hc.dot}"></span><span class="call">${esc(shipLabel(s))}</span>` +
    `<span class="xo">XO ${esc(s.xo || '—')}</span>${q ? `<span class="qbadge">⚑ ${q}</span>` : ''}</div>` +
    `<div class="mission">${mission}</div>` +
    `<div class="staterow"><span class="plan-pill ${pill.cls}">${esc(pill.label)}</span>` +
    `<span class="dodbar"><i style="width:${pct}%"></i></span>` +
    `<span class="tnum" style="font-size:11px;color:var(--text-secondary)">${esc(dodTxt)}</span></div>` +
    `<div class="metrics"><span>steps <b class="tnum">${esc(stepsTxt)}</b></span><span>crew <b class="tnum">${s.crew || 0}</b></span></div>` +
    `<div class="foot"><span class="dot ${hc.dot}" style="width:6px;height:6px"></span>${s.plan ? esc(hc.label) : '<span class="notrep">XO not reported yet</span>'} · ${esc(s.login_host || s.endpoint || '')}</div>` +
    `</button>`
  );
}

// The REAL ship-side docking-code command (ux-spec §4.1 — never invented): DEPLOY.md:274-275
// + ARCHITECTURE.md:114-115 name `bin/nostromo-dock.sh mint` (usage at bin/nostromo-dock.sh:5),
// the shell fallback for the XO window's DOCKING panel; both hit the broker mint
// `POST /pairing/keys` → `pairing_mint` (broker/src/routes.rs:406) → nostromo_wire::encode.
const DOCK_CMD = 'bin/nostromo-dock.sh mint';

const reducedMotion = () =>
  !!settings.console.reducedMotion || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);

// §4.1 zero-ships hero — rendered INSIDE #wall in place of the card grid.
function wallEmptyHtml() {
  return (
    `<div class="wall-empty panel">` +
    `<span class="eyebrow">▚ No ships docked</span>` +
    `<p class="lede">The Flag Bridge shows every NOSTROMO ship that docks here — its XO, crew, mission progress and the questions it needs answered.</p>` +
    `<ol class="steps">` +
    `<li><span class="n">01</span><span>On the ship, generate a docking code: <code id="dockcmd">${esc(DOCK_CMD)}</code><button class="copy" id="copycmd" type="button">copy</button> <span class="ghost-note">(or the XO window's DOCKING panel)</span></span></li>` +
    `<li><span class="n">02</span><span>Paste it into DOCK A SHIP → VERIFY</span></li>` +
    `<li><span class="n">03</span><span>DOCK — the ship appears here within ~10 s</span></li>` +
    `</ol>` +
    `<button class="primary" id="emptydock" type="button">⚓ DOCK A SHIP</button>` +
    `</div>`
  );
}

// §4.2 drill-in designed empty (no ships / none selected) — content-height, no "—" panel.
function renderDrillEmpty(msg) {
  teardownShipTerminal();
  shipViewFor = null;
  controlBuiltFor = null;
  document.getElementById('drilldot').className = 'dot dark';
  document.getElementById('drilltitle').textContent = 'SHIP · NONE SELECTED';
  document.getElementById('drillsub').innerHTML = '';
  document.getElementById('drillcrew').innerHTML = `<div class="feedempty">${esc(msg)}</div>`;
  document.getElementById('drillship').innerHTML = '';
  document.getElementById('drillcontrol').innerHTML = '';
  document.getElementById('drillcontrol').className = '';
  document.getElementById('drillfeeds').innerHTML = '';
}

function renderFleet(data) {
  lastFleet = data || { ships: [] };
  const ships = rankFleet((data.ships || []).map((s) => ({ ...s, nickname: shipLabel(s), summaryAgeMs: 0, alerts: [] })));

  // Command-bar chips: fleet totals.
  let online = 0, stale = 0, dark = 0, openq = 0;
  for (const s of ships) {
    const c = healthClass(s.health).card;
    if (c === 'online') online++;
    else if (c === 'stale') stale++;
    else dark++;
    openq += s.open_questions || 0;
  }
  // §4.1 (I2): ONE "NO SHIPS DOCKED" chip at zero ships instead of four zeros; the word labels
  // are wrapped in .lbl so the ≤700px LCARS tier can drop them (numbers + dots remain).
  document.getElementById('fleetchips').innerHTML = ships.length
    ? `<span class="chip"><span class="dot ok"></span><b class="tnum">${ships.length}</b> <span class="lbl">ships</span></span>` +
      `<span class="chip"><span class="dot ok"></span><b class="tnum">${online}</b> <span class="lbl">online</span></span>` +
      `<span class="chip"><span class="dot warn"></span><b class="tnum">${stale}</b> <span class="lbl">stale</span></span>` +
      `<span class="chip"><span class="dot dark"></span><b class="tnum">${dark}</b> <span class="lbl">dark</span></span>` +
      (openq ? `<span class="chip"><span class="qbadge">⚑ ${openq}</span> <span class="lbl">open</span></span>` : '')
    : `<span class="chip"><span class="dot dark"></span><b>NO SHIPS DOCKED</b></span>`;
  document.getElementById('wallcount').textContent = `· ${ships.length} ship${ships.length === 1 ? '' : 's'}`;

  // The wall: ship cards, or the §4.1 first-run hero at zero ships (in place of the grid).
  const el = document.getElementById('wall');
  el.innerHTML = ships.length ? ships.map(shipCardHtml).join('') : wallEmptyHtml();
  for (const t of el.querySelectorAll('.ship')) t.addEventListener('click', () => selectShip(t.dataset.ship));
  const emptyDock = el.querySelector('#emptydock');
  if (emptyDock) {
    // "⚓ DOCK A SHIP" focuses the docking-code box (scrolls to it on narrow layouts).
    emptyDock.addEventListener('click', () => {
      const dc = document.getElementById('dockcode');
      dc.scrollIntoView({ block: 'center', behavior: reducedMotion() ? 'auto' : 'smooth' });
      dc.focus();
    });
  }
  const copyCmd = el.querySelector('#copycmd');
  if (copyCmd) {
    copyCmd.addEventListener('click', async () => {
      try {
        await navigator.clipboard.writeText(DOCK_CMD);
        copyCmd.textContent = 'copied';
        setTimeout(() => (copyCmd.textContent = 'copy'), 1200);
      } catch (_) {
        /* clipboard unavailable — the command is visible to select by hand */
      }
    });
  }

  // Roster panel (right aside) — one row per ship.
  document.getElementById('rosterlist').innerHTML =
    ships
      .map((s) => {
        const hc = healthClass(s.health);
        return `<li><span class="dot ${hc.dot}"></span><span class="rname">${esc(shipLabel(s))}</span><span class="rmeta">${esc(hc.label)} · ${esc(s.xo || '')}</span></li>`;
      })
      .join('') || '<li class="feedempty">no ships docked</li>';

  if (!ships.length) {
    // §4.2 / §4.4 zero-ships empties: a designed drill-in + roster bus log, not a black void.
    selectedShip = null;
    renderDrillEmpty('No ship docked — dock one to see its XO, crew, live terminal and feeds here.');
    document.getElementById('buslog').innerHTML = '<div class="busrow"><code>no traffic yet</code></div>';
    return;
  }
  // Auto-select the top-ranked ship if none chosen yet, so the drill-in is never empty.
  if (!selectedShip) selectShip(ships[0].instance_id);
}

// ============ DRILL-IN (always visible, inline; never hides the wall) ============
async function selectShip(id) {
  if (!id) return;
  const changed = id !== selectedShip;
  selectedShip = id;
  // Re-mark the selected card without a full re-render.
  for (const c of document.querySelectorAll('#wall .ship')) c.classList.toggle('sel', c.dataset.ship === id);

  const ship = await api(`/api/ships/${encodeURIComponent(id)}`);
  if (!ship) return;

  const hc = healthClass(ship.health);
  const m = missionModel(ship.summary, Date.now());
  const pill = planPill(ship.summary && ship.summary.plan ? { state: (ship.summary.plan.state || '') } : null, hc.card === 'dark');
  document.getElementById('drilldot').className = `dot ${hc.dot}`;
  document.getElementById('drilltitle').textContent = shipLabel(ship);
  document.getElementById('drillsub').innerHTML = m.loaded
    ? `<span class="plan-pill ${pill.cls}">${esc(pill.label)}</span>` +
      (m.sha ? `<span>${esc(String(m.sha).slice(0, 8))}</span>` : '') +
      `<span>DoD <b>${esc(fmtBar(m.dod))}</b></span><span>steps <b>${esc(fmtBar(m.steps))}</b></span>` +
      `<span style="color:var(--ok)">● ${esc(m.freshness ?? 'fresh')}</span>`
    : `<span>${esc(ship.health || '')} · XO ${esc(ship.xo || '')} · ${esc(ship.login_host || ship.endpoint || '')}</span>`;

  // CREW roster
  const panes = ship.crew_panes || [];
  document.getElementById('drillcrew').innerHTML =
    `<div class="crew-row">` +
    (panes
      .map((p) => {
        const st = p.paused ? 'warn' : p.connected === false ? 'dark' : p.ready ? 'ok' : 'warn';
        return `<div class="crew"><span class="dot ${st}" style="width:7px;height:7px"></span><span class="cname">${esc(p.label || p.id || '')}</span><span class="cwhat">${esc(p.topic || roleDisplay(p.role))}</span>${p.model ? `<span class="cmodel">${esc(p.model)}</span>` : ''}</div>`;
      })
      .join('') || '<span class="feedempty">no crew reported yet</span>') +
    `</div>`;

  // LIVE terminal + CONTROL — built once per ship (survive the 2 s poll).
  if (shipViewFor !== id) {
    buildShipView(id, ship);
    shipViewFor = id;
  }
  if (controlBuiltFor !== id || changed) {
    armState = new ArmState();
    buildControlPanel(id, ship);
    controlBuiltFor = id;
  }

  // FEEDS: ACTIVITY + TRAFFIC (newest-first, capped).
  const act = activityModel(ship.activity || []);
  const shownAct = act.rows.slice(-VISIBLE_ACTIVITY).reverse();
  const traffic = trafficModel(ship.bus || []);
  const shownBus = traffic.rows.slice(-VISIBLE_BUS).reverse();
  document.getElementById('drillfeeds').innerHTML =
    `<div class="feeds">` +
    `<div class="feed"><div class="fh"><span>Activity</span><span>${act.count}</span></div>` +
    `<div class="fb">${shownAct.length ? shownAct.map((r) => `<div class="actrow"><span class="actpane">${esc(r.pane)}</span> ${esc(r.text)}</div>`).join('') : '<div class="feedempty">no activity yet</div>'}</div></div>` +
    `<div class="feed"><div class="fh"><span>Traffic · Bus</span><span>${traffic.count}</span></div>` +
    `<div class="fb">${shownBus.length ? shownBus.map((r) => `<div class="busrow"><b>${esc(r.kind)}</b>${r.from ? ` · ${esc(r.from)}${r.to ? `→${esc(r.to)}` : ''}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</div>`).join('') : '<div class="feedempty">no bus traffic yet</div>'}</div></div>` +
    `</div>`;

  // The roster/bus panel's buslog mirrors the selected ship's recent bus.
  document.getElementById('buslog').innerHTML = shownBus.length
    ? shownBus.map((r) => `<div class="busrow"><code>${esc(r.kind)}${r.from ? ` src=${esc(r.from)}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</code></div>`).join('')
    : '<div class="busrow"><code>no bus traffic</code></div>';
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
  const opts = panes.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)} (${esc(roleDisplay(p.role))})</option>`).join('');
  el.className = 'ctlpanel';
  el.innerHTML =
    `<button id="ctlarm" type="button">⌁ Arm control</button>` +
    `<select id="ctltarget">${opts}</select>` +
    `<input id="ctltext" placeholder="type to send — armed sends a real keystroke…" autocomplete="off" />` +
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
  const refreshArm = () => {
    const now = Date.now();
    const armed = armState.isArmed(now);
    armBtn.textContent = armed ? armState.label(now) : '⌁ Arm control';
    armBtn.className = armed ? 'armed' : '';
    sendBtn.disabled = !armed;
    for (const b of keyBtns) b.disabled = !armed;
  };
  if (window.__ctlTimer) clearInterval(window.__ctlTimer);
  window.__ctlTimer = setInterval(refreshArm, 500);

  armBtn.addEventListener('click', () => {
    armState.arm(Date.now());
    setNote('armed — CONTROL for 5 min');
    refreshArm();
  });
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
        if (!window.confirm(`Type into the XO of ${shipLabel(ship)}?\n\n"${text}"`)) {
          armState.dropOnSwitch();
          refreshArm();
          setNote('XO send cancelled', true);
          return;
        }
        armState.confirmXo(Date.now());
      }
    }
    const res = await api(`/api/ships/${encodeURIComponent(id)}/input`, {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ pane_id: paneId, text, press_enter: pressEnter, confirm }),
    });
    if (res && res.ok) {
      setNote(`sent to ${paneId}`);
      textInp.value = '';
    } else setNote(`refused: ${(res && res.error) || 'send failed'}`, true);
    refreshArm();
  }
  sendBtn.addEventListener('click', () => textInp.value && send(textInp.value, true));
  textInp.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && ev.altKey) {
      ev.preventDefault();
      armState.arm(Date.now());
      setNote('armed — CONTROL for 5 min');
      refreshArm();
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
      setNote(res && res.ok ? `sent ${b.dataset.key}` : `refused: ${(res && res.error) || 'failed'}`, !(res && res.ok));
    });
  }
  refreshArm();
}

// ---- LIVE SHIP terminal (xterm.js pty over WS) ----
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
function connectShipTerminal(id, paneId, termEl, dotEl) {
  teardownShipTerminal();
  termEl.innerHTML = '';
  // eslint-disable-next-line no-undef
  shipTerm = new Terminal({ fontFamily: '"SF Mono", Menlo, monospace', fontSize: 12, scrollback: 5000, disableStdin: true, cursorBlink: false, convertEol: false, allowProposedApi: true });
  shipTerm.open(termEl);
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
  const def = (panes.find((p) => p.role === 'controller') || panes[0] || {}).id || '';
  const opts = panes.map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)}</option>`).join('');
  el.innerHTML =
    `<div class="shipbar"><span id="shipdot"></span>` +
    (panes.length ? `<select id="shippane">${opts}</select>` : '<span class="feedempty">no panes reported</span>') +
    `<button id="shipscrollbtn" type="button" style="margin-left:auto">⇊ Scrollback</button></div>` +
    `<div id="shipterm"></div><pre id="shipscroll"></pre>`;
  const paneSel = el.querySelector('#shippane');
  const termEl = el.querySelector('#shipterm');
  const dotEl = el.querySelector('#shipdot');
  const scrollBtn = el.querySelector('#shipscrollbtn');
  const scrollEl = el.querySelector('#shipscroll');
  if (!panes.length) {
    dotEl.textContent = '';
    return;
  }
  paneSel.value = def;
  connectShipTerminal(id, def, termEl, dotEl);
  paneSel.addEventListener('change', () => {
    scrollEl.style.display = 'none';
    connectShipTerminal(id, paneSel.value, termEl, dotEl);
  });
  scrollBtn.addEventListener('click', async () => {
    const pane = paneSel.value;
    scrollBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/scrollback?pane=${encodeURIComponent(pane)}&lines=500`);
    scrollBtn.disabled = false;
    scrollEl.textContent = res && res.ok ? res.text || '(no scrollback)' : `scrollback unavailable: ${(res && res.error) || 'failed'}`;
    scrollEl.style.display = 'block';
  });
}

// ============ FLEET INBOX (rich question cards) ============
function questionCardHtml(c) {
  const hdr =
    `<div class="qhdr"><span class="ship-tag">${esc(c.callsign || '')}</span>` +
    `<span class="sev ${c.severity === 'high' ? 'high' : 'routine'}">${esc(c.severity)}</span>` +
    `<span>${esc(c.id)}</span><span class="age">${esc(c.ageStr)}</span></div>`;
  const ctx = c.context ? `<p class="qcontext">${esc(c.context)}</p>` : '';
  const qtext = `<h3 class="qtext">${esc(c.question)}</h3>`;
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
      `<div class="qopts"><button data-id="${esc(c.id)}">Answer</button></div>`;
  } else {
    body = `<div class="qopts"><input class="qfree" data-id="${esc(c.id)}" placeholder="answer" /><button data-id="${esc(c.id)}">Answer</button></div>`;
  }
  return `<article class="qcard ${c.severity === 'high' ? 'high' : ''}" data-id="${esc(c.id)}">${hdr}${qtext}${ctx}${body}</article>`;
}

function renderQuestions(data) {
  lastQuestions = data;
  const r = renderList(data.questions || [], Date.now());
  document.getElementById('qbadge').textContent = `· ${r.openBadge} open`;
  const byId = new Map(r.cards.map((c) => [String(c.id), c]));
  document.getElementById('qlist').innerHTML = r.cards.length
    ? r.cards.map(questionCardHtml).join('')
    : '<div class="qempty"><span class="qflag">⚑</span>No open questions. When an XO needs a decision it lands here — answer it in place.</div>';

  for (const radio of document.querySelectorAll('#qlist input[type="radio"]')) {
    radio.addEventListener('change', () => {
      const card = radio.closest('.qcard');
      const free = card.querySelector('.qfree');
      const wantFree = radio.value === '__free__' && radio.checked;
      free.hidden = !wantFree;
      if (wantFree) free.focus();
    });
  }
  for (const b of document.querySelectorAll('#qlist button')) {
    b.addEventListener('click', async () => {
      const id = b.dataset.id;
      const card = byId.get(id);
      const cardEl = b.closest('.qcard');
      const free = cardEl.querySelector('.qfree');
      let body;
      const checked = cardEl.querySelector('input[type="radio"]:checked');
      if (card && card.hasOptions && checked && checked.value !== '__free__') {
        const key = Number(checked.value);
        const opt = card.options.find((o) => Number(o.key) === key);
        body = { text: opt ? opt.label : String(key), option_key: key };
      } else {
        body = { text: free ? free.value : '' };
      }
      await api(`/api/questions/${encodeURIComponent(id)}/answer`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
      });
      poll();
    });
  }
}

// ============ SETTINGS modal ============
function buildSettingsPanel() {
  const c = settings.console;
  const el = document.getElementById('settingsbody');
  const themeOpts = THEMES.map((t) => `<option value="${t}"${t === c.theme ? ' selected' : ''}>${t}</option>`).join('');
  el.innerHTML =
    `<div class="row"><label>Theme</label><select id="setTheme">${themeOpts}</select></div>` +
    `<div class="row"><label>Arm window (min)</label><input id="setArm" type="number" min="${ARM_WINDOW_MIN.min}" max="${ARM_WINDOW_MIN.max}" value="${c.armWindowMin}" /></div>` +
    `<div class="row"><label><input id="setReadOnly" type="checkbox"${c.globalReadOnly ? ' checked' : ''}/> Global read-only (disable all control)</label></div>` +
    `<div class="row"><label><input id="setXoConfirm" type="checkbox"${c.xoConfirm ? ' checked' : ''}/> Require XO second-arm confirm</label></div>` +
    `<div class="row"><label><input id="setMotion" type="checkbox"${c.reducedMotion ? ' checked' : ''}/> Reduced motion</label></div>` +
    `<div class="row"><label><input id="setHeartbeat" type="checkbox"${c.heartbeat ? ' checked' : ''}/> [FLAG] heartbeat</label></div>` +
    `<div class="row" id="setNote"></div>`;
  const note = el.querySelector('#setNote');
  const commit = (msg) => {
    saveSettings();
    applySettings();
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
  el.querySelector('#setReadOnly').addEventListener('change', () => {
    settings.toggle('globalReadOnly');
    commit();
    if (selectedShip) selectShip(selectedShip);
  });
  el.querySelector('#setXoConfirm').addEventListener('change', () => {
    settings.toggle('xoConfirm');
    commit();
  });
  el.querySelector('#setMotion').addEventListener('change', () => {
    settings.toggle('reducedMotion');
    commit();
  });
  el.querySelector('#setHeartbeat').addEventListener('change', () => {
    settings.toggle('heartbeat');
    commit();
  });
}
function openSettings() {
  document.getElementById('settingsview').hidden = false;
}
function closeSettings() {
  document.getElementById('settingsview').hidden = true;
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
let dockPhase = 'verify';
function setDockPhase(phase) {
  dockPhase = phase;
  if (phase === 'dock') {
    dockBtn.textContent = 'DOCK';
    dockBtn.disabled = false;
    dockPreview.hidden = false;
  } else {
    dockBtn.textContent = 'VERIFY';
    dockBtn.disabled = dockCode.value.trim() === '';
    dockPreview.hidden = true;
  }
}
dockCode.addEventListener('input', () => {
  if (dockPhase === 'dock') {
    dock.reset();
    dockMsg.textContent = '';
    setDockPhase('verify');
  } else dockBtn.disabled = dockCode.value.trim() === '';
});
document.getElementById('dockform').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (dockPhase === 'verify') {
    const r = dock.paste(dockCode.value.trim());
    if (r.state === 'preview') {
      dockEndpoint.value = r.preview.endpoint;
      dockMeta.textContent = `scope: ${esc(r.preview.scopeHint)} · ${esc(r.preview.phrase)}`;
      dockMsg.textContent = '';
      setDockPhase('dock');
    } else {
      dockMsg.textContent = r.error || 'invalid docking code';
      setDockPhase('verify');
    }
    return;
  }
  if (dock.state !== 'preview') {
    setDockPhase('verify');
    return;
  }
  const f = dock.decoded.fields;
  const endpoint = dockEndpoint.value.trim() || f.endpoint;
  dock.confirmPair();
  dockBtn.disabled = true;
  const res = await api('/api/dock', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ endpoint, cred_hex: toHex(f.cred), pin: Array.from(f.pin), nickname: dockNick.value || null }),
  });
  const ok = res && res.ok;
  dock.onPairResult(ok ? { ok: true } : { ok: false, error: res && res.error });
  if (ok) {
    ev.target.reset();
    dock.reset();
    dockMsg.textContent = '';
    setDockPhase('verify');
  } else {
    dockMsg.textContent = dock.error || 'dock failed';
    dockBtn.disabled = false;
  }
  poll();
});
setDockPhase('verify');

// ============ wiring ============
async function doLogout(ev) {
  if (ev) ev.preventDefault();
  await fetch('/logout', { method: 'POST' });
  location.href = '/login';
}
document.getElementById('logout').addEventListener('click', doLogout);
buildSettingsPanel();
document.getElementById('settingsbtn').addEventListener('click', openSettings);
// §3.4: the LCARS rail SETTINGS (88) / LOG OUT (99) pills share the cmdbar handlers — under
// [data-theme=lcars] the cmdbar copies are hidden, so each control is on screen exactly once.
document.getElementById('railsettings').addEventListener('click', openSettings);
document.getElementById('raillogout').addEventListener('click', doLogout);
document.getElementById('settingsclose').addEventListener('click', closeSettings);
document.getElementById('settingsview').addEventListener('click', (ev) => {
  if (ev.target.id === 'settingsview') closeSettings(); // backdrop click
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') closeSettings();
});

function applyDevice() {
  document.body.dataset.device = deviceMode(window.innerWidth);
}

async function poll() {
  const f = await api('/api/fleet');
  if (f) renderFleet(f);
  const q = await api('/api/questions');
  if (q) renderQuestions(q);
  if (selectedShip) selectShip(selectedShip);
}

applySettings();
applyDevice();
window.addEventListener('resize', applyDevice);
poll();
setInterval(poll, 2000);
