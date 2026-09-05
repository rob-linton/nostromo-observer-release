// app.js — the minimal Flag Bridge console shell (S5.3). Reuses the tested pure
// modules (ranking.mjs sort, questions.mjs render) against the daemon's JSON API,
// polling every 2 s. The full FLEET/SHIP/DOCK/QUESTIONS DOM (xterm.js SHIP view,
// arm-to-type, MISSION drawer) builds on this + the S6 modules in a follow-up.

import { rankFleet } from './ranking.mjs';
import { renderList, ageLabel } from './questions.mjs';
import { DockFlow } from './dock.mjs';
import { WallModel, wallGrid } from './wall.mjs';
import { shipColour, textTwin } from './colours.mjs';
import { missionModel } from './mission.mjs';
import { activityModel, trafficModel } from './activity.mjs';
import { ArmState } from './picker.mjs';
import { SettingsModel, THEMES, ARM_WINDOW_MIN } from './settings.mjs';
import { deviceMode, phoneArmLabel } from './phone.mjs';

// How many feed rows to show by default (the bounded ring is larger server-side).
const VISIBLE_ACTIVITY = 40;
const VISIBLE_BUS = 25;

const esc = (s) =>
  String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

// A {done,total}-shaped progress field (mission.mjs progressBar) renders as "N/M"; a
// bare value renders as itself; missing → "—". Without this a progressBar object
// stringifies to the literal "[object Object]" (the S6 render bug the visual pass caught).
const fmtBar = (pb) => (pb && typeof pb === 'object' ? `${pb.done ?? '?'}/${pb.total ?? '?'}` : String(pb ?? '—'));

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (r.status === 401) {
    location.href = '/login';
    return null;
  }
  return r.json().catch(() => null);
}

// XO WALL — the fleet overview: one coloured XO tile per ship (attention-ordered via
// rankFleet), each showing health · XO state · crew · open-question count · plan state,
// and a "XO not reported yet" tell (§9.6/§9.7). Click a tile to drill into that ship.
let lastQuestions = { questions: [] };
let drilledShip = null; // instance_id currently drilled into, or null (fleet view)
let wall = new WallModel([]);

// CONTROL panel (S6 Stage 2b) — the arm-to-type send bar, built ONCE per drill-in so the
// input box + arm countdown survive the 2 s poll refresh (re-rendering it would wipe what
// the operator is typing and reset the arm). `armState` is the picker.mjs state machine.
let armState = new ArmState();
let controlBuiltFor = null; // ship id the CONTROL panel is currently built for

// LIVE SHIP terminal (S6.4) — an xterm.js pty for a selected pane, fed over a WebSocket.
// Built once per drill-in (like the CONTROL panel) so it survives the poll refresh; the
// pane selector reconnects it. `Terminal` is the xterm.js global from the <script> tag.
let shipTerm = null;
let shipWs = null;
let shipViewFor = null; // ship id the SHIP terminal is currently built for
let shipPane = null; // pane id currently streamed

// SETTINGS (settings.mjs) — console theme / arm window / read-only / motion, persisted to
// localStorage and applied to the DOM. One model for the whole console.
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
    /* private mode / quota — settings just don't persist */
  }
}
// Apply the console settings to the DOM: theme (a [data-theme] attribute on :root — the
// shared token contract, OP-4 PR-1), reduced-motion, global read-only.
function applySettings() {
  const c = settings.console;
  // Theme is a [data-theme] attribute on :root so the CSS token maps select by value;
  // reduced-motion / read-only stay body classes (they are state, not theme).
  document.documentElement.dataset.theme = THEMES.includes(c.theme) ? c.theme : 'crt';
  document.body.classList.toggle('reduced-motion', !!c.reducedMotion);
  document.body.classList.toggle('read-only', !!c.globalReadOnly);
}

function shipLabel(s) {
  return s.callsign || s.nickname || s.endpoint;
}

