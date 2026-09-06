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

// ===== OP-6 P0 (ux-spec 2026-09-06): responsive LCARS tiers + designed empty states — the §8
// gate items the crew can self-check from the tree (the controller's Chrome pass does the rest).
test('§3.1: the LCARS sweep row is `auto`, never a fixed 56px that lets a wrapped header overlap', () => {
  assert.ok(/\[data-theme="lcars"\] body\{[^}]*grid-template-rows:auto 1fr auto/.test(html), 'sweep row is auto');
  assert.ok(!/grid-template-rows:var\(--sweep-h\) 1fr auto/.test(html), 'the fixed sweep row (R1 root cause) is gone');
  assert.ok(/\[data-theme="lcars"\] \.cmdbar\{[^}]*min-height:var\(--sweep-h\)/.test(html), '.cmdbar keeps a min-height instead');
});

test('§3.2: ≤1180px dissolves the two .col wrappers and orders Wall→Inbox→Ship→Dock→Fleet Link', () => {
  assert.ok(/main\.workspace \.col\{display:contents\}/.test(html), '.col dissolves to display:contents');
  assert.ok(/#fleetview\{order:1\}/.test(html) && /#questionsview\{order:2\}/.test(html) && /#drillview\{order:3\}/.test(html) && /#dockview\{order:4\}/.test(html) && /#rosterview\{order:5\}/.test(html), 'the five blocks are ordered Wall→Inbox→Ship→Dock→Fleet Link');
});

test('§3.3: ≤900px LCARS is one column sweep/rail/main/foot with a horizontal sticky rail band', () => {
  assert.ok(/grid-template-areas:"sweep" "rail" "main" "foot"/.test(html), 'one-column body areas');
  assert.ok(/#lcars-rail\{flex-direction:row;flex-wrap:wrap[^}]*position:sticky/.test(html), 'rail is a horizontal sticky band');
  assert.ok(/\.lc-cap,\[data-theme="lcars"\] \.lc-grow,\[data-theme="lcars"\] \.lc-brand\{display:none\}/.test(html), 'caps/grow/brand hidden on narrow');
  assert.ok(/\.lc-pill\{flex:1 1 auto[^}]*min-height:44px/.test(html), 'rail pills are ≥44px targets');
  assert.ok(/\(min-width:901px\) and \(max-width:1180px\)\{[\s\S]*?--rail-w:96px/.test(html), 'compact tier narrows the rail to 96px');
  assert.ok(/\.cmdbar \.chip \.lbl\{display:none\}/.test(html) && /class="lbl"/.test(app), 'chip word labels drop ≤700px via .lbl spans');
  assert.ok(/#lcars-foot \.sub\{display:none\}/.test(html) && /<span class="sub">/.test(html), 'footer collapses to one span ≤900px');
  assert.ok(/\.fleet-wall\{grid-template-columns:1fr\}/.test(html), 'wall is one column ≤700px');
  // Decision recorded in §3.3: .lc-grow stays flex:1 at desktop (NOT capped).
  assert.ok(/\.lc-grow\{flex:1;/.test(html), '.lc-grow is not capped at desktop');
});

test('§3.4: SETTINGS + LOG OUT live in the rail as pills 88/99; nav pills numbered 01–04, SHIP before DOCK', () => {
  assert.ok(/id="railsettings"[^>]*>SETTINGS <span class="ix">88<\/span>/.test(html), 'rail SETTINGS 88 pill');
  assert.ok(/id="raillogout"[^>]*>LOG OUT <span class="ix">99<\/span>/.test(html), 'rail LOG OUT 99 pill');
  assert.ok(/railsettings'\)\.addEventListener\('click', openSettings\)/.test(app), 'rail SETTINGS bound to openSettings');
  assert.ok(/raillogout'\)\.addEventListener\('click', doLogout\)/.test(app), 'rail LOG OUT bound to the logout handler');
  assert.ok(/\.cmdbar #settingsbtn,\[data-theme="lcars"\] \.cmdbar #logout\{display:none\}/.test(html), 'cmdbar copies hidden under LCARS only');
  const rail = html.slice(html.indexOf('<nav id="lcars-rail"'), html.indexOf('</nav>'));
  const order = ['FLEET <span class="ix">01', 'INBOX <span class="ix">02', 'SHIP <span class="ix">03', 'DOCK <span class="ix">04'].map((s) => rail.indexOf(s));
  assert.ok(order.every((i) => i >= 0), 'all four numbered nav pills present');
  assert.ok(order[0] < order[1] && order[1] < order[2] && order[2] < order[3], 'ordered FLEET/INBOX/SHIP/DOCK');
  assert.ok(/aria-label="Sections"/.test(html), 'rail is a labelled nav');
});

test('§4: designed empty states — hero with the REAL docking command, single NO-SHIPS chip, drill/inbox/roster empties', () => {
  assert.ok(/function wallEmptyHtml/.test(app) && /class="wall-empty panel"/.test(app), 'the zero-ships hero renders inside #wall');
  assert.ok(/No ships docked/.test(app) && /class="steps"/.test(app) && /id="emptydock"/.test(app), 'hero has eyebrow, steps, and the DOCK A SHIP button');
  // The docking command is the documented ship-side mint command, not invented (DEPLOY.md:274-275).
  assert.ok(/const DOCK_CMD = 'bin\/nostromo-dock\.sh mint'/.test(app), 'step 01 uses the real `bin/nostromo-dock.sh mint`');
  assert.ok(/id="copycmd"/.test(app) && /clipboard\.writeText\(DOCK_CMD\)/.test(app), 'copy button copies the command');
  assert.ok(/getElementById\('dockcode'\)/.test(app) && /dc\.focus\(\)/.test(app), 'DOCK A SHIP focuses #dockcode');
  assert.ok(/NO SHIPS DOCKED/.test(app), 'a single NO SHIPS DOCKED chip replaces four zeros');
  assert.ok(!/id="wallnote"/.test(html), 'the old ghost-note is gone (the hero replaces it)');
  assert.ok(/function renderDrillEmpty/.test(app) && /SHIP · NONE SELECTED/.test(app), 'drill-in designed empty');
  assert.ok(/class="qempty"/.test(app) && /\.qempty\{/.test(html), 'inbox designed empty');
  assert.ok(/class="feedempty">no ships docked/.test(app) && /no traffic yet/.test(app), 'roster/bus designed empties');
  assert.ok(/\.panel\{min-height:0\}/.test(html), 'panels are content-height (no black box)');
});

test('§6: a11y baseline — focus-visible, ≥44px targets ≤900px, 12px min text ≤700px, reduced motion', () => {
  assert.ok(/:focus-visible\{outline:2px solid var\(--focus-ring\)/.test(html), 'focus-visible on controls');
  assert.ok(/\.qopt,\.qopts button,#dockbtn,\.modal-h \.close[^}]*min-height:44px/.test(html), '≥44px touch targets ≤900px');
  assert.ok(/\(max-width:700px\)\{[\s\S]*?font-size:12px/.test(html), '12px minimum text ≤700px');
  assert.ok(/prefers-reduced-motion:reduce/.test(html) && /prefers-reduced-motion: reduce/.test(app), 'reduced motion honoured in CSS + JS');
});
