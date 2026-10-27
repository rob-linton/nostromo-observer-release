#!/usr/bin/env node
if (typeof process !== "undefined" && process.env.NOSTROMO_LIVE_OPT_IN !== "1") {
  throw new Error("This helper can affect a running system. Review it in an isolated test account before setting NOSTROMO_LIVE_OPT_IN=1.");
}

// Self-test for .nostromo-review-agent/workflows/adversary-panel.mjs with MOCK agents (no model calls, $0).
//
// The Workflow runtime supplies top-level await/return and the agent/parallel/phase/log globals, so
// this wraps the script in an async function and injects mocks. It pins the v3 behaviour:
//   * routine mode rotates over the five delivery lenses (offset mod 5) and never runs the
//     harness-only lenses (instrument, money); mode "harness" runs instrument + money + xo;
//   * a bare fire with no obs/sd refuses (the cross-tenant mis-target guard);
//   * the verifier's class and severity overwrite the finder's on confirmed findings (the backlog
//     importer routes on the finding's own fields); an index it skipped, a "not verified: budget"
//     verdict and every finding of a failed verifier are UNVERIFIED (never refuted);
//   * a lens or critic that throws or returns nothing is reported and the run is not clean;
//   * delivery findings are verified before harness ones when the cap bites, and overflow is kept;
//   * zero findings is a legitimate CLEAN result (the critic still checks coverage once);
//   * the result carries next_offset for the launcher to persist.
// Then it feeds results through `nostromo-harness-backlog.py import-panel --dry-run` and checks the routing:
// confirmed delivery major -> escalation; unverified delivery major -> escalation marked UNVERIFIED;
// reclassified harness, unverified harness and harness minors -> backlog; a delivery critic item ->
// delivery-findings; a non-panel file -> exit 2.
// Run: node bin/nostromo-adversary-panel-selftest.js   (exit 0 = all pass)
'use strict'
const fs = require('fs')
const os = require('os')
const path = require('path')
const { execFileSync } = require('child_process')

const ROOT = path.resolve(__dirname, '..')
const SRC = fs.readFileSync(path.join(ROOT, '.nostromo-review-agent/workflows/adversary-panel.mjs'), 'utf8')
  .replace(/^export const meta/m, 'const meta')
// eslint-disable-next-line no-new-func
const makeWf = new Function('args', 'agent', 'parallel', 'phase', 'log', 'process',
  `return (async () => {\n${SRC}\n})()`)

const fails = []
function check (name, cond) {
  console.log((cond ? 'PASS ' : 'FAIL ') + name)
  if (!cond) fails.push(name)
}

// script: label -> result (or a function of the prompt). Records every call.
function mocks (script) {
  const calls = []
  const agent = async (prompt, opts) => {
    calls.push({ label: opts.label, prompt })
    const r = script[opts.label]
    return typeof r === 'function' ? r(prompt) : (r === undefined ? { findings: [], scanned: 'mock' } : r)
  }
  const parallel = async fns => Promise.all(fns.map(f => f()))
  return { calls, agent, parallel, phase: () => {}, log: () => {} }
}

const run = (args, script) => {
  const m = mocks(script)
  return makeWf(args, m.agent, m.parallel, m.phase, m.log, { env: {} }).then(r => ({ r, calls: m.calls }))
}

const F = (claim, cls, sev = 'major') => ({ claim, citation: `x.md:${claim.length}`, consequence: 'c', severity: sev, class: cls })
const P = { obs: '/obs', sd: '/sd' };

