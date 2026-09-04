// node --test for phone layout (§9.7, S6.4) — the "no horizontal scroll" guarantee.

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  deviceMode,
  fleetLayout,
  wrapText,
  statusFitsPhone,
  xoWallPhone,
  phoneArmLabel,
} from '../assets/phone.mjs';

test('deviceMode breakpoints', () => {
  assert.equal(deviceMode(390), 'phone');
  assert.equal(deviceMode(1024), 'tablet');
  assert.equal(deviceMode(1920), 'desktop');
});

test('FLEET is a single-column vertical list with no horizontal scroll', () => {
  const l = fleetLayout('phone');
  assert.equal(l.columns, 1);
  assert.equal(l.orientation, 'vertical');
  assert.equal(l.noHorizontalScroll, true);
  assert.equal(l.wrap, true);
});

test('wrapText never exceeds the column width (no sideways overflow)', () => {
  // A ≤60-char status wraps within a narrow phone card.
  const status = 'XO stalled 27 min · last tick 13:45 · usage 63% weekly';
  for (const line of wrapText(status, 32)) {
    assert.ok(line.length <= 32, `line "${line}" is ${line.length} > 32`);
  }
  // A single word longer than the width is hard-broken, still ≤ cols.
  const long = 'x'.repeat(100);
  assert.ok(wrapText(long, 40).every((l) => l.length <= 40));
  assert.equal(statusFitsPhone(status, 32), true);
});

test('XO WALL on phone is one-at-a-time with ship chips', () => {
  assert.deepEqual(xoWallPhone(4), { mode: 'single', chips: 4 });
  assert.deepEqual(xoWallPhone(20), { mode: 'single', chips: 10 }, 'capped at 10');
});

test('phone arm label reads "VIEW — hold to arm" when disarmed', () => {
  assert.equal(phoneArmLabel(false), 'VIEW — hold to arm');
  assert.equal(phoneArmLabel(true), '✎ CONTROL');
});
