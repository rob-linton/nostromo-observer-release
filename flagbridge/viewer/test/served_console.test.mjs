// node --test: the served console mounts the UNIFIED FULL-BLEED DASHBOARD (OP-6) matching the
// validated mockup — a fleet WALL + an always-visible inline DRILL-IN + a FLEET INBOX aside +
// DOCK + ROSTER, on the 4-theme [data-theme] token seam, with SETTINGS as a dismissable modal
// (never pinned to the page). Guards the "LCARS skin landed but the mockup LAYOUT did not" gap
// and the "merged-but-unwired module" defect class.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');
const html = read('index.html');
const app = read('assets/app.js');

test('index.html IS a unified dashboard: command bar + workspace grid + wall + inline drill + inbox aside', () => {
  assert.ok(/class="cmdbar"/.test(html), 'a top command bar');
  assert.ok(/<main class="workspace">/.test(html), 'a single workspace grid (not a view stack)');
  assert.ok(/main\.workspace\{[^}]*grid-template-columns/.test(html), 'the workspace is a CSS grid');
  assert.ok(/id="wall"/.test(html) && /class="fleet-wall"/.test(html), 'the FLEET WALL grid is mounted');
  assert.ok(/id="drillview"/.test(html) && /id="questionsview"/.test(html), 'drill-in + inbox both present');
  assert.ok(/id="dockview"/.test(html) && /id="rosterview"/.test(html), 'dock + roster panels present');
  assert.ok(/id="fleetchips"/.test(html), 'the command-bar fleet chips are mounted');
  // The old view-SWITCHER is gone: no back button, no separate mission/q/activity/bus screens.
  assert.ok(!/id="drillback"/.test(html), 'no back-to-fleet button (drill is inline, not a screen)');
  assert.ok(!/id="drillmission"/.test(html) && !/id="drillq"/.test(html), 'old drill sub-screens removed');
  assert.ok(!/id="ships"/.test(html), 'the old flat #ships list is gone');
});