function renderFleet(data) {
  const ships = rankFleet(
    (data.ships || []).map((s) => ({ ...s, nickname: shipLabel(s), summaryAgeMs: 0, alerts: [] })),
  );
  document.getElementById('badge').textContent = `${ships.length} ships`;

  // Model each ship as an XO-pane tile (colour + report state), for the wall + Stage-2 nav.
  wall = new WallModel(
    ships.map((s, i) => ({
      shipId: s.instance_id,
      callsign: shipLabel(s),
      paneId: 'XO',
      hasReported: !!s.plan,
      colour: shipColour(s, i),
    })),
  );

  const el = document.getElementById('wall');
  const grid = wallGrid(el.clientWidth || window.innerWidth || 1200, ships.length);
  el.style.gridTemplateColumns = `repeat(${grid.cols}, minmax(0, 1fr))`;
  el.innerHTML = ships
    .map((s, i) => {
      const c = shipColour(s, i);
      const plan = s.plan ? `${esc(s.plan.name || 'NO PLAN LOADED')} · ${esc(s.plan.state || '')}` : 'no summary';
      const rep = s.plan ? '' : '<span class="notrep"> · XO not reported yet</span>';
      return `<div class="tile" data-ship="${esc(s.instance_id || '')}" style="border-left-color:${esc(c.hex)}">
        <b>${esc(textTwin(shipLabel(s), c))}</b>
        <div class="sub">${esc(s.health)} · XO ${esc(s.xo)} · ${s.crew || 0} crew · ? ${s.open_questions || 0}${rep}</div>
        <div class="sub">${plan}</div>
      </div>`;
    })
    .join('');
  for (const t of el.querySelectorAll('.tile')) {
    t.addEventListener('click', () => drillIn(t.dataset.ship));
  }
}

const roleDisplay = (r) => (r === 'controller' ? 'XO' : r === 'worker' ? 'Crew' : r || '');

function paneStatus(p) {
  if (p.paused) return 'paused';
  if (p.user_active) return 'user-active';
  if (p.connected === false) return 'disconnected';
  return p.ready ? 'ready' : 'busy';
}

