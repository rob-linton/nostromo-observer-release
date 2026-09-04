/* NOSTROMO Remote Bridge — console client.
   Mirrors every broker pane via xterm.js (full colour from the raw stream, or
   plain text from the fallback) and injects keystrokes through the bridge.

   Sizing uses xterm FONT SIZE to fit (no CSS transforms) — so text never gets
   clipped, native scrollback scrolls smoothly, and the focus view can scroll
   horizontally. Grid columns are operator-selectable; output can be paused. */

'use strict';

const $ = (id) => document.getElementById(id);
const grid = $('grid');
const switcher = $('switcher');
const focusStage = $('focus-stage');
const focusLabel = $('focus-label');
const focusStat = $('focus-stat');
const cmd = $('cmd');
const led = $('led');
const ledtext = $('ledtext');
const clientsBar = $('clients');
const traffic = $('traffic');
const roster = $('roster');
// Focus view: fit at most this many rows to the stage height at a readable
// font; taller panes (the forced-tall ~200-row terminal) overflow and the stage
// scrolls vertically instead of shrinking the font to an unreadable size.
const FOCUS_TARGET_ROWS = 42;
const busFill = $('bus-fill');
const busRate = $('bus-rate');
const rosterH = $('roster-h');
const railClock = $('rail-clock');

const THEME = {
  background: '#000000', foreground: '#d2f5de', cursor: '#33ff66',
  selectionBackground: '#0c3a1d',
  black: '#0b0f0b', red: '#ff5c5c', green: '#33ff66', yellow: '#ffb000',
  blue: '#5aa6ff', magenta: '#c98bff', cyan: '#38e8ff', white: '#cfe8d8',
  brightBlack: '#3a4a40', brightRed: '#ff8a8a', brightGreen: '#7dffa6',
  brightYellow: '#ffd166', brightBlue: '#93c7ff', brightMagenta: '#e0b6ff',
  brightCyan: '#9af3ff', brightWhite: '#ffffff',
};

const panes = new Map();   // id -> {sum, term, tile, body, wrap, head, chip, lastSeq}
let activeId = null;
let focusMode = false;
let mountedFocusId = null;
let gridCols = 2;          // operator-selectable columns in the laptop grid
let paused = false;
const pauseBuf = new Map(); // id -> [{t,b64,seq}] buffered while paused
let userFont = null;        // focus-view font px; null = auto fit-to-height
let myClientId = null;      // this browser's viewer id (to mark "(you)")
let railShow = true;        // NOSTROMO-LINK rail visible (phone defaults off)
let busEvents = [];         // recent bus events for the TRAFFIC LOG + throughput
const phone = window.matchMedia('(max-width: 900px)');

const el = (tag, cls) => { const e = document.createElement(tag); if (cls) e.className = cls; return e; };
const clamp = (v, a, b) => Math.max(a, Math.min(b, v));
const isPhone = () => phone.matches;
const effectiveFocus = () => isPhone() || focusMode;
const b64ToBytes = (b64) => Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
// Controller first, then workers by label.
const rank = (r) => (r === 'controller' ? 0 : 1);
const sortedPanes = () => [...panes.values()].sort(
  (a, b) => rank(a.sum.role) - rank(b.sum.role) || (a.sum.label || '').localeCompare(b.sum.label || ''));
const sortedIds = () => sortedPanes().map((p) => p.sum.id);
const setText = (e, t) => { if (e && e.textContent !== t) e.textContent = t; };
const setCls = (e, c) => { if (e && e.className !== c) e.className = c; };
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

// ---- terminals / panes ------------------------------------------------

function makeTerm(sum) {
  return new Terminal({
    cols: Math.max(sum.cols || 80, 2),
    rows: Math.max(sum.rows || 24, 2),
    fontFamily: '"SF Mono", Menlo, "Roboto Mono", monospace',
    fontSize: 12,
    lineHeight: 1.0,
    theme: THEME,
    scrollback: 5000,
    disableStdin: true,
    cursorBlink: false,
    allowProposedApi: true,
    convertEol: false,
  });
}

