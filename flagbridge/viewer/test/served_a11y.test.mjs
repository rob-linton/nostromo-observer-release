// node --test: the served console's ACCESSIBILITY contract — the P3 RED→GREEN gate.
//
// WHY THIS EXISTS (UX spec 2026-09-06 §6 + §9.3 "Readability/a11y" + §9.4 item 8): the
// controller's in-depth review found no headings / landmarks / live regions; a Settings dialog
// with no focus management (focus never enters, page stays tabbable, not restored); a focus
// ring at 1.24:1 on the orange LCARS sweep; `--text-ghost` failing WCAG AA wherever it carries
// instructions; touch targets 23–39px; health/selection conveyed by colour alone; and
// prefers-reduced-motion honoured only via the settings checkbox. These tests were written
// FIRST (test-first), against the served/embedded surface, so whoever lands P3 has a RED→GREEN
// gate. Sibling of served_console.test.mjs / served_login.test.mjs — same pattern: read the
// files the daemon embeds, assert the property, every scan carries a non-vacuity floor.
//
// RED/GREEN GATING — how main stays green while these are RED:
//   Tests that are EXPECTED TO FAIL until P3 lands are declared with `red(...)`, which runs
//   them as node:test TODO cases by default: they EXECUTE (so the report shows the real
//   state), but a failure is reported as `# todo`, NOT as a suite failure — so `node --test`
//   exits 0 on main. Set `A11Y_STRICT=1` to drop the TODO wrapper and make every RED case a
//   real failure (the enforcement mode for the P3 PR and for CI once P3 is in):
//       node --test flagbridge/viewer/test/served_a11y.test.mjs               # main: green
//       A11Y_STRICT=1 node --test flagbridge/viewer/test/served_a11y.test.mjs  # P3 gate: RED until fixed
//   Tests declared with plain `test(...)` are GREEN TODAY and act as regression guards.
//   Each RED case carries a `// RED until P3 lands (spec §9.3)` marker. NEVER weaken a test to
//   make it pass — fix index.html/app.js (w4's files) instead.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');
const html = read('index.html');
const app = read('assets/app.js');

const STRICT = process.env.A11Y_STRICT === '1';
const RED_NOTE = 'RED until P3 lands (spec §9.3) — set A11Y_STRICT=1 to enforce';
/** A test expected to fail until P3 lands: runs always; failure is a TODO unless A11Y_STRICT=1. */
const red = (name, fn) => test(`[RED-until-P3] ${name}`, { todo: STRICT ? false : RED_NOTE }, fn);

// ---- helpers ----------------------------------------------------------------------------

/** The text of a CSS block `selector{...}` with NO nested braces (the token blocks). */
function flatBlock(css, selectorRe) {
  const m = css.match(new RegExp(selectorRe.source + '\\s*\\{([^}]*)\\}'));
  return m ? m[1] : null;
}

/** The full brace-balanced body of `@media <query>{ ... }` (rules nest one level). */
function mediaBlock(css, query) {
  const start = css.indexOf(`@media ${query}`);
  if (start < 0) return null;
  const open = css.indexOf('{', start);
  let depth = 0;
  for (let i = open; i < css.length; i++) {
    if (css[i] === '{') depth++;
    else if (css[i] === '}' && --depth === 0) return css.slice(open + 1, i);
  }
  return null;
}

