// node --test for per-ship colours + text twins (§9.7).

import test from 'node:test';
import assert from 'node:assert/strict';
import { PALETTE, assignColour, shipColour, textTwin } from '../assets/colours.mjs';

test('palette has 10 distinct hues, each with a text-twin name', () => {
  assert.equal(PALETTE.length, 10);
  const hexes = new Set(PALETTE.map((p) => p.hex.toLowerCase()));
  assert.equal(hexes.size, 10, 'all hues distinct');
  assert.ok(PALETTE.every((p) => p.name && p.name.length), 'every hue is named');
});

test('assignColour is stable and wraps at 10', () => {
  assert.deepEqual(assignColour(0), PALETTE[0]);
  assert.deepEqual(assignColour(9), PALETTE[9]);
  assert.deepEqual(assignColour(10), PALETTE[0], 'wraps');
  assert.deepEqual(assignColour(0), assignColour(0), 'stable');
});

test('shipColour honours a saved override then falls back to the index hue', () => {
  // No override → index hue.
  assert.deepEqual(shipColour({}, 3), PALETTE[3]);
  // String override matching a palette hex → the named palette entry.
  assert.deepEqual(shipColour({ colour: '#228833' }, 0), PALETTE[2]);
  // A custom hex not in the palette → carried through as 'custom'.
  const custom = shipColour({ colour: '#123456' }, 0);
  assert.equal(custom.hex, '#123456');
  assert.equal(custom.name, 'custom');
  // Object override.
  assert.deepEqual(shipColour({ colour: { hex: '#000', name: 'ink' } }, 0), {
    hex: '#000',
    name: 'ink',
  });
});

test('textTwin never relies on colour alone', () => {
  assert.equal(textTwin('DALLAS', { hex: '#4477AA', name: 'blue' }), 'DALLAS (blue)');
  assert.equal(textTwin('KANE', null), 'KANE');
});