function ensurePane(sum) {
  let p = panes.get(sum.id);
  if (!p) {
    const term = makeTerm(sum);
    const tile = el('div', 'tile');
    const head = el('div', 'tile-head');
    head.innerHTML = '<span class="sdot"></span><span class="label"></span>' +
      '<span class="role"></span><span class="stat"></span>' +
      '<span class="zoom" title="zoom">⛶</span>';
    const body = el('div', 'tile-body');
    const wrap = el('div', 'term-wrap');
    body.appendChild(wrap);
    tile.appendChild(head);
    tile.appendChild(body);
    // Click a tile to SELECT it (the dock controls below then target it, while
    // the whole grid stays visible); the zoom button enlarges it to focus.
    tile.addEventListener('click', () => setActive(sum.id));
    head.querySelector('.zoom').addEventListener('click', (e) => { e.stopPropagation(); focusPane(sum.id); });
    grid.appendChild(tile);
    term.open(wrap);
    // Read-only mirror: stop xterm's hidden textarea from ever opening the iOS
    // keyboard / a text editor (it has no input role here — disableStdin is on).
    const ta = wrap.querySelector('.xterm-helper-textarea');
    if (ta) { ta.readOnly = true; ta.setAttribute('inputmode', 'none'); ta.setAttribute('aria-hidden', 'true'); ta.tabIndex = -1; }

    const chip = el('div', 'chip');
    chip.innerHTML = '<span class="sdot"></span><span class="ctext"></span>';
    chip.addEventListener('click', () => setActive(sum.id));
    switcher.appendChild(chip);

    p = { sum, term, tile, body, wrap, head, chip, lastSeq: 0 };
    panes.set(sum.id, p);
    setTimeout(scheduleLayout, 60);
  }
  p.sum = sum;
  if (p.term.cols !== sum.cols || p.term.rows !== sum.rows) {
    if (sum.cols >= 2 && sum.rows >= 2) { p.term.resize(sum.cols, sum.rows); scheduleLayout(); }
  }
  updateChrome(p);
  return p;
}

function removePane(id) {
  const p = panes.get(id);
  if (!p) return;
  if (mountedFocusId === id) mountedFocusId = null;
  pauseBuf.delete(id);
  try { p.term.dispose(); } catch (_) {}
  p.tile.remove();
  p.chip.remove();
  panes.delete(id);
}

function statusOf(s) {
  if (!s.connected) return ['offline', 'OFFLINE'];
  if (s.user_active) return ['user', 'OPERATOR'];
  if (s.paused) return ['paused', 'PAUSED'];
  // Phase D: a headless worker's state comes from the event stream, not the pty.
  if (s.headless && s.headless_state) {
    switch (s.headless_state) {
      case 'working': return ['working', 'WORKING'];
      case 'error':   return ['error', 'ERROR'];
      case 'starting':return ['ready', 'STARTING'];
      case 'idle':    return ['ready', `idle ${s.idle_for_secs}s`];
    }
  }
  if (s.ready) return ['ready', `idle ${s.idle_for_secs}s`];
  return ['ready', 'BUSY'];
}

function updateChrome(p) {
  const s = p.sum;
  const [cls, txt] = statusOf(s);
  const label = s.label || s.id.slice(0, 6);
  setCls(p.head.querySelector('.sdot'), 'sdot ' + cls);
  setText(p.head.querySelector('.label'), label);
  const role = p.head.querySelector('.role');
  // Display rename (S1.2): XO / CREW. The wire value s.role stays controller/worker
  // and drives the CSS class below unchanged.
  setText(role, s.role === 'controller' ? 'XO' : 'CREW');
  setCls(role, 'role ' + s.role);
  setText(p.head.querySelector('.stat'), txt);
  setCls(p.chip.querySelector('.sdot'), 'sdot ' + cls);
  setText(p.chip.querySelector('.ctext'), label);
  if (activeId === p.sum.id) updateFocusHead();
}

// ---- incoming data ----------------------------------------------------

