// mission.mjs — the MISSION drawer model (§9.7 "MISSION drawer"): the whole
// Mission summary shaped for the per-ship drawer, with the TWO freshness stamps
// (§9.6: deterministic fields carry `generated_at`, the LLM sentence carries its
// own age), DoD/step bars, operator gates/items, open questions with a jump to the
// QUESTIONS screen, crew lines, "copy as text", and the "NO PLAN LOADED" state.
// Pure logic over a `nostromo.harness-summary/1` object; node --test covers it.

import { formatAge } from './questions.mjs';

export const NO_PLAN = 'NO PLAN LOADED — MASTER_PLAN.md is the starter template';

function parseTs(s) {
  if (!s) return null;
  const t = Date.parse(s);
  return Number.isNaN(t) ? null : t;
}

/** Human age of an rfc3339 stamp relative to `nowMs`, or null if unparseable. */
export function ageOf(tsStr, nowMs) {
  const t = parseTs(tsStr);
  return t == null ? null : formatAge(nowMs - t);
}

/** A text progress bar: `{done, total, pct, bar}` with a `width`-cell bar. */
export function progressBar(done, total, width = 10) {
  const t = Math.max(0, Number(total) || 0);
  const d = Math.max(0, Math.min(Number(done) || 0, t || Number(done) || 0));
  const filled = t > 0 ? Math.round((d / t) * width) : 0;
  return {
    done: d,
    total: t,
    pct: t > 0 ? Math.round((d / t) * 100) : 0,
    bar: '█'.repeat(filled) + '░'.repeat(Math.max(0, width - filled)),
  };
}

/** Shape a `nostromo.harness-summary/1` into the MISSION drawer model. A summary
 *  with `plan.loaded === false` (or absent) renders the NO PLAN LOADED notice. */
export function missionModel(summary, nowMs) {
  const plan = (summary && summary.plan) || {};
  if (!summary || !plan.loaded) {
    return { loaded: false, notice: NO_PLAN };
  }
  const attention = summary.attention || {};
  const loops = summary.loops || {};
  const superFire = loops.super_tick && loops.super_tick.last_fire;
  return {
    loaded: true,
    // plan.name IS the ACTIVE PROGRAM heading the controller set (§9.7, G-6).
    planName: plan.name || '',
    state: plan.state || 'UNKNOWN',
    sha: plan.master_plan_sha || '',
    mtime: plan.mtime || '',
    goal: plan.goal || '',
    dod: progressBar((plan.dod || {}).done, (plan.dod || {}).total),
    steps: progressBar((plan.steps || {}).shipped, (plan.steps || {}).total),
    llmParagraph: plan.summary || '',
    // Freshness shown TWICE (§9.6): the LLM sentence's own age (hourly super-tick)…
    llmAge: ageOf(superFire, nowMs),
    // …and the deterministic fields' age (every ~10 min tick).
    freshness: ageOf(summary.generated_at, nowMs),
    liveStatusDelta: plan.live_status_delta || '',
    operatorGates: plan.operator_gates || [],
    operatorItems: attention.operator_items || [],
    openQuestions: (attention.open_questions || []).map((q) => ({
      id: q.id,
      question: q.question,
      severity: q.severity,
      jump: 'QUESTIONS', // WHY/jump target: the QUESTIONS screen (§7)
    })),
    crew: (summary.workers || []).map((w) => ({
      label: w.label,
      category: w.category,
      topic: w.topic,
      step: w.current_step,
    })),
    mergedThisBlock: (summary.recent || {}).merged_this_block || [],
    loops: { tick: loops.tick, superTick: loops.super_tick, watchdog: loops.watchdog },
  };
}

/** A plain-text export of the drawer ("copy as text", §9.7). */
export function copyAsText(m) {
  if (!m.loaded) return m.notice;
  const lines = [];
  lines.push(`PLAN: ${m.planName} · ${m.state}${m.sha ? ' · ' + m.sha : ''}`);
  if (m.goal) lines.push(`GOAL: ${m.goal}`);
  lines.push(
    `DoD: ${m.dod.done}/${m.dod.total} (${m.dod.pct}%)  STEPS: ${m.steps.done}/${m.steps.total} (${m.steps.pct}%)`,
  );
  if (m.llmParagraph) lines.push(`SUMMARY (${m.llmAge || '—'} ago): ${m.llmParagraph}`);
  if (m.freshness) lines.push(`updated ${m.freshness} ago`);
  if (m.liveStatusDelta) lines.push(`STATUS: ${m.liveStatusDelta}`);
  if (m.operatorGates.length) lines.push(`GATES: ${m.operatorGates.join('; ')}`);
  if (m.operatorItems.length) lines.push(`OPERATOR: ${m.operatorItems.join('; ')}`);
  if (m.openQuestions.length) lines.push(`QUESTIONS: ${m.openQuestions.map((q) => q.id).join(', ')}`);
  if (m.crew.length) lines.push(`CREW: ${m.crew.map((c) => `${c.label}:${c.category || '?'}`).join(', ')}`);
  if (m.mergedThisBlock.length) lines.push(`MERGED: ${m.mergedThisBlock.join('; ')}`);
  return lines.join('\n');
}
