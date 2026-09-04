// node --test for the DOCK pairing-flow state machine (§9.7 / §9.5, S5.7).

import test from 'node:test';
import assert from 'node:assert/strict';
import { DockFlow, decodeErrorCopy, pairErrorCopy } from '../assets/dock.mjs';
import { encodeDockingCode } from '../assets/nk1.mjs';

const EXAMPLE = 'nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2';

test('paste a valid code → PREVIEW with endpoint, scope hint, phrase; nothing sent', () => {
  const f = new DockFlow();
  const r = f.paste(EXAMPLE);
  assert.equal(r.state, 'preview');
  assert.equal(r.preview.endpoint, '10.0.0.12:8921');
  assert.equal(r.preview.scopeHint, 'control');
  assert.equal(r.preview.phrase, 'marble opal rune maple amber');
  assert.equal('cred' in r.preview, false, 'PREVIEW never carries the credential');
});

test('a corrupted code → in-place error with a character position', () => {
  const f = new DockFlow();
  // Flip one data character to break the checksum.
  const bad = EXAMPLE.replace('ys9qqq', 'ys9qqp');
  const r = f.paste(bad);
  assert.equal(r.state, 'error');
  assert.ok(/checksum failed/.test(r.error));
  assert.equal(typeof r.position, 'number');
});

test('a broker-family port → the distinct broker-port error', () => {
  const code = encodeDockingCode({
    v6: false,
    scopeHint: 'view',
    addr4: [10, 0, 0, 1],
    port: 8911,
    pin: new Array(12).fill(1),
    cred: new Array(16).fill(2),
  });
  const f = new DockFlow();
  const r = f.paste(code);
  assert.equal(r.state, 'error');
  assert.ok(/broker port/.test(r.error), `got "${r.error}"`);
});

test('CONNECT & PAIR → pairing → paired (OPEN SHIP)', () => {
  const f = new DockFlow();
  f.paste(EXAMPLE);
  assert.equal(f.confirmPair().state, 'pairing');
  const r = f.onPairResult({ ok: true, client_id: 'cid-1', scope: 'control' });
  assert.equal(r.state, 'paired');
  assert.equal(r.openShip, true);
});

test('pairing failures map to distinct copy', () => {
  const f = new DockFlow();
  f.paste(EXAMPLE);
  f.confirmPair();
  assert.ok(/identity mismatch/.test(f.onPairResult({ ok: false, error: 'pin-mismatch' }).error));
  assert.ok(/already used/.test(pairErrorCopy('cred-bound-elsewhere')));
  assert.ok(/expired/.test(pairErrorCopy('cred-expired')));
  assert.ok(/VPN/.test(pairErrorCopy('unreachable')));
  assert.ok(/revoked/.test(pairErrorCopy('revoked')));
});

test('confirmPair is a no-op unless in preview; reset clears', () => {
  const f = new DockFlow();
  assert.equal(f.confirmPair().ok, false, 'nothing to pair from idle');
  f.paste(EXAMPLE);
  f.reset();
  assert.equal(f.state, 'idle');
  assert.equal(f.preview, null);
});

test('decodeErrorCopy covers the decode error kinds', () => {
  assert.ok(/character 3/.test(decodeErrorCopy({ error: 'checksum', position: 2 })));
  assert.ok(/reserved flag/.test(decodeErrorCopy({ error: 'reserved-flag' })));
  assert.equal(decodeErrorCopy({ error: 'wrong-prefix' }), 'not a valid Docking Code');
});
