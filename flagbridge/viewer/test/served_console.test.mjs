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
  assert.ok(/function shipCardHtml/.test(app), 'app.js builds ship cards (name is an anchor for served_a11y.test.mjs too)');
  assert.ok(/className = `ship \$\{/.test(app), 'cards use the .ship class');
  assert.ok(/class="dodbar"/.test(app) && /class="plan-pill/.test(app), 'card has a DoD bar + plan pill');
  assert.ok(/class="mission"/.test(app) && /class="metrics"/.test(app), 'card shows mission + steps/crew metrics');
  assert.ok(/\/api\/fleet/.test(app), 'the wall is keyed to /api/fleet');
  assert.ok(/function selectShip/.test(app), 'clicking a card selects it (inline drill), not a screen swap');
  assert.ok(/function pickAutoSelect/.test(app) && /selectShip\(pick\)/.test(app), 'auto-selects a ship so the drill is never empty');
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
  assert.ok(/function cardInner/.test(app), 'inbox builds rich cards');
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
  assert.ok(/ranked\.length/.test(app), 'counts derive from the (ranked) fleet');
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

// ===== P0.1 amendments (ux-spec §9.1 V4/V6/V8, §9.2 C1, §9.4) — the controller's 5-lens review
// findings, each pinned at the served surface.
const at700 = html.slice(html.indexOf('@media (max-width:700px)'));
const at900 = html.slice(html.indexOf('@media (max-width:900px)'), html.indexOf('@media (max-width:700px)'));

test('P0.1: fonts are self-hosted via /assets/fonts.css — no Google Fonts <link> remains', () => {
  assert.ok(/href="\/assets\/fonts\.css"/.test(html), 'index.html links /assets/fonts.css');
  assert.ok(!/fonts\.googleapis\.com/.test(html) && !/fonts\.gstatic\.com/.test(html), 'no Google Fonts links');
});

test('P0.1 (1) V8: the zero-ships hero spans the whole wall (grid-column 1/-1, no 72ch cap)', () => {
  assert.ok(/\.wall-empty\{[^}]*grid-column:1 \/ -1/.test(html), '.wall-empty spans every wall column');
  assert.ok(!/\.wall-empty\{[^}]*max-width:72ch/.test(html), 'the 635px max-width cause is gone');
});

test('P0.1 (2) C1: #dockpreview[hidden] actually hides (display:grid no longer defeats the attribute)', () => {
  assert.ok(/#dockpreview\[hidden\]\{display:none\}/.test(html), '[hidden] wins over the grid display');
});

test('P0.1 (3) V4: dock inputs fill their column (width:100%, min-width:0, border-box) + preview labels stack', () => {
  assert.ok(/form\.dock input\{[^}]*width:100%/.test(html) && /form\.dock input\{[^}]*min-width:0/.test(html) && /form\.dock input\{[^}]*box-sizing:border-box/.test(html), 'dock inputs are sized to the column');
  assert.ok(/#dockpreview label\{display:grid;gap:4px\}/.test(html), 'preview labels are stacked grids');
});

test('P0.1 (4) V6: LCARS body is min-height 100vh/100dvh and the ≤900 workspace is overflow:visible', () => {
  assert.ok(/\[data-theme="lcars"\] body\{[^}]*min-height:100vh;min-height:100dvh/.test(html), '100vh with the 100dvh progressive override');
  assert.ok(/\[data-theme="lcars"\] main\.workspace\{overflow:visible\}/.test(at900), 'no inner scroll trap on the one-column tier');
});

test('P0.1 (5): ≤700px the ONLINE pill collapses to the dot only (text hidden); the ⚑ chip stays', () => {
  assert.ok(/id="linkpill"/.test(html) && /class="link-dot" id="linkdot"/.test(html) && /id="badge"/.test(html), 'the pill is dot + badge text');
  assert.ok(/\.cmdbar #badge\{display:none\}/.test(at700), 'badge text hidden ≤700');
  assert.ok(/\.cmdbar #linkpill\{padding:6px 8px;gap:0\}/.test(at700), 'pill tightens to the dot');
  assert.ok(!/\.qbadge\{display:none\}/.test(at700), 'the ⚑ open-questions chip is not hidden');
});

test('P0.1 (6): the 12px floor ≤700 covers every small-text element (incl. .qbadge, .sev, .tnum, .rmeta, .qopt .rec)', () => {
  const floor = at700.match(/\{font-size:12px\}/g) || [];
  assert.ok(floor.length >= 1, 'a 12px floor rule exists');
  for (const sel of ['.ghost-note', '.eyebrow', '.ship .foot', '.ship .tnum', '.roster .rmeta', '.qbadge', '.sev', '.qopt .rec', '.qopt .qeff', '#shipdot', '#dockmeta', '#ctlnote', '.wall-empty code', '.qempty', '.lc-pill .ix'])
    assert.ok(at700.includes(sel), `floor covers ${sel}`);
  assert.ok(/\.wall-group,\.ship \.dodtxt\{font-size:12px\}/.test(at700), 'the P1 group header + DoD text are floored too');
  assert.ok(/class="tnum dodtxt"/.test(app) && !/style="font-size:11px"/.test(app), 'the inline 11px DoD text became a class the floor can reach');
});

test('P0.1 (7): disabled buttons are visibly disabled', () => {
  assert.ok(/button:disabled,button\[disabled\]\{opacity:\.45;cursor:not-allowed\}/.test(html), 'button:disabled rule');
});

test('P0.1 (8): attention-first on narrow — body.has-questions puts the Inbox before the wall ≤900', () => {
  assert.ok(/body\.has-questions #questionsview\{order:0\}/.test(at900), 'Inbox reorders first when questions are open');
  assert.ok(/classList\.toggle\('has-questions', r\.openBadge > 0\)/.test(app), 'renderQuestions toggles body.has-questions');
});

// ===== P1 (ux-spec §9.6 row P1; §9.2 C2–C6; §9.4 items 1–3; §5.1/§5.2; §3.4) — one assertion set
// per item (a)–(i), each pinned at the served app.js.
test('P1 (a): keyed poll reconcile — #qlist/#wall/feeds patch by id; no wholesale innerHTML rebuild of #qlist', () => {
  assert.ok(/const cardEls = new Map\(\)/.test(app) && /const wallEls = new Map\(\)/.test(app), 'per-card UI state held in Maps by id');
  assert.ok(/function isLiveCard/.test(app) && /contains\(document\.activeElement\)/.test(app) && /data-user\]:checked/.test(app) && /free\.value\.trim\(\)/.test(app), 'a card holding focus, a user radio or typed text is live');
  assert.ok(/if \(!live\) \{/.test(app), 'a live card is never rebuilt');
  assert.ok(/list\.replaceChildren\(\.\.\.desired\)/.test(app) && /wall\.replaceChildren\(\.\.\.desired\)/.test(app), 'ordering via replaceChildren of reused nodes');
  assert.ok(!/getElementById\('qlist'\)\.innerHTML = /.test(app) && !/list\.innerHTML = r\.cards/.test(app), 'the wholesale #qlist innerHTML rebuild is gone');
  assert.ok(/const drafts = new Map\(\)/.test(app) && /function restoreDraft/.test(app), 'drafts survive a forced re-render');
  assert.ok(/id === selectedShip \? ' sel' : ''/.test(app), '.sel preserved across the reconcile');
  assert.ok(/feedsHtml !== feedHash/.test(app) && /crewHtml !== crewHash/.test(app), 'drill feeds/crew are hash-gated (no scroll jump every poll)');
  assert.ok(/age\.textContent !== c\.ageStr/.test(app), 'the ticking age is patched in place, not re-rendered');
});

test('P1 (b): derived liveness — LIVE / STALE ≥8 s / LINK LOST from poll success; backoff, in-flight guard, hidden pause, online retry', () => {
  assert.ok(/const STALE_AFTER_S = 8/.test(app) && /function renderLink/.test(app), 'liveness derived from the last successful poll');
  assert.ok(/LIVE · updated \$\{age \?\? 0\}s ago/.test(app) && /STALE · updated/.test(app) && /LINK LOST/.test(app), 'three states + an "updated Ns ago" stamp');
  assert.ok(/pill\.className = `pill-btn \$\{st\}`/.test(app) && /#linkpill\.live \.link-dot/.test(html) && /#linkpill\.stale \.link-dot/.test(html) && /#linkpill\.lost \.link-dot/.test(html), '#badge + .link-dot driven by the state class');
  assert.ok(/function markLinkFail/.test(app) && /link\.error = err/.test(app), 'error text carried into LINK LOST');
  assert.ok(/async function poll\(\) \{[\s\S]*?try \{[\s\S]*?\} catch \(e\) \{[\s\S]*?markLinkFail/.test(app), 'poll wrapped in try/catch');
  assert.ok(/const POLL_MAX_MS = 15000/.test(app) && /Math\.min\(POLL_MAX_MS, POLL_MS \* 2 \*\* Math\.min\(link\.failures, 3\)\)/.test(app), 'backoff to ~15 s while failing');
  assert.ok(/if \(inFlight\) return;/.test(app), 'in-flight guard');
  assert.ok(/if \(document\.hidden\) return;/.test(app), 'polling pauses while hidden');
  assert.ok(/addEventListener\('online', \(\) => schedulePoll\(0\)\)/.test(app) && /visibilitychange/.test(app) && /if \(!document\.hidden\) schedulePoll\(0\)/.test(app), 'immediate retry on online / visible');
  assert.ok(!/setInterval\(poll, 2000\)/.test(app), 'the fixed 2 s setInterval is replaced by the scheduled poll');
});

test('P1 (c): api() returns {ok:false,status,error} on non-2xx/throw and every caller renders the failure', () => {
  assert.ok(/return \{ ok: false, status: r\.status, error:/.test(app) && /return \{ ok: false, status: 0, error:/.test(app), 'the failure contract on non-2xx and on throw');
  assert.ok(/const failed = \(res\) => !res \|\| res\.ok === false/.test(app), 'a single failed() predicate');
  for (const site of ['renderDrillUnavailable(ship)', "Couldn't send —", "Couldn't dock —", 'scrollback unavailable:', 'refused: ${(res && res.error) || failText(res)}'])
    assert.ok(app.includes(site), `caller renders failure: ${site}`);
  assert.ok(/reason=expired/.test(app), '401 → login with a reason');
});

test('P1 (d) I3: a non-200 /api/ships/:id renders "data unavailable (HTTP n) — retrying", keeps the selection, never a phantom', () => {
  assert.ok(/function renderDrillUnavailable/.test(app) && /data unavailable \(\$\{esc\(failText\(res\)\)\}\) — retrying/.test(app), 'the drill sub-text');
  assert.ok(/#drillsub \.unavail\{color:var\(--warn\)\}/.test(html), 'rendered in --warn');
  assert.ok(/if \(failed\(ship\)\) \{\s*renderDrillUnavailable\(ship\);\s*return;/.test(app), 'the selection stays; nothing else renders from the failed body');
  assert.ok(/body\.error \|\| body\.message/.test(app), "w2's {ok:false,status:404,error} body is consumed");
});

test('P1 (e): answer flow — pending/disabled, ANSWERED flip, inline error + re-enable, empty free text blocked, second-press CONFIRM', () => {
  assert.ok(/btn\.disabled = true;\s*btn\.textContent = 'Sending…'/.test(app), 'pending label + disabled during the POST');
  assert.ok(/answered\.set\(c\.id, \{ text: label, at: Date\.now\(\) \}\)/.test(app) && /ANSWERED · \$\{esc\(local\.text\)\} · \$\{hhmm\(local\.at\)\}/.test(app), 'ok → ANSWERED · <option/text> · time');
  assert.ok(/answered\.delete\(id\)/.test(app), 'the answered card is removed once the poll no longer lists it');
  assert.ok(/Couldn't send — \$\{failText\(res\)\}\. Try again\./.test(app) && /btn\.disabled = false;\s*btn\.textContent = 'Answer'/.test(app), 'failure → inline .err + re-enable');
  assert.ok(/Type an answer first/.test(app), 'an empty free-text submit is blocked');
  assert.ok(/import \{ renderList, needsConfirm, confirmText \} from '\.\/questions\.mjs'/.test(app), 'needsConfirm/confirmText wired from questions.mjs');
  assert.ok(/needsConfirm\(q, label\) && !confirmArmed\.has\(c\.id\)/.test(app) && /btn\.textContent = `CONFIRM · /.test(app) && /btn\.title = confirmText\(q, label\)/.test(app), 'inline second-press CONFIRM on the same button');
  assert.ok(!/window\.confirm\(`Answer/.test(app), 'no modal for the answer confirm');
  assert.ok(/c\.state !== 'open' \|\| local/.test(app) && /class="qstate"/.test(app) && /WITHDRAWN · /.test(app), 'computed answered-*/withdrawn display states render instead of open cards (C6)');
});

test('P1 (f): ranking — API rows mapped to ranking.mjs contract; wall rendered as NEEDS YOU / RUNNING / DARK groups', () => {
  assert.ok(/function toRankShape/.test(app) && /openQuestions: s\.open_questions/.test(app) && /health: \{ kind: hc\.kind/.test(app) && /summaryStale:/.test(app) && /summaryAgeMs: typeof s\.summary_age_ms === 'number'/.test(app), 'openQuestions / health.kind / summaryStale / summaryAgeMs mapped');
  assert.ok(/rankFleet\(\(data\.ships \|\| \[\]\)\.map\(toRankShape\)\)/.test(app), 'the attention sort fires on the mapped rows');
  assert.ok(/\['needs', 'NEEDS YOU'\]/.test(app) && /\['running', 'RUNNING'\]/.test(app) && /\['dark', 'DARK'\]/.test(app), 'three labelled groups in that order');
  assert.ok(/class="count">· \$\{members\.length\}/.test(app) && /\.wall-group\{grid-column:1 \/ -1/.test(html), 'each group header carries its count and spans the wall');
  assert.ok(/health && typeof health === 'object' \? health\.kind : health/.test(app), "w2's health-enum object is consumed when it lands (string today)");
});

test('P1 (g): auto-select the highest-attention IDENTIFIED ship; UNIDENTIFIED · <id6>; designed no-panes terminal well', () => {
  assert.ok(/function pickAutoSelect/.test(app) && /filter\(\(s\) => s\.identified\)/.test(app) && /filter\(\(s\) => s\.openQuestions > 0\)/.test(app), 'identified first, open questions preferred');
  assert.ok(/const isIdentified =/.test(app) && /typeof s\.identified === 'boolean' \? s\.identified/.test(app), "has label + crew panes, or w2's `identified` when present");
  assert.ok(/UNIDENTIFIED · \$\{id6\(s\.instance_id\)\}/.test(app) && /awaiting first XO report/.test(app), 'unreported ships are UNIDENTIFIED · <id6> + awaiting first XO report');
  assert.ok(/class="term-empty"/.test(app) && /\.term-empty\{border:1px dashed/.test(html), 'no-panes → a designed well, not a 200px black box');
});

test('P1 (h) C5: a settings change re-renders #drillcontrol live (Global read-only takes effect immediately)', () => {
  assert.ok(/const rerenderControl = \(\) => \{[\s\S]*?controlBuiltFor = null;[\s\S]*?buildControlPanel\(selectedShip, lastShipDetail\)/.test(app), 'the control bar is rebuilt from the cached detail');
  assert.ok(/const commit = \(msg\) => \{[\s\S]*?rerenderControl\(\)/.test(app), 'every setting commit re-renders control');
});

test('P1 (i) §3.4: rail current-section via IntersectionObserver (.sel + aria-current); scroll honours reduced motion', () => {
  assert.ok(/function initRail/.test(app) && /new IntersectionObserver\(/.test(app), 'an IntersectionObserver drives the rail');
  assert.ok(/p\.classList\.toggle\('sel', on\)/.test(app) && /setAttribute\('aria-current', 'true'\)/.test(app), '.sel + aria-current on the matching pill');
  assert.ok(/behavior: reducedMotion\(\) \? 'auto' : 'smooth'/.test(app), 'scrollIntoView honours reduced motion');
});
