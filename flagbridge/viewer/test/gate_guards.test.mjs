// node --test: the two NON-VACUITY guards in bin/flagbridge-gate.mjs that stop the overflow
// group reporting clean over a region it never measured.
//
// WHY THIS FILE EXISTS. Collapsing a panel with `display:none` removes its whole subtree from the
// scan. Before round 8 nothing noticed: `scanned` was computed and only ever printed, never
// asserted; `cards_fit_column`'s non-vacuity was `cards.length > 0` over the ship and question
// cards COMBINED, which the six wall cards satisfy on their own; and the self-test probe is
// `position:absolute` on `<body>`, so it is detected identically at full coverage and at none.
// Every count stays at zero and the verdict stays green while the subject set quietly shrinks —
// the unfailable-check class, inside the instrument built to catch it.
//
// Measured on a live private instance, identical page, one minute apart, only the collapse
// differing (reports/orchestrator/ux-render-console-2026-09-07-r8/round8-evidence.json):
//
//   expanded baseline   regions wall=92 inbox=22 drill=118 dock=7 link=12   selftest=true  cards PASS
//   panels collapsed    regions ... dock=0 link=0                          selftest=true  cards PASS
//   + inbox hidden      regions ... dock=0 link=0 inbox=0                  selftest=true  cards FAIL
//
// The probe never moved, and `scanned` drifted only 317 -> 294 -> 272 — a 7% then 14% slide no
// threshold could tell from ordinary content variation. That is why the guard names the regions
// instead of counting elements.

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';

const here = dirname(fileURLToPath(import.meta.url));
const gate = readFileSync(join(here, '..', '..', '..', 'bin', 'flagbridge-gate.mjs'), 'utf8');

test('the overflow scan records WHICH regions it covered, by their body not their header', () => {
  const sel = /const REGION_SEL = \{([^}]*)\}/.exec(gate);
  assert.ok(sel, 'the scan declares its regions');
  // Each selector must be the region's BODY. A collapsed panel keeps its header text, so a
  // header-level selector would stay non-zero and the guard would never fire.
  assert.match(sel[1], /inbox: '#qlist'/, 'inbox is the card list, not the toolbar');
  assert.match(sel[1], /dock: '#dockview \.panel-b'/, 'dock is the panel body, not .panel-h');
  assert.match(sel[1], /link: '#rosterlist'/, 'fleet link is the roster list, not its band');
  assert.match(sel[1], /drill: '#drillview \.panel-b'/, 'drill is the panel body');
  assert.match(gate, /regions\[name\] = root \? els\.filter\(\(e\) => root\.contains\(e\)\)\.length : 0/, 'counted from the SCANNED set, not from the DOM — the two differ once anything is hidden');
  assert.match(gate, /return \{[^{}]*\bregions\b[^{}]*\};/, 'the scan result returns `regions` so the check can assert it (robust to trailing fields like page_fit)');
});

test('a region the scan never reached fails the check instead of passing quietly', () => {
  const block = /if \(page === 'console' && o\.regions\) \{[\s\S]*?\n  \}/.exec(gate);
  assert.ok(block, 'the subject-region assertion exists');
  assert.match(block[0], /const empty = required\.filter\(\(r\) => !\(o\.regions\[r\] > 0\)\)/, 'zero coverage is the failure condition');
  assert.match(block[0], /empty\.length === 0,/, 'and it is asserted, not merely printed');
  assert.match(block[0], /NOT MEASURED/, 'the detail says the region was unmeasured, not that it was clean');
  // the empty state legitimately hides the drill body and roster (body.no-ships), so the
  // required set is scoped rather than the guard being weakened for every state
  assert.match(block[0], /state === 'empty' \? \['wall', 'inbox', 'dock'\]/, 'empty-state scoping');
  assert.match(block[0], /\['wall', 'inbox', 'drill', 'dock', 'link'\]/, 'populated requires all five');
});

test('cards_fit_column asserts each subset SIZE, not that the union is non-empty', () => {
  const add = /add\(\s*'cards_fit_column',[\s\S]*?\);/.exec(gate);
  assert.ok(add, 'the check exists');
  assert.match(gate, /const shipCards = \$\$\('#wall \.ship'\)\.filter\(visible\)/, 'ship cards counted separately');
  assert.match(gate, /const qCards = \$\$\('#qlist \.qcard'\)\.filter\(visible\)/, 'question cards counted separately');
  assert.match(gate, /const subjectsOk = shipCards\.length === 6 && qCards\.length === 2/, 'both subset sizes are asserted against the fixture');
  assert.ok(!/cards\.length > 0 && overflow === 0/.test(gate), 'the old union non-vacuity is gone — six wall cards satisfied it alone');
  assert.match(add[0], /SUBJECT SET SHRANK/, 'and a shrunken subject set says so rather than reporting clean');
});

test('the self-test probe cannot substitute for either guard', () => {
  // Recorded because it is the reason both guards are needed: the probe is absolutely positioned
  // on <body>, so it is outside every collapsible region and fires identically either way. If
  // this ever changes, the comment above stops being true and this test should be revisited.
  assert.match(gate, /probe\.setAttribute\('style', 'position:absolute;left:0;top:0;width:40px/, 'the probe is absolute on body');
  assert.match(gate, /document\.body\.appendChild\(probe\)/, 'appended to body, not into a measured region');
});