// Phase D: a headless (stream-json) worker's /output carries NDJSON events, not
// terminal bytes. Render each event as a compact coloured transcript line (mirrors
// the broker's render_transcript) instead of feeding raw JSON to xterm.
function ndjEventToLines(v) {
  const t = v.type;
  if (t === 'system' && v.subtype === 'init') {
    const sid = String(v.session_id || '').slice(0, 12);
    return `\x1b[2m[init] session=${sid} model=${v.model || '?'}\x1b[0m\r\n`;
  }
  if (t === 'assistant') {
    let c = v.message && v.message.content, text = '', tools = [];
    if (typeof c === 'string') text = c;
    else if (Array.isArray(c)) for (const b of c) {
      if (b && b.type === 'text' && typeof b.text === 'string') text += b.text;
      if (b && b.type === 'tool_use' && b.name) tools.push(b.name);
    }
    let out = '';
    if (text.trim()) out += `\x1b[38;5;79m▸ ${text.trim()}\x1b[0m\r\n`;
    for (const tn of tools) out += `\x1b[2m  ⚙ ${tn}\x1b[0m\r\n`;
    return out;
  }
  if (t === 'user') return `\x1b[2m  ↳ tool_result\x1b[0m\r\n`;
  if (t === 'result') {
    const ok = v.is_error ? '\x1b[31mERROR\x1b[0m' : '\x1b[32mok\x1b[0m';
    const cost = (typeof v.total_cost_usd === 'number' ? v.total_cost_usd : 0).toFixed(4);
    const tail = v.result ? ' — ' + String(v.result).slice(0, 80) : '';
    return `[result] ${ok} $${cost}${tail}\r\n`;
  }
  return ''; // stream_event / rate_limit_event / other → transcript noise, skip
}
function writeHeadless(p, bytes) {
  // A PER-PANE streaming decoder — a shared one would splice a multi-byte UTF-8
  // char that straddles a frame boundary on one pane into another pane's stream.
  if (!p.dec) p.dec = new TextDecoder();
  p.ndjBuf = (p.ndjBuf || '') + p.dec.decode(bytes, { stream: true });
  let idx;
  while ((idx = p.ndjBuf.indexOf('\n')) >= 0) {
    const line = p.ndjBuf.slice(0, idx).trim();
    p.ndjBuf = p.ndjBuf.slice(idx + 1);
    if (!line) continue;
    let v; try { v = JSON.parse(line); } catch (_) { continue; }
    const out = ndjEventToLines(v);
    if (out) p.term.write(out);
  }
}

function applySnap(id, b64, seq) {
  const p = panes.get(id);
  if (!p) return;
  p.term.reset();
  if (p.sum.headless) { p.ndjBuf = ''; p.dec = null; writeHeadless(p, b64ToBytes(b64)); }
  else p.term.write(b64ToBytes(b64));
  p.lastSeq = seq || 0;
}
function applyOut(id, b64, seq) {
  const p = panes.get(id);
  if (!p) return;
  if (seq != null && p.lastSeq != null && seq <= p.lastSeq) return;
  if (p.sum.headless) writeHeadless(p, b64ToBytes(b64));
  else p.term.write(b64ToBytes(b64));
  if (seq != null) p.lastSeq = seq;
}

// When paused, buffer frames instead of writing (a snap collapses the buffer),
// so the displayed screen freezes and history can be read without it scrolling.
function onFrame(id, t, b64, seq) {
  if (paused) {
    let buf = pauseBuf.get(id) || [];
    if (t === 'snap') buf = [{ t, b64, seq }]; else buf.push({ t, b64, seq });
    pauseBuf.set(id, buf);
    updatePauseBadge();
    return;
  }
  if (t === 'snap') applySnap(id, b64, seq); else applyOut(id, b64, seq);
}

function renderRoster(list, broker) {
  // Only LIVE panes belong on the bus: a dead/disconnected session (a killed
  // term lingering in the broker's reconnect window) is dropped so it doesn't
  // show as a ghost OFFLINE tile. It reappears the instant it reconnects.
  list = (list || []).filter((s) => s.connected);
  let structureChanged = false;
  const seen = new Set();
  for (const sum of list) {
    seen.add(sum.id);
    if (!panes.has(sum.id)) structureChanged = true;
    ensurePane(sum);
  }
  for (const id of [...panes.keys()]) if (!seen.has(id)) { removePane(id); structureChanged = true; }
  // Order controller-first in both the grid and the switcher (write only on change).
  sortedPanes().forEach((p, i) => {
    const o = String(i);
    if (p.tile.style.order !== o) { p.tile.style.order = o; p.chip.style.order = o; }
  });
  // Default the active/focused pane to the controller (first sorted).
  if (!activeId || !panes.has(activeId)) { activeId = sortedIds()[0] || null; structureChanged = true; }
  if (broker === 'offline') { led.classList.add('off'); setText(ledtext, 'BROKER DOWN'); }
  else if (broker === 'online') { led.classList.remove('off'); setText(ledtext, 'ONLINE'); }
  renderRailRoster(list); // rail ROSTER updates every tick (separate from terminal layout)
  // CRITICAL: only re-mount / re-layout when the pane SET changed. A routine
  // 1 Hz status tick must NOT run layout — that DOM write interrupts the
  // in-progress touch scroll and is what made scrolling janky on both axes.
  if (structureChanged) applyView();
}