// DRILL-IN — one ship's XO-bridge-level detail: MISSION (mission.mjs from the full summary),
// CREW (the live per-worker roster: role/label/status/topic/model), and that ship's QUESTIONS.
async function drillIn(id) {
  if (!id) return;
  const ship = await api(`/api/ships/${encodeURIComponent(id)}`);
  if (!ship) return;
  drilledShip = id;
  document.getElementById('fleetview').hidden = true;
  document.getElementById('drillview').hidden = false;
  document.getElementById('drilltitle').textContent = shipLabel(ship);
  document.getElementById('drillsub').textContent =
    `${ship.health || ''} · XO ${ship.xo || ''} · ${ship.login_host || ship.endpoint || ''}`;

  // MISSION
  const m = missionModel(ship.summary, Date.now());
  document.getElementById('drillmission').innerHTML = m.loaded
    ? `<div class="card"><b>MISSION — ${esc(m.planName || '')} · ${esc(m.state)}</b>${m.sha ? ` · ${esc(String(m.sha).slice(0, 8))}` : ''}
        <div class="sub">DoD ${esc(fmtBar(m.dod))} · steps ${esc(fmtBar(m.steps))} · fresh ${esc(m.freshness ?? '—')}</div>
        ${m.llmParagraph ? `<div>${esc(m.llmParagraph)}</div>` : ''}
        ${m.liveStatusDelta ? `<div><i>${esc(m.liveStatusDelta)}</i></div>` : ''}</div>`
    : `<div class="card"><b>MISSION</b> — ${esc(m.notice)}</div>`;

  // CREW (live roster)
  const panes = ship.crew_panes || [];
  const crew =
    panes
      .map(
        (p) =>
          `<div class="crewrow"><b>${esc(p.label || p.id || '')}</b> <span class="role">${esc(roleDisplay(p.role))}</span> · ${esc(paneStatus(p))} · idle ${p.idle_for_secs || 0}s${p.model ? ` · ${esc(p.model)}` : ''}${p.topic ? `<div class="topic">${esc(p.topic)}</div>` : ''}</div>`,
      )
      .join('') || '<div class="crewrow">no crew reported yet</div>';
  document.getElementById('drillcrew').innerHTML = `<h2>CREW (${panes.length})</h2>${crew}`;

  // LIVE SHIP terminal (S6.4). Built once per drill-in; the pane selector reconnects it.
  if (shipViewFor !== id) {
    buildShipView(id, ship);
    shipViewFor = id;
  }

  // LIVE ACTIVITY — the per-worker output tail the console folded from the ship's `out`
  // frames (S6 Stage 2a). Rendered NEWEST-FIRST and capped to a visible tail (the bounded
  // ring is 150 server-side) so it reads live at a glance, not an overwhelming wall.
  const act = activityModel(ship.activity || []);
  const shownAct = act.rows.slice(-VISIBLE_ACTIVITY).reverse();
  const moreAct = act.count > shownAct.length ? ` · showing latest ${shownAct.length}` : '';
  document.getElementById('drillactivity').innerHTML =
    `<h2>ACTIVITY (${act.count})${moreAct}</h2>` +
    (act.count
      ? `<div class="feed">${shownAct
          .map((r) => `<div class="actrow"><span class="actpane">${esc(r.pane)}</span> ${esc(r.text)}</div>`)
          .join('')}</div>`
      : '<div class="feedempty">no activity streamed yet</div>');

  // TRAFFIC LOG — the bus events the console folded from the ship's `bus` frames (the
  // XO-bridge NOSTROMO-LINK equivalent). Bus payloads are UNTRUSTED — activity.mjs formats
  // them defensively and we escape every field before it hits the DOM. Newest-first + capped.
  const traffic = trafficModel(ship.bus || []);
  const shownBus = traffic.rows.slice(-VISIBLE_BUS).reverse();
  const moreBus = traffic.count > shownBus.length ? ` · showing latest ${shownBus.length}` : '';
  document.getElementById('drillbus').innerHTML =
    `<h2>TRAFFIC LOG (${traffic.count})${moreBus}</h2>` +
    (traffic.count
      ? `<div class="feed">${shownBus
          .map(
            (r) =>
              `<div class="busrow"><b>${esc(r.kind)}</b>${r.from ? ` · ${esc(r.from)}${r.to ? `→${esc(r.to)}` : ''}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</div>`,
          )
          .join('')}</div>`
      : '<div class="feedempty">no bus traffic yet</div>');

  // CONTROL — the arm-to-type send bar (S6 Stage 2b). Built ONCE per drill-in so the input
  // + arm survive the 2 s poll refresh; only rebuilt when the drilled ship changes.
  if (controlBuiltFor !== id) {
    armState = new ArmState();
    buildControlPanel(id, ship);
    controlBuiltFor = id;
  }

  // QUESTIONS for this ship (filtered from the last fleet-wide poll).
  const qs = (lastQuestions.questions || []).filter((q) => q.instance_id === id);
  const nowMs = Date.now();
  document.getElementById('drillq').innerHTML =
    `<h2>QUESTIONS (${qs.length})</h2>` +
    (qs
      .map(
        (q) =>
          `<div class="q"><b>${esc(q.id)}</b> · ${esc(q.severity)} · ${esc(ageLabel(q.asked_at, nowMs))} · ${esc(q.question)}</div>`,
      )
      .join('') || '<div class="q">none</div>');
}

// CONTROL panel — the arm-to-type send bar. A VIEW-scope console gets a locked notice; a
// CONTROL/XO console gets a target selector + input + ARM (⌥⏎) + SEND + control keys, all
// gated on a live arm. picker.mjs's ArmState is the source of truth for the arm window,
// arm-drop-on-switch, and the XO second-arm confirm. The server re-checks the scope + XO
// confirm (defense-in-depth) and the ship's control window is the real boundary.
function buildControlPanel(id, ship) {
  const el = document.getElementById('drillcontrol');
  const scope = ship.scope || 'view';
  if (settings.console.globalReadOnly) {
    el.className = 'ctlpanel viewonly';
    el.innerHTML = '🔒 GLOBAL READ-ONLY — control is disabled fleet-wide (SETTINGS).';
    return;
  }
  if (scope === 'view') {
    el.className = 'ctlpanel viewonly';
    el.innerHTML = '🔒 VIEW — this console is paired for VIEW only (no control on this ship).';
    return;
  }
  const panes = ship.crew_panes || [];
  const opts = panes
    .map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)} (${esc(roleDisplay(p.role))})</option>`)
    .join('');
  el.className = 'ctlpanel';
  el.innerHTML =
    `<h2 style="margin:0">CONTROL</h2>` +
    `<select id="ctltarget">${opts}</select>` +
    `<input id="ctltext" placeholder="type to send (⌥⏎ arms, Enter sends)" autocomplete="off" />` +
    `<button id="ctlarm" type="button">🔒 VIEW</button>` +
    `<button id="ctlsend" type="button" disabled>SEND</button>` +
    `<span class="ctlkeys">` +
    `<button class="ctlkey" data-key="enter" type="button" disabled>⏎</button>` +
    `<button class="ctlkey" data-key="esc" type="button" disabled>esc</button>` +
    `<button class="ctlkey" data-key="C-c" type="button" disabled>C-c</button>` +
    `</span>` +
    `<span id="ctlnote"></span>`;

  const targetSel = el.querySelector('#ctltarget');
  const textInp = el.querySelector('#ctltext');
  const armBtn = el.querySelector('#ctlarm');
  const sendBtn = el.querySelector('#ctlsend');
  const note = el.querySelector('#ctlnote');
  const keyBtns = [...el.querySelectorAll('.ctlkey')];

  const paneRole = (paneId) => (panes.find((p) => p.id === paneId) || {}).role;
  const setNote = (msg, isErr) => {
    note.textContent = msg || '';
    note.className = isErr ? 'err' : '';
  };
  const refreshArm = () => {
    const now = Date.now();
    const armed = armState.isArmed(now);
    armBtn.textContent = armState.label(now);
    armBtn.className = armed ? 'armed' : '';
    sendBtn.disabled = !armed;
    for (const b of keyBtns) b.disabled = !armed;
  };
  // Keep the countdown live (and expire the arm) without re-rendering the panel.
  if (window.__ctlTimer) clearInterval(window.__ctlTimer);
  window.__ctlTimer = setInterval(refreshArm, 500);

  armBtn.addEventListener('click', () => {
    armState.arm(Date.now());
    setNote('armed — CONTROL for 5 min');
    refreshArm();
  });
  // Switching target drops the arm (picker.mjs arm-drop-on-switch) — must re-arm.
  targetSel.addEventListener('change', () => {
    const r = armState.dropOnSwitch();
    if (r.armDropped) setNote('target changed — arm dropped, re-arm to send');
    refreshArm();
  });

  async function send(text, pressEnter) {
    const now = Date.now();
    if (!armState.isArmed(now)) {
      setNote('arm first (⌥⏎ or ARM)', true);
      return;
    }
    const paneId = targetSel.value;
    let confirm = false;
    // The XO (controller) pane always needs `confirm:true` server-side. When SETTINGS
    // xoConfirm is ON we gate it behind the second-arm dialog (§9.7); when OFF the operator
    // has pre-authorised, so we still send confirm:true but skip the prompt.
    if (paneRole(paneId) === 'controller') {
      confirm = true;
      if (settings.console.xoConfirm && armState.state !== 'xo') {
        armState.armXo(now);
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
    } else {
      setNote(`refused: ${(res && res.error) || 'send failed'}`, true);
    }
    refreshArm();
  }

  sendBtn.addEventListener('click', () => {
    const t = textInp.value;
    if (t) send(t, true);
  });
  // ⌥⏎ arms; Enter sends the current line.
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
  // Control keys (C-c/esc/enter) — a raw key to the selected pane, same arm gate.
  for (const b of keyBtns) {
    b.addEventListener('click', async () => {
      if (!armState.isArmed(Date.now())) {
        setNote('arm first (⌥⏎ or ARM)', true);
        return;
      }
      const res = await api(`/api/ships/${encodeURIComponent(id)}/control`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ pane_id: targetSel.value, key: b.dataset.key }),
      });
      setNote(res && res.ok ? `sent ${b.dataset.key} to ${targetSel.value}` : `refused: ${(res && res.error) || 'failed'}`, !(res && res.ok));
    });
  }

  refreshArm();
}

