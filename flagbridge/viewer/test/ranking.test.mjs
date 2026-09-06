// node --test coverage for the FLEET card ranking (§9.4.3 / §9.7).

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  SEVERITY,
  severityReasons,
  deriveSeverity,
  compareCards,
  rankFleet,
} from '../assets/ranking.mjs';

test('each severity tier is derived from the taxonomy', () => {
  assert.equal(deriveSeverity({ health: { kind: 'LinkLost' } }), 0, 'ship offline = 0');
  assert.equal(deriveSeverity({ health: { kind: 'Unpaired' } }), 0, 'unpaired = 0');
  assert.equal(
    deriveSeverity({ health: { kind: 'Degraded', brokerOffline: true } }),
    0,
    'broker offline = 0',
  );
  assert.equal(deriveSeverity({ xo: 'off' }), 0, 'XO off = 0');
  assert.equal(deriveSeverity({ xo: 'hung' }), 0, 'XO hung = 0');

  assert.equal(deriveSeverity({ openQuestions: 2 }), 1, 'open question = 1');
  // OP-15: an UNREADABLE inbox must not rank as "nothing pending" — null is not zero
  assert.equal(deriveSeverity({ openQuestions: null, openQuestionsKnown: false }), 1, 'unknown question count ranks as attention, not as zero');
  assert.equal(deriveSeverity({ openQuestions: 0, openQuestionsKnown: true }), 99, 'a KNOWN zero stays a quiet ship');
  assert.equal(deriveSeverity({}), 99, 'an ABSENT count keeps its old meaning — this change reinterprets nothing');
  assert.match(severityReasons({ openQuestions: null, openQuestionsKnown: false, openQuestionsLastKnown: 2 }).map((x) => x.reason).join(' '), /unknown — inbox unreadable \(last known 2\)/, 'the reason says unknown and carries the last known figure');
  assert.equal(deriveSeverity({ operatorItems: 1 }), 1, 'operator item = 1');
  assert.equal(deriveSeverity({ escalations: 3 }), 1, 'escalations = 1');
  assert.equal(deriveSeverity({ workers: [{ state: 'error' }] }), 1, 'worker error = 1');

  assert.equal(deriveSeverity({ xo: 'stalled' }), 2, 'XO stalled = 2');
  assert.equal(deriveSeverity({ summaryStale: true }), 2, 'summary stale = 2');
  assert.equal(deriveSeverity({ usagePct: 92 }), 2, 'usage >=90% = 2');
  assert.equal(deriveSeverity({ intentViolated: true }), 2, 'intent violated = 2');
  assert.equal(
    deriveSeverity({ workers: [{ state: 'permission' }] }),
    2,
    'worker at permission prompt = 2',
  );

  assert.equal(deriveSeverity({ planDone: true }), 3, 'plan done = 3 (info)');
  // the WIRE value is `plan-done` (#327 xo enum) — the old `plan_done` never matched anything
  assert.equal(deriveSeverity({ xo: 'plan-done' }), 3, "xo 'plan-done' (wire spelling) = 3");
  assert.notEqual(deriveSeverity({ xo: 'plan_done' }), 3, "the underscore spelling is not a wire value and must not rank as plan done");
  assert.equal(deriveSeverity({ newConsolePaired: true }), 3, 'new console = 3');
  assert.equal(
    deriveSeverity({ workers: [{ state: 'human_typing' }] }),
    3,
    'human typing = 3',
  );

  assert.equal(deriveSeverity({ nickname: 'quiet' }), SEVERITY.NONE, 'nothing = NONE');
});

test('the most-severe condition wins when several trigger', () => {
  const ship = {
    health: { kind: 'Unpaired' }, // 0
    usagePct: 95, // 2
    openQuestions: 4, // 1
  };
  assert.equal(deriveSeverity(ship), 0);
  const reasons = severityReasons(ship);
  // Non-vacuity: every triggered condition is listed, not just the winner.
  assert.ok(reasons.length >= 3, `expected >=3 reasons, got ${reasons.length}`);
  assert.ok(reasons.some((r) => r.severity === 0));
  assert.ok(reasons.some((r) => r.severity === 1));
  assert.ok(reasons.some((r) => r.severity === 2));
});

