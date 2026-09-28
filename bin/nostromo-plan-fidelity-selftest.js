#!/usr/bin/env node
// Self-test for .nostromo-review-agent/workflows/plan-fidelity.mjs with MOCK agents (no model calls, $0).
//
// Pins: a fire without args.obs, or with a malformed plans list, refuses; full mode runs one audit agent per
// plan file up to 3 (a 4th joins the last group) and lean mode one; the stale-claim hunter always runs; only
// major / plan_stale rows and major stale claims go to the single verifier; a refuted one never reaches the
// result, an unanswered or budget-skipped one is UNVERIFIED (not refuted), and minor rows pass straight
// through; a failed audit, stale-claim or verify agent is listed in failed_agents with the lanes it did not
// audit; no verifier is spent when nothing is major; past the verify cap the findings are returned as
// overflow; every prompt carries the git -C / read-only rule and never a $HOME path; and no run uses more
// than 5 agents.
// Run: node bin/nostromo-plan-fidelity-selftest.js   (exit 0 = all pass)
'use strict'
const fs = require('fs')
const path = require('path')

const ROOT = path.resolve(__dirname, '..')
const SRC = fs.readFileSync(path.join(ROOT, '.nostromo-review-agent/workflows/plan-fidelity.mjs'), 'utf8')
  .replace(/^export const meta/m, 'const meta')
// eslint-disable-next-line no-new-func
const makeWf = new Function('args', 'agent', 'parallel', 'phase', 'log', `return (async () => {\n${SRC}\n})()`)

const fails = []
function check (name, cond) {
  console.log((cond ? 'PASS ' : 'FAIL ') + name)
  if (!cond) fails.push(name)
}

function run (args, script) {
  const calls = []
  const agent = async (prompt, opts) => {
    calls.push({ label: opts.label, prompt, opts })
    // An explicit null in the script is a FAILED agent; only an absent key falls back to the wildcard/default.
    const key = opts.label in script ? opts.label : opts.label.replace(/:\d+$/, ':*')
    const r = script[key]
    return typeof r === 'function' ? r(prompt) : (r === undefined ? { rows: [], lanes: [], claims: [], scanned: 'mock' } : r)
  }
  const parallel = async fns => Promise.all(fns.map(f => f()))
  return makeWf(args, agent, parallel, () => {}, () => {}).then(r => ({ r, calls }))
}

const plan = (n, lanes) => ({ path: `/obs/Documentation/PLANS/p${n}.md`, lanes: lanes.map(l => ({ label: l, cwd: `/src/${l}` })) })
const row = (lane, pr, sev) => ({ lane, pr_id: pr, claimed_status: 'shipped', actual_git_evidence: 'none found', plan_file_badge: '✅', mismatch_severity: sev })

