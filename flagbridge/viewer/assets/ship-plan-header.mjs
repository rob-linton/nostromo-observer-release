// ship-plan-header.mjs — a per-ship PLAN HEADER band for the HOME Fleet-Wall card and the
// SIMPLE ship box. Collapsed: the ship's 1-2 line `plan.summary` (what its XO is doing).
// Expanded: the fuller picture — goal, live-status delta, per-worker topics, operator items.
//
// Pure over a FLEET ship object (from /api/fleet). It reuses mission.mjs::missionModel — the
// same tested shaping the drill-in MISSION drawer uses — by shaping the fleet object's
// additive fields (plan.summary/goal/live_status_delta + sibling workers/attention, all added
// to /api/fleet in server.rs) into the summary-doc form missionModel expects. No new data path.
//
// SECURITY (§9.6.1): a ship's summary text is UNTRUSTED. Everything is escaped here, never
// rendered as raw HTML — the same discipline app.js uses. node --test covers the pure logic.
import { missionModel } from './mission.mjs';

const esc = (s) =>
  String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/** Ship instance_ids whose band is expanded. Kept here so a card re-render (hash change) or a
 *  SIMPLE rebuild re-applies the open state instead of collapsing it under the operator. */
export const EXPANDED = new Set();

/** Shape a /api/fleet ship into the model. Returns null when there is genuinely nothing to
 *  show (never reported / no plan loaded / empty summary) so the caller can render a muted
 *  "no plan reported" rather than an empty box that looks broken. */
export function shipPlanModel(ship) {
  const plan = (ship && ship.plan) || null;
  if (!plan || !plan.loaded) return null;
  const m = missionModel(
    { plan, workers: ship.workers, attention: ship.attention, generated_at: '' },
    0,
  );
  if (!m.loaded) return null;
  const hasBody = !!(m.llmParagraph || m.goal || m.liveStatusDelta || m.crew.length || m.operatorItems.length);
  if (!hasBody) return null;
  return m;
}

/** The band HTML for one ship. `expanded` defaults to the EXPANDED set. `variant` is 'home'
 *  or 'simple' (a class hook only). A ship with no plan reported yields a muted band, never a
 *  broken-looking placeholder. */
export function shipPlanBandHtml(ship, { expanded, variant = 'home' } = {}) {
  const id = (ship && ship.instance_id) || '';
  const isOpen = expanded == null ? EXPANDED.has(id) : !!expanded;
  const m = shipPlanModel(ship);
  if (!m) {
    return (
      `<div class="shipplan none ${esc(variant)}" data-shipplan data-ship="${esc(id)}">` +
      `<span class="shipplan-sum muted">no plan reported</span></div>`
    );
  }
  const collapsed = m.llmParagraph || m.goal || 'plan loaded';
  // The expandable body: only lines that carry content, so a sparse summary is not padded with
  // empty rows. Order = goal · live-status delta · per-worker topics · operator items.
  const rows = [];
  if (m.goal) rows.push(`<div class="shipplan-row"><span class="k">GOAL</span><span class="v">${esc(m.goal)}</span></div>`);
  if (m.liveStatusDelta) rows.push(`<div class="shipplan-row"><span class="k">NOW</span><span class="v">${esc(m.liveStatusDelta)}</span></div>`);
  if (m.crew.length) {
    const crew = m.crew
      .map((w) => `<li><b>${esc(w.label || '—')}</b>${w.step ? ` <span class="step">${esc(w.step)}</span>` : ''}${w.topic ? ` — ${esc(w.topic)}` : ''}</li>`)
      .join('');
    rows.push(`<div class="shipplan-row"><span class="k">CREW</span><ul class="shipplan-crew">${crew}</ul></div>`);
  }
  if (m.operatorItems.length) {
    const items = m.operatorItems.map((it) => `<li>${esc(typeof it === 'string' ? it : it.text || JSON.stringify(it))}</li>`).join('');
    rows.push(`<div class="shipplan-row"><span class="k">OPERATOR</span><ul class="shipplan-ops">${items}</ul></div>`);
  }
  const body = rows.length ? rows.join('') : `<div class="shipplan-row muted">summary only — no further detail reported</div>`;
  return (
    `<div class="shipplan ${esc(variant)}${isOpen ? ' open' : ''}" data-shipplan data-ship="${esc(id)}">` +
    `<div class="shipplan-head">` +
    `<button class="shipplan-x" type="button" data-shipplan-x data-ship="${esc(id)}" aria-expanded="${isOpen ? 'true' : 'false'}" aria-label="${isOpen ? 'Collapse plan detail' : 'Expand plan detail'}" title="${isOpen ? 'Collapse' : 'Expand plan detail'}">${isOpen ? '▾' : '▸'}</button>` +
    `<span class="shipplan-sum" title="${esc(collapsed)}">${esc(collapsed)}</span>` +
    `</div>` +
    `<div class="shipplan-full">${body}</div>` +
    `</div>`
  );
}

/** Toggle a ship's expanded state and reflect it on a live band element without a full
 *  re-render (so it is instant and survives the next poll's re-render via EXPANDED). Returns
 *  the new open state. */
export function toggleShipPlan(id, bandEl) {
  const open = !EXPANDED.has(id);
  if (open) EXPANDED.add(id);
  else EXPANDED.delete(id);
  if (bandEl) {
    bandEl.classList.toggle('open', open);
    const x = bandEl.querySelector('[data-shipplan-x]');
    if (x) {
      x.setAttribute('aria-expanded', open ? 'true' : 'false');
      x.textContent = open ? '▾' : '▸';
      x.setAttribute('aria-label', open ? 'Collapse plan detail' : 'Expand plan detail');
    }
  }
  return open;
}