test('explicit alerts on the ship are folded into severity', () => {
  const ship = { alerts: [{ severity: 0, kind: 'xo hung' }] };
  assert.equal(deriveSeverity(ship), 0);
});

test('cards sort attention-first, then summary age, then nickname', () => {
  const ships = [
    { nickname: 'RIPLEY', summaryAgeMs: 1000 }, // NONE
    { nickname: 'DALLAS', health: { kind: 'LinkLost' }, summaryAgeMs: 100 }, // 0
    { nickname: 'KANE', openQuestions: 1, summaryAgeMs: 500 }, // 1
    { nickname: 'LAMBERT', openQuestions: 1, summaryAgeMs: 9000 }, // 1, older
    { nickname: 'ASH', summaryAgeMs: 5000 }, // NONE, older than RIPLEY
  ];
  const order = rankFleet(ships).map((s) => s.nickname);
  assert.deepEqual(order, ['DALLAS', 'LAMBERT', 'KANE', 'ASH', 'RIPLEY']);
});

test('within equal severity and age, nickname breaks the tie', () => {
  const ships = [
    { nickname: 'ZULU', summaryAgeMs: 100 },
    { nickname: 'ALPHA', summaryAgeMs: 100 },
    { nickname: 'MIKE', summaryAgeMs: 100 },
  ];
  assert.deepEqual(rankFleet(ships).map((s) => s.nickname), ['ALPHA', 'MIKE', 'ZULU']);
});

test('rankFleet does not mutate its input', () => {
  const ships = [
    { nickname: 'B', health: { kind: 'LinkLost' } },
    { nickname: 'A' },
  ];
  const before = ships.map((s) => s.nickname).join(',');
  rankFleet(ships);
  assert.equal(ships.map((s) => s.nickname).join(','), before, 'input order preserved');
});

test('compareCards is a total order (antisymmetric on the sample)', () => {
  const a = { nickname: 'A', openQuestions: 1, summaryAgeMs: 10 };
  const b = { nickname: 'B', health: { kind: 'LinkLost' }, summaryAgeMs: 5 };
  assert.ok(compareCards(a, b) > 0, 'a (sev1) sorts after b (sev0)');
  assert.ok(compareCards(b, a) < 0, 'b sorts before a');
  assert.equal(compareCards(a, a), 0, 'reflexive');
});

test('a ship that has never reported ranks with a stale summary once it passes one /tick cycle', () => {
  // The operator's complaint at its root: the link is healthy, so NOTHING else in the
  // taxonomy fires for a silent ship. Without this it sits at severity 99 — "no attention" —
  // at the bottom of the wall, looking fine, for as long as it stays quiet.
  const silent = { identified: false, dockAgeMs: 11 * 60 * 1000 };
  assert.equal(deriveSeverity(silent), 2, 'past a /tick cycle it wants attention');
  assert.match(severityReasons(silent).map((x) => x.reason).join(' | '), /never reported/);
  // …and NOT before. A harness still coming up is not a fault.
  assert.equal(deriveSeverity({ identified: false, dockAgeMs: 30 * 1000 }), 99, 'thirty seconds in is normal');
  // explicit signals only — the discipline that broke the fixtures last time it was skipped
  assert.equal(deriveSeverity({ dockAgeMs: 6 * 3600 * 1000 }), 99, 'an ABSENT identified must not re-rank');
  assert.equal(deriveSeverity({ identified: true, dockAgeMs: 6 * 3600 * 1000 }), 99, 'a REPORTING ship is not silent');
  assert.equal(deriveSeverity({ identified: false }), 99, 'and no dock age means no claim');
});