;(async () => {
  let threw = false
  try { await run({ plans: [plan(1, ['w1'])] }, {}) } catch (e) { threw = /args\.obs/.test(e.message) }
  check('a fire without args.obs refuses', threw)
  const refuses = async args => { try { await run(args, {}); return false } catch (e) { return /args\.plans/.test(e.message) } }
  check('plans that is not an array, or an entry without a path, is refused rather than silently dropped',
    await refuses({ obs: '/obs' }) && await refuses({ obs: '/obs', plans: 'p1.md' })
    && await refuses({ obs: '/obs', plans: [plan(1, ['w1']), { lanes: [] }] })
    && await refuses({ obs: '/obs', plans: [{ path: '/p.md', lanes: [{ label: 'w1' }] }] }))

  const four = [plan(1, ['w1']), plan(2, ['w2']), plan(3, ['w3']), plan(4, ['w4'])]
  const { r: rf, calls: cf } = await run({ obs: '/obs', plans: four }, {})
  const audits = cf.filter(c => c.label.startsWith('audit:'))
  check('full mode: 3 audit agents for 4 plan files, the 4th joining the last group',
    audits.length === 3 && audits[2].prompt.includes('p3.md') && audits[2].prompt.includes('p4.md'))
  check('the stale-claim hunter always runs', cf.some(c => c.label === 'stale-claims'))
  check('audit agents are read-only Explore agents', audits.every(c => c.opts.agentType === 'Explore'))
  check('no verifier is spent when nothing is major', !cf.some(c => c.label === 'verify:batch') && rf.agents_used === 4)
  check('every prompt carries the git -C rule and the obs path, never a $HOME path',
    cf.every(c => /git -C <lane cwd>/.test(c.prompt) && !/\$HOME|operator2/.test(c.prompt))
    && cf.some(c => c.prompt.includes('/obs/reports/orchestrator/orchestrator-*.jsonl')))

  const { calls: cl } = await run({ obs: '/obs', plans: four, mode: 'lean' }, {})
  check('lean mode: one audit agent covering every plan file',
    cl.filter(c => c.label.startsWith('audit:')).length === 1 && ['p1', 'p2', 'p3', 'p4'].every(p => cl[0].prompt.includes(p)))
  const { calls: cs } = await run(JSON.stringify({ obs: '/obs', plans: [plan(1, ['w1'])], mode: 'lean' }), {})
  check('args may arrive as a JSON string', cs.some(c => c.label === 'audit:0'))

  const script = {
    'audit:*': { rows: [row('w1', 'PR-1', 'major'), row('w1', 'PR-2', 'minor'), row('w1', 'PR-3', 'plan_stale'), row('w1', 'PR-4', 'none')],
      lanes: [{ label: 'w1', prs_shipped_24h: 2 }], scanned: 's' },
    'stale-claims': { claims: [
      { claim: 'S3 in flight', why_stale: 'merged', evidence: '#12', suggested_edit: 'mark done', severity: 'major' },
      { claim: 'next PR is S4', why_stale: 'renamed', evidence: '#13', suggested_edit: 'x', severity: 'minor' }], scanned: 's' },
    'verify:batch': p => {
      const idx = t => Number((p.split('\n').find(l => l.includes(t)) || '[-1]').match(/^\[(\d+)\]/)[1])
      return { verdicts: [
        { index: idx('PR-1:'), holds: true, why: 'reproduced' },
        { index: idx('"S3 in flight"'), holds: false, why: 'still open on GitHub' },
        // PR-3 (plan_stale) deliberately gets no verdict
      ] }
    },
  }
  const { r, calls } = await run({ obs: '/obs', plans: [plan(1, ['w1'])] }, script)
  const vp = calls.find(c => c.label === 'verify:batch')
  check('only major / plan_stale rows and major claims go to the verifier',
    vp && vp.prompt.includes('PR-1') && vp.prompt.includes('PR-3') && vp.prompt.includes('S3 in flight')
    && !vp.prompt.includes('PR-2') && !vp.prompt.includes('next PR is S4'))
  const ids = r.rows.map(x => x.pr_id).sort().join(',')
  check('a verified major row is kept, an unanswered plan_stale row is held back, minor/none rows pass through',
    ids === 'PR-1,PR-2,PR-4')
  check('a refuted major claim is dropped (and reported), a minor claim passes through',
    r.stale_claims.length === 1 && r.stale_claims[0].claim === 'next PR is S4'
    && r.refuted.some(f => /S3 in flight/.test(f.finding)))
  check('the unanswered plan_stale row is UNVERIFIED, not refuted',
    r.unverified.some(f => /PR-3/.test(f.finding)) && !r.refuted.some(f => /PR-3/.test(f.finding)))
  check('lane assessments and the agent count are returned, no failed agents',
    r.lanes.length === 1 && r.agents_used === 3 && r.failed_agents.length === 0)

  // Failures are reported, never read as clean.
  const { r: rfail } = await run({ obs: '/obs', plans: [plan(1, ['w1']), plan(2, ['w2', 'w3'])] },
    { 'audit:1': null, 'stale-claims': () => { throw new Error('rate limited') } })
  const fa = Object.fromEntries(rfail.failed_agents.map(x => [x.agent, x]))
  check('a failed audit agent lists the lanes it did NOT audit; a thrown stale-claim hunt is listed too',
    fa['audit:1'] && fa['audit:1'].lanes_not_audited.join(',') === 'w2,w3' && fa['stale-claims']
    && !fa['audit:0'] && rfail.stale_claims.length === 0)
  const { r: rvf } = await run({ obs: '/obs', plans: [plan(1, ['w1'])] },
    { 'audit:*': script['audit:*'], 'verify:batch': null })
  check('a failed verifier makes every major finding UNVERIFIED (none refuted) and is listed in failed_agents',
    rvf.unverified.length === 2 && rvf.refuted.length === 0 && rvf.failed_agents.some(x => x.agent === 'verify:batch')
    && rvf.rows.map(x => x.pr_id).sort().join(',') === 'PR-2,PR-4')
  const { r: rbud } = await run({ obs: '/obs', plans: [plan(1, ['w1'])] },
    { 'audit:*': script['audit:*'], 'verify:batch': { verdicts: [{ index: 0, holds: false, why: 'not verified: budget' }, { index: 1, holds: false, why: 'merged in the last hour' }] } })
  check('"not verified: budget" is UNVERIFIED; a reasoned holds=false is refuted',
    rbud.unverified.length === 1 && rbud.refuted.length === 1 && /merged in the last hour/.test(rbud.refuted[0].why))

  const many = Array.from({ length: 12 }, (_, i) => row('w1', `PR-${i + 10}`, 'major'))
  const { r: ro, calls: co } = await run({ obs: '/obs', plans: four }, { 'audit:*': { rows: many, lanes: [], scanned: 's' } })
  check('past the verify cap, findings are returned as overflow, and a run never exceeds 5 agents',
    ro.unverified_overflow.length === 26 && co.length <= 5)

  console.log()
  if (fails.length) {
    console.log(`SELFTEST FAILED: ${fails.length} case(s)`)
    process.exit(1)
  }
  console.log('SELFTEST PASSED: plan-fidelity grouping, lean mode, verify routing and cap, prompt rules')
})().catch(e => { console.error(e); process.exit(1) })