(async () => {
  // Bare fire refuses.
  let threw = false
  try { await run({}, {}) } catch (e) { threw = /obs\/sd not provided/.test(e.message) }
  check('a fire without obs/sd refuses (no hardcoded-login default)', threw)

  // Rotation over the five routine lenses.
  const lensSets = []
  for (const off of [0, 3, 1]) {
    const { r } = await run({ ...P, lensOffset: off }, {})
    lensSets.push(r.lenses_run.join(','))
    if (off === 3) check('offset 3 wraps mod 5 and reports next_offset 1', r.next_offset === 1)
  }
  check('routine offset 0 runs progress,intent,evidence', lensSets[0] === 'progress,intent,evidence')
  check('routine offset 3 runs omission,xo,progress', lensSets[1] === 'omission,xo,progress')
  const { r: rs } = await run({ ...P, lensOffset: '2' }, {})
  check('a stringified offset is honoured', rs.lenses_run.join(',') === 'evidence,omission,xo')
  const seenLenses = new Set()
  let harnessLensRan = false
  for (const off of [0, 1, 2, 3, 4]) {
    const { calls: co } = await run({ ...P, lensOffset: off }, {})
    co.filter(c => c.label.startsWith('lens:')).forEach(c => seenLenses.add(c.label.slice(5)))
    harnessLensRan = harnessLensRan || co.some(c => /lens:(instrument|money)/.test(c.label))
  }
  check('routine mode covers all five delivery lenses across offsets and never runs instrument/money',
    seenLenses.size === 5 && !harnessLensRan)
  check('the args may arrive as a JSON string', (await run(JSON.stringify({ ...P, lensOffset: 1 }), {})).r.lenses_run[0] === 'intent')

  // Harness mode.
  const { r: rh } = await run({ ...P, mode: 'harness' }, {})
  check('mode harness runs instrument, money, xo', rh.lenses_run.join(',') === 'instrument,money,xo' && rh.mode === 'harness')

  // Clean result.
  const { r: rc, calls: cc } = await run({ ...P }, { 'critic:completeness': { findings: [], scanned: 's', clean_because: 'coverage sound' } })
  check('zero findings is a CLEAN result, and the critic checks coverage once',
    rc.clean === true && rc.confirmed.length === 0 && cc.filter(c => c.label === 'critic:completeness').length === 1
    && rc.critic_clean_because === 'coverage sound')
  check('no verifier is spent on a clean run', !cc.some(c => c.label === 'verify:batch'))
  check('the prompt no longer tells lenses a clean report is a failed audit',
    !cc.some(c => /almost certainly a failed audit/.test(c.prompt)) && cc.some(c => /clean result is an honest/.test(c.prompt)))

  // Verification: class/severity override, skipped index refuted.
  const script = {
    'lens:progress': { findings: [F('lane w2 idle 3h with S4 unstarted', 'delivery'), F('tick.md wording drift', 'delivery')], scanned: 's' },
    'lens:intent': { findings: [F('operator ruled no AWS; lane w4 deployed', 'delivery', 'critical')], scanned: 's' },
    'lens:evidence': { findings: [F('floor gate reads stale cache', 'harness'), F('minor nit', 'harness', 'minor')], scanned: 's' },
    'verify:batch': prompt => {
      const idx = [...prompt.matchAll(/^\[(\d+)\] LENS: \S+\s+CLASS CLAIMED: (\S+).*\n\s+CLAIM: (.*)$/gm)]
      const byClaim = Object.fromEntries(idx.map(m => [m[3], Number(m[1])]))
      return {
        verdicts: [
          { index: byClaim['operator ruled no AWS; lane w4 deployed'], holds: true, why: 'reproduced', class: 'delivery' },
          { index: byClaim['lane w2 idle 3h with S4 unstarted'], holds: true, why: 'reproduced', class: 'delivery', severity: 'critical' },
          { index: byClaim['tick.md wording drift'], holds: true, why: 'it is a doc defect', class: 'harness' },
          // 'floor gate reads stale cache' deliberately gets no verdict
        ],
      }
    },
    'critic:completeness': { findings: [F('nobody read the release evidence', 'delivery')], scanned: 's' },
  }
  const { r, calls } = await run({ ...P }, script)
  const vp = calls.find(c => c.label === 'verify:batch').prompt
  const order = [...vp.matchAll(/^\[(\d+)\] LENS: \S+\s+CLASS CLAIMED: (\S+)\s+SEVERITY CLAIMED: (\S+)/gm)].map(m => `${m[2]}/${m[3]}`)
  check('delivery findings are verified before harness ones, critical first',
    order[0] === 'delivery/critical' && order.indexOf('harness/major') === order.length - 1)
  const byC = Object.fromEntries(r.confirmed.map(f => [f.claim, f]))
  check('the verifier\'s class wins: a delivery-claimed doc defect is confirmed as harness',
    byC['tick.md wording drift'] && byC['tick.md wording drift'].class === 'harness'
    && byC['tick.md wording drift'].class_claimed === 'delivery')
  check('the verifier\'s severity wins (major -> critical) and the claimed one is kept',
    byC['lane w2 idle 3h with S4 unstarted'].severity === 'critical'
    && byC['lane w2 idle 3h with S4 unstarted'].severity_claimed === 'major')
  check('an index the verifier skipped is UNVERIFIED, never confirmed and never refuted',
    !byC['floor gate reads stale cache'] && r.unverified.some(f => f.claim === 'floor gate reads stale cache')
    && !r.refuted.some(f => f.claim === 'floor gate reads stale cache'))
  check('minors are returned, unverified', r.minor.length === 1 && r.minor[0].claim === 'minor nit')
  check('the result is not clean', r.clean === false)

  // Route it through the backlog importer (dry run in a scratch reports dir).
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'panel-selftest-'))
  const out = path.join(tmp, 'panel.json')
  fs.writeFileSync(out, JSON.stringify({ result: r }))
  const txt = execFileSync('python3', ['-B', path.join(ROOT, 'bin/nostromo-harness-backlog.py'), 'import-panel', out,
    '--run', 'wf_selftest', '--dry-run'], { env: { ...process.env, NOSTROMO_REPORTS_DIR: tmp }, encoding: 'utf8' })
  const esc = txt.split('\n').filter(l => /^\s+ESCALATION /.test(l))
  const bl = txt.split('\n').filter(l => /^\s+backlog /.test(l))
  const dl = txt.split('\n').filter(l => /^\s+delivery /.test(l))
  check('import: the two confirmed delivery findings become escalations',
    esc.length === 2 && esc.some(l => /operator ruled no AWS/.test(l)) && esc.some(l => /\[critical\].*lane w2 idle/.test(l)))
  check('import: the reclassified harness finding, the minor and the unverified harness finding go to the backlog; the delivery critic item to delivery-findings',
    bl.some(l => /tick\.md wording drift/.test(l)) && bl.some(l => /minor nit/.test(l))
    && dl.some(l => /:K0 .*release evidence/.test(l)) && !bl.some(l => /release evidence/.test(l))
    && bl.some(l => /:V0 .*floor gate reads stale cache/.test(l)))

  // Failures are never clean, and unverified delivery findings still reach the operator.
  const { r: rl } = await run({ ...P }, { 'lens:intent': null, 'lens:evidence': () => { throw new Error('rate limited') },
    'critic:completeness': { findings: [], scanned: 's', clean_because: 'fine' } })
  check('a lens that returned nothing or threw is in failed_lenses and the run is NOT clean',
    rl.failed_lenses.join(',') === 'intent,evidence' && rl.clean === false && rl.coverage.length === 1)
  const { r: rcf } = await run({ ...P }, { 'critic:completeness': null })
  check('a failed critic is reported and the run is NOT clean', rcf.critic_failed === true && rcf.clean === false)
  const lensDel = { 'lens:progress': { findings: [F('lane w3 idle 4h with S5 unstarted', 'delivery'), F('gate reads cache', 'harness')], scanned: 's' } }
  const { r: rvf } = await run({ ...P }, { ...lensDel, 'verify:batch': null })
  check('a failed verifier makes every major finding UNVERIFIED, none refuted, and says so',
    rvf.verifier_failed === true && rvf.unverified.length === 2 && rvf.refuted.length === 0 && rvf.confirmed.length === 0
    && rvf.clean === false)
  const { r: rbud } = await run({ ...P }, { ...lensDel, 'verify:batch': { verdicts: [
    { index: 0, holds: false, why: 'not verified: budget', class: 'harness', severity: 'minor' },
    { index: 1, holds: false, why: 'the cache is refreshed every run', class: 'harness' }] } })
  check('"not verified: budget" is UNVERIFIED and keeps the finder\'s class; a reasoned holds=false is refuted',
    rbud.unverified.length === 1 && rbud.unverified[0].class === 'delivery' && rbud.unverified[0].severity === 'major'
    && rbud.refuted.length === 1 && rbud.refuted[0].claim === 'gate reads cache')
  const out2 = path.join(tmp, 'panel2.json')
  fs.writeFileSync(out2, JSON.stringify({ result: JSON.stringify(rvf) }))   // a JSON-string result is unwrapped
  const txt2 = execFileSync('python3', ['-B', path.join(ROOT, 'bin/nostromo-harness-backlog.py'), 'import-panel', out2,
    '--run', 'wf_selftest2', '--dry-run'], { env: { ...process.env, NOSTROMO_REPORTS_DIR: tmp }, encoding: 'utf8' })
  check('import: an unverified delivery major becomes an escalation marked UNVERIFIED; the failed verifier is printed',
    /ESCALATION panelwfselfte:V0 \[high\] UNVERIFIED \(the verifier failed\): lane w3 idle/.test(txt2)
    && /backlog +panelwfselfte:V1 .*gate reads cache/.test(txt2) && /VERIFIER failed/.test(txt2))
  const bad = path.join(tmp, 'notapanel.json')
  fs.writeFileSync(bad, JSON.stringify({ result: { summary: 'agent crashed' } }))
  let status = 0
  try {
    execFileSync('python3', ['-B', path.join(ROOT, 'bin/nostromo-harness-backlog.py'), 'import-panel', bad, '--run', 'x', '--dry-run'],
      { env: { ...process.env, NOSTROMO_REPORTS_DIR: tmp }, encoding: 'utf8', stdio: 'pipe' })
  } catch (e) { status = e.status }
  check('import: a file that is not a panel result (no lenses_run) is refused with exit 2, never read as empty', status === 2)

  // Overflow past the verify cap is kept.
  const many = Array.from({ length: 13 }, (_, i) => F(`finding number ${i} about lane ${i}`, i < 4 ? 'harness' : 'delivery'))
  const { r: ro } = await run({ ...P }, { 'lens:progress': { findings: many, scanned: 's' } })
  check('past the verify cap, findings are returned as unverified_overflow (harness ones last)',
    ro.unverified_overflow.length === 3 && ro.unverified_overflow.every(f => f.class === 'harness'))

  console.log()
  if (fails.length) {
    console.log(`SELFTEST FAILED: ${fails.length} case(s)`)
    process.exit(1)
  }
  console.log('SELFTEST PASSED: panel v3 rotation, modes, clean result, verifier class/severity override, backlog routing')
})().catch(e => { console.error(e); process.exit(1) })