test('the fleet wall renders rich ship cards from /api/fleet (name, status, mission, DoD bar, steps/crew)', () => {
  assert.ok(/function shipCardHtml/.test(app), 'app.js builds ship cards');
  assert.ok(/class="ship /.test(app), 'cards use the .ship class');
  assert.ok(/class="dodbar"/.test(app) && /class="plan-pill/.test(app), 'card has a DoD bar + plan pill');
  assert.ok(/class="mission"/.test(app) && /class="metrics"/.test(app), 'card shows mission + steps/crew metrics');
  assert.ok(/\/api\/fleet/.test(app), 'the wall is keyed to /api/fleet');
  assert.ok(/function selectShip/.test(app), 'clicking a card selects it (inline drill), not a screen swap');
  assert.ok(/selectShip\(ships\[0\]\.instance_id\)/.test(app), 'auto-selects a ship so the drill is never empty');
  // The .ship card styles exist + are token-driven.
  assert.ok(/\.ship\{/.test(html) && /\.dodbar\b/.test(html) && /\.plan-pill\b/.test(html), 'wall-card styles present');
});

test('the drill-in is ALWAYS visible inline — selecting a ship never hides the wall', () => {
  assert.ok(/id="drillcrew"/.test(html) && /id="drillship"/.test(html) && /id="drillcontrol"/.test(html) && /id="drillfeeds"/.test(html), 'drill-in has crew + terminal + control + feeds regions');
  assert.ok(/\/api\/ships\//.test(app) && /crew_panes/.test(app), 'drill fetches per-ship detail + renders the roster');
  // selectShip must NOT toggle a .hidden view (the old bug hid the wall on drill).
  assert.ok(!/fleetview'\)\.hidden\s*=/.test(app), 'selecting a ship does not hide the fleet view');
});

test('SETTINGS is a DISMISSABLE modal overlay, never pinned to the page', () => {
  assert.ok(/id="settingsview"[^>]*class="modal"|class="modal" id="settingsview"/.test(html), 'settings is a .modal overlay');
  assert.ok(/id="settingsview"[^>]*\bhidden\b/.test(html), 'the modal is hidden by default');
  assert.ok(/id="settingsclose"/.test(html), 'the modal has a close button');
  assert.ok(/function openSettings/.test(app) && /function closeSettings/.test(app), 'open/close handlers exist');
  assert.ok(/settingsclose'\)\.addEventListener/.test(app), 'the close button dismisses it');
  assert.ok(/'Escape'/.test(app), 'Esc dismisses it');
  assert.ok(/backdrop click/.test(app) || /id === 'settingsview'/.test(app), 'a backdrop click dismisses it');
  assert.ok(/new SettingsModel\(/.test(app) && /function buildSettingsPanel/.test(app), 'settings.mjs is wired');
});

test('all FOUR themes reskin the one layout through the token seam', () => {
  assert.ok(/:root\s*\{[^}]*--ground/.test(html), 'crt (default) token block');
  assert.ok(/\[data-theme="light"\]/.test(html), 'light theme');
  assert.ok(/\[data-theme="dark"\]/.test(html), 'dark theme');
  assert.ok(/\[data-theme="lcars"\]/.test(html), 'lcars theme');
  assert.ok(/documentElement\.dataset\.theme/.test(app), 'the theme is applied as [data-theme] on :root');
  // The layout uses token vars, not hardcoded colours, so a theme reskins it.
  assert.ok(/var\(--surface\)/.test(html) && /var\(--accent\)/.test(html) && /var\(--text-primary\)/.test(html), 'components use token vars');
});

test('the FLEET INBOX renders rich question cards: context + preferred-first options + recommended + Something else', () => {
  assert.ok(/function questionCardHtml/.test(app), 'inbox builds rich cards');
  assert.ok(/c\.context/.test(app) && /class="qcontext"/.test(app), 'a context paragraph');
  assert.ok(/c\.hasOptions/.test(app) && /type="radio"/.test(app), 'multiple-choice radio options');
  assert.ok(/o\.recommended/.test(app) && /class="rec"/.test(app), 'the preferred option is badged Recommended');
  assert.ok(/o\.effect/.test(app), 'each option shows its one-line effect');
  assert.ok(/Something else/.test(app) && /__free__/.test(app), 'a Something else… free-text fallback');
  assert.ok(/option_key: key/.test(app), 'a chosen option submits its option_key');
  assert.ok(/placeholder="answer"/.test(app), 'a legacy no-options question keeps a free-text box');
  assert.ok(/\/api\/questions\//.test(app), 'answers POST to /api/questions/:id/answer');
});

test('the MISSION header formats DoD/steps as N/M, never a raw {done,total} object', () => {
  assert.ok(/const fmtBar =/.test(app), 'fmtBar formatter exists');
  assert.ok(/fmtBar\(m\.dod\)/.test(app) && /fmtBar\(m\.steps\)/.test(app), 'DoD + steps render via fmtBar');
  assert.ok(/pb\.done.*pb\.total/.test(app), 'fmtBar formats done/total');
});

test('the LIVE SHIP terminal (xterm.js + WS pty) is mounted', () => {
  assert.ok(/xterm\.js/.test(html) && /xterm\.css/.test(html), 'xterm bundle loaded');
  assert.ok(/id="drillship"/.test(html), 'a SHIP terminal region');
  assert.ok(/function buildShipView/.test(app) && /new Terminal\(/.test(app), 'xterm terminal is built');
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(id\)\}\/ws\?pane=/.test(app) && /new WebSocket\(/.test(app), 'the pane WS is opened');
  assert.ok(/b64ToBytes/.test(app) && /shipTerm\.write\(/.test(app), 'snap/out bytes written to the terminal');
  assert.ok(/\/scrollback\?pane=/.test(app), 'scrollback-on-demand is wired');
});

test('the CONTROL arm-to-type panel is scope-gated and wired', () => {
  assert.ok(/id="drillcontrol"/.test(html), 'a CONTROL region');
  assert.ok(/from '\.\/picker\.mjs'/.test(app) && /\bArmState\b/.test(app), 'picker.mjs ArmState imported');
  assert.ok(/function buildControlPanel/.test(app), 'the CONTROL panel is built');
  assert.ok(/ship\.scope/.test(app) && /viewonly/.test(app), 'scope-gated (view → locked)');
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(id\)\}\/input/.test(app), 'send posts to the ship input route');
  assert.ok(/pane_id: paneId/.test(app) && /armXo\(/.test(app) && /confirmXo\(/.test(app), 'pane_id + XO second-arm confirm wired');
  assert.ok(/controlBuiltFor/.test(app), 'the panel persists across the poll refresh');
});

test('the ACTIVITY + TRAFFIC feeds render newest-first, capped, from /api/ships', () => {
  assert.ok(/from '\.\/activity\.mjs'/.test(app), 'activity.mjs imported');
  assert.ok(/activityModel\(ship\.activity/.test(app) && /trafficModel\(ship\.bus/.test(app), 'feeds keyed to ship.activity/ship.bus');
  assert.ok(/slice\(-VISIBLE_ACTIVITY\)\.reverse\(\)/.test(app) && /slice\(-VISIBLE_BUS\)\.reverse\(\)/.test(app), 'newest-first + capped');
  assert.ok(/esc\(r\.text\)/.test(app) && /esc\(r\.kind\)/.test(app), 'feed fields escaped (bus is untrusted)');
});

test('the command bar + roster show fleet counts + per-ship rows from /api/fleet', () => {
  assert.ok(/getElementById\('fleetchips'\)/.test(app), 'command-bar chips populated');
  assert.ok(/getElementById\('rosterlist'\)/.test(app), 'the roster panel is populated');
  assert.ok(/ships\.length/.test(app), 'counts derive from the fleet');
});
