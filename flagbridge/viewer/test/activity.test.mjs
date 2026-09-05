// node --test: the drill-in LIVE ACTIVITY + TRAFFIC LOG feed model (S6 Stage 2a, §9.7).

import test from 'node:test';
import assert from 'node:assert/strict';
import { activityModel, busRow, trafficModel } from '../assets/activity.mjs';

test('activityModel normalizes rows and keeps console order', () => {
  const m = activityModel([
    { pane: 'crew-1', text: 'building release', n: 0, seq: 7 },
    { pane: 'crew-1', text: 'tests: 82 pass', n: 1, seq: 7 },
  ]);
  assert.equal(m.count, 2);
  assert.deepEqual(
    m.rows.map((r) => `${r.pane}:${r.text}`),
    ['crew-1:building release', 'crew-1:tests: 82 pass'],
  );
});

test('activityModel is robust to a missing/garbage input', () => {
  assert.deepEqual(activityModel(), { rows: [], count: 0 });
  assert.deepEqual(activityModel(null), { rows: [], count: 0 });
  assert.deepEqual(activityModel('nope'), { rows: [], count: 0 });
  // A row missing fields coerces to empty strings / 0, never throws.
  const m = activityModel([{}, { pane: 5, text: 9, n: '3' }]);
  assert.deepEqual(m.rows[0], { pane: '', text: '', n: 0 });
  assert.deepEqual(m.rows[1], { pane: '5', text: '9', n: 3 });
});

test('busRow formats a structured event (kind/from/summary)', () => {
  const r = busRow({
    id: 1,
    from: 'xo',
    kind: 'git_pull',
    payload: { note: 'pull at your earliest convenience', sha: 'abc1234' },
  });
  assert.equal(r.id, '1');
  assert.equal(r.kind, 'git_pull');
  assert.equal(r.from, 'xo');
  assert.equal(r.summary, 'pull at your earliest convenience');
});

test('busRow summarizes a payload with no note as compact k=v', () => {
  const r = busRow({ id: 2, kind: 'heads_up', payload: { file: 'src/lib.rs', lines: 12 } });
  assert.equal(r.summary, 'file=src/lib.rs · lines=12');
});

test('busRow reads UNTRUSTED/hostile shapes defensively, never throws', () => {
  // Non-object, arrays, nested objects, missing kind — all safe.
  assert.deepEqual(busRow(null), { id: '', kind: 'event', from: '', to: '', summary: '' });
  assert.deepEqual(busRow('a string'), { id: '', kind: 'event', from: '', to: '', summary: '' });
  assert.deepEqual(busRow([1, 2, 3]), { id: '', kind: 'event', from: '', to: '', summary: '' });
  const r = busRow({ kind: 'x', payload: { nested: { a: 1 }, list: [1, 2] } });
  assert.equal(r.summary, 'nested={…} · list=[2]');
  // `t` is used when `kind` is absent (a raw bus frame).
  assert.equal(busRow({ t: 'ping' }).kind, 'ping');
});

test('trafficModel maps the whole bus tail', () => {
  const m = trafficModel([
    { id: 1, kind: 'git_pull', from: 'xo', payload: { note: 'pull' } },
    { id: 2, kind: 'memory_promote', from: 'xo', message: 'promoted 1 learning' },
  ]);
  assert.equal(m.count, 2);
  assert.equal(m.rows[0].summary, 'pull');
  assert.equal(m.rows[1].summary, 'promoted 1 learning');
  assert.deepEqual(trafficModel(), { rows: [], count: 0 });
  assert.deepEqual(trafficModel(null), { rows: [], count: 0 });
});
