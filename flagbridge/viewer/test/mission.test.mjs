// node --test for the MISSION drawer model (§9.7 / §9.6).

import test from 'node:test';
import assert from 'node:assert/strict';
import { missionModel, copyAsText, progressBar, ageOf, NO_PLAN } from '../assets/mission.mjs';

const NOW = 1_800_000_000_000; // fixed epoch ms
const iso = (minsAgo) => new Date(NOW - minsAgo * 60_000).toISOString();

const loadedSummary = () => ({
  schema: 'nostromo.harness-summary/1',
  generated_at: iso(10), // deterministic fields refreshed 10 min ago
  generator: 'tick',
  loops: {
    tick: { cadence_s: 600, last_fire: iso(10) },
    super_tick: { cadence_s: 3600, last_fire: iso(41) }, // LLM summary 41 min old
    watchdog: { cadence_s: 3600, last_fire: iso(20) },
  },
  plan: {
    loaded: true,
    dialect: 'v2',
    name: 'NOSTROMO Flag Bridge',
    state: 'IN_FLIGHT',
    master_plan_sha: 'abc123def456',
    mtime: iso(10),
    goal: 'one console over the fleet',
    dod: { total: 8, done: 7 },
    steps: { total: 31, shipped: 26, in_progress: 3, not_started: 2 },
    operator_gates: ['Slack apps (S2.12)'],
    live_status_delta: 'nothing built yet',
    summary: 'The fleet is wiring the console read path.',
  },
  attention: {
    operator_items: ['budget for run 11'],
    open_questions: [{ id: 'DALLAS-q17', question: 'merge #6931?', severity: 'high', status: 'open' }],
  },
  workers: [{ label: 'w4', category: 'busy_progressing', topic: 'console', current_step: '[S6.2]' }],
  recent: { merged_this_block: ['#234 S5.5', '#236 S5.6'] },
});

test('template / absent plan renders NO PLAN LOADED', () => {
  assert.deepEqual(missionModel(null, NOW), { loaded: false, notice: NO_PLAN });
  assert.deepEqual(missionModel({ plan: { loaded: false } }, NOW), { loaded: false, notice: NO_PLAN });
  assert.equal(copyAsText(missionModel(null, NOW)), NO_PLAN);
});

test('plan.name equals the ACTIVE PROGRAM heading (G-6)', () => {
  const m = missionModel(loadedSummary(), NOW);
  assert.equal(m.loaded, true);
  assert.equal(m.planName, 'NOSTROMO Flag Bridge');
  assert.equal(m.state, 'IN_FLIGHT');
  assert.equal(m.sha, 'abc123def456');
});

test('two freshness stamps: deterministic 10 min, LLM 41 min', () => {
  const m = missionModel(loadedSummary(), NOW);
  assert.equal(m.freshness, '10 min', 'deterministic fields age');
  assert.equal(m.llmAge, '41 min', 'the LLM sentence carries its OWN age');
  assert.notEqual(m.freshness, m.llmAge, 'shown twice, distinctly');
});

test('DoD and step bars', () => {
  const m = missionModel(loadedSummary(), NOW);
  assert.equal(m.dod.done, 7);
  assert.equal(m.dod.total, 8);
  assert.equal(m.dod.pct, 88);
  assert.equal(m.steps.done, 26);
  assert.equal(m.steps.total, 31);
  assert.equal(progressBar(7, 8, 8).bar.length, 8);
});

test('open questions carry a QUESTIONS jump; crew and merged surface', () => {
  const m = missionModel(loadedSummary(), NOW);
  assert.equal(m.openQuestions[0].id, 'DALLAS-q17');
  assert.equal(m.openQuestions[0].jump, 'QUESTIONS');
  assert.equal(m.crew[0].label, 'w4');
  assert.deepEqual(m.mergedThisBlock, ['#234 S5.5', '#236 S5.6']);
  assert.deepEqual(m.operatorGates, ['Slack apps (S2.12)']);
});

test('copyAsText includes the plan name and both progress figures', () => {
  const txt = copyAsText(missionModel(loadedSummary(), NOW));
  assert.ok(txt.includes('NOSTROMO Flag Bridge'));
  assert.ok(txt.includes('DoD: 7/8'));
  assert.ok(txt.includes('STEPS: 26/31'));
  assert.ok(txt.includes('DALLAS-q17'));
});

test('ageOf tolerates a missing/garbage stamp', () => {
  assert.equal(ageOf(null, NOW), null);
  assert.equal(ageOf('not-a-date', NOW), null);
  assert.equal(ageOf(iso(5), NOW), '5 min');
});
