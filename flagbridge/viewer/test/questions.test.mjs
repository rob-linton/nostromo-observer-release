// node --test coverage for the QUESTIONS screen render + interaction (§9.7 / §9.6.1).

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  formatAge,
  ageLabel,
  sortQuestions,
  cardState,
  stateLabel,
  cardModel,
  orderedOptions,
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

test('ageLabel guards a bad/zero/placeholder asked_at (the "20701 d" render bug)', () => {
  const now = 1_700_000_000_000; // a real epoch-ms "now"
  // A real ms timestamp formats normally.
  assert.equal(ageLabel(now - 5_000, now), '5 s');
  assert.equal(ageLabel(now - 38 * 60_000, now), '38 min');
  // Missing / zero / negative / non-finite → "—", never a giant span.
  assert.equal(ageLabel(undefined, now), '—');
  assert.equal(ageLabel(null, now), '—');
  assert.equal(ageLabel(0, now), '—');
  assert.equal(ageLabel(-1, now), '—');
  assert.equal(ageLabel(NaN, now), '—');
  // A tiny placeholder (the fake ship's asked_at:1000) → "—", NOT "20701 d".
  assert.equal(ageLabel(1000, now), '—');
  // A ship that stamped seconds instead of ms is converted, not treated as epoch-0.
  assert.equal(ageLabel((now - 5_000) / 1000, now), '5 s');
  // A future timestamp reads "just now", never a negative span.
  assert.equal(ageLabel(now + 60_000, now), 'just now');
});

test('sortQuestions: high first, then oldest, then id', () => {
  const list = [
    q({ id: 'A-q1', callsign: 'A', severity: 'routine', asked_at: 100 }),
    q({ id: 'B-q1', callsign: 'B', severity: 'high', asked_at: 300 }),
    q({ id: 'C-q1', callsign: 'C', severity: 'high', asked_at: 200 }),
  ];
  assert.deepEqual(sortQuestions(list).map((x) => x.id), ['C-q1', 'B-q1', 'A-q1']);
});

test('sortQuestions: the recently-resolved trail sorts BELOW anything still active', () => {
  // A question answered away from the console (acked) is retained as a trail entry, but it
  // must never sort above one still awaiting an answer — even a high-severity resolved one
  // below a routine open one. Mirrors the console's render_sorted (inbox.rs).
  const list = [
    q({ id: 'HIGH-acked', severity: 'high', status: 'acked', asked_at: 1 }),
    q({ id: 'ROUTINE-open', severity: 'routine', status: 'open', asked_at: 9 }),
    q({ id: 'HIGH-open', severity: 'high', status: 'open', asked_at: 5 }),
    q({ id: 'ROUTINE-withdrawn', severity: 'routine', status: 'withdrawn', asked_at: 2 }),
  ];
  assert.deepEqual(
    sortQuestions(list).map((x) => x.id),
    ['HIGH-open', 'ROUTINE-open', 'HIGH-acked', 'ROUTINE-withdrawn'],
    'active band (high then routine) first, then the resolved trail',
  );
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

test('cardState: a RESOLVED (acked) question keeps its answer provenance in the trail', () => {
  // The retained-trail fix: an acked question that was answered away from the console must
  // still show HOW it was answered, not read as "open" or blankly "cleared".
  assert.equal(
    cardState(q({ status: 'acked', answer: { by: 'terminal', at: 1 } })),
    'answered-terminal',
    'answered at the XO terminal, then acked',
  );
  assert.equal(
    cardState(q({ status: 'acked', answer: { by: 'slack:U9', at: 1 } })),
    'answered-slack',
  );
  // A console answer is "delivering" only until acked; once acked it is plain "answered".
  assert.equal(
    cardState(q({ status: 'answered', answer: { by: 'console:x', at: 1 } })),
    'answered-delivering',
  );
  assert.equal(
    cardState(q({ status: 'acked', answer: { by: 'console:x', at: 1 } })),
    'answered',
  );
  // A bare ack with no answer, and an expired question, read as a plain "resolved".
  assert.equal(cardState(q({ status: 'acked' })), 'cleared');
  assert.equal(cardState(q({ status: 'expired' })), 'cleared');
  assert.equal(stateLabel(q({ status: 'acked', answer: { by: 'terminal', at: 1 } })).startsWith('answered at the terminal'), true);
  assert.equal(stateLabel(q({ status: 'acked' })), 'resolved');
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

test('orderedOptions puts the recommended option first + normalizes fields (S6 QUESTIONS UX)', () => {
  const opts = orderedOptions({
    options: [
      { key: 2, label: 'Before', effect: 'sooner but risky' },
      { key: 1, label: 'After', description: 'safest', recommended: true },
    ],
  });
  // recommended sorts to #1; `description` is read as the effect.
  assert.equal(opts[0].label, 'After');
  assert.equal(opts[0].effect, 'safest');
  assert.equal(opts[0].recommended, true);
  assert.equal(opts[1].label, 'Before');
  assert.equal(opts[1].recommended, false);
  // Robust to missing/garbage.
  assert.deepEqual(orderedOptions({}), []);
  assert.deepEqual(orderedOptions({ options: null }), []);
  const bare = orderedOptions({ options: [{ label: 'x' }] });
  assert.equal(bare[0].key, 1, 'missing key defaults to the 1-based index');
  assert.equal(bare[0].effect, '');
});

test('cardModel exposes context + hasOptions; a legacy question falls back to free-text', () => {
  const rich = cardModel(
    q({
      context: 'The cert run rotates the console TLS identity.',
      options: [
        { key: 1, label: 'After', effect: 'safest', recommended: true },
        { key: 2, label: 'Before', effect: 'sooner' },
      ],
    }),
    10_000,
    '#0f0',
  );
  assert.equal(rich.context, 'The cert run rotates the console TLS identity.');
  assert.equal(rich.hasOptions, true);
  assert.equal(rich.options[0].recommended, true);

  // Legacy: no context, no options → free-text fallback (RIPLEY-q1/q2).
  const legacy = cardModel(
    { id: 'RIPLEY-q1', callsign: 'RIPLEY', severity: 'high', question: 'Merge?', asked_at: 0, status: 'open' },
    10_000,
  );
  assert.equal(legacy.context, '');
  assert.equal(legacy.hasOptions, false);
  assert.deepEqual(legacy.options, []);
});

test('cardModel formats age and carries options', () => {
  const now = 1_700_000_000_000;
  const m = cardModel(q({ asked_at: now - 38 * 60_000 }), now, '#0f0');
  assert.equal(m.ageStr, '38 min');
  assert.equal(m.options.length, 2);
  assert.equal(m.shipColour, '#0f0');
});

test('cardModel age is robust to a bad asked_at (renders "—", not "20701 d")', () => {
  const now = 1_700_000_000_000;
  assert.equal(cardModel(q({ asked_at: 1000 }), now, '#0f0').ageStr, '—');
  assert.equal(cardModel(q({ asked_at: 0 }), now, '#0f0').ageStr, '—');
});