function onMsg(m) {
  if (m.t === 'roster') renderRoster(m.panes, m.broker);
  else if (m.t === 'snap') onFrame(m.id, 'snap', m.b64, m.seq);
  else if (m.t === 'out') onFrame(m.id, 'out', m.b64, m.seq);
  else if (m.t === 'whoami') { myClientId = m.id; }
  else if (m.t === 'clients') renderClients(m.clients);
  else if (m.t === 'bus') addTraffic(m.ev);
  else if (m.t === 'bus_snapshot') renderTrafficSnapshot(m.events);
}

// ---- NOSTROMO-LINK rail: traffic log + roster + bus throughput ---------

function fmtTs(ms) { const d = ms ? new Date(ms) : new Date(); return d.toTimeString().slice(0, 8); }
function trafficRow(ev) {
  const div = el('div', 'tlog');
  div.innerHTML =
    `<div class="thead"><span class="tts">${fmtTs(ev.ts_ms)}</span> ${esc(ev.from || '?')} ` +
    `<span class="tkind">${esc(ev.kind || '')}</span> <span class="tok">[OK]</span></div>` +
    `<div class="tpay">${esc(ev.payload || '')}</div>`;
  return div;
}
function addTraffic(ev) {
  if (!ev) return;
  busEvents.push(ev);
  if (busEvents.length > 300) busEvents.shift();
  traffic.insertBefore(trafficRow(ev), traffic.firstChild); // newest on top
  while (traffic.children.length > 60) traffic.removeChild(traffic.lastChild);
  updateBusMeter();
}
function renderTrafficSnapshot(events) {
  busEvents = (events || []).slice(-300);
  traffic.innerHTML = '';
  for (const ev of (events || [])) traffic.insertBefore(trafficRow(ev), traffic.firstChild);
  while (traffic.children.length > 60) traffic.removeChild(traffic.lastChild);
  updateBusMeter();
}
function updateBusMeter() {
  const since = Date.now() - 3600000;
  const n = busEvents.filter((e) => (e.ts_ms || 0) >= since).length;
  setText(busRate, n + '/h');
  busFill.style.width = (Math.min(n / 10, 1) * 100) + '%';
}
function idleStr(s) {
  if (s >= 3600) return Math.floor(s / 3600) + 'h';
  if (s >= 60) return Math.floor(s / 60) + 'm';
  return s + 's';
}
function renderRailRoster(list) {
  if (!list) return;
  setText(rosterH, `ROSTER · ${list.length} NODE${list.length === 1 ? '' : 'S'}`);
  const sorted = [...list].sort(
    (a, b) => rank(a.role) - rank(b.role) || (a.label || '').localeCompare(b.label || ''));
  let html = '';
  for (const s of sorted) {
    const cls = statusOf(s)[0];
    const stat = !s.connected ? 'OFFLINE' : (s.user_active ? 'OPERATOR' : (s.paused ? 'PAUSED' : (s.ready ? 'RDY' : 'BUSY')));
    html += `<div class="rnode"><span class="sdot ${cls}"></span>` +
      `<span class="rname ${esc(s.role)}">${esc(s.label || s.id.slice(0, 6))}</span>` +
      `<span class="rstat">${stat} ${idleStr(s.idle_for_secs || 0)}</span>` +
      `<span class="rack">ack#${s.ack || 0}</span></div>`;
  }
  roster.innerHTML = html;
}
function applyRail() { $('app').classList.toggle('rail-show', railShow); scheduleLayout(); }

// Yellow boxes at the top — every connected viewer, grouped by IP, so it's
// obvious who is watching the bridge. The current browser is marked "(you)".
function renderClients(list) {
  if (!list || !list.length) { clientsBar.innerHTML = ''; return; }
  const groups = new Map();
  for (const c of list) {
    const g = groups.get(c.ip) || { ip: c.ip, n: 0, you: false };
    g.n += 1;
    if (c.id === myClientId) g.you = true;
    groups.set(c.ip, g);
  }
  let html = '<span class="lbl">VIEWERS</span>';
  for (const g of groups.values()) {
    const cnt = g.n > 1 ? ` <span class="cnt">&times;${g.n}</span>` : '';
    const you = g.you ? ' <span class="cnt">(you)</span>' : '';
    html += `<span class="client-box${g.you ? ' you' : ''}">${esc(g.ip)}${cnt}${you}</span>`;
  }
  clientsBar.innerHTML = html;
}

