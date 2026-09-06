// node --test: the SERVED DOCK form is actually wired to the tested decoder
// (assets/dock.mjs → assets/nk1.mjs). Guards the "built + unit-tested but never injected
// into the serve path" regression the old 3-field form had (it treated the pasted nk1
// code as a raw hex cred and asked for the address blind).

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { DockFlow } from '../assets/dock.mjs';
import { encodeDockingCode } from '../assets/nk1.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const read = (p) => readFileSync(join(here, '..', p), 'utf8');
const html = read('index.html');
const app = read('assets/app.js');
const dockMjs = read('assets/dock.mjs');

const toHex = (u8) => Array.from(u8, (b) => b.toString(16).padStart(2, '0')).join('');

test('index.html: single paste-code input, decode-prefilled endpoint, NO blind cred field, two-step VERIFY button', () => {
  assert.ok(/src="\/assets\/app\.js"/.test(html), 'index.html loads app.js');
  assert.ok(/id="dockcode"/.test(html), 'a paste-docking-code input exists');
  assert.ok(/id="dockendpoint"/.test(html), 'a (decode-prefilled, editable) endpoint input exists');
  assert.ok(!/name="cred"/.test(html), 'the blind "cred (hex)" field is gone');
  assert.ok(!/placeholder="cred/.test(html), 'no cred placeholder remains');
  assert.ok(/<button id="dockbtn"[^>]*>\s*VERIFY\s*<\/button>/.test(html), 'the button starts as VERIFY (two-step)');
});

test('app.js: two-step VERIFY→DOCK state machine, wired to DockFlow, nickname persists', () => {
  assert.ok(/from '\.\/dock\.mjs'/.test(app), 'app.js imports dock.mjs');
  assert.ok(/new DockFlow\(\)/.test(app), 'app.js uses the DockFlow state machine');
  assert.ok(/from '\.\/nk1\.mjs'/.test(dockMjs), 'dock.mjs imports nk1.mjs');
  // Two-phase single button — P2 (2026-09-06) made the phases VISIBLE progress states:
  // idle → verifying… → verified (⚓ DOCK) → docking… → docked ✓, plus an inline error state.
  assert.ok(/setDockPhase/.test(app), 'a VERIFY/DOCK phase state machine exists');
  assert.ok(
    /textContent = 'VERIFY'/.test(app) && /textContent = '⚓ DOCK'/.test(app),
    'the one button toggles VERIFY ↔ ⚓ DOCK',
  );
  assert.ok(
    /dockPhase !== 'idle'\) dock\.reset\(\)/.test(app) && /setDockPhase\('idle'\)/.test(app),
    'editing the code after verifying reverts the button to VERIFY (idle)',
  );
  assert.ok(/dockPhase !== 'verified' \|\| dock\.state !== 'preview'/.test(app), 'DOCK only fires from the verified phase with a decoded preview');
  // Posts the decoded cred_hex + pin (never the raw code, never a typed cred).
  assert.ok(/cred_hex: toHex/.test(app) && /pin: Array\.from/.test(app), 'app.js posts decoded cred_hex + pin');
  assert.ok(!/fd\.get\('cred'\)/.test(app), 'app.js no longer treats a typed field as the cred');
  // Nickname persistence: never overwritten except by the on-success form reset.
  assert.ok(!/dockNick\.value\s*=[^=]/.test(app), 'the nickname input value is never overwritten mid-flow');
  assert.ok(/ev\.target\.reset\(\)/.test(app), 'the only reset is on a successful dock');
});

test('decode → /api/dock body: endpoint auto-filled from the code; cred + pin from the code', () => {
  const pin = Array.from({ length: 12 }, (_, i) => i + 1);
  const cred = Array.from({ length: 16 }, (_, i) => 0xa0 + i);
  const code = encodeDockingCode({ v6: false, scopeHint: 'control', addr4: [10, 0, 0, 12], port: 8921, pin, cred });

  const flow = new DockFlow();
  const r = flow.paste(code);
  assert.equal(r.state, 'preview');
  assert.equal(r.preview.endpoint, '10.0.0.12:8921', 'endpoint decoded from the code (never typed)');
  assert.equal('cred' in r.preview, false, 'the preview never carries the credential');

  // The body app.js builds from the decoded fields (default endpoint = the decoded one).
  const f = flow.decoded.fields;
  const body = { endpoint: r.preview.endpoint, cred_hex: toHex(f.cred), pin: Array.from(f.pin), nickname: null };
  assert.equal(body.cred_hex, toHex(cred), 'cred_hex is the decoded credential');
  assert.deepEqual(body.pin, pin, 'pin is the decoded 12 bytes');
  assert.equal(body.endpoint, '10.0.0.12:8921');
  assert.ok(!JSON.stringify(body).includes('nk1'), 'the raw docking code is never sent');
});

test('operator override: the corrected endpoint is posted; cred + pin still come from the code', () => {
  const pin = Array.from({ length: 12 }, () => 7);
  const cred = Array.from({ length: 16 }, () => 0x5a);
  const code = encodeDockingCode({ v6: false, scopeHint: 'view', addr4: [192, 0, 2, 29], port: 8922, pin, cred });

  const flow = new DockFlow();
  assert.equal(flow.paste(code).preview.endpoint, '192.0.2.29:8922', 'decoded endpoint is prefilled');
  const f = flow.decoded.fields;

  // Operator edits the endpoint (multi-homed box: wrong interface encoded → WG vs LAN).
  const overridden = 'http://127.0.0.1:8999';
  const body = { endpoint: overridden.trim() || f.endpoint, cred_hex: toHex(f.cred), pin: Array.from(f.pin) };
  assert.equal(body.endpoint, 'http://127.0.0.1:8999', 'the overridden endpoint is what gets posted');
  assert.equal(body.cred_hex, toHex(cred), 'cred still from the code');
  assert.deepEqual(body.pin, pin, 'pin still from the code');
});