/** #rgb / #rrggbb → [r,g,b] 0-255. */
function hexToRgb(hex) {
  let h = hex.replace('#', '');
  if (h.length === 3) h = h.split('').map((c) => c + c).join('');
  const n = parseInt(h, 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}
/** WCAG 2.x relative luminance. */
function luminance([r, g, b]) {
  const lin = (c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}
/** WCAG contrast ratio (≥1). */
function contrast(fg, bg) {
  const [a, b] = [luminance(hexToRgb(fg)), luminance(hexToRgb(bg))];
  const [hi, lo] = a > b ? [a, b] : [b, a];
  return (hi + 0.05) / (lo + 0.05);
}
/** The body of `function <name>() { ... }` up to its closing brace at column 0. */
function fnBody(src, name) {
  const m = src.match(new RegExp(`function ${name}\\([^)]*\\)\\s*\\{([\\s\\S]*?)\\n\\}`));
  return m ? m[1] : null;
}

const BLOCKS = ['fleetview', 'drillview', 'questionsview', 'dockview', 'rosterview']; // Wall/Ship/Inbox/Dock/Fleet Link
const THEMES = [
  ['crt', /:root(?!\[)/],
  ['light', /:root\[data-theme="light"\]/],
  ['dark', /:root\[data-theme="dark"\]/],
  ['lcars', /:root\[data-theme="lcars"\]/],
];

// ===== (1) headings ============================================================================

red('(1) a visually-hidden <h1> names the console, and every block has one <h2>', () => {
  // RED until P3 lands (spec §9.3): today index.html has zero <h1>/<h2> and no sr-only class.
  assert.ok(/\.(sr-only|visually-hidden)\s*\{/.test(html), 'a visually-hidden utility class is defined');
  assert.ok(/<h1[^>]*class="[^"]*(sr-only|visually-hidden)[^"]*"/.test(html), 'a visually-hidden <h1> is present');
  // One <h2> per block, in DOM order: each block's extent runs to the next block's id.
  const pos = BLOCKS.map((id) => [id, html.indexOf(`id="${id}"`)]);
  assert.ok(pos.every(([, i]) => i >= 0), `all ${BLOCKS.length} blocks found (non-vacuity)`);
  const ordered = [...pos].sort((a, b) => a[1] - b[1]);
  let scanned = 0;
  ordered.forEach(([id, i], k) => {
    const end = k + 1 < ordered.length ? ordered[k + 1][1] : html.length;
    scanned++;
    assert.ok(/<h2\b/.test(html.slice(i, end)), `block #${id} carries an <h2>`);
  });
  assert.equal(scanned, BLOCKS.length, 'non-vacuity: every block scanned');
});

// ===== (2) landmarks + live region ==============================================================

test('(2a) the LCARS rail is a labelled <nav> (GREEN today — regression guard)', () => {
  // the rail stopped being a list of sections and became the ship switcher (operator 2026-09-07),
  // so its label names ships now. The property under test is that the nav IS labelled, not the word.
  assert.ok(/<nav[^>]*id="lcars-rail"[^>]*aria-label="[^"]+"/.test(html), 'the rail nav carries an aria-label');
});

red('(2b) <main> is labelled by a heading and the inbox <aside> is labelled', () => {
  // RED until P3 lands (spec §9.3): <main> and <aside> exist but carry no accessible name.
  assert.ok(/<main[^>]*>/.test(html) && /<aside[^>]*>/.test(html), 'main + aside present (non-vacuity)');
  assert.ok(/<main[^>]*aria-labelledby="[^"]+"/.test(html), '<main aria-labelledby> points at the visually-hidden <h1>');
  assert.ok(/<aside[^>]*aria-label="[^"]+"/.test(html), '<aside aria-label> names the Fleet Inbox');
});

red('(2c) the open-question count is a polite live region (role=status aria-live=polite)', () => {
  // RED until P3 lands (spec §9.3): #qbadge is a bare <span class="count">.
  const i = html.indexOf('id="qbadge"');
  assert.ok(i >= 0, '#qbadge present (non-vacuity)');
  const near = html.slice(Math.max(0, i - 400), i + 200);
  assert.ok(/role="status"/.test(near), '#qbadge (or its wrapper) has role="status"');
  assert.ok(/aria-live="polite"/.test(near), '#qbadge (or its wrapper) is aria-live="polite"');
});

// ===== (3) the Settings dialog ==================================================================

test('(3a) the Settings panel is role=dialog aria-modal with a name (GREEN today)', () => {
  const m = html.match(/<div class="modal-dialog"[^>]*>/);
  assert.ok(m, 'the modal-dialog element exists');
  assert.ok(/role="dialog"/.test(m[0]) && /aria-modal="true"/.test(m[0]), 'role=dialog + aria-modal');
  assert.ok(/aria-label="[^"]+"/.test(m[0]), 'the dialog has an accessible name');
});

red('(3b) the Settings dialog traps focus — an inert toggle on main/rail/sweep or a trap function', () => {
  // RED until P3 lands (spec §9.3): openSettings only flips `hidden`; the page stays tabbable.
  const inert = /\binert\b/.test(app) || /\binert\b/.test(html);
  const trap = /function\s+(trapFocus|focusTrap)\b|\b(trapFocus|focusTrap)\s*\(/.test(app);
  assert.ok(inert || trap, 'either `inert` is toggled on the background regions or a documented focus-trap function exists');
});

red('(3c) opening Settings moves focus INTO the dialog; closing RESTORES it', () => {
  // RED until P3 lands (spec §9.3): today neither handler touches focus at all.
  const open = fnBody(app, 'openSettings');
  const close = fnBody(app, 'closeSettings');
  assert.ok(open && close, 'openSettings + closeSettings exist (non-vacuity)');
  assert.ok(/activeElement/.test(open), 'openSettings records document.activeElement (the opener) to restore later');
  assert.ok(/\.focus\(/.test(open), 'openSettings moves focus into the dialog (close button / first control)');
  assert.ok(/\.focus\(/.test(close), 'closeSettings restores focus to the recorded opener');
});

// ===== (4) :focus-visible ======================================================================

test('(4a) a :focus-visible ring using --focus-ring reaches every control (GREEN today)', () => {
  const rules = html.match(/[^{}]*:focus-visible\s*\{[^}]*\}/g) || [];
  assert.ok(rules.length >= 1, 'at least one :focus-visible rule (non-vacuity)');
  const ring = rules.find((r) => /outline:\s*2px solid var\(--focus-ring\)/.test(r));
  assert.ok(ring, 'a 2px --focus-ring outline');
  // A bare `:focus-visible` selector applies to every control; otherwise the rule must list them.
  const sel = ring.slice(0, ring.indexOf('{'));
  const universal = /^\s*:focus-visible\s*$/.test(sel);
  const listed = ['.lc-pill', '.ship', '.qopt', 'button', 'input'].every((s) => sel.includes(s));
  assert.ok(universal || listed, 'the ring covers rail pills, ship cards, qopt rows, buttons and inputs');
});

red('(4b) a DISTINCT on-accent focus outline is scoped to the orange LCARS sweep/rail', () => {
  // RED until P3 lands (spec §9.3): --focus-ring is 1.24:1 on the sweep; only one global rule exists.
  assert.ok(/--on-accent\s*:/.test(html), '--on-accent token defined (non-vacuity)');
  const scoped = /\[data-theme="lcars"\][^{]*(\.cmdbar|#lcars-rail|\.lc-pill)[^{]*:focus-visible[^{]*\{[^}]*var\(--on-accent\)/;
  assert.ok(scoped.test(html), 'a :focus-visible rule scoped to the LCARS sweep/rail whose outline uses var(--on-accent)');
});

// ===== (5) prefers-reduced-motion ===============================================================

test('(5) @media (prefers-reduced-motion: reduce) is honoured in CSS, not only the settings checkbox (GREEN today)', () => {
  const body = mediaBlock(html, '(prefers-reduced-motion:reduce)') ?? mediaBlock(html, '(prefers-reduced-motion: reduce)');
  assert.ok(body, 'a prefers-reduced-motion media query exists in the served CSS');
  assert.ok(/transition:\s*none/.test(body) || /transform:\s*none/.test(body) || /scroll-behavior:\s*auto/.test(body), 'it disables motion (transition/transform/smooth-scroll)');
});

// ===== (6) touch targets =======================================================================

test('(6) ≤900px: .lc-pill / .qopt / #dockbtn / #ctlsend / .close are ≥44px targets (GREEN today)', () => {
  const body = mediaBlock(html, '(max-width:900px)');
  assert.ok(body, 'the ≤900px media block exists (non-vacuity)');
  const rules44 = (body.match(/[^{}]*\{[^}]*min-height:\s*44px[^}]*\}/g) || []);
  assert.ok(rules44.length >= 1, 'at least one 44px rule inside the block');
  let matched = 0;
  for (const sel of ['.lc-pill', '.qopt', '#dockbtn', '#ctlsend', '.close']) {
    assert.ok(rules44.some((r) => r.slice(0, r.indexOf('{')).includes(sel)), `${sel} has min-height:44px ≤900px`);
    matched++;
  }
  assert.equal(matched, 5, 'non-vacuity: all five target selectors checked');
});

// ===== (7) --text-ghost contrast ================================================================

red('(7) --text-ghost meets WCAG AA (≥4.5:1) against --surface AND --ground in every theme', () => {
  // RED until P3 lands (spec §9.3): computed from the token hex — ~3.1–3.7:1 on all four themes today.
  let scanned = 0;
  const report = [];
  for (const [name, selRe] of THEMES) {
    const block = flatBlock(html, selRe);
    assert.ok(block, `${name} token block found`);
    const tok = (k) => (block.match(new RegExp(`${k}\\s*:\\s*(#[0-9a-fA-F]{3,6})`)) || [])[1];
    const ghost = tok('--text-ghost'), surface = tok('--surface'), ground = tok('--ground');
    assert.ok(ghost && surface && ground, `${name}: --text-ghost/--surface/--ground are hex`);
    scanned++;
    const cs = contrast(ghost, surface), cg = contrast(ghost, ground);
    report.push(`${name}: ghost ${ghost} vs surface ${surface} = ${cs.toFixed(2)}:1, vs ground ${ground} = ${cg.toFixed(2)}:1`);
    assert.ok(cs >= 4.5, `${name}: --text-ghost on --surface is ${cs.toFixed(2)}:1 (< 4.5:1)`);
    assert.ok(cg >= 4.5, `${name}: --text-ghost on --ground is ${cg.toFixed(2)}:1 (< 4.5:1)`);
  }
  assert.equal(scanned, THEMES.length, `non-vacuity: all ${THEMES.length} themes measured\n  ${report.join('\n  ')}`);
});

// ===== (8) health / selection not by colour alone =============================================

test('(8a) every ship card carries a TEXT status pill, not only a coloured border (GREEN today)', () => {
  const body = fnBody(app, 'shipCardHtml');
  assert.ok(body, 'shipCardHtml exists (non-vacuity)');
  assert.ok(/class="plan-pill/.test(body), 'the card template emits a .plan-pill');
  // The pill carries interpolated TEXT (a status/plan label), not just a colour class.
  const pill = body.match(/class="plan-pill[^"]*"[^>]*>\s*\$\{[^}]+\}/);
  assert.ok(pill, 'the .plan-pill interpolates a text label');
  assert.ok(/\.plan-pill\b/.test(html), '.plan-pill is styled in the served CSS');
});

red('(8b) the selected ship card carries aria-pressed reflecting selection', () => {
  // RED until P3 lands (spec §9.3): selection is a `.sel` class + border colour only.
  const body = fnBody(app, 'shipCardHtml');
  assert.ok(body && /selectedShip/.test(body), 'the template knows the selected ship (non-vacuity)');
  assert.ok(/aria-pressed="\$\{[^}]*\}"|aria-pressed=\$\{[^}]*\}|aria-pressed="(true|false)"/.test(body), 'cards emit aria-pressed tied to selection');
});