// ---- pause ------------------------------------------------------------

function setPaused(p) {
  paused = p;
  if (!p) {
    for (const [id, buf] of pauseBuf) for (const f of buf) onFrameApply(id, f);
    pauseBuf.clear();
    const ap = panes.get(activeId); if (ap) try { ap.term.scrollToBottom(); } catch (_) {}
  }
  updatePauseUI();
}
function onFrameApply(id, f) { if (f.t === 'snap') applySnap(id, f.b64, f.seq); else applyOut(id, f.b64, f.seq); }
function updatePauseUI() {
  const btn = $('pause');
  btn.classList.toggle('on', paused);
  btn.firstChild.textContent = paused ? '▶ LIVE ' : '⏸ PAUSE ';
  updatePauseBadge();
}
function updatePauseBadge() {
  let n = 0; for (const b of pauseBuf.values()) n += b.length;
  $('pausebadge').textContent = paused && n ? `+${n}` : '';
}

// ---- view / layout ----------------------------------------------------

function focusPane(id) { activeId = id; focusMode = true; userFont = null; applyView(); scheduleFocusToLive(); }
function backToGrid() { focusMode = false; applyView(); }
function setActive(id) {
  activeId = id; userFont = null; applyView();
  const p = panes.get(id);
  if (p) try { p.term.refresh(0, p.term.rows - 1); } catch (_) {}
  scheduleFocusToLive();
}
// After a focus (re)layout settles, pin the view to the bottom (live) so a
// tall pane opens on the input/latest, not the banner at the top.
function scheduleFocusToLive() {
  requestAnimationFrame(() => requestAnimationFrame(() => { try { focusToLive(); } catch (_) {} }));
}
function nextPane() { cyclePane(1); }
function prevPane() { cyclePane(-1); }
function cyclePane(dir) {
  const ids = sortedIds();
  if (!ids.length) return;
  let i = ids.indexOf(activeId);
  i = (i + dir + ids.length) % ids.length;
  setActive(ids[i]);
}

// Phase D: a headless worker takes a stdin TURN, not pty keystrokes. When one is
// the selected pane, hide the pty-only keys (via #app.hl-active) and reword the
// input box; the text box (a turn) + Ctrl-C (SIGINT) stay usable.
function updateInputMode() {
  const p = activeId ? panes.get(activeId) : null;
  const hl = !!(p && p.sum && p.sum.headless);
  $('app').classList.toggle('hl-active', hl);
  cmd.placeholder = hl
    ? 'send a turn to the selected crew station…  (Send = a new turn)'
    : 'type to inject into the selected pane…  (Send = Enter)';
}

function applyView() {
  const foc = effectiveFocus();
  $('app').classList.toggle('focus', foc);
  $('app').classList.toggle('docked', !!activeId); // a pane is selected → show dock
  updateInputMode();
  updateActiveTile();
  if (foc) {
    if (mountedFocusId && mountedFocusId !== activeId) {
      const op = panes.get(mountedFocusId);
      if (op) op.body.appendChild(op.wrap);
      mountedFocusId = null;
    }
    const p = panes.get(activeId);
    if (p && mountedFocusId !== activeId) { focusStage.appendChild(p.wrap); mountedFocusId = activeId; }
    updateFocusHead();
  } else if (mountedFocusId) {
    const op = panes.get(mountedFocusId);
    if (op) op.body.appendChild(op.wrap);
    mountedFocusId = null;
  }
  updateSwitcherActive();
  scheduleLayout();
}

function updateFocusHead() {
  const p = panes.get(activeId);
  if (!p) return;
  setText(focusLabel, p.sum.label || '—');
  setText(focusStat, statusOf(p.sum)[1]);
}
function updateSwitcherActive() {
  for (const [id, p] of panes) p.chip.classList.toggle('active', id === activeId);
}
function updateActiveTile() {
  for (const [id, p] of panes) p.tile.classList.toggle('active', id === activeId);
}

