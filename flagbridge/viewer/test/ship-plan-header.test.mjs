import { test } from 'node:test';
import assert from 'node:assert/strict';
import { shipPlanModel, shipPlanBandHtml, toggleShipPlan, EXPANDED } from '../assets/ship-plan-header.mjs';

const shipWith = (plan, extra = {}) => ({ instance_id: 'iid-dallas-0', callsign: 'DALLAS', plan, ...extra });

test('no plan reported → muted band, never a broken placeholder', () => {
  for (const ship of [
    { instance_id: 'x', plan: null },
    shipWith({ loaded: false, name: 'NO PLAN LOADED' }),
    shipWith({ loaded: true, summary: '' }), // loaded but empty summary + no goal/crew
  ]) {
    const html = shipPlanBandHtml(ship);
    assert.match(html, /shipplan none/, 'muted variant');
    assert.match(html, /no plan reported/);
    assert.ok(!html.includes('shipplan-x'), 'no expander on an empty band');
    assert.equal(shipPlanModel(ship), null);
  }
});

test('collapsed shows the 1-2 line summary; expander present when there is a plan', () => {
  const ship = shipWith({ loaded: true, name: 'Prog', summary: 'wiring the S6 fleet UX into the serve path' });
  const html = shipPlanBandHtml(ship, { expanded: false });
  assert.match(html, /shipplan-sum/);
  assert.match(html, /wiring the S6 fleet UX/);
  assert.match(html, /data-shipplan-x/, 'has an expander');
  assert.match(html, /aria-expanded="false"/);
  assert.ok(!/ open"/.test(html), 'collapsed by default');
});

test('expanded surfaces goal, live-status, per-worker topics and operator items', () => {
  const ship = shipWith(
    { loaded: true, name: 'Prog', summary: 'short line', goal: 'ship the console', live_status_delta: 'S6 landing now' },
    {
      workers: [{ label: 'crew-1', category: 'on_plan', topic: 'console UX', current_step: 'S6.1' }],
      attention: { operator_items: ['approve the paid run'] },
    },
  );
  const html = shipPlanBandHtml(ship, { expanded: true });
  assert.match(html, /shipplan[^"]* open/, 'open class set');
  assert.match(html, /aria-expanded="true"/);
  assert.match(html, /ship the console/, 'goal');
  assert.match(html, /S6 landing now/, 'live-status delta');
  assert.match(html, /crew-1/, 'per-worker topic');
  assert.match(html, /S6\.1/, 'current step');
  assert.match(html, /approve the paid run/, 'operator item');
});

test('untrusted ship text is escaped (§9.6.1 — never raw HTML)', () => {
  const ship = shipWith({ loaded: true, name: 'x', summary: '<img src=x onerror=alert(1)>', goal: '</div><script>evil()</script>' });
  const html = shipPlanBandHtml(ship, { expanded: true });
  assert.ok(!html.includes('<img src=x'), 'summary not raw');
  assert.ok(!html.includes('<script>evil'), 'goal not raw');
  assert.match(html, /&lt;img src=x/, 'summary escaped');
});

test('toggle flips EXPANDED and survives re-render', () => {
  EXPANDED.clear();
  const ship = shipWith({ loaded: true, name: 'p', summary: 'line' });
  assert.ok(!/ open"/.test(shipPlanBandHtml(ship)), 'default collapsed');
  const open = toggleShipPlan('iid-dallas-0', null);
  assert.equal(open, true);
  assert.ok(EXPANDED.has('iid-dallas-0'));
  assert.match(shipPlanBandHtml(ship), /shipplan[^"]* open/, 're-render reflects EXPANDED');
  toggleShipPlan('iid-dallas-0', null);
  assert.ok(!EXPANDED.has('iid-dallas-0'), 'toggles back');
});
