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

  // LIVE ACTIVITY — the per-worker output tail the console folded from the ship's `out`
  // frames (S6 Stage 2a). Newest at the bottom; auto-scroll to it so the feed reads live.
  const act = activityModel(ship.activity || []);
  const actEl = document.getElementById('drillactivity');
  actEl.innerHTML =
    `<h2>ACTIVITY (${act.count})</h2>` +
    (act.count
      ? `<div class="feed">${act.rows
          .map((r) => `<div class="actrow"><span class="actpane">${esc(r.pane)}</span> ${esc(r.text)}</div>`)
          .join('')}</div>`
      : '<div class="feedempty">no activity streamed yet</div>');
  const feed = actEl.querySelector('.feed');
  if (feed) feed.scrollTop = feed.scrollHeight;

  // TRAFFIC LOG — the bus events the console folded from the ship's `bus` frames (the
  // XO-bridge NOSTROMO-LINK equivalent). Bus payloads are UNTRUSTED — activity.mjs formats
  // them defensively and we escape every field before it hits the DOM.
  const traffic = trafficModel(ship.bus || []);
  document.getElementById('drillbus').innerHTML =
    `<h2>TRAFFIC LOG (${traffic.count})</h2>` +
    (traffic.count
      ? `<div class="feed">${traffic.rows
          .map(
            (r) =>
              `<div class="busrow"><b>${esc(r.kind)}</b>${r.from ? ` · ${esc(r.from)}${r.to ? `→${esc(r.to)}` : ''}` : ''}${r.summary ? ` · ${esc(r.summary)}` : ''}</div>`,
          )
          .join('')}</div>`
      : '<div class="feedempty">no bus traffic yet</div>');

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

function drillBack() {
  drilledShip = null;
  document.getElementById('drillview').hidden = true;
  document.getElementById('fleetview').hidden = false;
}
document.getElementById('drillback').addEventListener('click', drillBack);

function renderQuestions(data) {
  lastQuestions = data;
  document.getElementById('qbadge').textContent = data.open_badge ? `(${data.open_badge})` : '';
  const r = renderList(data.questions || [], Date.now());
  document.getElementById('qlist').innerHTML = r.cards
    .map(
      (c) =>
        `<div class="q"><b>${esc(c.id)}</b> · ${esc(c.severity)} · ${esc(c.ageStr)} · <i>${esc(c.stateLabel)}</i><div>${esc(c.question)}</div><input data-id="${esc(c.id)}" placeholder="answer" /><button data-id="${esc(c.id)}">SEND</button></div>`,
    )
    .join('');
  for (const b of document.querySelectorAll('#qlist button')) {
    b.addEventListener('click', async () => {
      const id = b.dataset.id;
      const inp = document.querySelector(`#qlist input[data-id="${CSS.escape(id)}"]`);
      await api(`/api/questions/${encodeURIComponent(id)}/answer`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ text: inp.value }),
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

poll();
setInterval(poll, 2000);
