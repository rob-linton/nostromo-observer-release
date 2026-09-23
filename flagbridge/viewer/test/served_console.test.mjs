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
  assert.ok(/class="meter"/.test(app) && /class="plan-pill/.test(app), 'card has a (segmented) DoD meter + plan pill');
  assert.ok(/class="mission"/.test(app) && /class="metrics"/.test(app), 'card shows mission + steps/crew metrics');
  assert.ok(/\/api\/fleet/.test(app), 'the wall is keyed to /api/fleet');
  assert.ok(/function selectShip/.test(app), 'clicking a card selects it (inline drill), not a screen swap');
  assert.ok(/function pickAutoSelect/.test(app) && /selectShip\(pick\)/.test(app), 'auto-selects a ship so the drill is never empty');
  // The .ship card styles exist + are token-driven.
  assert.ok(/\.ship\{/.test(html) && /\.meter \.seg\b/.test(html) && /\.plan-pill\b/.test(html), 'wall-card styles present (segmented meter)');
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

test('all FIVE themes reskin the one layout through the token seam', () => {
  assert.ok(/:root\s*\{[^}]*--ground/.test(html), 'bare :root (crt values) token block');
  assert.ok(/<html lang="en" data-theme="lcars">/.test(html), 'the initial <html data-theme> is lcars — the default, no CRT flash');
  assert.ok(/\[data-theme="light"\]/.test(html), 'light theme');
  assert.ok(/\[data-theme="dark"\]/.test(html), 'dark theme');
  assert.ok(/\[data-theme="lcars"\]/.test(html), 'lcars theme');
  assert.ok(/\[data-theme="graphite"\]/.test(html), 'graphite theme (added 2026-09-09)');
  // graphite's highlight is graphite ORANGE (#ff6600, brand accent 2), NOT the red accent (#e23626)
  assert.match(html, /:root\[data-theme="graphite"\][^}]*--accent:#ff6600/, 'graphite accent is the brand orange');
  assert.ok(!/:root\[data-theme="graphite"\][^}]*--accent:#e23626/.test(html), 'graphite does NOT use the red accent for the highlight');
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
  // the mockup's answer ROW: the button plus the ack hint (this was styled in P2.1 but never
  // emitted — dead CSS is how a design element goes missing without any test noticing)
  // the mockup writes the hint with a 🛰 emoji; the console's font stack has no emoji face and
  // it rendered as tofu in a headless capture, so the hint keeps the words and drops the glyph
  assert.ok(/class="qopts qact"/.test(app) && /class="why">↩ sends an ack to the ship/.test(app), 'the Answer row carries the ack hint');
  assert.ok(!/\u{1F6F0}/u.test(app), 'no emoji that the self-hosted font stack cannot render');
  assert.ok((app.match(/class="qopts qact"/g) || []).length === 2, 'BOTH card shapes (options and legacy free-text) carry it');
  assert.ok(/\.qact \.why\{/.test(html), 'and the hint is styled');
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
  assert.ok(/b64ToBytes/.test(app) && /t\.term\.write\(/.test(app) && /function applySnap/.test(app) && /function applyOut/.test(app), 'snap/out bytes written to each pane tile (seq-deduped)');
  assert.ok(/\/scrollback\?pane=/.test(app), 'scrollback-on-demand is wired');
});

test('a term captures the mouse-wheel on click and releases it on click-out (scroll-focus)', () => {
  // clicking a feed tile sets the wheel-focus (which term owns the wheel) + a visible cue
  assert.ok(/function setWheelFocus\(paneId\)/.test(app), 'setWheelFocus tracks which term owns the wheel');
  assert.ok(/setWheelFocus\(sum\.id\)/.test(app), 'clicking a feed tile captures the wheel to that term');
  assert.ok(/classList\.toggle\('wheel-own'/.test(app) && /\.tile\.wheel-own\{/.test(html), 'the wheel-owning term shows a distinct cue');
  // the drill-in wheel handler acts ONLY for the term that owns the wheel, scrolls its own
  // scrollback, and stops the event so it never chains to the surrounding scroll view
  assert.ok(/termEl\.addEventListener\(\s*'wheel'/.test(app), 'a wheel handler is attached to the term');
  assert.ok(/if \(wheelPane !== sum\.id\) return;/.test(app), 'the handler acts only for the term that owns the wheel');
  assert.ok(/\.xterm-viewport'\);[\s\S]{0,60}scrollTop \+= evt\.deltaY/.test(app), 'it scrolls the term own scrollback');
  assert.ok(/evt\.preventDefault\(\);\s*evt\.stopPropagation\(\);/.test(app), 'and stops the wheel chaining to the surrounding view');
  // a click that is NOT inside a term tile RELEASES the wheel back to the surrounding view
  assert.ok(/closest\('#shiptiles \.tile[^']*'\)\)[\s\S]{0,40}setWheelFocus\(null\)/.test(app), 'clicking outside a term releases the wheel');
  // SIMPLE terms capture their own wheel too (the operator named the SIMPLE zoom term)
  assert.ok(/function makeSimpleTerm[\s\S]{0,1400}addEventListener\(\s*'wheel'/.test(app), 'SIMPLE terms capture their own wheel');
});

test('SIMPLE grid: a controller (pty) glance tile FILLS the tile width like the worker tiles', () => {
  // operator 2026-09-09: the controller rendered "weirdly narrow" — contain-fit is height-bound for
  // a tall pty in a wide tile. fitSimpleTerm gained a fillWidth mode: scale by iW/nW, anchored to the
  // bottom-left so the width fills and the spinner/newest output stays visible.
  const fit = sliceFn(app, 'function fitSimpleTerm');
  assert.match(fit, /function fitSimpleTerm\(term, container, fillWidth\)/, 'fitSimpleTerm takes a fillWidth mode');
  assert.match(fit, /if \(fillWidth\)/, 'a fillWidth branch');
  assert.match(fit, /Math\.min\(1, iW \/ nW\)/, 'fillWidth scales by tile-width / natural-width, capped at 1x (never blows the font up)');
  assert.match(fit, /transformOrigin = 'bottom left'/, 'anchored bottom-left so the newest rows + spinner stay visible');
  assert.match(fit, /position = 'absolute'[\s\S]{0,80}bottom = '0'/, 'pinned to the tile bottom (top overflow clips)');
  // the SIMPLE GRID passes fillWidth (contain-fit is kept for the ZOOM view + console home)
  const mss = sliceFn(app, 'function mountSimpleStreams');
  assert.match(mss, /st\.fillWidth = true/, 'grid tiles are marked fillWidth');
  assert.match(mss, /fitSimpleTerm\(st\.term, host, true\)/, 'the grid initial fit + ResizeObserver fill width');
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

test('§9.8: a new console paired flows card -> ranking (the set-true path that was dead)', () => {
  // the Rust card sets `new_console_paired` (cargo-tested serve path); toRankShape maps it to the
  // camelCase field ranking.mjs already raises as the severity-3 "new console paired" row.
  assert.ok(/newConsolePaired: !!s\.new_console_paired/.test(app), 'toRankShape maps new_console_paired -> newConsolePaired');
});

test('the UNDOCK control is present, arm-gated, high-consequence-confirmed, and wired to DELETE', () => {
  // pure decision logic is imported + a framed control is rendered
  assert.ok(/from '\.\/undock\.mjs'/.test(app), 'undock.mjs imported');
  assert.ok(/undockConfirmMessage/.test(app), 'the high-consequence confirm copy is used');
  assert.ok(/id="ctlundock"/.test(app), 'an UNDOCK button is rendered in the control bar');
  assert.ok(/class="ctlundock"/.test(app) && /\.ctlundock\{/.test(html), 'it is a FRAMED control, styled (LCARS)');
  // it is DISABLED until armed, and refreshArm drives it alongside SEND
  assert.ok(/id="ctlundock"[^>]*disabled/.test(app), 'the button ships disabled (arm gate)');
  assert.ok(/undockBtn\.disabled = !armed/.test(app), 'arm state enables/disables it like SEND');
  // clicking: arm-check → confirm → DELETE /api/ships/:id
  assert.ok(/if \(!armState\.isArmed\(Date\.now\(\)\)\)[\s\S]*?undockBtn/.test(app) || /undockBtn\.addEventListener\('click', async[\s\S]*?armState\.isArmed/.test(app), 'the click checks the arm first');
  assert.ok(/window\.confirm\(undockConfirmMessage\(/.test(app), 'a high-consequence window.confirm gates the DELETE');
  assert.ok(/api\(`\/api\/ships\/\$\{encodeURIComponent\(id\)\}`, \{\s*method: 'DELETE'/.test(app), 'it calls DELETE /api/ships/:id (control scope; server 403s view-scope)');
  // on success it removes the tile + clears the drill (reuses the #327 aftermath copy)
  assert.ok(/wallEls\.delete\(id\)/.test(app) && /renderDrillEmpty\(/.test(app), 'on 200 it drops the tile + clears the drill');
  // undock does NOT require a target pane (unlike SEND) — available even with no crew panes
  assert.ok(/undock is available now/.test(app), 'undock is offered even before crew panes report');
});

test('the ACTIVITY + TRAFFIC feeds render newest-first, capped, from /api/ships', () => {
  assert.ok(/from '\.\/activity\.mjs'/.test(app), 'activity.mjs imported');
  assert.ok(/activityModel\(ship\.activity/.test(app) && /trafficModel\(ship\.bus/.test(app), 'feeds keyed to ship.activity/ship.bus');
  assert.ok(/slice\(-VISIBLE_ACTIVITY\)\.reverse\(\)/.test(app) && /slice\(-VISIBLE_BUS\)\.reverse\(\)/.test(app), 'newest-first + capped');
  assert.ok(/esc\(readable\(r\.text\)\)/.test(app) && /esc\(r\.kind\)/.test(app), 'feed fields escaped (bus is untrusted) — the activity text after its readable projection');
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
  // the brand disc was removed entirely on operator directive 2026-09-07 ("remove this weird
  // circle"), so the narrow tier hides caps + filler and there is no brand left to hide.
  assert.ok(/\.lc-cap,\[data-theme="lcars"\] \.lc-grow\{display:none\}/.test(html), 'caps/grow hidden on narrow');
  assert.ok(!/\.lc-brand/.test(html), 'and the brand disc leaves no rule behind');
  assert.ok(/\.lc-pill\{flex:1 1 auto[^}]*min-height:44px/.test(html), 'rail pills are ≥44px targets');
  assert.ok(/\(min-width:901px\) and \(max-width:1180px\)\{[\s\S]*?--rail-w:96px/.test(html), 'compact tier narrows the rail to 96px');
  assert.ok(/\.cmdbar \.chip \.lbl\{display:none\}/.test(html) && /class="lbl"/.test(app), 'chip word labels drop ≤700px via .lbl spans');
  assert.ok(/#lcars-foot \.sub\{display:none\}/.test(html) && /<span class="sub">/.test(html), 'footer collapses to one span ≤900px');
  assert.ok(/\.fleet-wall\{grid-template-columns:minmax\(0,1fr\)\}/.test(html), 'wall is one column ≤700px (minmax(0,1fr): the column can never grow past the viewport)');
  // Decision recorded in §3.3: .lc-grow stays flex:1 at desktop (NOT capped).
  assert.ok(/\.lc-grow\{flex:1;/.test(html), '.lc-grow is not capped at desktop');
});

test('§3.4: SETTINGS + LOG OUT live in the rail as pills 88/99; nav pills numbered 01–04, SHIP before DOCK', () => {
  assert.ok(/id="railsettings"[^>]*>SETTINGS <span class="ix">88<\/span>/.test(html), 'rail SETTINGS 88 pill');
  assert.ok(/id="raillogout"[^>]*>LOG OUT <span class="ix">99<\/span>/.test(html), 'rail LOG OUT 99 pill');
  assert.ok(/railsettings'\)\.addEventListener\('click', openSettings\)/.test(app), 'rail SETTINGS bound to openSettings');
  assert.ok(/raillogout'\)\.addEventListener\('click', doLogout\)/.test(app), 'rail LOG OUT bound to the logout handler');
  // operator 2026-09-09: SETTINGS + LOG OUT now live in the rail BOTTOM-LEFT on EVERY theme (they
  // were missing there on crt/light/dark). So the cmdbar copies are hidden on ALL themes, and the
  // rail copies are NO LONGER hidden on non-LCARS.
  assert.ok(/\.cmdbar #settingsbtn,\.cmdbar #logout\{display:none\}/.test(html), 'cmdbar copies hidden on EVERY theme (the rail carries them)');
  assert.ok(!/#lcars-rail #raillogout\{display:none\}/.test(html), 'the rail SETTINGS/LOG OUT are no longer hidden on non-LCARS');
  // REVERSED by operator directive 2026-09-07: "you can remove these UX items from the left
  // sidepanel, they dont really do anything, and replace them with each ship that is docked". The
  // four numbered anchors scrolled a page that already fits the window. Asserted as the inverse so
  // they cannot creep back, and paired with the property that replaced them: the rail's entries
  // come from DATA, which is the half a hand-written ship list would silently fail.
  const rail = html.slice(html.indexOf('<nav id="lcars-rail"'), html.indexOf('</nav>'));
  assert.ok(!/href="#(fleetview|questionsview|drillview|dockview)"/.test(rail), 'the four dead section anchors are gone from the rail');
  assert.ok(/<div id="railships">/.test(rail), 'and the rail hosts the ship switcher instead');
  assert.ok(/function renderRail\(ranked\)/.test(app) && /renderRail\(ranked\)/.test(app), 'which is built from the ranked fleet, not hand-written');
  assert.ok(/aria-label="Ships"/.test(html), 'rail is a labelled nav');
});

test('§3.4b: the rail STOPS are reachable — SETTINGS 88 / LOG OUT 99 are never pushed below the fold', () => {
  // MEASURED DEFECT (2026-09-07, controller's mockup-vs-production diff): `.lc-grow` is
  // `flex:1` inside a grid row as tall as the whole dashboard, so on a 1440x900 viewport it
  // grew to 1210px and pushed #railsettings/#raillogout/.lc-brand to y=1542/1590/1638 —
  // roughly 700px past the fold. Under LCARS the cmdbar copies are display:none, so the
  // DEFAULT theme had NO reachable log-out anywhere on the first screen of a
  // password-protected console. The rail is now viewport-sticky, which bounds the filler.
  const railRule = /\[data-theme="lcars"\] #lcars-rail\{([^}]*)\}/.exec(html);
  assert.ok(railRule, 'the LCARS rail rule is identifiable');
  assert.ok(/position:sticky/.test(railRule[1]), 'the rail sticks to the viewport instead of spanning the document');
  assert.ok(/height:calc\(100dvh[^)]*\)/.test(railRule[1]), 'its height is bounded by the VIEWPORT, so the filler cannot grow without limit');
  assert.ok(/align-self:start/.test(railRule[1]), 'it does not stretch to the full grid row');
  // the filler must remain the flexible element (it absorbs the leftover viewport height)
  assert.ok(/\[data-theme="lcars"\] \.lc-grow\{flex:1/.test(html), 'the filler is what absorbs the slack');
  // and the tail must still come AFTER the filler in the rail, as the mockup has it
  const rail = html.slice(html.indexOf('<nav id="lcars-rail"'), html.indexOf('</nav>'));
  // The brand disc that used to close the rail was removed on operator directive 2026-09-07, so
  // LOG OUT is now the tail. The property this test exists for is unchanged and is the reason the
  // assertion is kept rather than dropped: the STOPS must still come after the filler, which is
  // what stopped them being pushed past the fold.
  const order = ['lc-grow', 'railsettings', 'raillogout'].map((k) => rail.indexOf(k));
  assert.ok(order.every((i) => i >= 0), `filler, SETTINGS and LOG OUT are all in the rail (${order})`);
  assert.deepEqual(order, [...order].sort((a, b) => a - b), 'order is filler → SETTINGS → LOG OUT');
  assert.ok(!/lc-brand/.test(rail), 'and the brand disc is gone from the rail');
  // <=900 turns the rail into a horizontal band, where the viewport height rule must NOT apply
  const band = /@media \(max-width:900px\)[\s\S]*?#lcars-rail\{([^}]*)\}/.exec(html);
  assert.ok(band, 'the <=900 band rule is identifiable');
  assert.ok(/height:auto/.test(band[1]) && /align-self:stretch/.test(band[1]), 'the band resets the sticky-column geometry');
});

test('mockup parity: quiet severity, plain FLAG BRIDGE tag, option labels in the display face', () => {
  // The controller diffed the served console against
  // PLANS/nostromo-flag-bridge/design/flag-bridge-console-lcars-mockup.html at 1440 and found
  // three divergences. These assertions hold the resolution so a later edit cannot drift back.

  // (1) OPTION LABELS keep the mockup's uppercase, but the FACE is now the body face (Inter).
  // OPERATOR DECISION 2026-09-08 (via /blockers): Inter SUPERSEDES the mockup for the LCARS
  // small-UI — the Antonio display face rendered janky at UI sizes (uneven stems / muddy counters,
  // measured at deviceScaleFactor:1). Recorded as a by_decision divergence in emit-divergences.mjs.
  assert.ok(/\[data-theme="lcars"\] \.qoptlabel\{[^}]*font-family:var\(--font-body\)/.test(html),
    'option labels use the body face (Inter) under LCARS — operator ruled Inter supersedes the mockup display face');
  assert.ok(/\[data-theme="lcars"\] \.qoptlabel\{[^}]*text-transform:uppercase/.test(html),
    'option labels keep the mockup uppercase under LCARS');
  // ...and the per-option EFFECT line stays in the body face, as `.opt .od` does in the mockup.
  assert.ok(!/\[data-theme="lcars"\] \.qopt \.qeff\{[^}]*text-transform:uppercase/.test(html),
    'the option effect line is NOT uppercased');
  // (1b) THE QUESTION BODY IS DELIBERATELY LEFT IN SENTENCE CASE. Uppercase removes the
  // word-shape cues that carry long prose, and the question is what the operator acts on.
  // If this assertion ever fails, the change is a REGRESSION, not a fidelity fix.
  assert.ok(!/\.qtext\{[^}]*text-transform:uppercase/.test(html) && !/\[data-theme="lcars"\] \.qtext\{[^}]*text-transform:uppercase/.test(html),
    'the question headline is never uppercased (readability decision, controller-agreed 2026-09-07)');

  // (2) SEVERITY is quiet inline text — no box competing with the ship tag beside it — and
  // its colour comes from the BAND, not from the text. These two travel together: the band is
  // what carries severity in the mockup, which is why `.qhead .sev` has no colour rule. A
  // future edit that re-adds a colour here WITHOUT removing the band makes it redundant; one
  // that removes the band without restoring a colour loses severity entirely. Hence one test.
  const sev = /\n\s*\.sev\{([^}]*)\}/.exec(html);
  assert.ok(sev, 'the .sev rule is identifiable');
  assert.ok(!/padding:/.test(sev[1]) && !/border-radius:/.test(sev[1]), 'severity carries no pill box');
  assert.ok(!/\.sev\.high\{/.test(html), 'severity text carries no colour of its own — the band carries it');
  // the band, base + the LCARS colours the mockup specifies
  assert.ok(/\n\s*\.qhdr\{[^}]*background:var\(--surface-raised\)/.test(html), 'the header is a band in every theme');
  assert.ok(/\.qcard\.high \.qhdr\{background:var\(--crit-soft\)\}/.test(html), 'the high band is distinct from the routine band');
  // REVERSED by operator directive 2026-09-07: "You keep purple for section headers and avoid the
  // use of purple within sections." A question CARD is an item inside the Fleet Inbox section, not
  // a section, so its head takes the interior surface. The assertion is inverted rather than
  // deleted: the rule it now protects is that purple does NOT leak into card heads.
  assert.ok(!/\[data-theme="lcars"\] \.qhdr\{[^}]*background:var\(--accent-4\)/.test(html),
    'the routine question head is NOT purple — purple marks a section, and a card is not one');
  assert.ok(/\[data-theme="lcars"\] \.qcard\.high \.qhdr\{[^}]*background:var\(--crit\)/.test(html),
    'severity still colours the high band — that is meaning, not decoration');
  assert.ok(/\[data-theme="lcars"\] \.qcard\.high \.qhdr\{[^}]*background:var\(--crit\)/.test(html), 'LCARS high band is the mockup crit');
  assert.ok(/\[data-theme="lcars"\] \.qcard\.high \.qhdr \.ship-tag\{[^}]*color:var\(--crit\)/.test(html), 'the ship tag inverts on the high band so it stays legible');
  // (2b) the ANSWER button is the mockup's pill: --ok fill, display face, uppercase
  const ans = /\[data-theme="lcars"\] \.qopts button\{([^}]*)\}/.exec(html);
  assert.ok(ans, 'the LCARS answer-button rule is identifiable');
  // OPERATOR DECISION 2026-09-08: the ANSWER pill keeps the mockup --ok fill + uppercase, but its
  // FACE is now the body face (Inter) — Inter supersedes the mockup for the LCARS small-UI.
  for (const need of ['background:var\\(--ok\\)', 'font-family:var\\(--font-body\\)', 'text-transform:uppercase']) {
    assert.ok(new RegExp(need).test(ans[1]), `the ANSWER button carries ${need}`);
  }

  // (3) The FLAG BRIDGE tag is plain tracked text, not a bordered box.
  const tier = /\n\s*\.wordmark \.tier\{([^}]*)\}/.exec(html);
  assert.ok(tier, 'the .wordmark .tier rule is identifiable');
  assert.ok(!/border:/.test(tier[1]) && !/border-radius:/.test(tier[1]), 'the FLAG BRIDGE tag is not boxed');
  assert.ok(/text-transform:uppercase/.test(tier[1]) && /letter-spacing:/.test(tier[1]), 'it stays tracked uppercase, as the mockup has it');
});

test('SUPERSET: the ship\'s CREW SLOTS inventory reaches the operator, and an unknown is never a confident zero', () => {
  // The original bridge serves GET /api/slots. The console fetched it into `SlotsView` and
  // dropped it — nothing carried it to the model, the payload or the UI — so a capability the
  // old bridge had was missing here. bin/flagbridge-superset-routes.mjs named it as the one
  // measured gap. These assertions hold the whole carry, not just the regex it checks.
  assert.ok(/Crew slots/.test(app), 'the drill cascade renders a Crew slots block');
  assert.ok(/ship\.slots/.test(app), 'it reads the slots the ship payload now carries');
  assert.ok(/filled\}\/\$\{total\} filled/.test(app), 'it states filled of total');
  assert.ok(/String\(free\)\.padStart\(2, '0'\)\} free<\/span>/.test(app), 'and the free count');
  // the honesty rule this whole surface is built on: unknown != zero
  assert.ok(/not reported by this ship yet/.test(app), 'an unreported inventory says so');
  const idx = app.indexOf('const sl = ship.slots');
  assert.ok(idx > 0, 'the slots block is identifiable');
  const block = app.slice(idx, idx + 1400);
  assert.ok(/if \(!sl\)/.test(block), 'the absent case is handled FIRST, before any count is printed');
  assert.ok(!/0\/0/.test(block), 'it never prints a 0/0 for a ship that has not reported');
  assert.ok(/hidden/.test(block), 'hidden slots are surfaced when the ship reports them');
});

test('§4: designed empty states — hero with the REAL docking command, single NO-SHIPS chip, drill/inbox/roster empties', () => {
  assert.ok(/function wallEmptyHtml/.test(app) && /class="wall-empty panel welcome"/.test(app), 'the zero-ships hero (the welcome) renders inside #wall');
  assert.ok(/No ships docked/.test(app) && /class="steps reg"/.test(app) && /id="emptydock"/.test(app), 'hero has eyebrow, steps, and the DOCK A SHIP button');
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

test('P0.1 (4) V6 SUPERSEDED: the LCARS shell is LOCKED to the viewport, not merely at least it', () => {
  // This test asserted `min-height:100vh;min-height:100dvh`, which was correct until the operator
  // reported the defect it causes: min-height grows to AT LEAST the viewport and never caps, so
  // the page runs past the fold and scrolls. Reproduced at 900px — the VERIFY button on the very
  // bottom edge, the inbox and fleet link entirely below it. A bare `height` locks it and the
  // regions scroll internally instead.
  const body = /\[data-theme="lcars"\] body\{([^}]*)\}/.exec(html);
  assert.ok(body, 'the LCARS body rule is identifiable');
  // `height:100dvh` is a SUBSTRING of `min-height:100dvh`, so a naive test passes on the very
  // thing it means to exclude. Anchor on the separator before it.
  assert.match(body[1], /(^|;)height:100vh;height:100dvh/, 'a BARE height, locked to the viewport');
  assert.ok(!/(^|;)min-height:100dvh/.test(body[1]), 'and specifically NOT min-height, which only grows');
  assert.match(body[1], /overflow:hidden/, 'the shell itself does not scroll');
  // a locked shell is defeated from inside unless its areas may be shorter than their content
  assert.match(html, /\[data-theme="lcars"\] body > \*\{min-height:0\}/, 'grid areas may shrink below content');
  assert.match(html, /\[data-theme="lcars"\] main\.workspace\{[^}]*overflow:auto[^}]*min-height:0\}/, 'the workspace is the region that scrolls');
});

test('P0.1 (5): ≤700px the ONLINE pill collapses to the dot only (text hidden); the ⚑ chip stays', () => {
  assert.ok(/id="linkpill"/.test(html) && /class="link-dot" id="linkdot"/.test(html) && /id="badge"/.test(html), 'the pill is dot + badge text');
  // operator 2026-09-09: the LIVE pill is FIXED width — the badge (the "updated Ns ago" part) has a
  // reserved min-width so the pill never reflows as the seconds tick or LIVE flips to STALE.
  assert.ok(/#badge\{min-width:\d+px\}/.test(html), 'the link badge has a reserved min-width (fixed pill, no per-second jitter)');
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
  assert.ok(/class="lab tnum"/.test(app) && !/style="font-size:11px"/.test(app), 'the DoD text is the meter label (a class the floor can reach), never an inline 11px style');
});

test('P0.1 (7): disabled buttons are visibly disabled', () => {
  assert.ok(/button:disabled,button\[disabled\]\{opacity:\.45;cursor:not-allowed\}/.test(html), 'button:disabled rule');
});

test('P0.1 (8): attention-first on narrow — body.has-questions puts the Inbox before the wall ≤900', () => {
  assert.ok(/body\.has-questions #questionsview\{order:0\}/.test(at900), 'Inbox reorders first when questions are open');
  assert.ok(/classList\.toggle\('has-questions', openCount > 0 \|\| !badgeKnown\)/.test(app), 'renderQuestions toggles body.has-questions — including when the badge is UNKNOWN');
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
  assert.ok(/pill\.className = `pill-btn sw-pill \$\{st\}`/.test(app) && /#linkpill\.live \.link-dot/.test(html) && /#linkpill\.stale \.link-dot/.test(html) && /#linkpill\.lost \.link-dot/.test(html), '#badge + .link-dot driven by the state class');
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
  assert.ok(/if \(failed\(ship\)\) \{[\s\S]{0,700}?renderDrillUnavailable\(ship\);\s*return;\s*\}/.test(app), 'inside the failed() block the retry path renders the unavailable line and returns — nothing renders from the failed body');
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
  assert.ok(/function toRankShape/.test(app) && /openQuestions: typeof s\.open_questions === 'number' \? s\.open_questions : null/.test(app) && /health: \{ kind: hc\.kind/.test(app) && /summaryStale:/.test(app) && /summaryAgeMs: typeof s\.summary_age_ms === 'number'/.test(app), 'openQuestions (null-preserving) / health.kind / summaryStale / summaryAgeMs mapped');
  assert.ok(/rankFleet\(\(data\.ships \|\| \[\]\)\.map\(toRankShape\)\)/.test(app), 'the attention sort fires on the mapped rows');
  assert.ok(/\['needs', 'NEEDS YOU'\]/.test(app) && /\['running', 'RUNNING'\]/.test(app) && /\['dark', 'DARK'\]/.test(app), 'three labelled groups in that order');
  assert.ok(/class="count">· \$\{members\.length\}/.test(app) && /\.wall-group\{grid-column:1 \/ -1/.test(html), 'each group header carries its count and spans the wall');
  assert.ok(/health && typeof health === 'object' \? health\.kind : health/.test(app), "w2's health-enum object is consumed when it lands (string today)");
});

test('P1 (g): auto-select the highest-attention IDENTIFIED ship; UNIDENTIFIED · <id6>; designed no-panes terminal well', () => {
  assert.ok(/function pickAutoSelect/.test(app) && /filter\(\(s\) => s\.identified\)/.test(app) && /const withQ = pool\.filter\(needsYou\)/.test(app), 'identified first; a ship that needs you — open questions OR an unreadable inbox — preferred');
  assert.ok(/const isIdentified =/.test(app) && /typeof s\.identified === 'boolean' \? s\.identified/.test(app), "has label + crew panes, or w2's `identified` when present");
  assert.ok(/UNIDENTIFIED · \$\{id6\(s\.instance_id\)\}/.test(app) && /awaiting first XO report/.test(app), 'unreported ships are UNIDENTIFIED · <id6> + awaiting first XO report');
  assert.ok(/class="term-empty"/.test(app) && /\.term-empty\{border:1px dashed/.test(html), 'no-panes → a designed well, not a 200px black box');
});

test('P1 (h) C5: a settings change re-renders #drillcontrol live (Global read-only takes effect immediately)', () => {
  assert.ok(/const rerenderControl = \(\) => \{[\s\S]*?controlBuiltFor = null;[\s\S]*?buildControlPanel\(selectedShip, lastShipDetail\)/.test(app), 'the control bar is rebuilt from the cached detail');
  assert.ok(/const commit = \(msg\) => \{[\s\S]*?rerenderControl\(\)/.test(app), 'every setting commit re-renders control');
});

// ===== P2 (operator orders 2026-09-06): LCARS default · first-run registration welcome · label
// overrun sweep (measured by tools/overflow-audit.mjs; the greppable rules are pinned here).
const settingsSrc = read('assets/settings.mjs');

test('P2 (1): LCARS is the DEFAULT theme — settings.mjs literal, THEMES lcars-first, <html data-theme="lcars">, app.js fallback', () => {
  assert.ok(/theme: 'lcars'/.test(settingsSrc), "settings.mjs default reads literally theme: 'lcars'");
  assert.ok(/export const THEMES = \['lcars', 'crt', 'light', 'dark', 'graphite'\]/.test(settingsSrc), 'THEMES lists lcars first and keeps all five (graphite added 2026-09-09)');
  assert.ok(/<html lang="en" data-theme="lcars">/.test(html), 'initial attribute is lcars (no CRT flash before the persisted choice applies)');
  assert.ok(/THEMES\.includes\(c\.theme\) \? c\.theme : 'lcars'/.test(app), 'app.js falls back to lcars, never crt');
  assert.ok(/THEME_LABELS = \{ lcars: 'LCARS · Star Trek \(default\)', crt: 'CRT green', light: 'Light', dark: 'Dark', graphite: 'graphite · orange' \}/.test(app), 'the picker offers all five, labelled');
  assert.ok(/\[data-theme="crt"\] body::before/.test(html), 'the CRT scanline stays scoped to crt (selectable, not default)');
});

test('P2 (2): the first-run WELCOME — display heading, purpose line, 3-step strip, separated copy pill, helper text, progress states, compact rows', () => {
  assert.ok(/class="welcome-h">No ships docked — <span class="hl">welcome aboard<\/span><\/h2>/.test(app), 'display-face heading NO SHIPS DOCKED — WELCOME ABOARD');
  // OPERATOR DECISION 2026-09-08: Inter supersedes the mockup for the LCARS small-UI headings.
  assert.ok(/\[data-theme="lcars"\] \.welcome-h\{font-family:var\(--font-body\)/.test(html), 'WELCOME heading in the body face (Inter) under LCARS — operator ruled Inter supersedes the mockup');
  assert.ok(/\.wall-empty\{[^}]*border-left:8px solid var\(--accent\)/.test(html) && /\[data-theme="lcars"\] \.wall-empty\{border-left-color:var\(--accent-3\);border-radius:var\(--radius-panel\)\}/.test(html), 'gold stripe + elbow radius like the #333 login card');
  assert.ok(/class="lede">The Flag Bridge shows every NOSTROMO ship/.test(app), 'one-line purpose');
  assert.ok((app.match(/<li class="step"><span class="n">0[123]<\/span>/g) || []).length === 3, 'three numbered registration steps');
  assert.ok(/<code class="cmd" id="dockcmd" data-scroll="x">\$\{esc\(DOCK_CMD\)\}<\/code><button class="copy" id="copycmd"/.test(app), 'the command is a code block with a SEPARATE copy button');
  assert.ok(/\.wall-empty code\.cmd\{[^}]*overflow-x:auto/.test(html) && /\.wall-empty \.cmdblock\{[^}]*gap:10px/.test(html), 'overflow-x:auto on the code block only; a gap separates the pill');
  assert.ok(/class="fh" id="dockcode-help">From the XO window's DOCKING panel, or <code>bin\/nostromo-dock\.sh mint<\/code> on the ship\./.test(html), 'docking-code helper text');
  assert.ok(/class="fh" id="docknick-help">How this ship is labelled on the wall/.test(html), 'nickname helper text');
  assert.ok(/id="dockprog"/.test(html) && /data-step="code"/.test(html) && /data-step="verify"/.test(html) && /data-step="dock"/.test(html), 'code · verify · dock progress strip');
  for (const st of ["case 'verifying':", "case 'verified':", "case 'docking':", "case 'docked':", "case 'error':"]) assert.ok(app.includes(st), `dock state ${st}`);
  assert.ok(/VERIFYING…/.test(app) && /DOCKING…/.test(app) && /DOCKED ✓/.test(app) && /setAttribute\('aria-invalid', 'true'\)/.test(app), 'visible progress labels + inline field error');
  assert.ok(/classList\.toggle\('no-ships', !ranked\.length\)/.test(app), 'body.no-ships toggled at zero ships');
  assert.ok(/body\.no-ships #drillview \.panel-b\{display:none\}/.test(html) && /body\.no-ships #rosterview \.buslog\{display:none\}/.test(html) && /body\.no-ships \.qempty\{/.test(html), 'Ship / Fleet Link / Inbox demote to compact rows');
  assert.ok(/body\.no-ships aside\.col #dockview\{order:-1\}/.test(html) && /body\.no-ships #dockview\{order:1\}/.test(html), 'DOCK leads at zero ships (desktop aside + narrow tiers)');
  assert.ok(/SHIP · NONE SELECTED/.test(app), 'the drill title the gate asserts is unchanged');
});

test('P2 (3a): overrun sweep — every 1fr track is minmax(0,1fr); flex/grid text children get min-width:0', () => {
  assert.ok(!/grid-template-columns:1fr\b(?!\))/.test(html.replace(/minmax\(0,1fr\)/g, 'X')), 'no bare 1fr track remains');
  assert.ok(/main\.workspace\{[^}]*grid-template-columns:minmax\(0,1\.62fr\) minmax\(0,1fr\)/.test(html), 'workspace columns');
  assert.ok(/\[data-theme="lcars"\] body\{[^}]*grid-template-columns:minmax\(var\(--rail-w\),max-content\) minmax\(0,1fr\)/.test(html), 'lcars body: rail grows to its widest pill, main cannot widen the page');
  for (const rule of ['main.workspace > *,.col > *,.panel-b,.panel-b > *,.section-head > *{min-width:0}', '.ship > *{min-width:0}', '.staterow > *{min-width:0}', '.qhdr > *{min-width:0', '.qopt > span{min-width:0}', '.crew > *{min-width:0}', '.roster li > *{min-width:0}', '.panel-h .hmeta > *{min-width:0', '.feed .fh > *{min-width:0}', '#drillship,#shipterm{min-width:0'])
    assert.ok(html.includes(rule), `min-width:0 rule: ${rule}`);
});

test('P2 (3b): overrun sweep — wrap or ellipsis WITH a title; nowrap only where wrapping between items is designed', () => {
  // every selector styled with text-overflow:ellipsis must carry a title in its app.js template
  const ellipsisSelectors = [...html.matchAll(/\n\s*([^{\n]+)\{[^}]*text-overflow:ellipsis/g)].map((m) => m[1].trim());
  assert.ok(ellipsisSelectors.length >= 1, `non-vacuity: found ellipsis rules (${ellipsisSelectors.join(' | ')})`);
  for (const sel of ellipsisSelectors) {
    const cls = sel.split(/[\s.]/).filter(Boolean).pop();
    assert.ok(new RegExp(`class="${cls}[^"]*" title="`).test(app), `${sel} → the template emits class="${cls}" WITH a title`);
  }
  // the 2-line mission clamp carries its title too
  assert.ok(/\.ship \.mission\{[^}]*-webkit-line-clamp:2/.test(html) && /class="mission" title="\$\{esc\(missionPlain\)\}"/.test(app), 'mission: 2-line clamp + title');
  for (const rule of ['.ship .call{', '.ship .xo{', '.ship .foot .fmeta{', '.qtext{', '.qcontext{', '.qoptlabel{', '.qopt .qeff{', '.roster .rname{', '.roster .rmeta{', '.crew .cn{', '.crew .cm{', '.panel-h .htitle{', '#dockmsg{', '#dockmeta{', '.field .fh{', '#ctlnote{'])
    assert.ok(new RegExp(rule.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[^}]*overflow-wrap:anywhere').test(html), `${rule} wraps (overflow-wrap:anywhere)`);
  assert.ok(/class="fmeta">/.test(app), 'the card footer text sits in a .fmeta span');
  assert.ok(/\.fleet-chips \.chip\{[^}]*white-space:nowrap/.test(html) && /\.fleet-chips\{[^}]*flex-wrap:wrap/.test(html), 'chips never break inside; they wrap between chips');
  assert.ok(/\[data-theme="lcars"\] \.lc-pill\{[^}]*white-space:nowrap/.test(html), 'rail pills never wrap mid-label');
  assert.ok(/\[data-theme="lcars"\] #lcars-foot span\{white-space:nowrap\}/.test(html) && /#lcars-foot\{[^}]*flex-wrap:wrap/.test(html), 'the ribbon wraps between labels, never mid-word');
  assert.ok(/\.qopts button\{[^}]*white-space:normal;overflow-wrap:anywhere/.test(html), 'Answer / CONFIRM · <label> wraps instead of overrunning the card');
  assert.ok(!/footer\.credit\{[^}]*overflow-wrap:anywhere/.test(html), 'the credit footer keeps normal word wrapping');
});

test('P2 (3c): overrun amendments — compact rail fits its labels; ≤700 two-row sweep (no lone ● pill row); .copy ≥12px cascade fix', () => {
  const compact = html.slice(html.indexOf('@media (min-width:901px) and (max-width:1180px)'), html.indexOf('@media (max-width:900px)'));
  assert.ok(/\[data-theme="lcars"\] \.lc-pill \.ix\{display:none\}/.test(compact), 'compact tier drops the 88/99 index so SETTINGS / LOG OUT fit');
  assert.ok(/\.cmdbar \.fleet-chips\{order:5;flex-basis:100%/.test(at700) && /\.cmdbar \.cmd-actions\{order:2\}/.test(at700), '≤700: chips take a full second row; the ● pill stays on row 1');
  // the cascade bug w3's gate pinned (`.wall-empty .copy{font-size:11px}` sat AFTER the ≤700 block
  // at equal specificity and won): a base rule after that block may set <12px ONLY if a LATER
  // ≤700 rule floors that exact selector back to 12px.
  const after700 = html.slice(html.indexOf('@media (max-width:700px)'));
  // brace-bounded parse of every ≤700 block (one-line or multi-line): the selectors of every rule
  // whose body sets font-size:12px are the floors
  const floors = new Set();
  const OPEN = '@media (max-width:700px){';
  for (let at = after700.indexOf(OPEN); at >= 0; at = after700.indexOf(OPEN, at + 1)) {
    let depth = 1;
    let i = at + OPEN.length;
    const start = i;
    while (i < after700.length && depth > 0) {
      if (after700[i] === '{') depth++;
      else if (after700[i] === '}') depth--;
      i++;
    }
    const content = after700.slice(start, i - 1);
    for (const r of content.matchAll(/([^{}]+)\{([^{}]*)\}/g)) if (/font-size:12px/.test(r[2])) for (const s of r[1].split(',')) floors.add(s.trim().replace(/^\/\*[\s\S]*?\*\/\s*/, ''));
  }
  const smalls = [];
  for (const r of after700.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const m = r[2].match(/font-size:(\d+(?:\.\d+)?)px/);
    const sel = r[1].replace(/\/\*[\s\S]*?\*\//g, '').trim().split('\n').pop().trim();
    if (m && Number(m[1]) < 12 && !sel.startsWith('@')) smalls.push([sel, Number(m[1])]);
  }
  assert.ok(smalls.length >= 1 && floors.size >= 2, `non-vacuity: scanned ${smalls.length} sub-12px base rules against ${floors.size} phone floors`);
  const unfloored = smalls.filter(([sel]) => !sel.split(',').every((s) => floors.has(s.trim())));
  assert.deepEqual(unfloored, [], `every sub-12px base rule after the ≤700 block is re-floored by a later phone rule (unfloored: ${JSON.stringify(unfloored)})`);
  assert.ok(/\.wall-empty \.copy\{[^}]*font-size:12px/.test(html), '.copy is 12px');
  // the 80-col min-content driver: tiles keep the pty's columns and scale their FONT to the tile
  // (the bridge viewer's rule) — the well can never widen the page
  // MEASURED 2026-09-06: mutating a live xterm's fontSize permanently blanks the DOM renderer's
  // rows at some widths, so the tile is scaled with a CSS transform and the font is never touched.
  assert.ok(/function fitTile\(t\)/.test(app) && /el\.style\.transform = s === 1 \? 'none' : `scale\(\$\{s\}\)`/.test(app) && /new ResizeObserver\(\(\) => fitTile\(t\)\)/.test(app), 'every terminal tile scales to its column (never widens the page)');
  assert.ok(!/options\.fontSize =/.test(app), 'the live terminal font is NEVER mutated (it blanks xterm\'s DOM renderer — measured)');
  assert.ok(/const MIN_TILE_SCALE = TERM_MIN_PX \/ TERM_PX/.test(app), 'a tile never shrinks past a 6px-equivalent cell');
  assert.ok(/#drillship,#shipterm\{min-width:0/.test(html) && /\.tile \.term\{[^}]*overflow:hidden/.test(html), 'the tile well is min-width:0 + overflow:hidden');
});

test('#327 ride-alongs: undocking the SELECTED ship clears the drill (no phantom from the truthy 404 object); ship-shape conformance', () => {
  // the drill render is gated on failed() — never on the truthiness of api()'s {ok:false,...}
  assert.ok(/const ship = await api\(`\/api\/ships\/\$\{encodeURIComponent\(id\)\}`\);[\s\S]{0,600}if \(failed\(ship\)\) \{/.test(app), 'drill render gated on failed(ship)');
  assert.ok(/ship\.status === 404 && !wallEls\.has\(id\)/.test(app) && /Ship undocked — select another on the Fleet Wall\./.test(app), 'a 404 for a ship the fleet no longer lists clears the drill');
  assert.ok(/selectedShip = null;\s*renderDrillEmpty\(wallEls\.size \?/.test(app), 'the stale selection is dropped');
  // #327 documented ship shape: health enum, xo enum incl. plan-done, identified, summary_age_ms
  const ranking = read('assets/ranking.mjs');
  assert.ok(/ship\.xo === 'plan-done'/.test(ranking) && !/plan_done/.test(ranking), "ranking.mjs matches the wire value 'plan-done'");
  for (const h of ["'online'", "'degraded'", "'unpaired'"]) assert.ok(app.includes(`h === ${h}`), `healthClass handles ${h} (link-lost falls through to LinkLost)`);
  assert.ok(/typeof s\.identified === 'boolean' \? s\.identified/.test(app) && /typeof s\.summary_age_ms === 'number'/.test(app), 'identified + summary_age_ms consumed from the row');
});

test('operator bug 2026-09-06: rail nav pills are never a silent no-op — synchronous .sel, hash sync, reveal + focus, observer defers to the click', () => {
  const body = app.slice(app.indexOf('function initRail'), app.indexOf('// ============ wiring'));
  assert.ok(body.length > 200, 'initRail present (non-vacuity)');
  assert.ok(/const setSel = \(hash\) => \{/.test(body) && /p\.classList\.toggle\('sel', on\)/.test(body), 'a setSel helper toggles .sel + aria-current');
  assert.ok(/addEventListener\('click', \(ev\) => \{\s*ev\.preventDefault\(\);\s*go\(p\.getAttribute\('href'\), true\);/.test(body), 'a pill click goes through go() synchronously');
  assert.ok(/const go = \(hash, fromClick\) => \{[\s\S]*?setSel\(hash\);[\s\S]*?scrollIntoView\([\s\S]*?reveal\(t\);/.test(body), 'go(): .sel first, then scroll (tall case), then reveal (always)');
  assert.ok(/const reveal = \(t\) => \{[\s\S]*?setAttribute\('tabindex', '-1'\)[\s\S]*?classList\.add\('reveal'\)[\s\S]*?t\.focus\(\{ preventScroll: true \}\)/.test(body), 'reveal(): tabindex -1, a .reveal outline, programmatic focus — visible even when nothing scrolls');
  assert.ok(/railPickUntil = Date\.now\(\) \+ REVEAL_MS/.test(body) && /if \(Date\.now\(\) < railPickUntil\) return;/.test(body), 'the IntersectionObserver never fights a click');
  assert.ok(/syncHash\(false\);\s*window\.addEventListener\('hashchange', \(\) => syncHash\(true\)\)/.test(body), '.sel syncs to location.hash on load and on hashchange');
  assert.ok(/else setSel\('#fleetview'\)/.test(body), 'no hash → FLEET is current');
  assert.ok(/const first = RAIL_ORDER\.find\(\(id\) => inView\.has\(id\)\)/.test(body), 'scroll-spy picks the FIRST in-view section in reading order (two columns can both intersect)');
  assert.ok(/#fleetview\.reveal,#questionsview\.reveal,#drillview\.reveal,#dockview\.reveal\{outline:2px solid var\(--edge-selected\)/.test(html), 'the reveal outline is styled (JS-timed, so it shows under reduced motion too)');
  assert.ok(/#fleetview:focus,#questionsview:focus,#drillview:focus,#dockview:focus\{outline:none\}/.test(html), 'the programmatic focus draws no second ring');
});

test('adversarial-review fixes (P2): dock progress + failure semantics, stale-response guard, timer, in-flight read-only, Copy case', () => {
  assert.ok(/state === 'docking' \|\| state === 'dockfail' \? 2/.test(app), 'DOCKING keeps code ✓ verify ✓ (the VERIFY tick never un-ticks during the POST)');
  assert.ok(/dockfail: 'dock'/.test(app) && /case 'dockfail':/.test(app) && /setDockPhase\('dockfail', `Couldn't dock/.test(app), 'a DOCK-step failure is its own state (the code was fine)');
  const dockfail = app.slice(app.indexOf("case 'dockfail':"), app.indexOf("case 'error':"));
  assert.ok(!/aria-invalid/.test(dockfail) && /dockPreview\.hidden = false/.test(dockfail) && /dockBtn\.disabled = false/.test(dockfail), 'dockfail: no aria-invalid on the code, preview kept, ⚓ DOCK stays live');
  // (DIV3 2026-09-07) the retry re-decodes via codeInput() — the ONE reader of the real code
  // (stashed-full-or-typed), since VERIFY truncates the on-screen code to nk1…xxxx.
  assert.ok(/if \(dockPhase === 'dockfail'\) \{[\s\S]*?dock\.paste\(codeInput\(\)\)[\s\S]*?dockPhase = 'verified';/.test(app) && !/if \(dockPhase === 'dockfail'\) \{[\s\S]{0,400}dockEndpoint\.value =/.test(app), 'retry from dockfail re-decodes silently WITHOUT overwriting an edited endpoint');
  assert.ok(/if \(id !== selectedShip\) return;/.test(app), 'a stale /api/ships response for a former selection never renders or clears the drill');
  assert.ok(/let dockedTimer = null;/.test(app) && /clearTimeout\(dockedTimer\);/.test(app) && /dockedTimer = setTimeout\(/.test(app), 'the DOCKED ✓ countdown is cancellable');
  assert.ok(/dockCode\.readOnly = inFlight;\s*dockNick\.readOnly = inFlight;/.test(app), 'fields are read-only while a verify/dock is in flight');
  assert.ok(/textContent = 'Copied'/.test(app) && /textContent = 'Copy'\)/.test(app) && />Copy<\/button>/.test(app), 'Copy → Copied → Copy (case preserved on non-uppercase themes)');
});

test('adversarial-review fixes (CSS lens): command never squeezed, .call never shrunk, answered text wraps, ribbon 12px, two-row sweep in every theme', () => {
  assert.ok(/\.wall-empty \.steps\{[^}]*grid-template-columns:repeat\(2,minmax\(0,1fr\)\)/.test(html) && /\.wall-empty \.steps \.step:first-child\{grid-column:1 \/ -1\}/.test(html), 'step 01 (the command) takes a full row; 02/03 pair beneath');
  const floor700 = at700.match(/\.wall-empty \.sd,[^{]*\{font-size:12px\}/);
  assert.ok(floor700 && !floor700[0].includes('.ship .call'), 'the ≤700 floor list no longer shrinks the 13px callsign');
  assert.ok(/\.qcard \.qstate\{[^}]*overflow-wrap:anywhere/.test(html) && /\.qcard \.qerr\{[^}]*overflow-wrap:anywhere/.test(html), 'an answered/errored card wraps its own text');
  assert.ok(/\[data-theme="lcars"\] #lcars-foot\{padding:0 16px;font-size:12px\}/.test(html), 'the LCARS ribbon is 12px on the narrow tiers (the one sub-12px phone text the gate could not see)');
  assert.ok(/\.cmdbar \.wordmark \.tier\{display:none\}/.test(at700) && /\.cmdbar #settingsbtn \.lbl\{display:none\}/.test(at700), '≤700 every theme drops the tier and collapses ⚙ Settings to its glyph');
  assert.ok(/id="settingsbtn" type="button" aria-label="Settings">⚙ <span class="lbl">Settings<\/span>/.test(html), 'the Settings label is a span (glyph keeps an aria-label)');
  // the audit tool now measures what the review found it could not: a scrolling designed scroller,
  // and an ANSWERED card with a long token
  const tool = read('tools/overflow-audit.mjs');
  assert.ok(/designed scroller is scrolling/.test(tool) && /async function answerCheck/.test(tool) && /\/answer\$\/\.test\(u\)\) return json\(\{ ok: true \}\)/.test(tool), 'audit: data-scroll must not scroll; the free-text answer flow is exercised');
});

// ===== OP-13 (operator directive 2026-09-06): the console is a SUPERSET of bridge/viewer. Every
// old-bridge capability S1–S15 is pinned here at the served surface; a missing one is a regression.
test('OP-13 superset: S1 COLS · S2 multi-pane grid · S3 follow-live · S5/S6 focus+zoom+click-select · S7 fit width · S8 cycle · S9 switcher · S10 quick keys · S12 LED · S14 headless · S15 phone', () => {
  const region = app.slice(app.indexOf('// ---- LIVE SHIP terminal GRID'), app.indexOf('// ============ FLEET INBOX'));
  assert.ok(region.length > 2000, 'the tile-grid region exists (non-vacuity)');
  // S1 COLS 1|2|3|4, persisted like the theme
  // the setter carries the ORIGINAL BRIDGE's name (bridge/viewer/assets/app.js:568) so a
  // bridge-identifier parity grep finds it, not just the capability oracle
  assert.ok(/data-cols="\$\{n\}"/.test(region) && /function setGridCols\(n\)/.test(app) && /setGridCols\(b\.dataset\.cols\)/.test(region) && /settings\.setTermCols\(n\)/.test(app) && /saveSettings\(\);/.test(app), 'S1: COLS buttons go through setGridCols and persist via settings.termCols');
  assert.ok(/grid\.style\.gridTemplateColumns = `repeat\(\$\{effective\}, minmax\(0, 1fr\)\)`/.test(region), 'S1: the bridge viewer column math (the EFFECTIVE count — the ask capped by what the width can hold)');
  assert.ok(/termCols: 2/.test(settingsSrc) && /setTermCols\(n\)/.test(settingsSrc), 'S1: settings.mjs carries termCols (default 2) + validator');
  // S2 every crew pane at once, one live xterm + one WebSocket per pane, disposed on ship switch
  assert.ok(/const tiles = new Map\(\)/.test(region) && /for \(const sum of ordered\) \{/.test(region) && /const term = new Terminal\(/.test(region), 'S2: per-pane xterm map');
  assert.ok(/\/ws\?pane=\$\{encodeURIComponent\(t\.sum\.id\)\}/.test(region), 'S2: one WebSocket per pane tile');
  assert.ok(/function teardownShipTerminal\(\) \{\s*for \(const t of tiles\.values\(\)\) disposeTile\(t\);/.test(region) && /t\.term\.dispose\(\)/.test(region) && /t\.ws\.close\(\)/.test(region), 'S2: N terminals + N sockets disposed on ship switch');
  assert.ok(/term\.resize\(sum\.cols, sum\.rows\)/.test(region), 'S2: tiles keep the ship pty size (font scales, content never re-wraps)');
  // S3 follow-live
  assert.ok(/function followToLive\(t\)[\s\S]*?t\.term\.scrollToBottom\(\)/.test(region), 'S3: scrollToBottom while following');
  assert.ok(/function applyOut[\s\S]*?followToLive\(t\);/.test(region) && /function applySnap[\s\S]*?followToLive\(t\);/.test(region), 'S3: every snap/out frame follows live');
  assert.ok(/term\.onScroll\(\(y\) => \{[\s\S]*?setFollow\(t, false\)/.test(region), 'S3: scrolling up pauses following');
  assert.ok(/class="follow on"/.test(region) && /id="followall"/.test(region), 'S3: per-tile ⤓ and ⤓ All buttons');
  // S5/S6 click-a-tile-to-select retargets ARM CONTROL; zoom-to-focus; dropdown = focused mode
  assert.ok(/tile\.addEventListener\('click', \(\) => \{[\s\S]*?setActivePane\(sum\.id\)/.test(region), 'S6: click a tile to select it');
  assert.ok(/function setActivePane[\s\S]*?getElementById\('ctltarget'\)[\s\S]*?sel\.dispatchEvent\(new Event\('change'\)\)/.test(region), 'S6: the control target follows the selected tile');
  assert.ok(/function setZoom\(paneId\)/.test(region) && /grid\.classList\.toggle\('zoomed', !!zoomPane\)/.test(region) && /\.tiles\.zoomed > \.tile:not\(\.zoom\)\{display:none\}/.test(html), 'S5: zoom-to-focus');
  assert.ok(/<option value="">ALL PANES · GRID<\/option>/.test(region) && /#shippane'\)\.addEventListener\('change', \(ev\) => setZoom\(ev\.target\.value \|\| null\)\)/.test(region), 'S5: the pane dropdown is the focused mode');
  // S7 fit width + font ±
  assert.ok(/function fitWidth\(t\)/.test(region) && /function bumpScale\(t, delta\)/.test(region) && /id="fitw"/.test(region) && /id="fontminus"/.test(region) && /id="fontplus"/.test(region), 'S7: A− / A+ / Fit');
  // S8 next/prev + [ ] keys
  assert.ok(/function cyclePane\(dir\)/.test(region) && /ev\.key === '\['/.test(region) && /ev\.key === '\]'/.test(region) && /id="shipprev"/.test(region) && /id="shipnext"/.test(region), 'S8: ◀ ▶ + [ ] cycle panes');
  // S9 switcher strip
  assert.ok(/function renderSwitcher\(\)/.test(region) && /function updateSwitcherActive\(\)/.test(region) && /id="switcher" role="tablist"/.test(region), 'S9: the pane switcher strip');
  // S10 quick keys (one raw char, no Enter, arm-gated)
  assert.ok(/class="qk" data-char="\$\{ch\}"/.test(app) && /for \(const b of qkBtns\) b\.addEventListener\('click', \(\) => send\(b\.dataset\.char, false\)\)/.test(app) && /for \(const b of qkBtns\) b\.disabled = !armed;/.test(app), 'S10: one-tap raw keys into the pty, gated on ARM');
  // S12 link LED
  assert.ok(/function updateShipDot\(\)[\s\S]*?dot\.className = `link-led \$\{cls\}`/.test(region) && /class="ledtext"/.test(region), 'S12: the ship link LED');
  // S13 bus throughput (the cascade) + S14 headless rendering + S15 phone
  assert.ok(/function renderCascade\(ship\)/.test(app) && /class="barmeter"/.test(app) && /Bus throughput/.test(app), 'S13: the segmented bus-throughput meter');
  assert.ok(/function ndjEventToLines\(v\)/.test(region) && /function writeHeadless\(t, bytes\)/.test(region) && /if \(t\.sum\.headless\)/.test(region), 'S14: headless (stream-json) panes render as readable lines');
  assert.ok(/if \(deviceMode\(window\.innerWidth\) === 'phone'\) setZoom\(/.test(region), 'S15: a phone starts in focused mode');
  // S4 PAUSE: frames buffer per tile while paused (a snap collapses the buffer), resume flushes in order
  assert.ok(/id="pause" type="button"/.test(region) && /function setPaused\(on\)/.test(region) && /t\.pending = \[\{ t: 'snap', b64, seq \}\]/.test(region) && /\(t\.pending = t\.pending \|\| \[\]\)\.push\(\{ t: 'out', b64, seq \}\)/.test(region) && /\(f\.t === 'snap' \? writeSnap : writeOut\)\(t, f\.b64, f\.seq\)/.test(region), 'S4: pause buffers snap/out per tile and resume flushes');
  // S11 clients bar. This used to be a documented PARTIAL: the bar showed this console plus
  // whatever the pane roster named, because the console DROPPED the two frames that carry the
  // truth — `clients` fell into a `_ => {}` in run_ship and `whoami` was discarded in the
  // adapter. Both are frozen flag-wire v1, so consuming them was not a wire change. The
  // renderer keeps the ORIGINAL BRIDGE's name (bridge/viewer/assets/app.js:348) so a
  // bridge-identifier parity grep finds it, not just the capability oracle.
  assert.ok(/id="clients" aria-label="Consoles on this bridge"/.test(region) && /function renderClients\(model\)/.test(app), 'S11: the clients bar and its renderer');
  // it consumes the SHIP's report, not an approximation assembled on the console
  assert.ok(/clients: ship\.clients,/.test(app) && /myClientId: typeof ship\.console_client_id === 'number' \? ship\.console_client_id : undefined,/.test(app), 'S11: the bar is fed from the ship\'s own client list + this console\'s id within it');
  assert.ok(/import \{ groupClients, SOURCE \} from '\.\/clients\.mjs';/.test(app), 'S11: the grouping is a testable module, not inline in the renderer');
  // the bridge's grouping semantics survive the port: ×N duplicates, (you), and an
  // approximate bar that admits what it is instead of passing for the real list
  assert.ok(/g\.n > 1 \? ` <span class="cnt">&times;\$\{g\.n\}<\/span>`/.test(app) && /\(you\)/.test(app), 'S11: duplicates counted, YOU marked');
  assert.ok(/const lbl = approx \? 'Consoles · partial' : 'Consoles';/.test(app), 'S11: a fallback bar is labelled partial, never presented as the ship\'s answer');
  assert.ok(/if \(!model\.youKnown\)/.test(app) && /which is me/.test(app), 'S11: when the ship never named this console, the bar says so rather than guessing a row');
  assert.ok(/\n\s*\.clients-bar \.client-box\.named\{border-style:dashed\}/.test(html) && /\n\s*\.clients-bar \.client-box\.unknown\{border-color:var\(--warn\)/.test(html), 'S11: a named console and an unidentifiable row are visually distinct from a reported client');
  // …and the renderer must actually ITERATE the model. Measured 2026-09-07: replacing the
  // loop head with `for (const g of [])` — a renderer that emits the label and zero client
  // boxes — left every assertion above GREEN (the strings live inside the now-dead loop)
  // AND left the gate's own sup_S11_clients_bar reporting PRESENT, because its box counter
  // accepts any non-empty <span> and the label span is one. Pinning the loop head is what
  // makes this suite able to fail on a gutted capability.
  assert.ok(/for \(const g of model\.boxes\) \{/.test(app), 'S11: the renderer iterates the grouped model — not a dead loop with the right strings inside it');
  // THE SILENT-SHIP CLOCK (#396 render half). A ship that never reported is Online and says
  // nothing else, so at six hours it read identically to one docked thirty seconds ago.
  assert.ok(/import \{ silenceOf \} from '\.\/silence\.mjs';/.test(app), 'silence: the decision is a testable module, not inline');
  assert.ok(/dockAgeMs: typeof s\.dock_age_ms === 'number' \? s\.dock_age_ms : null,/.test(app), "silence: #396's field is typed, and an unknown stays null rather than becoming a zero");
  // the LINK arm must CONSUME it — the whole finding of #395 was that pinning a computation
  // is not pinning its use, so this anchors on the rendered expression inside linkBadge
  assert.ok(/const q = silenceOf\(s\);/.test(app) && /const clock = q \? ` · <span class="silent \$\{esc\(q\.level\)\}"/.test(app), 'silence: linkBadge renders the clock');
  assert.ok(/return `<span class="linkb live"><span class="dot ok"><\/span>LIVE\$\{clock\}<\/span>`;/.test(app), 'silence: and the Online badge actually interpolates it — not a variable computed and dropped');
  // it must be in the card hash or the clock renders once and then never ticks
  assert.ok(/silenceKey\(s\)\]\);/.test(app) && /function silenceKey\(s\) \{/.test(app), 'silence: the card repaints when the displayed clock changes');
  // severity is carried in COLOUR too — a duration alone is easy to skim past
  assert.ok(/\n\s*\.linkb \.silent\.warn\{color:var\(--warn\)\}/.test(html) && /\n\s*\.linkb \.silent\.crit\{color:var\(--crit\)\}/.test(html) && /\n\s*\.linkb \.silent\.new\{color:var\(--text-secondary\)\}/.test(html), 'silence: new/warn/crit are visually distinct');
  // and it must NOT be dressed as a freshness claim — `fresh` means summary_age_ms on this card
  assert.ok(!/silent[^`"]{0,20}fresh/i.test(app), 'silence: the clock never calls itself fresh — it measures the ABSENCE of a report');
  // S14 before any stream: a headless tile shows its own [init] line, replaced by the first snap
  assert.ok(/term\.write\(`\\x1b\[2m \[init\] pane=\$\{sum\.label \|\| sum\.id\} model=/.test(region) && /\$\{sum\.headless \? ' headless' : ''\}/.test(region), 'S14: EVERY tile carries a readable [init] header before its first snap (space-padded: rows glue together in textContent)');
  assert.ok(/return `\\x1b\[2m \[init\] session=/.test(region) && /out \+= `\\x1b\[38;5;79m ▸ /.test(region), 'S14: every projected line keeps a whitespace boundary around its marker');
  assert.ok(/const readable = \(text\) => \{[\s\S]*?ndjEventToLines\(JSON\.parse\(s\)\)/.test(app) && /class="fb transcript"/.test(app), 'S14: the ACTIVITY feed projects NDJSON rows to readable lines');
  // S2 counts panes by tile: the switcher chips point at panes with data-sw, never data-pane
  assert.ok(/class="swchip chip" data-sw=/.test(region) && !/class="swchip[^"]*" data-pane=/.test(region), 'S2: chips use data-sw (a pane is counted once)');
  // S5: the tiles container IS the focus stage; the grid option reads as the back control
  assert.ok(/class="tiles focus-stage" id="shiptiles"/.test(region), 'S5: .focus-stage');
  // each tile owns its scrollback surface
  assert.ok(/<pre class="scrollback" hidden><\/pre>/.test(region) && /t\.el\.querySelector\('pre\.scrollback'\)/.test(region), 'per-tile scrollback <pre>');
  assert.ok(/\['1', '2', '3', '4', '5', '6', '7', '8', '9', 'y', 'n'\]/.test(app), 'S10: quick keys 1-9, y, n');
});

// §9.8-adjacent (operator 2026-09-07): the remote ACCOUNTS/USAGE panel, per ship — the console
// analogue of the term's NOSTROMO-LINK panel. PR1 is DISPLAY ONLY: the bars/marker/mode/badges
// render from the ship's already-polled /api/usage; the ACTIVATE / AUTO<->MANUAL / ENABLED
// controls are PR2. These pins are the regression guard for the data path + the render wiring.
test('ACCOUNTS/USAGE panel: display (bars/marker/ENABLED) + PR2 CONTROLS (armed ACTIVATE / AUTO-MANUAL; ENABLED display-only)', () => {
  // the builder takes (usage, ctl) and is wired into renderCascade with the control gate
  assert.ok(/function accountsCascadeHtml\(usage, ctl\)/.test(app), 'the ACCOUNTS panel builder exists (usage + ctl)');
  assert.ok(/accountsCascadeHtml\(ship\.usage, accountsCtl\(ship\)\)/.test(app), 'renderCascade renders the panel with its control gate');
  const fn = app.slice(app.indexOf('function accountsCascadeHtml(usage, ctl)'), app.indexOf('function renderCascade(ship)'));
  assert.ok(fn.length > 400, 'non-vacuity: the builder body was found');
  // ---- DISPLAY (PR1 behaviour, still holds) ----
  assert.ok(/Array\.isArray\(u\.accounts\)/.test(fn) && /u\.autoswap === true/.test(fn), 'reads the per-account array + the autoswap mode');
  assert.ok(/a\.is_active/.test(fn) && /a\.auto_enabled/.test(fn) && /a\.label/.test(fn), 'reads is_active/auto_enabled/label');
  assert.ok(/usageBarRow\('5h', a && a\.five_hour\)/.test(fn) && /usageBarRow\('7d', a && a\.seven_day\)/.test(fn), 'both 5h and 7d windows render');
  assert.ok(/function usageBarRow\(tag, w\)/.test(app) && /class="acct-track"/.test(app) && /width:\$\{v\}%/.test(app), 'the bar is a CSS track+fill (not block glyphs — font-coverage)');
  assert.ok(/on \? '●' : '·'/.test(fn), 'active marker is the covered ● / · pair');
  assert.ok(/util >= 90 \? 'crit' : util >= 70 \? 'warn' : 'ok'/.test(app), 'bar colour tiers: >=90 crit, >=70 warn, else ok');
  // ---- PR2 CONTROLS ----
  // the gate: control/xo scope AND not global-read-only; the armed flag comes from the shared arm
  assert.ok(/function accountsCtl\(ship\)/.test(app) && /scope === 'control' \|\| scope === 'xo'/.test(app) && /globalReadOnly/.test(app), 'accountsCtl gates on control/xo scope + not global-read-only');
  // ACTIVATE is a real button ONLY for an inactive, live-token account, carrying the label
  assert.ok(/const canActivate = canControl && !on && \(a && a\.state\) !== 'needs_login'/.test(fn), 'ACTIVATE offered only for an inactive, live-token account');
  assert.ok(/data-usage-activate="\$\{esc\(label\)\}"/.test(fn) && /class="acct-activate acct-ctl"/.test(fn), 'ACTIVATE button carries the account label');
  // AUTO/MANUAL is a live toggle when controllable
  assert.ok(/data-usage-autoswap="\$\{autoswap \? '0' : '1'\}"/.test(fn) && /acct-mode acct-ctl/.test(fn), 'AUTO/MANUAL is a live toggle when controllable');
  // both controls are ARM-gated (disabled until armed) and refreshArm tracks them at 500 ms
  assert.ok(/const dis = armed \? '' : ' disabled';/.test(fn), 'the controls render disabled until armed');
  assert.ok(/querySelectorAll\('#drillcascade \.acct-ctl'\)\) b\.disabled = !armed/.test(app), 'refreshArm tracks the account controls with the shared arm');
  // ENABLED/DISABLED stays DISPLAY-ONLY — no write attribute (there is no /usage/enabled route)
  assert.ok(/\? 'ENABLED' : 'DISABLED'/.test(fn) && !/data-usage-enabl/i.test(app), 'ENABLED is display-only — no per-account enable endpoint');
  // the delegated handler enforces a confirm and posts to the console usage routes — label / bool only
  assert.ok(/async function onAccountControlClick\(e\)/.test(app) && /document\.addEventListener\('click', onAccountControlClick\)/.test(app), 'the delegated account-control handler is wired');
  // bound the slice to the handler body (up to its registration) so the arm/confirm assertions
  // can't be satisfied by a DIFFERENT function further down the file
  const h = app.slice(
    app.indexOf('async function onAccountControlClick'),
    app.indexOf("document.addEventListener('click', onAccountControlClick)"),
  );
  assert.ok(h.length > 200 && h.length < 4000, 'the handler body was isolated (non-vacuity)');
  assert.ok(/window\.confirm\(/.test(h), 'a confirm gates the control action');
  assert.ok(/armState\.isArmed\(Date\.now\(\)\)/.test(h), 'the handler re-checks the arm at click time');
  assert.ok(/\/usage\/swap`/.test(h) && /body: JSON\.stringify\(\{ label \}\)/.test(h), 'ACTIVATE posts {label} to /usage/swap (never the uuid)');
  assert.ok(/\/usage\/autoswap`/.test(h) && /body: JSON\.stringify\(\{ enabled: enable \}\)/.test(h), 'AUTO/MANUAL posts {enabled} to /usage/autoswap');
  // the autoswap-reverts-on-restart caveat is surfaced when controllable
  assert.ok(/acct-caveat/.test(fn) && /reverts to MANUAL if the ship's broker restarts/.test(fn), 'the autoswap-reverts-on-restart caveat is shown');
  // per-tile wall bar derives from the active account (PR1 latent fix, still holds)
  assert.ok(/active\.five_hour/.test(app), 'shipUsage derives the per-tile bar from the active account');
});

test('P2.1 mockup fidelity: sweep pills · segmented meter · card anatomy · drill cascade · footer STARDATE/ONLINE · ANSWER ALL', () => {
  // (1) sweep pills
  assert.ok(/id="themetoggle"/.test(html) && /id="themename"/.test(html) && /function cycleTheme\(\)/.test(app) && /getElementById\('themetoggle'\)\.addEventListener\('click', cycleTheme\)/.test(app), '◱ THEME cycles + shows the current name');
  assert.ok(/id="inboxpill"/.test(html) && /ip\.hidden = badgeKnown && openCount === 0/.test(app) && /textContent = badgeKnown \? String\(openCount\) : `\$\{openCount\}\+\?`/.test(app), '⚑ N INBOX from the same count as the heading, hidden only at a KNOWN zero');
  assert.ok(/id="onlinepill"/.test(html) && /function renderFleetOnline\(total, online\)/.test(app) && /`ONLINE · \$\{online\}\/\$\{total\}` : 'ONLINE · 0 SHIPS'/.test(app) && /else if \(online > 0\) cls = 'warn';/.test(app), '● ONLINE names the readout (the mockup word) with the count; the dot hue says all / some / none');
  assert.ok(/class="pill-btn sw-pill fleet dark" id="onlinepill"/.test(html) && /class="pill-btn sw-pill alt" id="inboxpill"/.test(html) && /class="pill-btn sw-pill" id="linkpill"/.test(html), 'the sweep pills carry the mockup\'s .sw-pill');
  assert.ok(/\.cmdbar \.pill-btn \.lbl,\.cmdbar \.pill-btn \.tname\{display:none\}/.test(at700), '≤700 every sweep pill collapses to its glyph / dot / count');
  // (2) segmented meter · (3) cards
  assert.ok(/function meterHtml\(done, total, label\)/.test(app) && /class="seg\$\{i < on \? ' on' : ''\}"/.test(app) && /\[data-theme="lcars"\] \.meter \.seg\.on\{background:var\(--accent-3\)\}/.test(html), 'segmented gold DoD meter');
  assert.ok(/<div class="stripe" aria-hidden="true"><\/div>/.test(app) && /\.ship \.stripe\{[^}]*width:14px/.test(html) && /\.ship\.online \.stripe\{background:var\(--ok\)\}/.test(html) && /\.ship\.active \.stripe\{background:var\(--accent\)\}/.test(html) && !/\.ship::before/.test(html), '14px health stripe as a real .stripe element (blue/orange/gold/grey families)');
  assert.ok(/class="cn">/.test(app) && /class="cw" title="\$\{esc\(what\)\}"/.test(app) && /class="cm" title="model">\$\{esc\(p\.model \|\| '\?'\)\}/.test(app), 'crew chips: .cn node · .cw topic (ellipsis + title) · .cm model (? when unreported)');
  assert.ok(/class="state-tag \$\{st\}"/.test(app) && /STATE_LABEL = \{ online: 'Online', active: 'Active', stale: 'Stale', dark: 'Dark' \}/.test(app) && /class="state-tag none">No plan/.test(app), 'state-tag pills ONLINE / ACTIVE / STALE / DARK / No plan');
  assert.ok(/function linkBadge\(s\)/.test(app) && /class="linkb live"/.test(app) && /LINK LOST/.test(app), 'derived link badge LIVE / STALE · age / LINK LOST');
  assert.ok(/class="id6">· \$\{esc\(id6\(s\.instance_id\)\)\}/.test(app), 'UNIDENTIFIED · id6 anatomy');
  assert.ok(/\[data-theme="lcars"\] \.ship \.call\{font-size:16px/.test(html) && /\[data-theme="lcars"\] \.ship\{background:var\(--surface\);border:none;border-radius:var\(--radius-panel\)\}/.test(html), 'LCARS card: display-face callsign, elbow radius, no flat border');
  // (4) drill: bands, name pill, LIVE FEED well, cascade
  assert.ok(/\[data-theme="lcars"\] \.panel-h\{background:var\(--accent-4\)/.test(html) && /\[data-theme="lcars"\] #drillview \.htitle\{background:var\(--accent\)/.test(html) && /<span class="hlabel">Drill-in<\/span>/.test(html), 'accent-4 header bands + the name pill');
  assert.ok(/class="wtab" title="LIVE FEED · \$\{esc\(paneName\(sum\)\)\}">◤ LIVE FEED · /.test(app) && /\[data-theme="lcars"\] \.well \.wtab\{background:var\(--accent-3\)/.test(html) && /\.well \.wtab\{[^}]*text-overflow:ellipsis/.test(html), 'the LIVE FEED gold tab on every terminal tile (ellipsis WITH the full label as title)');
  assert.ok(/Roster · \$\{lastRanked\.length\} node/.test(app) && /class="chip \$\{chip\[0\]\}"/.test(app) && /\['online', 'RDY'\]/.test(app) && /\['stale', 'STALE'\]/.test(app) && /\['dark', 'LOST'\]/.test(app), 'ROSTER · N NODES with RDY / STALE / LOST pills + ages');
  assert.ok(/class="tlog"/.test(app) && /\.tlog b\{color:var\(--text-secondary\)/.test(html), 'labelled TRAFFIC list');
  // the metric row still carries sha · DoD · steps · ● fresh, but the OK colour is now EARNED:
  // an absent dod/steps block reads '—' rather than '0/0', and an uncomputable age says so
  assert.ok(/● fresh \$\{esc\(m\.freshness\)\}/.test(app) && /class="unavail">● freshness unknown/.test(app), 'header metric row: sha · DoD · steps · ● fresh Ns, and "freshness unknown" when there is none');
  assert.ok(/esc\(hasDod \? fmtBar\(m\.dod\) : '—'\)/.test(app) && /esc\(hasSteps \? fmtBar\(m\.steps\) : '—'\)/.test(app), 'an unreported dod/steps block reads — , never a fabricated 0/0');
  assert.ok(/const topicOf = \(p\) => \{[\s\S]*?workers\.find/.test(app), 'crew chips: topic from the pane or the summary workers, model badge when present');
  // (5) footer
  // REVERSED by operator directive 2026-09-07: "put the online - 1/1 in the left bottom corner in
  // the orange panel. also remove the stardate reference". The derived date readout and its clock
  // maths are gone; ONLINE is what leads the ribbon. Asserted as the inverse rather than deleted,
  // so neither the element nor the computation can return unnoticed.
  assert.ok(/id="footonline"/.test(html), '● ONLINE is on the ribbon');
  assert.ok(!/id="stardate"/.test(html), 'and the date readout is gone from the markup');
  assert.ok(!/function stardate\(/.test(app) && !/renderStardate/.test(app), 'and its computation is gone from app.js, not just the span');
  const footInner = /<footer id="lcars-foot"[^>]*>([\s\S]*?)<\/footer>/.exec(html);
  assert.ok(footInner && /^<span class="online/.test(footInner[1].trim()), 'ONLINE is the FIRST child of the orange footer');
  // ANSWER ALL
  assert.ok(/id="answerall"/.test(html) && /CONFIRM · answer \$\{targets\.length\}/.test(app) && /if \(!label\) continue;/.test(app), 'ANSWER ALL with the second-press CONFIRM rule; empty free text never sent');
});

test('OP-15 in the viewer: an UNKNOWN question count is never rendered as a confident zero', () => {
  // The server sends `open_questions: null` when it CANNOT READ a ship's inbox, alongside
  // open_questions_known / open_questions_last_known / inbox_state. `|| 0` in the render layer
  // turns that into "nothing pending" — the exact confusion OP-15 removed one layer down.
  assert.ok(!/openQuestions: s\.open_questions \|\| 0/.test(app), 'the `|| 0` coercion is GONE');
  assert.ok(/openQuestions: typeof s\.open_questions === 'number' \? s\.open_questions : null/.test(app), 'null is preserved as null');
  for (const f of ['open_questions_known', 'open_questions_last_known', 'inbox_state'])
    assert.ok(app.includes(f), `the viewer consumes the server's ${f}`);
  // one predicate, used by every consumer, so the three facts cannot drift apart
  assert.ok(/const inboxUnknown = \(s\) => !s\.openQuestionsKnown;/.test(app) && /const needsYou = \(s\) => inboxUnknown\(s\) \|\| \(s\.openQuestions \|\| 0\) > 0;/.test(app), 'a single inboxUnknown / needsYou predicate');
  // the CARD: unknown renders "⚑ ?", a real count renders the number, a known zero renders nothing
  assert.ok(/const qBadge = qUnknown/.test(app) && /class="qbadge unknown"/.test(app) && /⚑ \?<\/span>/.test(app), 'unknown → a ⚑ ? badge');
  assert.ok(/: q\s*\?\s*`<span class="qbadge">⚑ \$\{q\}<\/span>`\s*: ''/.test(app), 'a real count → the number; a known zero → no badge');
  assert.ok(/last known \$\{lastKnown\}/.test(app), 'the unknown badge carries the last figure we could stand behind');
  // the attention GROUPING and the auto-select both treat unknown as "go and look"
  assert.ok(/const groupOf = \(s\) => \(s\._hc\.card === 'dark' \? 'dark' : needsYou\(s\) \? 'needs' : 'running'\)/.test(app), 'an unreadable inbox lands in NEEDS YOU, not RUNNING');
  // the SWEEP CHIP reports a lower bound rather than a false total
  assert.ok(/if \(inboxUnknown\(s\)\) openqUnknownShips\+\+;\s*else openq \+= s\.openQuestions \|\| 0;/.test(app), 'only known counts are summed');
  assert.ok(/⚑ \$\{openq\}\$\{openqUnknownShips \? '\+\?' : ''\}/.test(app), 'the chip shows N+? when part of the fleet is unreadable');
  // the FLEET badge reads the server's own known-flag, and never hides on an unknown
  assert.ok(/const badgeKnown = data\.open_badge_known !== false && data\.unknown !== true;/.test(app), 'the fleet badge asks the server whether it is the real total');
  assert.ok(/ip\.hidden = badgeKnown && openCount === 0;/.test(app), 'the INBOX pill hides only on a KNOWN zero — "cannot see" must stay visible');
  assert.ok(/at least \$\{openCount\} open · \$\{unreadable \|\| '\?'\} ship\(s\) unreadable/.test(app), 'the heading says "at least N" when the total is unknown');
  // the count itself comes from the SERVER's badge, not from counting the received list —
  // the received set is only a lower bound on the fleet's pending total
  assert.ok(/const openCount = typeof data\.open_badge === 'number' \? data\.open_badge : r\.openBadge;/.test(app), 'the authoritative open_badge is preferred over a local recount');
  // THE INCIDENT ITSELF: an empty card list may only say "no open questions" when the server
  // vouches the badge is the true total. `{"open_badge":0,"questions":[]}` from an unreadable
  // fleet must NOT render as the calm empty state.
  assert.ok(/const empty = !badgeKnown/.test(app), 'the empty state branches on badgeKnown FIRST');
  assert.ok(/No questions <b>received<\/b>/.test(app) && /not<\/b> "nothing pending"/.test(app), 'an unvouched empty inbox says RECEIVED, and says it is not "nothing pending"');
  assert.ok(/\.qempty\.unknown\{border-style:solid;border-color:var\(--warn\)/.test(html), 'and it does not look like the calm empty state');
  // THE WORSE VARIANT (found by the sweep, not by me): the badge is VOUCHED and non-zero but no
  // cards arrived — ships report questions this console never received. Saying "no open
  // questions" there contradicts the screen's own heading and is the incident verbatim.
  assert.ok(/: openCount > 0\s*\?/.test(app) && /question\(s\) reported by ships but NOT received<\/b>/.test(app), 'a vouched non-zero badge with no cards says REPORTED BUT NOT RECEIVED');
  // the server writes plain-English alerts for exactly these states; they were discarded unread
  assert.ok(/const alerts = Array\.isArray\(data\.alerts\) \? data\.alerts : \[\];/.test(app) && /class="qalert /.test(app), "the server's inbox alerts are rendered");
  assert.ok(/id="qalerts"/.test(html) && /\.qalert\{border:1px solid var\(--warn\)/.test(html) && /\.qalert\.high\{border-color:var\(--crit\)\}/.test(html), 'and styled, with high severity distinct');
  // and the card hash notices a known<->unknown flip, or the poll reconcile would not repaint
  assert.ok(/s\.openQuestions, s\.openQuestionsKnown, s\.openQuestionsLastKnown, s\.inboxState/.test(app), 'the card hash covers the unknown fields');
  // VISUALLY distinct in every theme: a real count is solid, an unknown one is hollow with a ?
  // (anchored per rule: the first cut of this assertion matched the LCARS rule too, so deleting
  //  the BASE rule left it green — a mutation run caught it)
  assert.ok(/\n\s*\.qbadge\.unknown\{background:transparent;color:var\(--warn\);border:1px dashed var\(--warn\);padding:0 5px\}/.test(html), 'BASE unknown badge: hollow + dashed, not the solid fill of a real count');
  assert.ok(/\n\s*\[data-theme="lcars"\] \.qbadge\.unknown\{background:transparent;color:var\(--warn\);border:1px dashed var\(--warn\)\}/.test(html), 'and its own LCARS rule');
  assert.ok(/#inboxpill\.unknown\{border-color:var\(--warn\)/.test(html) && /\[data-theme="lcars"\] \.qbadge\.unknown\{/.test(html) && /\[data-theme="lcars"\] \.cmdbar #inboxpill\.unknown\{/.test(html), 'and distinct under LCARS too, not only the token default');
});

test('OP-15 follow-ups: the drill-in never asserts a state it cannot see', () => {
  // (a) a tile's "● LIVE" proves only that the BROWSER's socket opened. A ship whose own link is
  // down would otherwise show a frozen last-known screen tagged green LIVE.
  assert.ok(/let shipLinkDown = false;/.test(app), 'the console<->ship link is tracked separately from the browser socket');
  // the identifier is now paneName(sum) — operator 2026-09-07, "use their nicknames" — but the
  // property this guards is the STATE, not the string: a dark ship's tile must open LAST KNOWN.
  assert.ok(/if \(shipLinkDown\) setTileState\(t, 'lost', `○ LAST KNOWN · \$\{paneName\(t\.sum\)\}`\);/.test(app), 'a tile on a dark ship opens as LAST KNOWN, not LIVE');
  assert.ok(!/`[○●][^`]*\$\{t\.sum\.id\}`/.test(app), 'and no tile state line prints a raw pane id');
  assert.ok(/const linkDownNow = hc\.card === 'dark' \|\| hc\.kind === 'LinkLost' \|\| hc\.kind === 'Unpaired';/.test(app), 'the link state is re-read from the ship every poll');
  assert.ok(/if \(t\.state === 'live' && shipLinkDown\) setTileState\(t, 'lost'/.test(app) && /else if \(t\.state === 'lost' && !shipLinkDown && t\.ws && t\.ws\.readyState === 1\)/.test(app), 'existing tiles are re-badged both ways as the link drops and returns');
  // (b) an unreported plan block is not "0 of 0 done"
  assert.ok(/const hasDod = !!\(plan\.dod && \(plan\.dod\.total != null \|\| plan\.dod\.done != null\)\);/.test(app), 'dod presence is asked of the summary, not inferred from a coerced 0');
  assert.ok(/const hasSteps = !!\(plan\.steps &&/.test(app), 'and the same for steps');
  // and — the gap my own first pass left — the flags must actually GATE the rendered markup.
  // Computing hasDod and then printing fmtBar(m.dod) unconditionally passes a presence-only test.
  assert.ok(/DoD <b>\$\{esc\(hasDod \? fmtBar\(m\.dod\) : '—'\)\}<\/b>/.test(app), 'an unreported DoD renders as — , not 0\/0');
  assert.ok(/steps <b>\$\{esc\(hasSteps \? fmtBar\(m\.steps\) : '—'\)\}<\/b>/.test(app), 'and an unreported step count renders as —');
  // (c) freshness only earns the OK colour when there IS a freshness
  assert.ok(/<span class="unavail">● freshness unknown<\/span>/.test(app), 'a missing freshness stamp says unknown instead of a green fresh');
  assert.ok(/\.unavail\{/.test(html), 'and the unavailable state is styled');
  // (d) TIMESTAMPS, found by the render and not by the grep: the server sends
  //     summary_age_ms: 0 AND re-stamps last_seen_ms on every FAILED poll, so a ship at
  //     failed_polls=82 / reachable=false rendered a green "fresh 0s" beside its LINK LOST
  //     badge. Every age claim is now gated on the link, not on the number being present.
  assert.ok(/const linkDown = \(s\) => s\.reachable === false \|\| s\.stale === true;/.test(app), 'the link is judged from the explicit reachable/stale signals');
  assert.ok(/const freshText = \(s\) => \(linkDown\(s\) \? '—' : fmtAge\(s\.summaryAgeMs\)\);/.test(app), 'an unreachable ship states no age');
  assert.ok(/m\.freshness && !linkDown\(ship\)/.test(app), 'and the drill only paints the green fresh stamp when the console can actually see the ship');
  // non-vacuity: every age site must go through the gate, none straight to fmtAge
  const ageSites = app.match(/esc\(freshText\(s\)\)/g) || [];
  assert.ok(ageSites.length >= 3, `every rendered age goes through the link gate (found ${ageSites.length})`);
  assert.ok(!/fresh <b class="tnum">\$\{esc\(fmtAge/.test(app), 'no card metric renders a raw age');
});

test('P1 (i) §3.4: rail current-section via IntersectionObserver (.sel + aria-current); scroll honours reduced motion', () => {
  assert.ok(/function initRail/.test(app) && /new IntersectionObserver\(/.test(app), 'an IntersectionObserver drives the rail');
  assert.ok(/p\.classList\.toggle\('sel', on\)/.test(app) && /setAttribute\('aria-current', 'true'\)/.test(app), '.sel + aria-current on the matching pill');
  assert.ok(/behavior: reducedMotion\(\) \? 'auto' : 'smooth'/.test(app), 'scrollIntoView honours reduced motion');
});

// ============ ROUND 7: section bands, and expanding one ship's bridge to the window ============

test('every drill section carries the SAME band, not three different treatments', () => {
  // The operator's complaint was that the purple section band is applied inconsistently. Measured
  // against the served tree: .panel-h carried it, the feed headers carried a lighter
  // --surface-raised strip, and the pane grid carried nothing, which is why that region read as
  // undelineated. One fill, one face, one padding, on all three.
  const band = /\[data-theme="lcars"\] \.feed \.fh,\s*\n?\s*\[data-theme="lcars"\] \.shipbar\{([^}]*)\}/.exec(html);
  assert.ok(band, 'the feed headers and the pane-grid bar share one band rule');
  // REVERSED by operator directive 2026-09-07: "You keep purple for section headers and avoid the
  // use of purple within sections." These two bars sit INSIDE the drill-in, under its own purple
  // .panel-h, and painting them accent-4 too made the section read as one continuous purple slab.
  // They keep the band's SHAPE — same face, same padding, so the regions stay delineated, which is
  // what this test was written to protect — and only the fill drops to the interior surface.
  assert.match(band[1], /background:var\(--surface-raised\)/, 'interior bars take the interior surface, NOT the section purple');
  assert.ok(!/background:var\(--accent-4\)/.test(band[1]), 'and specifically not accent-4, which now marks section heads only');
  // OPERATOR DECISION 2026-09-08: the LCARS small-UI face is now Inter (--font-body). The test's
  // intent — ONE consistent face across all drill bands — still holds; only the face changed.
  assert.match(band[1], /font-family:var\(--font-body\)/, 'one consistent band face (Inter) — operator ruled Inter supersedes the mockup display face');
  assert.match(band[1], /padding:8px 14px/, "the mockup's band padding");
  assert.match(html, /\[data-theme="lcars"\] \.panel-h\{[^}]*background:var\(--accent-4\)/, '.panel-h keeps the band it already had');
  // the pane grid has to say WHAT the section is, or a band with only controls is still unlabelled
  assert.match(app, /class="bandtitle">Live feed</, 'the pane-grid band carries the section title');
});

test('the ship bridge expands to fill the window, and stays USABLE when it does', () => {
  assert.match(html, /<button class="hexpand" id="drillexpand"/, 'the control exists');
  // top-RIGHT of the ship-bridge header: it must sit after .hmeta, which takes margin-left:auto
  const header = /<div class="panel-h">[\s\S]*?id="drillexpand"[\s\S]*?<\/div>/.exec(html);
  assert.ok(header, 'the drill header block is findable');
  assert.ok(
    header[0].indexOf('id="drillsub"') < header[0].indexOf('id="drillexpand"'),
    'the button comes after the meta, i.e. hard right',
  );
  assert.match(html, /\.panel-h \.hexpand\{[^}]*order:99\}/, 'and stays right even when the band wraps');

  // A LAYOUT toggle, not the Fullscreen API — everything must stay mounted so the controls keep working.
  assert.match(app, /const EXPANDED_CLASS = 'bridge-expanded'/, 'expanding is a class on <body>');
  assert.ok(!/requestFullscreen|webkitRequestFullscreen/.test(app), 'not the Fullscreen API, which exits for reasons the console cannot see');
  assert.match(html, /body\.bridge-expanded #drillview\{[^}]*position:fixed[^}]*inset:8px/, 'the panel fills the app window');
  assert.match(html, /body\.bridge-expanded #drillview \.panel-b\{[^}]*overflow:auto/, 'its body scrolls rather than clipping');
  // The section banding must still read when the region fills the window.
  assert.match(html, /body\.bridge-expanded #drillview \.panel-h\{[^}]*position:sticky/, 'the band stays visible while the body scrolls');

  // The icon is DRAWN. U+26F6 is covered by no font on the Linux box this console runs on, so a
  // glyph-only control would render as a tofu box and mean nothing.
  assert.match(html, /\.panel-h \.hexpand::before\{content:""[^}]*border:1\.5px solid currentColor/, 'the icon is CSS, not a character');
  assert.ok(!/id="drillexpand"[^>]*>[^<\s]/.test(html), 'the button ships no text glyph');

  // Reversible from anywhere, and never left stranded over an empty panel.
  assert.match(app, /ev\.key === 'Escape' && document\.body\.classList\.contains\(EXPANDED_CLASS\)/, 'Esc collapses');
  assert.match(app, /document\.body\.classList\.remove\('bridge-expanded'\)/, 'losing the ship collapses it');
  // aria-pressed makes it one toggle to a screen reader rather than two unrelated buttons
  assert.match(html, /id="drillexpand"[\s\S]{0,220}aria-pressed="false"/, 'it ships as an unpressed toggle');
  assert.match(app, /setAttribute\('aria-pressed', on \? 'true' : 'false'\)/, 'and the state is announced');
});

// ============ ROUND 8: band deltas, and collapsible right-column blocks ============

test('the drill band opens flush-left and carries no shouting badge', () => {
  // The health dot led the band and pushed the name pill in, breaking the mockup's flush-left
  // inset. It moved to the END of the band — same signal, beside the freshness stamp.
  // Anchored to #drillview, NOT to "the first .panel-h in the document". It used to be the
  // latter, which was true only for as long as the drill happened to own the first band on the
  // page; the Fleet Wall becoming a real .panel put a band above it and this test began
  // asserting about the WRONG ELEMENT — reporting a flush-left regression in a band that has no
  // drill title in it at all. A test has to name its subject.
  const drill = /<div class="panel" id="drillview">[\s\S]*?<\/section>/.exec(html);
  assert.ok(drill, 'the #drillview block is findable');
  const header = /<div class="panel-h">[\s\S]*?<\/div>/.exec(drill[0]);
  assert.ok(header, 'the drill header block is findable');
  assert.ok(
    header[0].indexOf('id="drilltitle"') < header[0].indexOf('id="drilldot"'),
    'the name pill comes BEFORE the health dot, so the band starts flush left',
  );
  assert.match(html, /\.panel-h #drilldot\{[^}]*order:98\}/, 'and it is ordered to the tail of the band');
  // the dot is not deleted: removing the signal would be a different change from moving it
  assert.match(app, /getElementById\('drilldot'\)\.className = `dot \$\{hc\.dot\}`/, 'the health writer still runs');

  // The plan state was a filled pill; the mockup's band carries no state badge at all.
  assert.match(html, /#drillsub \.plan-pill\{[^}]*background:transparent[^}]*border:none/, 'demoted to meta weight in the drill band');
  assert.ok(!/#drillsub[^{]*\{[^}]*display:none/.test(html), 'demoted, not deleted — the fact is kept');
  // and ONLY in the drill band: the wall cards' plan pills are in the mockup and must not move
  assert.match(html, /\.ship .*\.plan-pill|\.plan-pill\{/, 'the base .plan-pill rule still exists for the wall');
});

test('the expand control reads at the band weight, not as a dark chip', () => {
  const rule = /\[data-theme="lcars"\] \.panel-h \.hexpand\{([^}]*)\}/.exec(html);
  assert.ok(rule, 'the lcars expand rule exists');
  assert.match(rule[1], /background:transparent/, 'no filled chip on an already-busy band');
  assert.ok(!/background:var\(--surface-raised\)/.test(rule[1]), 'specifically not the raised surface it used to carry');
  // the accent fill is reserved for ENGAGED, where weight carries meaning
  assert.match(html, /\.hexpand\[aria-pressed="true"\]\{[^}]*background:var\(--accent-3\)/, 'engaged still fills');
});

test('collapse targets each block by ID, because the three blocks are NOT the same shape', () => {
  // A generic `.panel.collapsed .panel-b` is a NO-OP on FLEET LINK (no .panel-b) and misses the
  // Inbox entirely (not a .panel). These assertions pin the shapes the allow-list depends on, so
  // the day one of them is refactored the test fails rather than the feature going quietly dead.
  assert.match(html, /<div class="panel dock" id="dockview">\s*\n\s*<div class="panel-h">/, '#dockview is a canonical panel');
  assert.match(html, /id="dockview"[\s\S]{0,600}?<div class="panel-b" id="dockbody">/, 'and its body is a .panel-b');
  const roster = /<div class="panel roster" id="rosterview">[\s\S]*?\n      <\/div>/.exec(html);
  assert.ok(roster, '#rosterview block findable');
  assert.ok(!/panel-b/.test(roster[0]), 'FLEET LINK has NO .panel-b — a generic rule would no-op here');
  assert.match(roster[0], /<ul id="rosterlist">[\s\S]*?class="buslog"/, 'its content is two direct children');
  // The Inbox was NOT a .panel — a bare .section-head over two siblings — which is why a generic
  // rule missed it entirely. The operator saw the consequence in a render: it sat between two
  // panels that both carried the purple band and had none itself. It is canonical now, so the
  // shapes that still differ are FLEET LINK's (asserted above) and this one's history.
  assert.match(html, /<div class="panel" id="questionsview">\s*\n\s*<div class="panel-h">/, 'the Inbox now has the canonical band');
  assert.match(html, /<div class="panel-b" id="questionsbody">/, 'and a real body to fold');

  // the rules name each block's REAL body region
  assert.match(html, /body\.dock-collapsed #dockview \.panel-b\{display:none\}/, 'dock hides its .panel-b');
  assert.match(html, /body\.link-collapsed #rosterview #rosterlist,\s*\n\s*body\.link-collapsed #rosterview \.buslog\{display:none\}/, 'fleet link hides BOTH its direct children');
  // composes with the existing no-ships precedent rather than replacing it
  assert.match(html, /body\.no-ships #rosterview \.buslog\{display:none\}/, 'the no-ships rule is untouched');
});

test('collapsing never mutates the DOM, and the Inbox is deliberately not collapsible', () => {
  // Removing or rewriting nodes would destroy cardEls / answered / confirmArmed and a half-typed
  // dock form. Collapse is a body class and CSS, nothing else.
  const fn = /function setBlockCollapsed\([\s\S]*?\n\}/.exec(app);
  assert.ok(fn, 'setBlockCollapsed exists');
  assert.ok(!/innerHTML|remove\(\)|removeChild|replaceChildren/.test(fn[0]), 'it mutates no nodes');
  assert.match(fn[0], /document\.body\.classList\.toggle\(cls, !!collapsed\)/, 'a body class drives it');

  // The allow-list is literal, and the Inbox is NOT in it: collapsing the inbox would leave
  // ANSWER ALL — which lives in its toolbar — above hidden cards whose :checked state survives.
  const list = /const COLLAPSIBLE = \{([^}]*)\}/.exec(app);
  assert.ok(list, 'the allow-list is literal, not derived from a selector');
  assert.match(list[1], /dock:/, 'dock may collapse');
  assert.match(list[1], /link:/, 'fleet link may collapse');
  // ANSWERED. The Inbox was held out because collapsing it puts ANSWER ALL — a live bulk-submit
  // — above hidden cards whose radio :checked state survives display:none untouched. The
  // operator has since asked for the band and its collapse explicitly, so it is the fourth
  // region on the SAME mechanism, and the hazard is closed rather than accepted.
  assert.match(list[1], /inbox:/, 'the Inbox is now the fourth collapsible region');
  assert.match(html, /body\.inbox-collapsed #answerall[^{]*\{display:none\}/, 'ANSWER ALL is hidden while the body is folded (collapsed or empty)');
  // in CSS, NOT via the `hidden` property — renderQuestions re-sets that on every poll and
  // would put the control straight back above the hidden cards
  const aa = /if \(aa\) aa\.hidden = /.exec(app);
  assert.ok(aa, 'renderQuestions still owns the hidden property, which is why CSS is the lever');
  // and folding must never make an unread question invisible: the count stays in the head
  assert.match(html, /body\.inbox-collapsed #questionsview \.panel-h \.count[^{]*\{display:inline\}/, 'the count badge survives the fold');

  // transient by construction: a persisted collapse can hide a question across a reload
  assert.ok(!/localStorage|sessionStorage/.test(fn[0]), 'collapse state is not persisted');

  // it is a real toggle to a screen reader, and says which region it controls
  assert.match(html, /class="hcollapse"[^>]*data-collapse="dock"[^>]*aria-expanded="true"[^>]*aria-controls="dockbody"/, 'dock button is a wired toggle');
  assert.match(html, /class="hcollapse"[^>]*data-collapse="link"[^>]*aria-controls="rosterlist buslog"/, 'link button names both regions it hides');
  // chevron drawn in CSS for the same reason the expand icon is
  assert.match(html, /\.panel-h \.hcollapse::before\{content:""[^}]*border-left:1\.5px solid currentColor/, 'the chevron is CSS, not a glyph');
});

// ============ ROUND 9: fill the available space ============

test('the aside stretches, and FLEET LINK is what grows into it', () => {
  // Measured before the change: the column stopped at its content and left ~424px (expanded) to
  // ~999px (collapsed) of dead black beneath FLEET LINK.
  assert.match(html, /main\.workspace > aside\.col\{align-self:stretch;min-height:0\}/, 'the ASIDE stretches to the column; overflow lives in the expanded panel content region, not here');
  // SUPERSEDED by the fit-to-window directive. `align-items:start` was kept and worked around
  // with a local `align-self` precisely so the wall and drill were not stretched — but that same
  // property is what stopped the columns reaching the window height, which is the defect the
  // operator reported. The grid now stretches and the shell is viewport-locked, so the columns
  // fill rather than overflow; the `align-self` rule stays and is simply no longer load-bearing.
  assert.match(html, /main\.workspace\{[^}]*align-items:stretch/, 'the grid stretches its columns');
  assert.ok(!/main\.workspace\{[^}]*max-width:\d+px/.test(html), 'and is no longer width-capped');

  // THIRD STATE OF THIS RULE, and the arc is the useful part.
  //   1. Nothing grew: the column ended at its content and left ~424-999px of dead black BENEATH
  //      Fleet link.
  //   2. FLEET LINK grew (#474-era): that band closed and an identical one opened INSIDE the panel
  //      — 174px at 1440x900 with a one-node roster.
  //   3. #492 stopped it growing again, which is state 1 in new clothes: "the fleet link now has
  //      dead space underneath".
  // States 1-3 were three placements of the SAME slack, and the operator rejected each in turn.
  // The resolution is not a fourth placement: the panel grows AND the ROWS absorb the growth
  // ("just autosize the ships in it to expand equally"), so there is no leftover anywhere to put.
  // Measured at 1440x900: one-node roster — 0px inside the list, 0px beneath the panel; six-node —
  // rows all 34px, still 0 and 0. Asserted as all three facts together, because any one of them
  // alone is satisfied by a state the operator has already rejected.
  // STATE 5 (operator 2026-09-07, reversing STATE 4): "when anything is collapsed dont let it
  // STATE 6 (operator 2026-09-07, reconciling the two directives). #517's "nothing grows" was the
  // far end of the swing and it left FLEET LINK small over a 469px void: "the text with the
  // scrollbar should expand to fill the dead space." The model is between the extremes — a
  // COLLAPSED/EMPTY panel is a fixed thin header, an EXPANDED panel with scrollable content GROWS
  // to fill. FLEET LINK (roster + traffic) grows; the DOCK (a form, no scrollable content) stays
  // natural. Proven RED->GREEN by bin/check-right-column-expand-fill.mjs (state 1: 469px void ->
  // FLEET LINK 660px filling; a stretching COLLAPSED panel is caught too).
  assert.match(html, /main\.workspace > aside\.col > #rosterview\{flex:1 1 auto;min-height:0/, 'FLEET LINK GROWS to fill — roster + traffic scroll within');
  assert.match(html, /main\.workspace > aside\.col > #dockview\{flex:0 0 auto;min-height:0\}/, 'the DOCK is a form, natural height, never a grower');
  assert.match(html, /body\.has-questions:not\(\.inbox-collapsed\):not\(\.inbox-empty\) main\.workspace > aside\.col > #questionsview\{flex:1 1 auto\}/, 'the inbox GROWS only while it has cards and is neither collapsed nor empty');
  // "The inbox is never compressed" was satisfiable while the column could GROW. Once the shell is
  // viewport-locked on every theme it is not: held rigid at 734px the inbox left 107px for the dock
  // and the roster — less than their two heads — so they were CUT instead, 253px unreachable,
  // measured under CRT at 1440. Priority now means it takes the largest share (its basis is much
  // the biggest, so it absorbs least of any shortfall) and yields by SCROLLING its own body rather
  // than by cutting its neighbours. Asserted with the body, because growth without the scroll is
  // the version that clips.
  assert.match(html, /main\.workspace > aside\.col > #questionsview\{flex:0 0 auto;min-height:0\}/, 'the inbox base is fixed — collapsed or empty it is a thin header, not a void');
  // an EMPTY inbox folds its body like a collapsed one, so 0-open reads as just the header band
  assert.match(html, /body\.inbox-empty #questionsview \.panel-b\{display:none\}/, 'a 0-open inbox folds to its header (operator: "0-open = just the header")');
  assert.match(html, /#questionsview > #questionsbody,#dockview > #dockbody\{flex:1 1 auto;min-height:0;overflow:auto\}/, 'the growable panel bodies carry their own overflow (the scrollbar-ed content)');
  assert.match(html, /#rosterview #rosterlist\{flex:1 1 auto;min-height:0;overflow:auto;display:flex/, 'the roster list takes FLEET LINK\'s grown height and scrolls within it');
  // CORRECTED 2026-09-07. This asserted `flex:1 0 auto` and PASSED while the operator was
  // photographing the void. It was not wrong about the source — :393 really did say that, and
  // measurement on a real console in real Chrome showed the BOX was already exact: one ship
  // 321.5px in a 321.5px pane, four ships 80.6/80.6/80.6/79.6. It was wrong about the SUBJECT.
  // The visible row stayed 17.3px at every N, because `align-items:center` centred the content
  // in a box that painted nothing. A grep cannot see that, and no edit to this line can either.
  // What this line can honestly assert is the share arithmetic; `1 1 0` replaces `1 0 auto`
  // because basis-0 makes the shares exactly equal (80.4x4) rather than content-biased, and
  // min-height + the list's overflow keep a long roster scrolling rather than squashing.
  // THE VISIBLE-SHARE PROPERTY IS NOT ASSERTED HERE. It is measured from real geometry by
  // bin/check-fleet-link-rows-fill.mjs, which fails on the build this line passed on.
  assert.match(html, /\.roster li\{[^}]*flex:1 1 0[^}]*\}/s, 'the ROWS take an equal share of the pane (basis 0 = exactly 1/N)');
  assert.match(html, /\.roster li\{[^}]*min-height:\d+px[^}]*\}/s, 'and keep a floor so a long roster scrolls instead of squashing');
});

test('a COLLAPSED block never stretches into a tall empty box', () => {
  // The trap in stretching the column at all: a 38px header strip told to grow becomes a tall
  // titled void. Collapsing takes the block out of the running.
  assert.match(html, /body\.link-collapsed main\.workspace > aside\.col > #rosterview\{flex:0 0 auto\}/, 'a collapsed fleet link does not grow');
  assert.match(html, /body\.dock-collapsed main\.workspace > aside\.col > #dockview\{flex:0 0 auto\}/, 'nor a collapsed dock');
});

test('"no inbox messages" is decided in ONE place, and unknown is not empty', () => {
  // A layout decision now rides on this predicate, which is exactly how `openCount === 0` would
  // become the 47-minute incident again in a new costume.
  const m = /const inboxEmpty = ([^;]+);/.exec(app);
  assert.ok(m, 'the predicate exists and is named');
  const p = m[1];
  assert.match(p, /badgeKnown/, 'the server must VOUCH the badge is the true total');
  assert.match(p, /openCount === 0/, 'the total is zero');
  assert.match(p, /alerts\.length === 0/, 'no alert about a ship it cannot read');
  assert.match(p, /r\.cards\.length === 0/, 'and nothing was received');
  // exactly one writer, so it can never be re-spelled somewhere looser
  assert.equal((app.match(/classList\.toggle\('inbox-empty'/g) || []).length, 1, 'one writer only');
  assert.equal((app.match(/const inboxEmpty =/g) || []).length, 1, 'one definition only');

  // The strict predicate buys exactly one thing, and it must never fire on an unreadable inbox:
  // only a VOUCHED empty shrinks its notice to the compact row.
  assert.match(html, /body\.inbox-empty \.qempty\{padding:9px 12px;font-size:12px/, 'a vouched-empty notice goes compact');
  // the unknown notice carries `qempty unknown` and body.inbox-empty is false in that state, so
  // the compaction cannot reach it — assert the state that makes that true
  assert.match(app, /class="qempty unknown"/, 'the unreadable notice is a distinct, louder card');
  assert.match(app, /⚑ \?/, 'and carries the unknown flag rather than a confident one');
});

// ============ S2.13 — type directly into the selected XO tile (SIMPLE ZOOM) ============
test('type-into-XO-tile: the zoomed XO term captures keystrokes and routes them through the arm + one-time-confirm + send-input path', () => {
  const fn = app.slice(app.indexOf('async function buildZoomControl'), app.indexOf('function shipUsage(s)'));
  assert.ok(fn.length > 400, 'buildZoomControl body found (non-vacuity)');
  // the ONE-TIME XO confirm (option 1): a single window.confirm on the first send after arming,
  // gated on the xoConfirm setting AND zoomArm not already in the 'xo' state; once confirmed it flows
  assert.ok(/function ensureXoConfirm\(\)/.test(fn), 'a one-time XO-confirm helper exists');
  assert.ok(/!settings\.console\.xoConfirm \|\| zoomArm\.state === 'xo'/.test(fn), 'confirm is one-time (skipped once armed-xo) and honours the setting');
  assert.ok(/zoomArm\.armXo\(/.test(fn) && /window\.confirm\(/.test(fn) && /zoomArm\.confirmXo\(/.test(fn), 'the confirm uses the second-arm armXo/confirmXo gate');
  // the keystroke capture on the ZOOMED TERM itself (a display-only disableStdin xterm)
  const cap = fn.slice(fn.indexOf('TYPE DIRECTLY INTO THE TILE'));
  assert.ok(cap.length > 200, 'the direct-capture block was found');
  assert.ok(/termEl\.addEventListener\('keydown'/.test(cap), 'keystrokes are captured on the tile');
  assert.ok(/if \(!zoomArm\.isArmed\(Date\.now\(\)\)\) return;/.test(cap), 'unarmed → the key keeps its normal scroll/navigate default (no capture)');
  // a printable char → one send(char,false); a named/editing key → sendKey(); Ctrl-C/D → the control keys
  assert.ok(/ev\.key\.length === 1.*send\(ev\.key, false\)/s.test(cap), 'a printable char is sent as one keystroke, no Enter');
  assert.ok(/NAMED_KEY\[ev\.key\].*sendKey\(NAMED_KEY\[ev\.key\]\)/s.test(cap), 'a named key routes through sendKey');
  assert.ok(/sendKey\(\/\[cC\]\/\.test\(ev\.key\) \? 'C-c' : 'C-d'\)/.test(cap), 'Ctrl-C / Ctrl-D map to the control keys');
  // the editing keys the console ControlKey set now supports (backspace/tab/arrows) are all mapped
  assert.ok(/Enter: 'enter'/.test(fn) && /Backspace: 'backspace'/.test(fn) && /Tab: 'tab'/.test(fn) && /Escape: 'esc'/.test(fn), 'Enter/Backspace/Tab/Esc are mapped');
  assert.ok(/ArrowUp: 'up'/.test(fn) && /ArrowDown: 'down'/.test(fn) && /ArrowLeft: 'left'/.test(fn) && /ArrowRight: 'right'/.test(fn), 'the four arrows are mapped');
  // the send/control POSTs reuse the console send-input path; char sends carry confirm:true (server xo-gate)
  assert.ok(/\/usage\/swap`/.test(app), 'sanity: the app is the full console build');
  assert.ok(/function send\(text, pressEnter\)[\s\S]*?\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/input`[\s\S]*?confirm: true/.test(fn), 'send() posts to /input with confirm:true');
  assert.ok(/function sendKey\(key\)[\s\S]*?\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/control`/.test(fn), 'sendKey() posts to /control');
  // the tile shows a live-typing cue when armed, and it is a LOCAL zoom arm (never the drill-in arm)
  assert.ok(/t\.classList\.toggle\('typing', armed\)/.test(fn), 'the tile gets a live-typing cue when armed');
  assert.ok(/const zoomArm = new ArmState\(\)/.test(app) && /LOCAL arm state for ZOOM/.test(app), 'ZOOM uses a dedicated local arm, never the drill-in control panel arm');
  // crew tiles stay read-only — buildZoomControl (and thus the capture) is only built for the XO
  assert.ok(/if \(z\.isXo\) buildZoomControl\(/.test(app), 'only the XO tile gets the interactive control + capture; crew stays read-only');
});

// ============ ROUND 10: no control is labelled with a glyph the client cannot render ============

test('every control icon is DRAWN; no U+26F6 or U+23F8 is typed anywhere', () => {
  // `fc-list ':charset=26F6'` and `:charset=23F8` both return ZERO fonts on the Linux box this
  // console runs on, so a typed glyph paints as a tofu square — and the per-tile zoom was
  // glyph-ONLY, so it read as nothing at all. Comments count too: the divergence check measures
  // occurrences in the SERVED bytes, which include them.
  assert.ok(!/⛶/.test(app) && !/⛶/.test(html), 'no U+26F6 anywhere, comments included');
  assert.ok(!/⏸/.test(app) && !/⏸/.test(html), 'no U+23F8 anywhere, comments included');

  // the icons exist and are built from borders + currentColor, so they follow every theme and
  // every engaged state without a per-theme rule each
  for (const cls of ['icn-frame', 'icn-grid', 'icn-pause', 'icn-play']) {
    assert.match(html, new RegExp(`\\.${cls}\\{[^}]*currentColor`), `${cls} is drawn from currentColor`);
  }
  // all five former glyph sites now carry a drawn icon
  assert.match(app, /<span class="icn icn-frame"><\/span>Zoom/, 'toolbar zoom');
  assert.match(app, /<span class="icn icn-grid"><\/span>Grid/, 'toolbar zoom, zoomed state');
  assert.match(app, /<span class="icn icn-pause"><\/span><span class="lbl">Pause<\/span>/, 'pause button');
  assert.match(app, /class="zoom"[^>]*><span class="icn icn-frame"><\/span><\/button>/, 'the per-tile zoom, which was icon-only and read as nothing');

  // the pause label is addressed by class, not by position. `childNodes[0]` was a bare text node
  // holding the glyph; with an icon span first it would have clobbered the icon instead.
  assert.ok(!/childNodes\[0\]\.textContent/.test(app), 'no positional label writes');
  assert.match(app, /const lab = b\.querySelector\('\.lbl'\)/, 'the label is addressed by class');
  assert.match(app, /icn\.className = 'icn ' \+ \(outputPaused \? 'icn-play' : 'icn-pause'\)/, 'and the icon swaps with the state');
});

// ============ ROUND 11: the fonts the design specifies are shipped AND selectable ============

test('every font stack leads with the NAMED face, not a generic', () => {
  // This is the half that made the other two invisible: `ui-monospace` was FIRST in the body
  // stack and always resolves, so IBM Plex Mono could never have been selected even once it was
  // shipped. A generic ahead of a named face is the defect, not the fallback after it.
  assert.match(html, /body\{[^}]*font-family:'IBM Plex Mono',ui-monospace,Menlo,monospace/, 'body leads with Plex Mono');
  assert.ok(!/font-family:ui-monospace,'IBM Plex Mono'/.test(html), 'the old generic-first order is gone');
  for (const m of html.matchAll(/--font-(display|body|data):([^;]+);/g)) {
    assert.match(m[2].trim(), /^'[^']+'/, `--font-${m[1]} must lead with a quoted family, got: ${m[2].trim()}`);
  }
});

test('--font-data is DEFINED, and every reference resolves to a shipped face', () => {
  // It was referenced seven times and defined none. Every use is `var(--font-data,ui-monospace,
  // monospace)` — valid CSS with a fallback, so nothing errored and the design's data face was
  // silently never selected. That is a fidelity bug, not a rendering fault.
  const defs = [...html.matchAll(/--font-data:\s*([^;]+);/g)].map((m) => m[1].trim());
  assert.ok(defs.length >= 2, `--font-data must be defined (base :root + lcars), found ${defs.length}`);
  for (const d of defs) assert.match(d, /^'IBM Plex Mono'/, 'and defined to the design face first');
  const refs = (html.match(/var\(--font-data/g) || []).length;
  assert.ok(refs >= 7, `the references are still there (${refs})`);
});

test('the faces the stacks name are actually self-hosted', () => {
  const css = read('assets/fonts.css');
  // A stack naming a face nobody ships is the same defect in a new place, so tie the two together.
  for (const fam of ['Antonio', 'Inter', 'IBM Plex Mono', 'Silkscreen']) {
    assert.ok(css.includes(`font-family: '${fam}'`), `${fam} has an @font-face`);
  }
  // IBM Plex Mono is NOT variable on Google Fonts: each weight is its own file. Assert the three
  // shipped weights point at three DISTINCT files, or a copy-paste would silently serve one
  // weight under three names.
  // The icon face (#501) is declared under EVERY family name — including Plex Mono — scoped by
  // unicode-range to the console's 32 symbol codepoints, and once per DECLARED weight because Chrome buckets a
  // family's faces by weight before applying unicode-range. Those rules are a separate, deliberate
  // category: they point at one shared STATIC file on purpose. Counting them here turned this
  // assertion into 6 !== 3 and would have been "fixed" by deleting the icon coverage, so the match
  // is scoped to the LATIN faces and the original intent — one distinct file per Plex weight — is
  // asserted unchanged below.
  const plex = [...css.matchAll(/font-family: 'IBM Plex Mono';[^}]*?font-weight: (\d+);[^}]*?url\('([^']+)'\)/gs)]
    .filter((m) => !/nostromo-flag-icons\.woff2/.test(m[2]));
  assert.equal(plex.length, 3, 'three Plex LATIN weights declared (500 deliberately not shipped)');
  assert.deepEqual(plex.map((m) => m[1]).sort(), ['400', '600', '700'], 'the weights the console asks for');
  assert.equal(new Set(plex.map((m) => m[2])).size, 3, 'three DISTINCT files — Plex Mono is not a variable font');

  // Silkscreen is the CRT theme's face; LCARS keeps Antonio. Scoping it matters — a pixel face
  // is a strong choice the design does not ask for in light or dark.
  assert.match(html, /:root\[data-theme="crt"\] \{[^}]*--font-display:'Silkscreen'/, 'Silkscreen is scoped to crt');
  assert.match(html, /:root\[data-theme="lcars"\]\{[^}]*--font-display:'Antonio'/s, 'LCARS keeps Antonio');
});

test('a declared face must also be CONSUMED, or it is 16 KB that nothing can request', () => {
  // Caught live: --font-display was defined for crt and NOTHING under crt used var(--font-display),
  // so the headings resolved to the body stack and Silkscreen stayed `unloaded` with
  // document.fonts.check false. Shipping a font is declare + serve + REFERENCE; the first two
  // alone look exactly like success.
  assert.match(html, /\[data-theme="crt"\] h2,\[data-theme="crt"\] \.eyebrow,\[data-theme="crt"\] \.htitle[^{]*\{font-family:var\(--font-display\)\}/, 'crt consumes its display face');
  assert.match(html, /\[data-theme="crt"\] body\{font-family:var\(--font-body\)\}/, 'and its body face');
  // every --font-* variable that is DEFINED must be referenced somewhere, in any theme
  for (const m of html.matchAll(/--font-(display|body|data):/g)) {
    assert.ok(html.includes(`var(--font-${m[1]}`), `--font-${m[1]} is referenced, not just defined`);
  }
});

// ============ THE CONSOLE HOME — the DEFAULT landing view (PR-A, operator 2026-09-08) ============
// The zoomed single XO term as the console's landing surface (realizes proposed-home-mockup.html),
// with keystroke PASSTHROUGH (no per-message arm). These guard the four properties that make it
// correct: it is a full-bleed view; it is the DEFAULT landing; the passthrough is NO-ARM; and the
// existing views (home/ship/simple) stay reachable + unbroken. Each is RED-provable (delete the
// feature → the assert fires).
function sliceFn(src, sig) {
  const i = src.indexOf(sig);
  if (i < 0) return '';
  let d = 0; const j = src.indexOf('{', i);
  for (let k = j; k < src.length; k++) { if (src[k] === '{') d++; else if (src[k] === '}' && --d === 0) return src.slice(i, k + 1); }
  return src.slice(i);
}

test('console home: a full-bleed #consolehome view exists, taken out of the layout like SIMPLE', () => {
  assert.ok(/id="consolehome"/.test(html), 'the #consolehome section is mounted');
  assert.match(html, /#consolehome\.chome\{position:fixed;inset:0;z-index:200/, 'a full-bleed overlay (not a card in the workspace)');
  assert.match(html, /#consolehome\.chome\[hidden\]\{display:none\}/, 'hidden when not the active view');
  // the console view takes the workspace + simpleview OUT of the layout (display:none), same lesson as #504
  assert.match(html, /body\[data-view="console"\] main\.workspace/, 'console view drops the workspace from the layout');
  assert.match(html, /body\[data-view="console"\] #simpleview/, 'console view drops the simple overlay from the layout');
  // its chrome is hidden like SIMPLE (full screen, minimal decorations)
  assert.match(html, /body\[data-view="console"\] header\.cmdbar[\s\S]{0,160}display:none/, 'the cmdbar/rail/foot/credit are hidden in console view');
});

test('console home: it is the DEFAULT landing view (boot) and a poll-safe render is wired', () => {
  assert.match(app, /\['home', 'ship', 'simple', 'console'\]\.includes\(view\)/, 'console is a first-class view in setView');
  assert.match(app, /setView\('console'\); \/\/ the console home/, 'boot lands on the console home, not the wall');
  assert.ok(/function renderConsoleHome/.test(app), 'renderConsoleHome exists');
  assert.match(app, /dataset\.view === 'console'\) renderConsoleHome\(ranked\)/, 'the 2 s poll re-renders the console home');
  // poll-SAFE: it must NOT rebuild the live term every poll — it guards on the mounted (ship,pane)
  const rch = sliceFn(app, 'function renderConsoleHome');
  assert.ok(/cur\.dataset\.ship === z\.ship && cur\.dataset\.pane === z\.pane/.test(rch) && /updateConsoleBanner\(ranked, z\); return;/.test(rch), 'renderConsoleHome guards the mounted term (no teardown-per-poll)');
  // the term reuses the LIVE stream machinery (xterm + the shared zoom socket), so it scrolls + shows a live cursor
  const mnt = sliceFn(app, 'function mountConsoleTerm');
  assert.ok(/makeSimpleTerm\(termHost/.test(mnt) && /openZoomSocket\(st\)/.test(mnt), 'the XO term is a live xterm on the shared zoom stream');
});

test('console home: keystroke PASSTHROUGH is NO-ARM (one-time confirm, then it flows)', () => {
  const pass = sliceFn(app, 'async function buildConsolePassthrough');
  assert.ok(pass, 'buildConsolePassthrough exists');
  // NO per-message arm gate (unlike the SIMPLE zoom's buildZoomControl, which gates every send on isArmed)
  assert.ok(!/isArmed/.test(pass), 'the console passthrough never gates a send on an arm state');
  assert.ok(!/Arm control/.test(pass), 'no "Arm control" button in the console home (no arm/SEND lease)');
  // a single confirm on the first keystroke (option 1, operator-approved), honouring the xoConfirm setting
  assert.ok(/function ensureConfirm/.test(pass) && /settings\.console\.xoConfirm/.test(pass), 'a one-time confirm gates the first keystroke');
  // printable -> /input (confirm:true); named/editing keys -> /control; Ctrl-C/D -> control keys
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/input/.test(pass) && /confirm: true/.test(pass), 'printable text is a confirm:true /input write');
  assert.ok(/\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/control/.test(pass), 'named/editing keys go via /control');
  assert.ok(/ev\.key\.length === 1.*send\(ev\.key, false\)/s.test(pass), 'a printable keydown on the term sends the char (no arm)');
  assert.ok(/NAMED_KEY\[ev\.key\]/.test(pass) && /c: 'C-c', d: 'C-d'/.test(pass), 'Enter/Backspace/Tab/Esc/arrows + Ctrl-C/D route to keys');
});

test('console home: the banner + the existing views stay reachable (nothing broken)', () => {
  // banner: switcher + minimal usage + GLANCE (the belayed 3-mode grid) + HOME (the fleet wall)
  assert.ok(/id="chomeswitch"/.test(app), 'a ship/XO switcher');
  assert.ok(/id="chomeusage"/.test(app) && /shipUsageHtml\(s\)/.test(app), 'the minimal 5h/wk usage bar (wired to the active account, PR1)');
  assert.match(app, /id="chomeglance"[\s\S]{0,240}▤ GLANCE/, 'a GLANCE button — the 3-mode glance is kept reachable, not the landing');
  assert.match(app, /id="chomehome"[\s\S]{0,240}◂ HOME/, 'a HOME button to the fleet wall');
  // the console click handler routes GLANCE -> simple and HOME -> home (the belayed views are one click away)
  assert.match(app, /closest\('#chomeglance'\).*setView\('simple'\)/s, 'GLANCE reaches the 3-mode glance');
  assert.match(app, /closest\('#chomehome'\).*setView\('home'\)/s, 'HOME reaches the fleet wall');
  // the rail carries CONSOLE + HOME + SIMPLE, and the ship pills still drill in — no existing view removed
  assert.ok(/id="railconsole"/.test(app) && /id="railhome"/.test(app) && /id="railsimple"/.test(app), 'the rail has CONSOLE + HOME + SIMPLE pills');
  assert.match(app, /t\.id === 'railconsole'[\s\S]{0,120}setView\('console'\)/, 'the CONSOLE pill returns to the landing');
  assert.ok(/setView\('ship'\)/.test(app), 'ship pills still drill into a ship (existing view intact)');
});

test('console home: the brand mark is CSS-DRAWN, not an uncovered glyph (font-coverage regression guard)', () => {
  assert.ok(!/▣/.test(html) && !/▣/.test(app), 'no U+25A3 glyph (outside every @font-face unicode-range — test #33)');
  assert.match(html, /\.chome-mark\{[^}]*border:/, 'the brand mark is a CSS-drawn bordered square');
  assert.ok(/<span class="chome-mark"/.test(app), 'app.js renders the CSS mark, not a glyph');
});

test('console home: MODEL + EFFORT are changeable from the console (PR-C, /model + /effort over the passthrough)', () => {
  const pass = sliceFn(app, 'async function buildConsolePassthrough');
  // the two selectors are built into the control bar (control scope only)
  assert.ok(/id="chomemodel"/.test(pass) && /id="chomeeffort"/.test(pass), 'a MODEL and an EFFORT selector');
  // MODEL sends /model <arg>; EFFORT sends /effort <arg>; via the autocomplete-safe separated-Enter sender
  assert.ok(/function sendCommand/.test(pass), 'a slash-command sender exists');
  assert.match(pass, /sendCommand\(`\/model \$\{a\}`\)/, 'the MODEL select sends /model <arg>');
  assert.match(pass, /sendCommand\(`\/effort \$\{a\}`\)/, 'the EFFORT select sends /effort <arg>');
  // autocomplete-safe: the command is typed WITHOUT a glued Enter, then a SEPARATE /control enter submits it
  assert.match(pass, /await send\(text, false\)[\s\S]{0,120}sendKey\('enter'\)/, 'command typed then submitted by a separate Enter (autocomplete-safe)');
  // the model display→arg map MIRRORS the fleet canonical map (/model claude-opus-4-8 is live-confirmed)
  assert.match(app, /\{ label: 'Opus 4\.8', arg: 'claude-opus-4-8' \}/, 'the canonical Opus 4.8 → claude-opus-4-8 mapping');
  assert.ok(/arg: 'default'/.test(app), 'a "default (account)" model option');
  // EFFORT: xhigh is the fleet default (set at launch via --effort, OBSERVER_TERM_EFFORT) — listed
  // FIRST and labelled "(fleet default)"; ultracode is gone (operator: "no ultracode").
  const effortBlock = (app.match(/const CONSOLE_EFFORT_CHOICES = \[([\s\S]*?)\];/) || [])[1];
  assert.ok(effortBlock, 'non-vacuity: the CONSOLE_EFFORT_CHOICES array literal was found');
  const effortArgs = [...effortBlock.matchAll(/arg: '([^']+)'/g)].map((m) => m[1]);
  assert.deepEqual(effortArgs, ['xhigh', 'max', 'high', 'medium', 'low'], 'the effort choices: xhigh (fleet default) first, max still an explicit choice');
  assert.match(effortBlock, /^\s*\{ label: 'xhigh \(fleet default\)', arg: 'xhigh' \}/, 'xhigh is the FIRST effort choice, marked as the fleet default');
  assert.ok(!effortArgs.includes('ultracode') && !/ultracode/i.test(effortBlock), 'ultracode is NOT an effort choice (it must not silently return)');
  // the current model is surfaced as the MODEL placeholder (read from the pane, not invented)
  assert.match(pass, /z\.p && z\.p\.model/, 'the current model is read from the pane and shown');
});

test('console home: ACCOUNTS show + swap (addendum) — reuses PR1/PR2 usage, tokens never cross the wire', () => {
  // a banner ACCOUNTS toggle + a drawer that reuses the drill-in accountsCascadeHtml panel
  assert.ok(/id="chomeaccts"/.test(app) && /id="chomeacctdrawer"/.test(app), 'a banner ACCOUNTS toggle + a drawer');
  const rca = sliceFn(app, 'function renderConsoleAccounts');
  assert.ok(/accountsCascadeHtml\(usage, \{ canControl, armed: true \}\)/.test(rca), 'the drawer reuses the accountsCascadeHtml panel');
  assert.match(app, /if \(t\.closest\('#chomeaccts'\)\)[\s\S]{0,120}consoleAcctOpen = !consoleAcctOpen/, 'the ACCOUNTS button toggles the drawer');
  // a CONSOLE-SCOPED control handler drives the SHOWN ship (not the drill-in selectedShip)
  const cac = sliceFn(app, 'async function onConsoleAccountControlClick');
  assert.ok(cac, 'a console-scoped account control handler exists');
  assert.match(cac, /\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/usage\/swap/, 'ACTIVATE swaps the SHOWN ship via /usage/swap (PR2 endpoint)');
  assert.match(cac, /\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/usage\/autoswap/, 'AUTO/MANUAL via /usage/autoswap');
  assert.ok(/body: JSON\.stringify\(\{ label \}\)/.test(cac), 'ACTIVATE sends only the LABEL — no credential/token/uuid crosses the wire');
  assert.ok(/window\.confirm/.test(cac), 'a deliberate confirm gates the swap');
  // the drill-in handler must IGNORE console-home clicks (else it swaps the wrong ship)
  const oacc = sliceFn(app, 'async function onAccountControlClick');
  assert.match(oacc, /closest\('#consolehome'\)\) return/, 'the drill-in account handler ignores #consolehome (no wrong-ship swap)');
  // scope is resolved fresh and never assumed control for a new ship
  assert.match(app, /consoleScope = 'view'; \/\/ unknown until buildConsolePassthrough re-fetches/, 'scope resets to view on a ship switch until re-fetched');
});

test('console home: fuller keystroke vocabulary (PR-B) — newline, Home/End, Ctrl-A/E/K/U', () => {
  const pass = sliceFn(app, 'async function buildConsolePassthrough');
  // Shift+Enter → newline (LF, no submit); Alt/Option+Enter → alt-enter (ESC+CR, no submit)
  assert.match(pass, /ev\.key === 'Enter' && ev\.shiftKey[\s\S]{0,80}sendKey\('newline'\)/, 'Shift+Enter sends a non-submitting newline');
  assert.match(pass, /ev\.key === 'Enter' && ev\.altKey[\s\S]{0,80}sendKey\('alt-enter'\)/, 'Alt/Option+Enter sends a non-submitting newline');
  // Ctrl+<letter> readline editing — a/e/k/u present; c/d are the interrupt/eof
  assert.match(pass, /CTRL_KEY = \{[^}]*a: 'c-a'[^}]*e: 'c-e'[^}]*k: 'c-k'[^}]*u: 'c-u'/, 'Ctrl-A/E/K/U map to readline edits');
  // Ctrl-W/R/L are DELIBERATELY excluded (browser-reserved: close tab / reload / omnibox)
  assert.ok(!/w: 'c-w'/.test(pass) && !/r: 'c-r'/.test(pass), 'browser-reserved Ctrl-W/R are not intercepted');
  // Home/End join the named-key map
  assert.match(pass, /Home: 'home', End: 'end'/, 'Home/End are line-nav keys');
});

test('drill-in centre: GRID default + FEED alternate toggle (PR-E) — keep both, no capability lost', () => {
  // the GRID/FEED toggle in the shipbar (segmented, like the SIMPLE ALL/XOs toggle)
  assert.ok(/id="drillmodectl"/.test(app) && /data-drillmode="grid"/.test(app) && /data-drillmode="feed"/.test(app), 'a GRID + FEED segmented toggle in the shipbar');
  // GRID is the DEFAULT (drillFeed starts false)
  assert.match(app, /let drillFeed = false;/, 'GRID is the default mode (drillFeed starts false)');
  // the original-bridge GRID capability is NOT regressed: cols/rows + the tiles path stay
  assert.ok(/function setGridCols/.test(app) && /id="colsctl"/.test(app) && /id="rowsctl"/.test(app), 'the four-pane grid + Cols/Rows controls are kept');
  // applyTileGrid is FEED-aware — one cell, without disturbing the saved Cols/Rows
  const atg = sliceFn(app, 'function applyTileGrid');
  assert.ok(/drillFeed \? 1 :/.test(atg) && /if \(drillFeed\) rows = 1;/.test(atg), 'FEED lays out as a single cell; GRID restores the saved cols/rows');
  // FEED marks the controller/XO tile and shows ONLY it (CSS), dimming the grid-only controls
  const adm = sliceFn(app, 'function applyDrillMode');
  assert.ok(adm && /role === 'controller'/.test(adm) && /feed-primary/.test(adm), 'FEED = the controller/XO pane, marked feed-primary');
  assert.match(html, /#drillship\.feed-mode #shiptiles \.tile:not\(\.feed-primary\)\{display:none\}/, 'FEED shows only the curated tile');
  assert.match(html, /#drillship\.feed-mode #colsctl,#drillship\.feed-mode #rowsctl\{opacity:[.0-9]+;pointer-events:none\}/, 'the grid-only Cols/Rows are dimmed in FEED');
  // the mode is re-applied after a rebuild (so it survives a ship / pane-set change) and toggled on click
  assert.match(app, /applyDrillMode\(\); \/\/ PR-E/, 'buildShipView re-asserts the mode after a rebuild');
  assert.match(app, /closest\('#drillmodectl button\[data-drillmode\]'\)/, 'a click on the toggle switches mode');
  // the grid ResizeObserver stands aside in FEED (does not re-impose the grid)
  assert.match(app, /if \(drillFeed\) return; \/\/ FEED mode owns the layout/, 'the grid ResizeObserver yields to FEED');
});

test('drill-centre divergence is RESOLVED in the register (operator ruled keep-both; toggle is the mechanism)', () => {
  const reg = read('tools/emit-divergences.mjs');
  const i = reg.indexOf("id: 'drill-centre-pane-grid-vs-single-feed'");
  assert.ok(i >= 0, 'the item is still registered');
  const block = reg.slice(i, i + 1400);
  assert.match(block, /state: 'mockup_stale'/, 'no longer an open by_decision — resolved (live is the superset, the mockup is behind)');
  assert.ok(/KEEP BOTH/.test(block) && /toggle/i.test(block), 'the note records the operator ruling + the toggle as the mechanism');
  assert.ok(/drillFeed/.test(block) && /drillmodectl/.test(block), 'its predicate asserts the toggle actually exists (non-vacuous)');
});

test('console home DEFECT-1: paints on mount (scrollback prefetch); an empty snap never wipes to black', () => {
  // openZoomSocket: an EMPTY snap must NOT reset the term (that was the black-forever bug)
  assert.match(app, /if \(bytes && bytes\.length\) \{ st\.term\.reset\(\); st\.term\.write\(bytes\); st\.painted = true; \}/, 'an empty snap is not painted (no reset→black)');
  // mountConsoleTerm: a placeholder + a scrollback prefetch on mount
  const mct = sliceFn(app, 'function mountConsoleTerm');
  assert.ok(/loading the XO/.test(mct), 'a placeholder is written on mount (never pure-black)');
  assert.ok(/prefetchConsoleScreen\(st, z\)/.test(mct), 'the scrollback prefetch is kicked off on mount');
  // the prefetch fetches /scrollback, guards live content, skips headless, CRLF-normalizes
  const pf = sliceFn(app, 'async function prefetchConsoleScreen');
  assert.ok(pf, 'prefetchConsoleScreen exists');
  assert.match(pf, /\/api\/ships\/\$\{encodeURIComponent\(z\.ship\)\}\/scrollback\?pane=/, 'it fetches the pane scrollback (REST)');
  assert.ok(/if \(st\.painted\) return;/.test(pf), 'it never overwrites live content already painted');
  assert.ok(/st\.headless/.test(pf), 'it skips headless panes (their /scrollback is empty by design)');
  assert.ok(/\\r\\n/.test(pf), 'CRLF-normalizes for xterm (convertEol:false)');
});

test('console home DEFECT-2: a card strip is the PRIMARY XO switcher (click to swap)', () => {
  assert.ok(/id="chomecards"/.test(app), 'the card strip container is in the console home');
  const rcc = sliceFn(app, 'function renderConsoleCards');
  assert.ok(rcc, 'renderConsoleCards exists');
  assert.ok(/consoleXoList\(ranked\)/.test(rcc) && /chome-card/.test(rcc), 'one card per XO across ships (rank order)');
  assert.ok(/active/.test(rcc) && /data-ship=/.test(rcc) && /data-pane=/.test(rcc), 'cards carry ship/pane + mark the active XO');
  // clicking a card sets consoleSel + re-mounts (the swap mechanism)
  assert.match(app, /closest\('\.chome-card\[data-ship\]'\)[\s\S]{0,240}consoleSel = \{ ship: card\.dataset\.ship, pane: card\.dataset\.pane \}[\s\S]{0,80}renderConsoleHome/, 'clicking a card switches the shown XO');
  assert.match(app, /renderConsoleCards\(ranked, z\); \/\/ DEFECT-2/, 'the strip refreshes each poll (add/remove ships, move highlight)');
  // the active card carries the XO-cyan border (not grey), and the strip scrolls on overflow
  assert.match(html, /\.chome-card\.active\{border-color:#4fd0e0/, 'the active card has the XO-accent border');
  assert.match(html, /\.chome-cards\{[^}]*overflow-x:auto/, 'the strip scrolls horizontally on overflow (cards stay legible)');
});

test('console home: a per-console PLAN band summarises the shown console (like the SIMPLE ship box)', () => {
  const chh = sliceFn(app, 'function consoleHomeHtml');
  assert.ok(chh, 'consoleHomeHtml exists');
  // it resolves the shown console's ship and renders the SAME tested band the SIMPLE view uses
  assert.match(chh, /const s = \(ranked \|\| \[\]\)\.find\(\(x\) => x\.instance_id === z\.ship\)/, 'resolves the shown ship for its plan band');
  assert.match(chh, /class="chome-planwrap" id="chomeplan">\$\{shipPlanBandHtml\(s, \{ variant: 'console' \}\)\}/, 'renders shipPlanBandHtml (the SIMPLE/HOME band) for the shown console');
  // ORDER: the band sits between the XO card strip and the term stage — "at the top of the console"
  const cards = chh.indexOf('id="chomecards"');
  const plan = chh.indexOf('id="chomeplan"');
  const stage = chh.indexOf('szoom chome-stage');
  assert.ok(cards >= 0 && plan >= 0 && stage >= 0 && cards < plan && plan < stage, 'the plan band is between the card strip and the term stage');
  // it refreshes each poll (plan.summary stays live; EXPANDED preserves an open expander)
  const ucb = sliceFn(app, 'function updateConsoleBanner');
  assert.match(ucb, /getElementById\('chomeplan'\)[\s\S]{0,160}shipPlanBandHtml\(s, \{ variant: 'console' \}\)/, 'updateConsoleBanner refreshes the band each poll');
  // the expander toggle is document-delegated, so it works in the console with no per-view wiring
  assert.match(app, /closest\('\[data-shipplan-x\]'\)/, 'the plan-band expander is document-delegated (works in every view)');
  // CSS: the wrap never steals the terminal's flex height, and un-boxes the inner band (like SIMPLE)
  assert.match(html, /#consolehome \.chome-planwrap\{[^}]*flex:0 0 auto/, 'the plan band is flex:0 0 auto (never steals the term height)');
  assert.match(html, /#consolehome \.chome-planwrap \.shipplan\{[^}]*border:none/, 'the inner band is un-boxed; the wrap supplies the divider');
});

test('console home: the XO card strip is DRAG-REORDERABLE, and the order persists + drives the list', () => {
  // cards are draggable
  const rcc = sliceFn(app, 'function renderConsoleCards');
  assert.match(rcc, /draggable="true"/, 'each XO card is draggable');
  // a persisted order store, applied inside consoleXoList so the strip, cycle + resolve all follow it
  assert.match(app, /const CONSOLE_ORDER_KEY = 'flagbridge\.console\.order\.v1'/, 'a persisted console-order key');
  assert.ok(/function loadConsoleOrder\(/.test(app) && /function saveConsoleOrder\(/.test(app) && /function orderConsoleXos\(/.test(app), 'load/save/order helpers exist');
  const cxl = sliceFn(app, 'function consoleXoList');
  assert.match(cxl, /return orderConsoleXos\(out\)/, 'consoleXoList applies the operator order (so the cycle + resolve follow it too)');
  // unknown ships keep rank order after the ordered ones (stable sort, Infinity rank)
  assert.match(app, /pos\.has\(x\.ship\) \? pos\.get\(x\.ship\) : Infinity/, 'ships not in the saved order fall after the ordered ones');
  // delegated drag listeners survive the per-poll rebuild, and a drop persists + re-renders the strip
  assert.ok(/addEventListener\('dragstart'/.test(app) && /addEventListener\('dragover'/.test(app) && /addEventListener\('drop'/.test(app), 'delegated dragstart/dragover/drop handlers');
  const dropIdx = app.indexOf("addEventListener('drop'");
  const dropChunk = app.slice(dropIdx, dropIdx + 1600);
  assert.match(dropChunk, /saveConsoleOrder\(ids\)/, 'a drop persists the new order');
  assert.match(dropChunk, /renderConsoleCards\(lastRanked \|\| \[\]/, 'a drop re-renders the strip in the new order');
  assert.match(dropChunk, /ev\.clientX > r\.left \+ r\.width \/ 2/, 'drop places before/after by which half of the target the cursor is over');
  // CSS affordances: grab cursor, faded drag source, insertion outline
  assert.match(html, /\.chome-card\[draggable="true"\]\{cursor:grab\}/, 'a grab cursor signals reorderability');
  assert.match(html, /\.chome-card\.dragging\{opacity/, 'the dragged card fades');
  assert.match(html, /\.chome-card\.dropinto\{/, 'the drop target shows an insertion outline');
});
