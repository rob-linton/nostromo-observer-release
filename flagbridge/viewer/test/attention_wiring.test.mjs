// node --test — F1 (S5.2): the ATTENTION model must be WIRED to the serve path, not merely
// computed. Two hardcodes hid the whole tested-green model: the FLEET digest passed a literal
// `attention_count=0`, and the console's `toRankShape` hardcoded `alerts: []`. So per-ship
// ATTENTION severity and the "N need attention" count never reached the wall or the pinned
// Slack digest. These tests FAIL if either hardcode regresses, and prove the console now uses
// the server-computed alerts verbatim (server-authoritative).

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { severityReasons, deriveSeverity } from '../assets/ranking.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const VIEWER = join(HERE, '..');
const app = readFileSync(join(VIEWER, 'assets/app.js'), 'utf8');
const server = readFileSync(join(VIEWER, '..', 'src/server.rs'), 'utf8');

test('console: `alerts: []` is no longer hardcoded — toRankShape maps the server alerts', () => {
  assert.ok(!/\n\s*alerts: \[\],/.test(app), 'the `alerts: []` hardcode is GONE from toRankShape');
  assert.ok(
    /alerts: Array\.isArray\(s\.alerts\)/.test(app),
    'alerts are carried from the server card (s.alerts), not fabricated client-side',
  );
});

test('server: the digest `attention_count` is the real model, not a literal 0', () => {
  assert.ok(
    /render_digest\([\s\S]{0,120}?manager\.attention_count\(\)/.test(server),
    'render_digest is passed manager.attention_count()',
  );
  assert.ok(
    !/render_digest\(&refs, now, &hhmm_utc\(\), ships, 0,/.test(server),
    'the literal `0` attention_count slot is GONE',
  );
});

test('server: attention_of is CALLED on the serve path and its alerts reach the card (F1)', () => {
  assert.ok(
    /fleet::attention_of\(&Self::ship_signals\(/.test(server),
    'attention_of is invoked with the live ship signals',
  );
  assert.ok(/"alerts": attention_alerts/.test(server), 'the ship card serialises the computed alerts');
  assert.ok(
    /pub fn attention_count\(&self\)/.test(server),
    'the fleet exposes attention_count for the digest',
  );
});

test('ranking: a ship carries the server alerts verbatim (server-authoritative)', () => {
  const ship = {
    // The wall also derives from these fields; the server alerts must WIN and not double-count.
    xo: 'off',
    openQuestions: 3,
    alerts: [
      { severity: 0, kind: 'ship_offline', reason: 'ship offline' },
      { severity: 1, kind: 'open_question', reason: 'open question' },
      { severity: 2, kind: 'usage_high', reason: 'usage >=90%' },
    ],
  };
  const reasons = severityReasons(ship);
  assert.deepEqual(
    reasons,
    [
      { severity: 0, reason: 'ship offline' },
      { severity: 1, reason: 'open question' },
      { severity: 2, reason: 'usage >=90%' },
    ],
    'exactly the server alerts, in order — the client re-derivation is not added on top',
  );
  assert.equal(deriveSeverity(ship), 0, 'most-severe is the ship-offline alert');
});

test('ranking: with NO server alerts, the client fallback still derives (older server / half-known ship)', () => {
  assert.equal(deriveSeverity({ xo: 'off' }), 0, 'XO off still ranks 0 via the fallback');
  assert.equal(deriveSeverity({ openQuestions: 2 }), 1, 'open questions still rank via the fallback');
  assert.equal(deriveSeverity({ alerts: [] }), 99, 'an empty alerts array falls through to the (empty) fallback, not a phantom alert');
});
