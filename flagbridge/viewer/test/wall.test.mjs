// node --test for the XO WALL model (§9.7).

import test from 'node:test';
import assert from 'node:assert/strict';
import { WallModel, wallGrid, paletteMatch } from '../assets/wall.mjs';

const panes = (n) =>
  Array.from({ length: n }, (_, i) => ({
    shipId: `iid${i}`,
    callsign: ['DALLAS', 'KANE', 'RIPLEY', 'LAMBERT', 'ASH', 'PARKER', 'BRETT', 'HOLD', 'NOSTROMO', 'MU'][i],
    paneId: 'ctrl',
    login: 'sample-user',
    host: `test-host${i}`,
    hasReported: true,
  }));

test('wallGrid: phone single, tablet 2 cols, desktop 5 cols', () => {
  assert.deepEqual(wallGrid(500, 4), { mode: 'single', cols: 1, rows: 4 });
  assert.deepEqual(wallGrid(1200, 4), { mode: 'grid', cols: 2, rows: 2 });
  assert.deepEqual(wallGrid(1920, 10), { mode: 'grid', cols: 5, rows: 2 });
  assert.deepEqual(wallGrid(1920, 3), { mode: 'grid', cols: 5, rows: 1 });
});

test('paletteMatch filters on `callsign › pane`', () => {
  const p = panes(3);
  assert.equal(paletteMatch('kane', p).length, 1);
  assert.equal(paletteMatch('› ctrl', p).length, 3, 'matches the pane segment');
  assert.equal(paletteMatch('', p).length, 3, 'empty query returns all');
  assert.equal(paletteMatch('zzz', p).length, 0);
});

test('constructor assigns per-ship colours and selects the first', () => {
  const w = new WallModel(panes(4));
  assert.equal(w.selected, 0);
  assert.ok(w.panes.every((p) => p.colour && p.colour.hex), 'every pane coloured');
  assert.notEqual(w.panes[0].colour.hex, w.panes[1].colour.hex, 'distinct colours');
});

test('select records previous, drops the arm, and flashes the target', () => {
  const w = new WallModel(panes(4));
  w.arm();
  assert.equal(w.armed, true);
  const t = w.select(2);
  assert.deepEqual(
    { ok: t.ok, selected: t.selected, previous: t.previous, flashTarget: t.flashTarget, armDropped: t.armDropped },
    { ok: true, selected: 2, previous: 0, flashTarget: 2, armDropped: true },
  );
  assert.equal(w.armed, false, 'arm dropped on switch');
  // Re-selecting the current pane is a no-op.
  assert.equal(w.select(2).ok, false);
});

test('switchBack toggles between the last two selections', () => {
  const w = new WallModel(panes(4));
  w.select(3);
  assert.equal(w.selected, 3);
  w.switchBack();
  assert.equal(w.selected, 0);
  w.switchBack();
  assert.equal(w.selected, 3, 'toggles back');
});

test('cycle wraps with [ and ]', () => {
  const w = new WallModel(panes(3));
  w.cycle(-1); // from 0 wraps to 2
  assert.equal(w.selected, 2);
  w.cycle(1); // 2 -> 0
  assert.equal(w.selected, 0);
});

test('leader-chord digits map 1->0 … 9->8, 0->9', () => {
  const w = new WallModel(panes(10));
  w.selectByDigit(1);
  assert.equal(w.selected, 0);
  w.selectByDigit(9);
  assert.equal(w.selected, 8);
  w.selectByDigit(0);
  assert.equal(w.selected, 9);
});

test('nameplate carries colour + login@host; unreported ships say so', () => {
  const p = panes(2);
  p[0].hasReported = false;
  const w = new WallModel(p);
  const np = w.nameplate();
  assert.equal(np.callsign, 'DALLAS');
  assert.ok(np.colour.hex);
  assert.equal(np.loginHost, 'sample-user@test-host0');
  assert.equal(np.reportState, 'not-reported');
  assert.equal(np.report, 'XO has not reported yet');
});
