// app.js — the minimal Flag Bridge console shell (S5.3). Reuses the tested pure
// modules (ranking.mjs sort, questions.mjs render) against the daemon's JSON API,
// polling every 2 s. The full FLEET/SHIP/DOCK/QUESTIONS DOM (xterm.js SHIP view,
// arm-to-type, MISSION drawer) builds on this + the S6 modules in a follow-up.

import { rankFleet } from './ranking.mjs';
import { renderList } from './questions.mjs';
import { DockFlow } from './dock.mjs';

const esc = (s) =>
  String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

async function api(url, opts) {
  const r = await fetch(url, opts);
  if (r.status === 401) {
    location.href = '/login';
    return null;
  }
  return r.json().catch(() => null);
}

function renderFleet(data) {
  const ships = (data.ships || []).map((s) => ({
    ...s,
    nickname: s.callsign || s.nickname || s.endpoint,
    summaryAgeMs: 0,
    alerts: [],
  }));
  document.getElementById('badge').textContent = `${ships.length} ships`;
  document.getElementById('ships').innerHTML = rankFleet(ships)
    .map((s) => {
      const plan = s.plan ? `${esc(s.plan.name || 'NO PLAN LOADED')} · ${esc(s.plan.state || '')}` : 'no summary';
      return `<div class="card"><b>${esc(s.nickname)}</b> · ${esc(s.login_host || s.endpoint)} · ${esc(s.health)} · XO ${esc(s.xo)} · ${s.crew || 0} crew · ? ${s.open_questions || 0}<div>${plan}</div></div>`;
    })
    .join('');
}

function renderQuestions(data) {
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
}

// DOCK: paste a Docking Code → decode via DockFlow (assets/dock.mjs → nk1.mjs) → the
// endpoint pre-fills (editable, for the multi-homed override) alongside the scope hint +
// fingerprint phrase → DOCK posts the (possibly-overridden) endpoint plus the cred + pin
// DECODED from the code. The operator never types the address blind, and never the cred.
const dock = new DockFlow();
const toHex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');
const dockCode = document.getElementById('dockcode');
const dockNick = document.getElementById('docknick');
const dockPreview = document.getElementById('dockpreview');
const dockEndpoint = document.getElementById('dockendpoint');
const dockMeta = document.getElementById('dockmeta');
const dockMsg = document.getElementById('dockmsg');
const dockBtn = document.getElementById('dockbtn');

function refreshDock() {
  const code = dockCode.value.trim();
  if (!code) {
    dock.reset();
    dockPreview.hidden = true;
    dockBtn.disabled = true;
    dockMsg.textContent = '';
    return;
  }
  const r = dock.paste(code);
  if (r.state === 'preview') {
    dockEndpoint.value = r.preview.endpoint; // pre-filled from the code, still editable
    dockMeta.textContent = `scope: ${esc(r.preview.scopeHint)} · ${esc(r.preview.phrase)}`;
    dockPreview.hidden = false;
    dockBtn.disabled = false;
    dockMsg.textContent = '';
  } else {
    dockPreview.hidden = true;
    dockBtn.disabled = true;
    dockMsg.textContent = r.error || '';
  }
}
dockCode.addEventListener('input', refreshDock);

document.getElementById('dockform').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  if (dock.state !== 'preview') return;
  const f = dock.decoded.fields;
  const endpoint = (dockEndpoint.value.trim() || f.endpoint); // decoded, operator-overridable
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
    dockCode.value = '';
    dockNick.value = '';
    dockPreview.hidden = true;
    dockMsg.textContent = '';
    dock.reset();
  } else {
    dockMsg.textContent = dock.error || 'dock failed';
    dockBtn.disabled = false;
  }
  poll();
});

document.getElementById('logout').addEventListener('click', async (ev) => {
  ev.preventDefault();
  await fetch('/logout', { method: 'POST' });
  location.href = '/login';
});

poll();
setInterval(poll, 2000);
