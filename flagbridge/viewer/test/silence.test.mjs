// THE SILENT-SHIP CLOCK — the contract behind "a ship docked six hours ago that never spoke
// must not look like one docked thirty seconds ago" (#389 → #396 server half → this).
//
// Every assertion here was mutation-proven RED. A test that cannot fail is worse than none:
// four checks in this repo have already been found unable to fail, one of them mine (#395).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { silenceOf, LEVEL, SILENT_WARN_MS, SILENT_CRIT_MS } from '../assets/silence.mjs';

const S = 1000, M = 60 * S, H = 60 * M;

test('the whole point: thirty seconds and six hours are DIFFERENT', () => {
  const young = silenceOf({ identified: false, dockAgeMs: 30 * S });
  const old = silenceOf({ identified: false, dockAgeMs: 6 * H });
  assert.ok(young && old, 'both are silent ships');
  assert.notEqual(
    young.level,
    old.level,
    'they must not render identically — that identity IS the defect this closes',
  );
  assert.equal(young.level, LEVEL.NEW, 'thirty seconds in, a harness is still coming up');
  assert.equal(old.level, LEVEL.CRIT, 'six hours in, it is the ship and not the connection');
  assert.notEqual(young.title, old.title, 'and they explain themselves differently');
});

test('the thresholds are the tick cycles, and they are boundaries not vibes', () => {
  const at = (ms) => silenceOf({ identified: false, dockAgeMs: ms }).level;
  assert.equal(at(SILENT_WARN_MS - 1), LEVEL.NEW, 'one ms under a /tick cycle is still new');
  assert.equal(at(SILENT_WARN_MS), LEVEL.WARN, 'a full /tick cycle with nothing said is a warn');
  assert.equal(at(SILENT_CRIT_MS - 1), LEVEL.WARN);
  assert.equal(at(SILENT_CRIT_MS), LEVEL.CRIT, 'a full /super-tick cycle is critical');
  assert.equal(SILENT_WARN_MS, 10 * M, 'one /tick');
  assert.equal(SILENT_CRIT_MS, 1 * H, 'one /super-tick');
});

test('a ship that HAS reported has no silent clock — its dock age is not the interesting number', () => {
  assert.equal(silenceOf({ identified: true, dockAgeMs: 6 * H }), null);
  // and the absent-field case keeps its old meaning rather than being read as "false"
  assert.equal(silenceOf({ dockAgeMs: 6 * H }), null, 'an ABSENT identified is not a silent ship');
  assert.equal(silenceOf({}), null);
  assert.equal(silenceOf(null), null);
});

test('an unknown dock age is stated, not swallowed and not turned into a zero', () => {
  // OP-15's rule applied here: the reassuring reading of a fact we do not have is the bug.
  // A bare LIVE is what made a silent ship invisible in the first place, so "I cannot say
  // how long" must still say SOMETHING.
  for (const dockAgeMs of [null, undefined, NaN, -1, 'soon']) {
    const q = silenceOf({ identified: false, dockAgeMs });
    assert.ok(q, `dockAgeMs=${String(dockAgeMs)} is still a silent ship`);
    assert.equal(q.level, LEVEL.UNKNOWN);
    assert.equal(q.age, null, 'never coerced to 0 — 0 would read as "just docked"');
    assert.notEqual(q.level, LEVEL.NEW, 'and unknown must not be quietly filed as harmless');
  }
});

test('zero is a real age, not a missing one', () => {
  const q = silenceOf({ identified: false, dockAgeMs: 0 });
  assert.equal(q.level, LEVEL.NEW, 'docked this instant');
  assert.equal(q.age, 0, 'a genuine 0 survives — only a NON-number becomes unknown');
});

test('non-vacuity: the module actually discriminates', () => {
  // Guards the file. If silenceOf ever returned a constant, or the import resolved to
  // something inert, every assertion above could pass while measuring nothing.
  const levels = new Set(
    [0, 30 * S, 11 * M, 6 * H, null].map((ms) => (silenceOf({ identified: false, dockAgeMs: ms }) || {}).level),
  );
  assert.ok(levels.size >= 4, `distinct levels across the range, got ${[...levels].join(',')}`);
  assert.equal(new Set([LEVEL.NEW, LEVEL.WARN, LEVEL.CRIT, LEVEL.UNKNOWN]).size, 4, 'the levels are distinct values');
});
