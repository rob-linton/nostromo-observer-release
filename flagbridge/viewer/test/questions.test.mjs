// node --test coverage for the QUESTIONS screen render + interaction (§9.7 / §9.6.1).

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatAge,
  sortQuestions,
  cardState,
  stateLabel,
  cardModel,
  renderList,
  needsConfirm,
  confirmText,
  buildAnswerRequest,
  QuestionsScreen,
} from '../assets/questions.mjs';

const q = (o) => ({
  id: 'DALLAS-q1',
  callsign: 'DALLAS',
  severity: 'routine',
  question: 'merge #6931 before or after?',
  options: [
    { key: 1, label: 'before' },
    { key: 2, label: 'after' },
  ],
  asked_at: 0,
  status: 'open',
  ...o,
});

test('formatAge buckets seconds/minutes/hours/days', () => {
  assert.equal(formatAge(5_000), '5 s');
  assert.equal(formatAge(38 * 60_000), '38 min');
  assert.equal(formatAge(3 * 3600_000), '3 h');
  assert.equal(formatAge(2 * 86400_000), '2 d');
});

test('sortQuestions: high first, then oldest, then id', () => {
  const list = [
    q({ id: 'A-q1', callsign: 'A', severity: 'routine', asked_at: 100 }),
    q({ id: 'B-q1', callsign: 'B', severity: 'high', asked_at: 300 }),
    q({ id: 'C-q1', callsign: 'C', severity: 'high', asked_at: 200 }),
  ];
  assert.deepEqual(sortQuestions(list).map((x) => x.id), ['C-q1', 'B-q1', 'A-q1']);
});

test('cardState maps status + provenance', () => {
  assert.equal(cardState(q({ status: 'open' })), 'open');
  assert.equal(cardState(q({ status: 'withdrawn' })), 'withdrawn');
  assert.equal(cardState(q({ status: 'acked' })), 'cleared');
  assert.equal(
    cardState(q({ status: 'answered', answer: { by: 'console:laptop', at: 1 } })),
    'answered-delivering',
  );
  assert.equal(
    cardState(q({ status: 'answered', answer: { by: 'slack:U123', at: 1 } })),
    'answered-slack',
  );
  assert.equal(
    cardState(q({ status: 'answered', answer: { by: 'terminal', at: 1 } })),
    'answered-terminal',
  );
});

test('stateLabel is human and names the ship for delivery', () => {
  assert.equal(stateLabel(q({ status: 'withdrawn' })), 'XO resolved it');
  assert.equal(
    stateLabel(q({ status: 'answered', answer: { by: 'console:x', at: 1 } })),
    'answered · delivering to DALLAS',
  );
  assert.ok(
    stateLabel(q({ status: 'answered', answer: { by: 'slack:U1', at: 1 } })).startsWith(
      'answered via Slack',
    ),
  );
});

test('needsConfirm: high always, GO in any answer, plain routine never', () => {
  assert.equal(needsConfirm(q({ severity: 'high' }), 'after'), true);
  assert.equal(needsConfirm(q({ severity: 'routine' }), 'GO for run 11'), true);
  assert.equal(needsConfirm(q({ severity: 'routine' }), 'after the cert run'), false);
  // "GOING" must NOT trip the standalone-GO rule.
  assert.equal(needsConfirm(q({ severity: 'routine' }), 'going ahead'), false);
});

test('buildAnswerRequest targets the answer route and never sends provenance', () => {
  const req = buildAnswerRequest(q({ id: 'KANE-q9' }), { text: 'after', optionKey: 2 });
  assert.equal(req.method, 'POST');
  assert.equal(req.url, '/api/questions/KANE-q9/answer');
  assert.deepEqual(req.body, { text: 'after', option_key: 2 });
  assert.equal('by' in req.body, false, 'the console never stamps provenance');
});

test('renderList: badge counts open, per-ship counts, cards sorted, FLAG flagged', () => {
  const list = [
    q({ id: 'DALLAS-q1', callsign: 'DALLAS', severity: 'high', status: 'open' }),
    q({ id: 'DALLAS-q2', callsign: 'DALLAS', severity: 'routine', status: 'open' }),
    q({ id: 'KANE-q1', callsign: 'KANE', status: 'answered', answer: { by: 'console:x', at: 1 } }),
    q({ id: 'FLAG-q1', callsign: 'FLAG', severity: 'high', status: 'open' }),
  ];
  const r = renderList(list, 10_000, { DALLAS: '#f00' });
  assert.equal(r.openBadge, 3, 'answered one is not counted');
  assert.deepEqual(r.perShip, { DALLAS: 2, FLAG: 1 });
  assert.equal(r.cards[0].severity, 'high', 'high sorts first');
  assert.ok(r.cards.find((c) => c.id === 'FLAG-q1').isFlag);
  assert.equal(r.cards.find((c) => c.id === 'DALLAS-q1').shipColour, '#f00');
});

test('QuestionsScreen multi-answer: routine sends, high/GO gated until confirmed', () => {
  const byId = {
    'DALLAS-q1': q({ id: 'DALLAS-q1', severity: 'high' }),
    'KANE-q1': q({ id: 'KANE-q1', callsign: 'KANE', severity: 'routine' }),
    'RIPLEY-q1': q({ id: 'RIPLEY-q1', callsign: 'RIPLEY', severity: 'routine' }),
  };
  const s = new QuestionsScreen();
  s.setDraft('DALLAS-q1', { optionKey: 2 }); // high → confirm
  s.setDraft('KANE-q1', { text: 'after the cert run' }); // routine → straight through
  s.setDraft('RIPLEY-q1', { text: 'GO' }); // GO → confirm
  s.setDraft('RIPLEY-q1', { text: 'GO' });

  assert.deepEqual(s.filled().sort(), ['DALLAS-q1', 'KANE-q1', 'RIPLEY-q1']);

  const first = s.prepareSend(byId);
  assert.equal(first.stubbed, false, 'write path is LIVE (S4.2 landed)');
  assert.equal(first.requests.length, 1, 'only the routine non-GO answer is ready');
  assert.equal(first.requests[0].url, '/api/questions/KANE-q1/answer');
  assert.deepEqual(first.confirms.map((c) => c.id).sort(), ['DALLAS-q1', 'RIPLEY-q1']);

  // After confirming, they are included.
  const second = s.prepareSend(byId, new Set(['DALLAS-q1', 'RIPLEY-q1']));
  assert.equal(second.requests.length, 3);
  assert.ok(second.confirms.length === 0);
});

test('confirmText repeats ship and question', () => {
  const t = confirmText(q({ callsign: 'KANE', question: 'GO for run 11?' }), 'GO');
  assert.ok(t.includes('KANE') && t.includes('GO for run 11?'));
});

test('cardModel formats age and carries options', () => {
  const m = cardModel(q({ asked_at: 0 }), 38 * 60_000, '#0f0');
  assert.equal(m.ageStr, '38 min');
  assert.equal(m.options.length, 2);
  assert.equal(m.shipColour, '#0f0');
});