// LIVE SHIP terminal — a real xterm.js pty for a selected pane, streamed over a WebSocket
// (snapshot first-frame + live output). A pane selector switches panes; a SCROLLBACK button
// fetches deeper history on demand. Output-only (typing is the CONTROL panel's POST /input).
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
      /* already closing */
    }
    shipWs = null;
  }
  if (shipTerm) {
    try {
      shipTerm.dispose();
    } catch (_) {
      /* already disposed */
    }
    shipTerm = null;
  }
}

function connectShipTerminal(id, paneId, termEl, dotEl) {
  teardownShipTerminal();
  shipPane = paneId;
  termEl.innerHTML = '';
  // eslint-disable-next-line no-undef
  shipTerm = new Terminal({
    fontFamily: '"SF Mono", Menlo, "Roboto Mono", monospace',
    fontSize: 12,
    scrollback: 5000,
    disableStdin: true,
    cursorBlink: false,
    convertEol: false,
    allowProposedApi: true,
  });
  shipTerm.open(termEl);
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/api/ships/${encodeURIComponent(id)}/ws?pane=${encodeURIComponent(paneId)}`;
  dotEl.textContent = '● connecting…';
  const ws = new WebSocket(url);
  shipWs = ws;
  ws.onopen = () => {
    dotEl.textContent = `● live · ${paneId}`;
  };
  ws.onmessage = (ev) => {
    let m;
    try {
      m = JSON.parse(ev.data);
    } catch (_) {
      return;
    }
    if ((m.t === 'snap' || m.t === 'out') && shipTerm) shipTerm.write(b64ToBytes(m.b64));
  };
  ws.onclose = () => {
    if (shipWs === ws) dotEl.textContent = '○ disconnected';
  };
  ws.onerror = () => {
    dotEl.textContent = '○ error';
  };
}

function buildShipView(id, ship) {
  teardownShipTerminal();
  const el = document.getElementById('drillship');
  const panes = ship.crew_panes || [];
  // Default to the XO (controller) pane, else the first.
  const def = (panes.find((p) => p.role === 'controller') || panes[0] || {}).id || '';
  const opts = panes
    .map((p) => `<option value="${esc(p.id)}">${esc(p.label || p.id)} (${esc(roleDisplay(p.role))})</option>`)
    .join('');
  el.innerHTML =
    `<h2>SHIP TERMINAL</h2>` +
    `<div class="shipbar">` +
    (panes.length ? `<select id="shippane">${opts}</select>` : '<span class="feedempty">no panes reported</span>') +
    `<button id="shipscrollbtn" type="button">SCROLLBACK</button>` +
    `<span id="shipdot"></span></div>` +
    `<div id="shipterm"></div>` +
    `<pre id="shipscroll"></pre>`;
  const paneSel = el.querySelector('#shippane');
  const termEl = el.querySelector('#shipterm');
  const dotEl = el.querySelector('#shipdot');
  const scrollBtn = el.querySelector('#shipscrollbtn');
  const scrollEl = el.querySelector('#shipscroll');
  if (!panes.length) {
    dotEl.textContent = '';
    return;
  }
  if (paneSel) paneSel.value = def;
  connectShipTerminal(id, def, termEl, dotEl);
  if (paneSel) {
    paneSel.addEventListener('change', () => {
      scrollEl.style.display = 'none';
      connectShipTerminal(id, paneSel.value, termEl, dotEl);
    });
  }
  // SCROLLBACK-on-demand: fetch deeper history for the current pane, show it above.
  scrollBtn.addEventListener('click', async () => {
    const pane = paneSel ? paneSel.value : def;
    scrollBtn.disabled = true;
    const res = await api(`/api/ships/${encodeURIComponent(id)}/scrollback?pane=${encodeURIComponent(pane)}&lines=500`);
    scrollBtn.disabled = false;
    if (res && res.ok) {
      scrollEl.textContent = res.text || '(no scrollback)';
      scrollEl.style.display = 'block';
    } else {
      scrollEl.textContent = `scrollback unavailable: ${(res && res.error) || 'failed'}`;
      scrollEl.style.display = 'block';
    }
  });
}

// SETTINGS panel — binds to the SettingsModel; every change persists + re-applies.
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

// PHONE (phone.mjs) — set the device class from the viewport so the CSS adapts, and relabel
// the arm button on a phone (long-press semantics). Runs on load + resize.
function applyDevice() {
  const mode = deviceMode(window.innerWidth);
  document.body.dataset.device = mode;
  const arm = document.getElementById('ctlarm');
  if (arm && mode === 'phone' && !arm.classList.contains('armed')) arm.textContent = phoneArmLabel(false);
}

function drillBack() {
  drilledShip = null;
  teardownShipTerminal();
  shipViewFor = null;
  controlBuiltFor = null; // rebuild the CONTROL panel fresh on the next drill-in
  if (window.__ctlTimer) {
    clearInterval(window.__ctlTimer);
    window.__ctlTimer = null;
  }
  document.getElementById('drillview').hidden = true;
  document.getElementById('fleetview').hidden = false;
}
document.getElementById('drillback').addEventListener('click', drillBack);

// One question card (S6 QUESTIONS UX): a plain-English CONTEXT paragraph, the question, and
// either AskUserQuestion-style radio options (preferred #1 badged "recommended") ending in a
// "Something else…" free-text fallback, OR — for a legacy no-options question — today's bare
// free-text box. Every dynamic field is escaped before the DOM.
function questionCardHtml(c) {
  const hdr = `<div class="qhdr"><b>${esc(c.id)}</b> · ${esc(c.severity)} · ${esc(c.ageStr)} · <i>${esc(c.stateLabel)}</i></div>`;
  const ctx = c.context ? `<p class="qcontext">${esc(c.context)}</p>` : '';
  const qtext = `<div class="qtext">${esc(c.question)}</div>`;
  let body;
  if (c.hasOptions) {
    const opts = c.options
      .map(
        (o, i) =>
          `<label class="qopt"><input type="radio" name="opt-${esc(c.id)}" value="${esc(o.key)}"${i === 0 ? ' checked' : ''}/>` +
          `<span class="qoptlabel">${esc(o.label)}${o.recommended ? '<span class="rec">recommended</span>' : ''}</span>` +
          (o.effect ? `<span class="qeff">${esc(o.effect)}</span>` : '') +
          `</label>`,
      )
      .join('');
    body =
      `<div class="qopts">${opts}` +
      `<label class="qopt qelse"><input type="radio" name="opt-${esc(c.id)}" value="__free__"/><span class="qoptlabel">Something else…</span></label>` +
      `<input class="qfree" data-id="${esc(c.id)}" placeholder="your answer" hidden />` +
      `<button data-id="${esc(c.id)}">SEND</button></div>`;
  } else {
    // BACKWARD-COMPAT: no options → today's free-text box (RIPLEY-q1/q2).
    body = `<div class="qopts"><input class="qfree" data-id="${esc(c.id)}" placeholder="answer" /><button data-id="${esc(c.id)}">SEND</button></div>`;
  }
  return `<div class="q" data-id="${esc(c.id)}">${hdr}${ctx}${qtext}${body}</div>`;
}

function renderQuestions(data) {
  lastQuestions = data;
  document.getElementById('qbadge').textContent = data.open_badge ? `(${data.open_badge})` : '';
  const r = renderList(data.questions || [], Date.now());
  const byId = new Map(r.cards.map((c) => [String(c.id), c]));
  document.getElementById('qlist').innerHTML = r.cards.map(questionCardHtml).join('');

  // "Something else…" reveals the free-text box; any option radio hides it again.
  for (const radio of document.querySelectorAll('#qlist input[type="radio"]')) {
    radio.addEventListener('change', () => {
      const card = radio.closest('.q');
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
      const cardEl = b.closest('.q');
      const free = cardEl.querySelector('.qfree');
      let body;
      const checked = cardEl.querySelector('input[type="radio"]:checked');
      if (card && card.hasOptions && checked && checked.value !== '__free__') {
        // A chosen option: send its key + label as the recorded answer text.
        const key = Number(checked.value);
        const opt = card.options.find((o) => Number(o.key) === key);
        body = { text: opt ? opt.label : String(key), option_key: key };
      } else {
        // Free text (the "Something else…" path, or a legacy no-options card).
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

async function poll() {
  const f = await api('/api/fleet');
  if (f) renderFleet(f);
  const q = await api('/api/questions');
  if (q) renderQuestions(q);
  // Keep an open drill-in live (crew/mission/questions refresh on the 2 s cadence).
  if (drilledShip) drillIn(drilledShip);
}

// DOCK: a TWO-STEP button. Paste a Docking Code → button reads VERIFY → click VERIFY to
// decode via DockFlow (assets/dock.mjs → nk1.mjs), which reveals the endpoint (pre-filled
// from the decoded addr:port, EDITABLE for the multi-homed override) + scope hint +
// fingerprint phrase → button flips to DOCK → click DOCK to POST the (possibly-overridden)
// endpoint plus the cred + pin DECODED from the code. Editing the code after verifying
// reverts to VERIFY (a changed code must be re-verified). The operator never types the
// address blind and never the credential; the code + nickname persist until a dock succeeds.
const dock = new DockFlow();
const toHex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
const dockCode = document.getElementById('dockcode');
const dockNick = document.getElementById('docknick');
const dockPreview = document.getElementById('dockpreview');
const dockEndpoint = document.getElementById('dockendpoint');
const dockMeta = document.getElementById('dockmeta');
const dockMsg = document.getElementById('dockmsg');
const dockBtn = document.getElementById('dockbtn');
let dockPhase = 'verify'; // 'verify' → decode; 'dock' → post

function setDockPhase(phase) {
  dockPhase = phase;
  if (phase === 'dock') {
    dockBtn.textContent = 'DOCK';
    dockBtn.disabled = false;
    dockPreview.hidden = false;
  } else {
    dockBtn.textContent = 'VERIFY';
    dockBtn.disabled = dockCode.value.trim() === ''; // enabled the moment a code is present
    dockPreview.hidden = true;
  }
}

// Editing the code after verifying invalidates the preview → back to VERIFY. NOTE: never
// touches the nickname (the persistence bug fix).
dockCode.addEventListener('input', () => {
  if (dockPhase === 'dock') {
    dock.reset();
    dockMsg.textContent = '';
    setDockPhase('verify');
  } else {
    dockBtn.disabled = dockCode.value.trim() === '';
  }
});

document.getElementById('dockform').addEventListener('submit', async (ev) => {
  ev.preventDefault();

  // Step 1 — VERIFY: decode the pasted code, reveal the editable endpoint + scope/phrase.
  if (dockPhase === 'verify') {
    const r = dock.paste(dockCode.value.trim());
    if (r.state === 'preview') {
      dockEndpoint.value = r.preview.endpoint; // pre-filled, editable
      dockMeta.textContent = `scope: ${esc(r.preview.scopeHint)} · ${esc(r.preview.phrase)}`;
      dockMsg.textContent = '';
      setDockPhase('dock'); // nickname + code left intact
    } else {
      dockMsg.textContent = r.error || 'invalid docking code';
      setDockPhase('verify');
    }
    return;
  }

  // Step 2 — DOCK: post the (possibly-overridden) endpoint + cred/pin from the code.
  if (dock.state !== 'preview') {
    setDockPhase('verify');
    return;
  }
  const f = dock.decoded.fields;
  const endpoint = dockEndpoint.value.trim() || f.endpoint; // decoded, operator-overridable
  dock.confirmPair();
  dockBtn.disabled = true;
  const res = await api('/api/dock', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({
      endpoint,
      cred_hex: toHex(f.cred), // credential from the code, never typed
      pin: Array.from(f.pin), // 12-byte pin from the code
      nickname: dockNick.value || null,
    }),
  });
  const ok = res && res.ok;
  dock.onPairResult(ok ? { ok: true } : { ok: false, error: res && res.error });
  if (ok) {
    ev.target.reset(); // ONLY reset on success — clears code + nickname for the next ship
    dock.reset();
    dockMsg.textContent = '';
    setDockPhase('verify');
  } else {
    dockMsg.textContent = dock.error || 'dock failed';
    dockBtn.disabled = false; // DOCK stays clickable to retry
  }
  poll();
});

setDockPhase('verify'); // initial: VERIFY, disabled until a code is pasted

document.getElementById('logout').addEventListener('click', async (ev) => {
  ev.preventDefault();
  await fetch('/logout', { method: 'POST' });
  location.href = '/login';
});

// SETTINGS — the ⚙ header button toggles the panel; the panel binds to the SettingsModel.
buildSettingsPanel();
document.getElementById('settingsbtn').addEventListener('click', () => {
  const v = document.getElementById('settingsview');
  v.hidden = !v.hidden;
});

// Apply persisted settings + the device class up front, and re-apply the device on resize.
applySettings();
applyDevice();
window.addEventListener('resize', applyDevice);

poll();
setInterval(poll, 2000);
