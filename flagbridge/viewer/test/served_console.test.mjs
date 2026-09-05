// node --test: the served console mounts the S6 fleet-management UX (XO WALL + per-ship
// drill-in), wiring the built modules (wall.mjs, colours.mjs, mission.mjs) into
// index.html/app.js. Guards the "built + unit-tested but never injected into the serve
// path" defect (the old page rendered only a flat #ships card list).

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');
const html = read('index.html');
const app = read('assets/app.js');

test('index.html mounts the XO WALL + a per-ship drill-in (not a flat card list)', () => {
  assert.ok(/id="wall"/.test(html), 'the XO WALL container is mounted');
  assert.ok(/id="fleetview"/.test(html) && /id="drillview"/.test(html), 'fleet + drill-in views exist');
  assert.ok(/id="drillmission"/.test(html) && /id="drillcrew"/.test(html) && /id="drillq"/.test(html), 'the drill-in has mission + crew + questions regions');
  assert.ok(/id="drillback"/.test(html), 'a back-to-fleet control exists');
  assert.ok(!/id="ships"/.test(html), 'the old flat #ships list is gone');
});

test('index.html mounts the LIVE ACTIVITY + TRAFFIC LOG feed regions (S6 Stage 2a)', () => {
  assert.ok(/id="drillactivity"/.test(html), 'the drill-in has a LIVE ACTIVITY region');
  assert.ok(/id="drillbus"/.test(html), 'the drill-in has a TRAFFIC LOG region');
  assert.ok(/\.feed\s*\{/.test(html), 'the feed has a scroll style');
});

test('app.js imports + mounts wall.mjs / colours.mjs / mission.mjs and drills in via /api/ships/', () => {
  assert.ok(/from '\.\/wall\.mjs'/.test(app), 'app.js imports wall.mjs');
  assert.ok(/from '\.\/colours\.mjs'/.test(app), 'app.js imports colours.mjs');
  assert.ok(/from '\.\/mission\.mjs'/.test(app), 'app.js imports mission.mjs');
  assert.ok(/new WallModel\(/.test(app), 'app.js builds the WallModel');
  assert.ok(/wallGrid\(/.test(app), 'app.js lays the wall out with wallGrid');
  assert.ok(/shipColour\(/.test(app), 'app.js colours the tiles per ship');
  assert.ok(/missionModel\(/.test(app), 'app.js renders the MISSION via missionModel');
  assert.ok(/\/api\/ships\//.test(app), 'the drill-in fetches per-ship detail from /api/ships/:id');
  assert.ok(/function drillIn/.test(app) && /crew_panes/.test(app), 'the drill-in renders the ship crew roster');
});

test('the MISSION render formats DoD/steps as N/M, never a raw {done,total} object', () => {
  // A {done,total} progress object must render via fmtBar (→ "N/M"), NOT be stringified
  // raw (which prints the literal "[object Object]" the visual pass caught).
  assert.ok(/const fmtBar =/.test(app), 'app.js defines the fmtBar formatter');
  assert.ok(/DoD \$\{esc\(fmtBar\(m\.dod\)\)\}/.test(app), 'DoD is rendered via fmtBar(m.dod)');
  assert.ok(/steps \$\{esc\(fmtBar\(m\.steps\)\)\}/.test(app), 'steps is rendered via fmtBar(m.steps)');
  assert.ok(!/DoD \$\{esc\(m\.dod\)\}/.test(app), 'the raw m.dod stringify (the bug) is gone');
  assert.ok(!/steps \$\{esc\(m\.steps\)\}/.test(app), 'the raw m.steps stringify (the bug) is gone');
  // fmtBar reads .done/.total and falls back to "—" for a missing value.
  assert.ok(/pb\.done.*pb\.total/.test(app), 'fmtBar formats done/total');
});

test('question age renders through the robust ageLabel guard (no "20701 d")', () => {
  assert.ok(/import \{[^}]*\bageLabel\b[^}]*\} from '\.\/questions\.mjs'/.test(app), 'app.js imports ageLabel');
  assert.ok(/ageLabel\(q\.asked_at/.test(app), 'the drill-in question age is guarded via ageLabel');
});

test('the QUESTIONS panel renders context + multiple-choice options + free-text fallback (S6 UX)', () => {
  assert.ok(/function questionCardHtml/.test(app), 'app.js builds the rich question card');
  // Context paragraph above the question.
  assert.ok(/c\.context/.test(app) && /class="qcontext"/.test(app), 'a context paragraph is rendered');
  // AskUserQuestion-style radio options with the recommended badge.
  assert.ok(/c\.hasOptions/.test(app), 'the render branches on hasOptions');
  assert.ok(/type="radio"/.test(app), 'options render as radios');
  assert.ok(/o\.recommended/.test(app) && /class="rec"/.test(app), 'the preferred option is badged recommended');
  assert.ok(/o\.effect/.test(app), 'each option shows its one-line effect/description');
  // The "Something else…" free-text fallback.
  assert.ok(/Something else/.test(app) && /__free__/.test(app), 'a Something else… free-text fallback exists');
  // Submitting an option records the option_key; free text sends plain text.
  assert.ok(/option_key: key/.test(app), 'a chosen option submits its option_key');
  // Backward-compat: a no-options card still renders a bare free-text box.
  assert.ok(/placeholder="answer"/.test(app), 'legacy no-options questions keep the free-text box');
  // The styles exist.
  assert.ok(/\.qopt\b/.test(html) && /\.qcontext\b/.test(html), 'the question-UX styles are present');
});

test('the drill-in renders the LIVE ACTIVITY + TRAFFIC LOG feed from /api/ships (S6 Stage 2a)', () => {
  assert.ok(/from '\.\/activity\.mjs'/.test(app), 'app.js imports activity.mjs');
  assert.ok(/activityModel\(ship\.activity/.test(app), 'app.js renders the activity tail from ship.activity');
  assert.ok(/trafficModel\(ship\.bus/.test(app), 'app.js renders the traffic log from ship.bus');
  // Every feed field is escaped before it reaches the DOM (bus payloads are untrusted).
  assert.ok(/esc\(r\.text\)/.test(app), 'activity text is escaped');
  assert.ok(/esc\(r\.kind\)/.test(app) && /esc\(r\.summary\)/.test(app), 'bus fields are escaped');
});

test('the feeds render newest-first + a capped visible tail (S6 Stage 2a polish)', () => {
  assert.ok(/VISIBLE_ACTIVITY\s*=\s*\d+/.test(app), 'activity has a visible cap');
  assert.ok(/VISIBLE_BUS\s*=\s*\d+/.test(app), 'traffic has a visible cap');
  // slice(-CAP).reverse() = newest-first, capped.
  assert.ok(/slice\(-VISIBLE_ACTIVITY\)\.reverse\(\)/.test(app), 'activity is newest-first + capped');
  assert.ok(/slice\(-VISIBLE_BUS\)\.reverse\(\)/.test(app), 'traffic is newest-first + capped');
});

test('the drill-in mounts the LIVE SHIP terminal (xterm.js + WS pty, S6.4)', () => {
  // The invisible-omission guard: a merged-but-unwired live-pty view must FAIL here.
  assert.ok(/xterm\.js/.test(html), 'index.html loads the xterm.js bundle');
  assert.ok(/xterm\.css/.test(html), 'index.html loads the xterm.css');
  assert.ok(/id="drillship"/.test(html), 'the drill-in has a SHIP terminal region');
  assert.ok(/function buildShipView/.test(app), 'app.js builds the SHIP view');
  assert.ok(/new Terminal\(/.test(app), 'app.js instantiates an xterm terminal');
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(id\)\}\/ws\?pane=/.test(app), 'the SHIP view opens the pane WS');
  assert.ok(/new WebSocket\(/.test(app), 'app.js opens a live WebSocket for the pty');
  assert.ok(/b64ToBytes/.test(app) && /shipTerm\.write\(/.test(app), 'snap/out bytes are written to the terminal');
  assert.ok(/\/scrollback\?pane=/.test(app), 'scrollback-on-demand is wired');
});

test('settings.mjs is actually mounted on the serve path (S6.4)', () => {
  // Guard the exact hole that hid S6 incompleteness: a merged-but-unimported module.
  assert.ok(/from '\.\/settings\.mjs'/.test(app), 'app.js imports settings.mjs');
  assert.ok(/new SettingsModel\(/.test(app), 'app.js builds the SettingsModel');
  assert.ok(/function buildSettingsPanel/.test(app) && /function applySettings/.test(app), 'settings panel + apply are wired');
  assert.ok(/id="settingsview"/.test(html) && /id="settingsbtn"/.test(html), 'index.html mounts the SETTINGS section + button');
  assert.ok(/documentElement\.dataset\.theme/.test(app) || /data-theme="/.test(html), 'the theme is applied to the DOM via [data-theme]');
});

test('phone.mjs is actually mounted on the serve path (S6.4)', () => {
  assert.ok(/from '\.\/phone\.mjs'/.test(app), 'app.js imports phone.mjs');
  assert.ok(/deviceMode\(/.test(app) && /function applyDevice/.test(app), 'the device class is derived + applied');
  assert.ok(/dataset\.device/.test(app), 'app.js sets the device class on the body');
  assert.ok(/data-device="phone"/.test(html), 'index.html has phone-responsive CSS');
});

test('the drill-in mounts the CONTROL arm-to-type panel (S6 Stage 2b)', () => {
  assert.ok(/id="drillcontrol"/.test(html), 'the drill-in has a CONTROL region');
  assert.ok(/from '\.\/picker\.mjs'/.test(app) && /\bArmState\b/.test(app), 'app.js imports picker.mjs ArmState');
  assert.ok(/function buildControlPanel/.test(app), 'app.js builds the CONTROL panel');
  // Scope-gated: a view console gets a locked notice, not a send bar.
  assert.ok(/ship\.scope/.test(app) && /viewonly/.test(app), 'the panel is scope-gated (view → locked)');
  // The send POSTs pane_id + confirm to the console→ship input route.
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(id\)\}\/input/.test(app), 'send posts to the ship input route');
  assert.ok(/pane_id: paneId/.test(app) && /confirm\b/.test(app), 'send carries pane_id + the XO confirm');
  // The XO second-arm confirm path is wired (armXo → confirm → confirmXo).
  assert.ok(/armXo\(/.test(app) && /confirmXo\(/.test(app), 'the XO second-arm confirm is wired');
  // Built once per ship so the input survives the poll refresh.
  assert.ok(/controlBuiltFor/.test(app), 'the panel persists across the poll refresh');
});
