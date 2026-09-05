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

test('the drill-in renders the LIVE ACTIVITY + TRAFFIC LOG feed from /api/ships (S6 Stage 2a)', () => {
  assert.ok(/from '\.\/activity\.mjs'/.test(app), 'app.js imports activity.mjs');
  assert.ok(/activityModel\(ship\.activity/.test(app), 'app.js renders the activity tail from ship.activity');
  assert.ok(/trafficModel\(ship\.bus/.test(app), 'app.js renders the traffic log from ship.bus');
  // Every feed field is escaped before it reaches the DOM (bus payloads are untrusted).
  assert.ok(/esc\(r\.text\)/.test(app), 'activity text is escaped');
  assert.ok(/esc\(r\.kind\)/.test(app) && /esc\(r\.summary\)/.test(app), 'bus fields are escaped');
});
