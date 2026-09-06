// S11 CONNECTED CLIENTS — the grouping contract, tested against the ORIGINAL bridge's
// semantics (bridge/viewer/assets/app.js:348-364) plus the console's superset.
//
// Every assertion here was mutation-proven: the fix was reverted and the test went RED.
// A test that cannot fail is worse than no test — three checks in this repo have already
// been found unable to fail (target_serves_current_tree, tag_vacuous, S3's matcher).

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { groupClients, SOURCE } from '../assets/clients.mjs';

const ip = (id, addr) => ({ id, ip: addr, since_ms: 1_700_000_000_000 + id });

test('S11 parity: the ship’s clients are grouped by IP and counted, exactly as the bridge does', () => {
  const r = groupClients({
    clients: [ip(1, '192.0.2.105'), ip(2, '192.0.2.105'), ip(3, '192.0.2.65')],
    myClientId: 2,
  });
  assert.equal(r.source, SOURCE.SHIP, 'a real list is reported as the ship’s own');
  const boxes = r.boxes.filter((b) => b.kind === 'client');
  assert.equal(boxes.length, 2, 'three clients on two IPs group into two boxes');
  const shared = boxes.find((b) => b.label === '192.0.2.105');
  assert.equal(shared.n, 2, 'duplicates on one IP are counted, not listed twice');
  assert.equal(boxes.find((b) => b.label === '192.0.2.65').n, 1);
});

test('S11 parity: "(you)" is marked by CLIENT ID, and only the row that is actually us', () => {
  const r = groupClients({
    clients: [ip(1, '192.0.2.105'), ip(2, '192.0.2.105'), ip(3, '192.0.2.65')],
    myClientId: 3,
  });
  assert.equal(r.youKnown, true);
  const you = r.boxes.filter((b) => b.you);
  assert.equal(you.length, 1, 'exactly one group is us');
  assert.equal(you[0].label, '192.0.2.65', 'the group holding OUR id, not the busiest one');
});

test('S11: with no id from the ship, NO row is marked "you" — a guess by IP is wrong behind one NAT', () => {
  // Two consoles on one dev box share an IP. Marking the shared row "(you)" would tell the
  // operator that the other console is them. Better to say nothing and admit it.
  const r = groupClients({ clients: [ip(1, '192.0.2.105'), ip(2, '192.0.2.105')] });
  assert.equal(r.youKnown, false, 'the console knows it cannot identify itself');
  assert.equal(r.boxes.filter((b) => b.you).length, 0, 'so it marks nobody');
});

test('S11: a ship that has not reported a list falls back, and SAYS it is approximate', () => {
  // The bar must never render empty: this console is demonstrably attached. But the
  // fallback is the console guessing about itself, and is labelled as such.
  for (const clients of [undefined, null, []]) {
    const r = groupClients({ clients, consoleLabels: ['captain-laptop'] });
    assert.equal(r.source, SOURCE.APPROXIMATE, `clients=${JSON.stringify(clients)} is not a report`);
    assert.ok(
      r.boxes.some((b) => b.kind === 'self' && b.you),
      'this console still appears, marked as us',
    );
    assert.ok(r.boxes.some((b) => b.kind === 'console' && b.label === 'captain-laptop'));
  }
});

test('S11 superset: named consoles off the roster are ADDITIVE evidence, never merged into an IP row', () => {
  // There is no join key between a console label and a client IP. Folding them together
  // would invent an attribution the data does not support.
  const r = groupClients({
    clients: [ip(1, '192.0.2.105')],
    myClientId: 1,
    consoleLabels: ['captain-laptop', 'captain-laptop', 'ops-desk'],
  });
  assert.equal(r.source, SOURCE.SHIP);
  assert.equal(r.boxes.filter((b) => b.kind === 'client').length, 1);
  const named = r.boxes.filter((b) => b.kind === 'console');
  assert.equal(named.length, 2, 'two distinct labels');
  assert.equal(named.find((b) => b.label === 'captain-laptop').n, 2, 'held on two panes');
  assert.equal(
    r.boxes.filter((b) => b.label === '192.0.2.105').length,
    1,
    'the IP row is untouched by the labels',
  );
});

test('S11: junk rows are dropped rather than rendered as blank boxes', () => {
  const r = groupClients({
    clients: [ip(1, '192.0.2.105'), { id: 2 }, { id: 3, ip: '   ' }, null],
    myClientId: 1,
  });
  assert.equal(r.boxes.filter((b) => b.kind === 'client').length, 1);
});

test('S11 non-vacuity: the module under test actually exports a working grouper', () => {
  // Guards the whole file: if groupClients ever returns a constant, or the import silently
  // resolves to something inert, every assertion above could pass vacuously.
  const a = groupClients({ clients: [ip(1, 'a')], myClientId: 1 });
  const b = groupClients({ clients: [ip(1, 'a'), ip(2, 'b')], myClientId: 1 });
  assert.notDeepEqual(a.boxes, b.boxes, 'different input must produce different output');
  assert.equal(typeof SOURCE.SHIP, 'string');
  assert.notEqual(SOURCE.SHIP, SOURCE.APPROXIMATE, 'the two sources are distinguishable');
});
