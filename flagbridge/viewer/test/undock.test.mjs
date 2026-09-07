// node --test: the UNDOCK control's pure decision logic (P1-client, ux-spec §9.4 item 4).
// The control mirrors the server's control-scope-only gate (server.rs api_undock ->
// UndockError::ViewScope -> 403) and the send/control arm interlock (picker.mjs ArmState).

import test from 'node:test';
import assert from 'node:assert/strict';
import { undockOffer, undockReady, undockConfirmMessage } from '../assets/undock.mjs';

test('undockOffer: control/xo scope is OFFERED, view scope is NOT (the server would 403)', () => {
  assert.deepEqual(undockOffer({ scope: 'control' }), { offer: true, reason: 'control' });
  assert.deepEqual(undockOffer({ scope: 'xo' }), { offer: true, reason: 'control' });
  assert.equal(undockOffer({ scope: 'view' }).offer, false);
  assert.equal(undockOffer({ scope: 'view' }).reason, 'view-scope');
  // A missing/garbage scope defaults to view (NOT offered) — fail closed.
  assert.equal(undockOffer({}).offer, false);
  assert.equal(undockOffer().offer, false);
  assert.equal(undockOffer({ scope: 'nonsense' }).offer, false);
});

test('undockOffer: Global read-only disables the control fleet-wide, even at control scope', () => {
  assert.deepEqual(undockOffer({ scope: 'control', globalReadOnly: true }), { offer: false, reason: 'global-read-only' });
  // read-only wins over scope regardless of scope value.
  assert.equal(undockOffer({ scope: 'xo', globalReadOnly: true }).offer, false);
});

test('undockReady: needs BOTH an offer AND an active arm (mirrors SEND)', () => {
  assert.deepEqual(undockReady({ scope: 'control', armed: true }), { ready: true, reason: 'ok' });
  // offered but not armed → not ready (the arm interlock)
  assert.deepEqual(undockReady({ scope: 'control', armed: false }), { ready: false, reason: 'not-armed' });
  // not offered → not ready, and the reason is the OFFER reason, not 'not-armed'
  assert.deepEqual(undockReady({ scope: 'view', armed: true }), { ready: false, reason: 'view-scope' });
  assert.deepEqual(undockReady({ scope: 'control', globalReadOnly: true, armed: true }), { ready: false, reason: 'global-read-only' });
  // armed but view-scope is STILL refused — an arm does not confer scope.
  assert.equal(undockReady({ scope: 'view', armed: true }).ready, false);
});

test('undockConfirmMessage: names the ship AND states both irreversible effects', () => {
  const m = undockConfirmMessage('RIPLEY');
  assert.match(m, /UNDOCK RIPLEY\?/, 'names the ship');
  assert.match(m, /FORGETS the dock/, 'states it forgets the dock (peers.json)');
  assert.match(m, /DROPS this ship's open inbox questions/, 'states it drops the questions');
  assert.match(m, /docking code to re-dock/i, 'states how to recover');
  // a missing name degrades to a safe generic, never "undefined"
  assert.match(undockConfirmMessage(), /UNDOCK this ship\?/);
  assert.doesNotMatch(undockConfirmMessage(), /undefined/);
});