// Layout scheduling with a BOUNDED retry budget so a font-fit that can't settle
// (e.g. sub-pixel rounding oscillation) can never become a perpetual timer
// (battery rule). External triggers refill the budget; internal re-measures spend it.
let layoutScheduled = false;
let layoutBudget = 0;
function scheduleLayout() {
  layoutBudget = 8;
  if (layoutScheduled) return;
  layoutScheduled = true;
  requestAnimationFrame(() => { layoutScheduled = false; layoutAll(); });
}
function retryLayout() {
  if (layoutBudget <= 0 || layoutScheduled) return;
  layoutBudget--;
  layoutScheduled = true;
  setTimeout(() => { layoutScheduled = false; layoutAll(); }, 50);
}

function layoutAll() {
  if (effectiveFocus()) {
    const p = panes.get(activeId);
    if (p) layoutFocus(p);
  } else {
    layoutGrid();
  }
}

// Grid: fit each terminal to its column width by FONT SIZE (no transform, no
// clipping). Column count is operator-selected; tiles shrink text, not content.
function layoutGrid() {
  // Fixed grid rows so tiles stay a normal size (e.g. 6 fit); each tall
  // terminal scrolls INSIDE its own tile-body rather than growing the tile.
  const numRows = Math.max(1, Math.ceil(panes.size / gridCols));
  grid.style.gridTemplateColumns = `repeat(${gridCols}, minmax(0, 1fr))`;
  grid.style.gridTemplateRows = `repeat(${numRows}, minmax(0, 1fr))`;
  let retry = false;
  for (const p of panes.values()) {
    const elem = p.term.element;
    if (!elem) { retry = true; continue; }
    elem.style.transform = '';
    p.wrap.style.width = ''; p.wrap.style.height = '';
    const availW = p.body.clientWidth;
    const renderedW = elem.offsetWidth;
    if (!availW || !renderedW) { retry = true; continue; }
    const cur = p.term.options.fontSize;
    const fs = clamp(Math.round(cur * availW / renderedW), 4, 16);
    if (fs !== cur) { p.term.options.fontSize = fs; retry = true; }
    else {
      // Font settled: give the wrap the terminal's true height so the
      // tile-body scroll extent is correct, then pin to the bottom (live).
      p.wrap.style.height = elem.offsetHeight + 'px';
      try { p.body.scrollTop = p.body.scrollHeight; } catch (_) {}
    }
  }
  if (retry) retryLayout();
}

// Focus: fit terminal HEIGHT to the stage (readable rows), let width overflow →
// the stage scrolls horizontally. A−/A+/FIT override the font; ⤓ jumps to live.
function layoutFocus(p) {
  const elem = p.term.element;
  if (!elem) { retryLayout(); return; }
  elem.style.transform = '';
  let fs = userFont;
  if (fs == null) {
    // Fill the screen HEIGHT — the terminal's rows span the full stage height at
    // a readable font; the wide line scrolls horizontally. (A+/A−/FIT W override.)
    const cur = p.term.options.fontSize;
    const availH = focusStage.clientHeight;
    const renderedH = elem.offsetHeight;
    if (!availH || !renderedH) { retryLayout(); return; }
    const rows = p.term.rows || 24;
    const visRows = Math.min(rows, FOCUS_TARGET_ROWS);
    fs = clamp(Math.round(cur * availH / renderedH * rows / visRows), 7, 28);
  }
  if (p.term.options.fontSize !== fs) { p.term.options.fontSize = fs; retryLayout(); return; }
  // Give the wrapper a DEFINITE size matching the terminal so the scroll extent
  // is correct in BOTH directions. xterm's text lives in a position:absolute
  // `.xterm-screen`, so `.xterm`.offsetWidth reports only the CONTAINER width —
  // measure the screen itself to get the true line width (else you can scroll
  // right into the overflow but get stuck there, unable to return left).
  const screen = elem.querySelector('.xterm-screen');
  const w = ((screen && screen.offsetWidth) || elem.offsetWidth) + 'px';
  const h = elem.offsetHeight + 'px';
  if (p.wrap.style.width !== w) p.wrap.style.width = w;
  if (p.wrap.style.height !== h) p.wrap.style.height = h;
}

