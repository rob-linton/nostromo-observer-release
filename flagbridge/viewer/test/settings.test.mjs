// node --test for the SETTINGS model (§9.7, S6.4).

import test from 'node:test';
import assert from 'node:assert/strict';
import { SettingsModel, defaultConsoleSettings, THEMES } from '../assets/settings.mjs';

test('defaults: view-safe, 5-min arm, XO confirm on, LCARS theme (operator order 2026-09-06)', () => {
  const c = defaultConsoleSettings();
  assert.equal(c.globalReadOnly, false);
  assert.equal(c.armWindowMin, 5);
  assert.equal(c.xoConfirm, true);
  assert.equal(c.reducedMotion, false);
  assert.equal(c.theme, 'lcars');
  assert.equal(THEMES[0], 'lcars', 'lcars is listed first (the default leads the picker)');
  assert.deepEqual([...THEMES].sort(), ['crt', 'dark', 'graphite', 'lcars', 'light'], 'all five themes stay selectable (graphite added 2026-09-09)');
});

test('the drill terminal grid remembers its column count (1–4, default 2), like the theme', () => {
  const s = new SettingsModel({});
  assert.equal(s.console.termCols, 2, 'default two columns (the original bridge default)');
  assert.deepEqual(s.setTermCols(3), { ok: true });
  assert.equal(s.console.termCols, 3);
  assert.equal(s.setTermCols(0).ok, false);
  assert.equal(s.setTermCols(5).ok, false);
  assert.equal(s.setTermCols('x').ok, false);
  assert.equal(s.console.termCols, 3, 'a rejected value leaves the setting alone');
  assert.equal(new SettingsModel(JSON.parse(JSON.stringify(s.toJSON()))).console.termCols, 3, 'persists through toJSON');
});

test('a persisted theme always wins over the lcars default (existing users keep their choice)', () => {
  const s = new SettingsModel({ console: { theme: 'crt' } });
  assert.equal(s.console.theme, 'crt');
  assert.equal(new SettingsModel({}).console.theme, 'lcars');
});

test('per-ship colour/nickname/read-only and local FORGET', () => {
  const s = new SettingsModel({ ships: [{ shipId: 'a' }, { shipId: 'b' }] });
  s.setColour('a', { hex: '#f00', name: 'red' });
  s.setNickname('a', 'DALLAS');
  s.setReadOnly('a', true);
  const a = s.shipsOrdered().find((x) => x.shipId === 'a');
  assert.deepEqual(a.colour, { hex: '#f00', name: 'red' });
  assert.equal(a.nickname, 'DALLAS');
  assert.equal(a.readOnly, true);
  s.forget('b');
  assert.equal(s.shipsOrdered().length, 1, 'FORGET removes only the local record');
});

test('reorder renumbers to a dense order', () => {
  const s = new SettingsModel({
    ships: [
      { shipId: 'A', order: 0 },
      { shipId: 'B', order: 1 },
      { shipId: 'C', order: 2 },
    ],
  });
  s.reorder('C', 0);
  assert.deepEqual(s.shipsOrdered().map((x) => x.shipId), ['C', 'A', 'B']);
  assert.deepEqual(s.shipsOrdered().map((x) => x.order), [0, 1, 2], 'dense');
});

test('console toggles and validated arm window / theme', () => {
  const s = new SettingsModel();
  assert.equal(s.toggle('reducedMotion'), true);
  assert.equal(s.toggle('reducedMotion'), false);
  assert.equal(s.setArmWindow(12).ok, true);
  assert.equal(s.console.armWindowMin, 12);
  assert.equal(s.setArmWindow(0).ok, false, 'below range rejected');
  assert.equal(s.setArmWindow(120).ok, false, 'above range rejected');
  assert.equal(s.console.armWindowMin, 12, 'unchanged on a rejected value');
  assert.equal(s.setTheme('dark').ok, true);
  assert.equal(s.setTheme('neon').ok, false);
  assert.ok(THEMES.includes(s.console.theme));
});

test('toJSON round-trips through the constructor', () => {
  const s = new SettingsModel({ ships: [{ shipId: 'a', nickname: 'DALLAS' }] });
  s.setArmWindow(9);
  const json = s.toJSON();
  const s2 = new SettingsModel(json);
  assert.equal(s2.console.armWindowMin, 9);
  assert.equal(s2.shipsOrdered()[0].nickname, 'DALLAS');
});