function zoomFocus(d) {
  const p = panes.get(activeId); if (!p) return;
  userFont = clamp((userFont != null ? userFont : p.term.options.fontSize) + d, 5, 30);
  scheduleLayout();
}
function fitFocusWidth() {
  const p = panes.get(activeId); if (!p) return;
  const cur = p.term.options.fontSize;
  const renderedW = p.term.element.offsetWidth;
  if (!renderedW) return;
  userFont = clamp(Math.floor(cur * focusStage.clientWidth / renderedW), 5, 30);
  scheduleLayout();
}
function focusToLive() {
  const p = panes.get(activeId); if (!p) return;
  try { p.term.scrollToBottom(); } catch (_) {}
  focusStage.scrollTop = focusStage.scrollHeight;
}

function setGridCols(n) {
  gridCols = clamp(n, 1, 4);
  for (const b of document.querySelectorAll('#cols-ctl button'))
    b.classList.toggle('on', Number(b.dataset.cols) === gridCols);
  if (!effectiveFocus()) scheduleLayout();
}

// ---- input ------------------------------------------------------------

function api(path, body) {
  return fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then((r) => { if (r.status === 401) location.href = '/login'; return r; })
    .catch(() => {});
}
function sendInput(text, pressEnter) { if (activeId) api(`/api/panes/${activeId}/input`, { text, press_enter: pressEnter }); }
function sendControl(key) { if (activeId) api(`/api/panes/${activeId}/control`, { key }); }
function doSend() { const t = cmd.value; cmd.value = ''; sendInput(t, true); }

// ---- websocket --------------------------------------------------------

let ws = null;
let backoff = 500;
function setLed(on) {
  led.classList.toggle('off', !on);
  ledtext.textContent = on ? 'ONLINE' : 'LINK LOST';
}
function connect() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => { backoff = 500; setLed(true); };
  ws.onmessage = (e) => { try { onMsg(JSON.parse(e.data)); } catch (_) {} };
  ws.onclose = () => { setLed(false); afterClose(); };
  ws.onerror = () => { try { ws.close(); } catch (_) {} };
}
function afterClose() {
  fetch('/api/panes').then((r) => {
    if (r.status === 401) { location.href = '/login'; return; }
    reconnect();
  }).catch(reconnect);
}
function reconnect() { setTimeout(connect, backoff); backoff = Math.min(backoff * 2, 15000); }

// ---- wiring -----------------------------------------------------------

cmd.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); doSend(); } });
$('send').addEventListener('click', doSend);
$('back').addEventListener('click', backToGrid);
$('logout').addEventListener('click', () => {
  fetch('/logout', { method: 'POST' }).finally(() => { location.href = '/login'; });
});
$('pause').addEventListener('click', () => setPaused(!paused));
$('zoomout').addEventListener('click', () => zoomFocus(-1));
$('zoomin').addEventListener('click', () => zoomFocus(1));
$('fitw').addEventListener('click', fitFocusWidth);
$('tobottom').addEventListener('click', focusToLive);
$('rail-toggle').addEventListener('click', () => { railShow = !railShow; applyRail(); });
$('rail-close').addEventListener('click', () => { railShow = false; applyRail(); });
for (const b of document.querySelectorAll('#cols-ctl button'))
  b.addEventListener('click', () => setGridCols(Number(b.dataset.cols)));
function tickClock() { setText(railClock, new Date().toTimeString().slice(0, 8)); }
setInterval(tickClock, 1000);

document.querySelectorAll('.key[data-ctl]').forEach((b) =>
  b.addEventListener('click', () => sendControl(b.dataset.ctl)));
const SEQ = { tab: '\t', up: '\x1b[A', down: '\x1b[B' };
document.querySelectorAll('.key[data-seq]').forEach((b) =>
  b.addEventListener('click', () => { const s = SEQ[b.dataset.seq]; if (s != null) sendInput(s, false); }));
// Single-keystroke picks for surveys/pickers — one raw char, NO Enter, so Claude
// sees a real keypress rather than a pasted line that lands in the prompt.
document.querySelectorAll('.qk[data-char]').forEach((b) =>
  b.addEventListener('click', () => sendInput(b.dataset.char, false)));

window.addEventListener('resize', scheduleLayout);
window.addEventListener('orientationchange', () => { userFont = null; setTimeout(scheduleLayout, 200); });
phone.addEventListener('change', () => { railShow = !isPhone(); applyRail(); applyView(); });

setLed(false);
setGridCols(2);
updatePauseUI();
railShow = !isPhone();   // rail docked on the Mac, hidden (overlay) on iOS
applyRail();
tickClock();
applyView();
connect();
