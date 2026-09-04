// node --test coverage for the nk1 Docking-Code codec (§9.5).
//
// Proves the codec three ways: (1) the Bech32 core against official BIP-173
// vectors; (2) round-trip self-consistency; (3) the plan's §9.5 FROZEN worked
// example decodes byte-for-byte — an independent cross-check on w2's nostromo-wire.

import test from 'node:test';
import assert from 'node:assert/strict';
import {
  bech32Decode,
  decodeDockingCode,
  encodeDockingCode,
  previewOf,
  fingerprintPhrase,
  normalize,
  formatWithHyphens,
  toHex,
  _internal,
} from '../assets/nk1.mjs';

// Reference reimplementation of broker/src/identity.rs `fingerprint_phrase`:
// first 5 bytes of sha256(SPKI), each byte % 64 into the 64-word FP_WORDS list.
const FP_WORDS = [
  'amber', 'anchor', 'apple', 'arrow', 'atlas', 'azure', 'basin', 'beacon',
  'birch', 'bison', 'bolt', 'brass', 'cabin', 'cedar', 'cinder', 'cobalt',
  'comet', 'coral', 'crane', 'delta', 'diode', 'dune', 'ember', 'falcon',
  'fern', 'flint', 'forge', 'frost', 'gale', 'granite', 'harbor', 'hazel',
  'helix', 'iris', 'ivory', 'jade', 'kite', 'lagoon', 'lark', 'lever',
  'lotus', 'maple', 'marble', 'meadow', 'nectar', 'nimbus', 'onyx', 'opal',
  'orbit', 'otter', 'petal', 'pilot', 'quartz', 'quill', 'raven', 'reef',
  'rune', 'sable', 'spruce', 'tidal', 'umber', 'vault', 'willow', 'zephyr',
];
const brokerPhrase = (bytes) =>
  Array.from(bytes).slice(0, 5).map((b) => FP_WORDS[b % 64]).join(' ');

test('Bech32 core validates official BIP-173 vectors', () => {
  // Distinctive, reliably-transcribed BIP-173 valid checksums.
  for (const v of ['A12UEL5L', 'a12uel5l', 'abcdef1qpzry9x8gf2tvdw0s3jn54khce6mua7lmqqqxw']) {
    const d = bech32Decode(v);
    assert.equal(d.error, undefined, `${v} should be a valid Bech32 string`);
  }
  // A single flipped character must fail the checksum (detection guarantee).
  const bad = 'a12uel5m'; // last data char changed
  assert.equal(bech32Decode(bad).error, 'checksum');
});

test('encode → decode round-trips the frozen layout', () => {
  const pin = Array.from({ length: 12 }, (_, i) => (0x11 + i) & 0xff);
  const cred = Array.from({ length: 16 }, (_, i) => (0xa0 + i) & 0xff);
  const code = encodeDockingCode({
    v6: false,
    scopeHint: 'control',
    addr4: [10, 0, 0, 12],
    port: 8921,
    pin,
    cred,
  });
  assert.equal(normalize(code).length, 65, 'IPv4 code is 65 chars');
  const d = decodeDockingCode(code);
  assert.ok(d.ok, 'round-trip decodes');
  assert.equal(d.fields.endpoint, '10.0.0.12:8921');
  assert.equal(d.fields.scopeHint, 'control');
  assert.equal(d.fields.v6, false);
  assert.equal(toHex(d.fields.pin), '1112131415161718191a1b1c');
  assert.equal(toHex(d.fields.cred), 'a0a1a2a3a4a5a6a7a8a9aaabacadaeaf');
});

test('the §9.5 worked example decodes byte-for-byte (independent oracle)', () => {
  // FROZEN vector from MASTER_PLAN §9.5 — must match nostromo-wire (w2 S3.1).
  const ex = 'nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2';
  const d = decodeDockingCode(ex);
  assert.ok(d.ok, 'the plan worked example must be a valid nk1 code');
  assert.equal(d.fields.host, '10.0.0.12');
  assert.equal(d.fields.port, 8921);
  assert.equal(d.fields.scopeHint, 'control'); // CTRL hint (bit2)
  assert.equal(d.fields.v6, false);
  assert.ok(toHex(d.fields.pin).startsWith('6aaf78e9'), 'pin prefix matches §9.5');
  assert.ok(toHex(d.fields.cred).startsWith('c6c3c2b4'), 'cred prefix matches §9.5');
});

test('decoded payload matches w2 nostromo-wire byte-for-byte (both halves at the wire)', () => {
  // The exact 35-byte payload w2's Rust codec publishes for the §9.5 example
  // (nostromo-wire/src/lib.rs:520). Two INDEPENDENT implementations (Rust encode,
  // JS decode) must agree on the frozen bytes, or one is wrong — this is the
  // seam's cross-language regression guard.
  const W2_PAYLOAD_HEX = '240a00000c22d96aaf78e9805fcc6ee7baedddc6c3c2b46758d01dafd553aff974202c';
  const ex = 'nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2';
  const d = decodeDockingCode(ex);
  assert.ok(d.ok);
  assert.equal(toHex(d.fields.payload), W2_PAYLOAD_HEX, 'JS decode == w2 nostromo-wire bytes');
});

test('IPv6 code is 85 chars and round-trips', () => {
  const addr16 = Array.from({ length: 16 }, (_, i) => i + 1);
  const pin = Array.from({ length: 12 }, () => 0);
  const cred = Array.from({ length: 16 }, () => 0);
  const code = encodeDockingCode({ v6: true, scopeHint: 'xo', addr16, port: 8922, pin, cred });
  assert.equal(normalize(code).length, 85, 'IPv6 code is 85 chars');
  const d = decodeDockingCode(code);
  assert.ok(d.ok);
  assert.equal(d.fields.v6, true);
  assert.equal(d.fields.scopeHint, 'xo');
  assert.equal(d.fields.port, 8922);
});

test('a broker-family port 891N is refused (broker is loopback-only)', () => {
  const code = encodeDockingCode({
    v6: false,
    scopeHint: 'view',
    addr4: [10, 0, 0, 1],
    port: 8911,
    pin: new Array(12).fill(1),
    cred: new Array(16).fill(2),
  });
  const d = decodeDockingCode(code);
  assert.equal(d.ok, false);
  assert.equal(d.error, 'broker-port');
  assert.equal(d.port, 8911);
});

test('a set reserved flag (bit1) is refused with a valid checksum', () => {
  // Hand-craft a payload with bit1 set so the checksum is valid but the flag isn't.
  const { convertBits, createChecksum, CHARSET } = _internal;
  const b0 = (1 << 5) | 0x02; // ver=1, bit1 reserved SET
  const payload = [b0, 10, 0, 0, 1, 0x22, 0xd9, ...new Array(12).fill(0), ...new Array(16).fill(0)];
  const data = convertBits(payload, 8, 5, true);
  const checksum = createChecksum('nk', data);
  let code = 'nk1';
  for (const d of data.concat(checksum)) code += CHARSET[d];
  const decoded = decodeDockingCode(code);
  assert.equal(decoded.ok, false);
  assert.equal(decoded.error, 'reserved-flag');
});

test('decode reports the failing character position', () => {
  const good = encodeDockingCode({
    v6: false,
    scopeHint: 'control',
    addr4: [10, 0, 0, 12],
    port: 8921,
    pin: new Array(12).fill(0x33),
    cred: new Array(16).fill(0x44),
  });
  // An out-of-charset char ('i' is excluded from Bech32) → invalid-char at its index.
  const withBadChar = good.slice(0, 10) + 'i' + good.slice(11);
  const d1 = decodeDockingCode(withBadChar);
  assert.equal(d1.ok, false);
  assert.equal(d1.error, 'invalid-char');
  assert.equal(d1.position, 10);

  // A single valid-charset typo → checksum error with a located position.
  const flip = good[12] === 'q' ? 'p' : 'q';
  const withTypo = good.slice(0, 12) + flip + good.slice(13);
  const d2 = decodeDockingCode(withTypo);
  assert.equal(d2.ok, false);
  assert.equal(d2.error, 'checksum');
  assert.equal(typeof d2.position, 'number', 'a single typo is locatable');
});

test('previewOf omits the credential (secret hygiene)', () => {
  const ex = 'nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2';
  const decoded = decodeDockingCode(ex);
  const p = previewOf(decoded);
  assert.ok(p.ok);
  assert.equal(p.endpoint, '10.0.0.12:8921');
  assert.equal(p.scopeHint, 'control');
  assert.ok(p.pinHex.startsWith('6aaf78e9'));
  assert.equal(p.credPresent, true);
  assert.equal('cred' in p, false, 'the preview must never carry the credential');
  assert.equal(typeof p.phrase, 'string');
  assert.equal(p.phrase.split(' ').length, 5, 'five-word fingerprint phrase');
});

test('fingerprint phrase is reconciled with the broker H2 identity (both sides match)', () => {
  const ex = 'nk1-ys9qqq-qvytvk-4tmcax-q9lnrw-u7awmh-wxc0pt-ge6c6q-w6l42n-4luhgg-pv3sfk-q2';
  const d = decodeDockingCode(ex);
  // The DOCK PREVIEW phrase (from the code's pin) equals the ship's phrase (from
  // the full SPKI hash) because both use the first 5 bytes of the same sha256.
  const expected = brokerPhrase(d.fields.pin);
  assert.equal(expected, 'marble opal rune maple amber');
  assert.equal(fingerprintPhrase(d.fields.pin), expected, 'JS phrase == broker algorithm');
  assert.equal(previewOf(d).phrase, expected, 'PREVIEW shows the ship-matching phrase');
});

test('hyphen formatting is display-only and reversible', () => {
  const compact = 'nk1ys9qqqqvytvk4tmcaxq9lnrwu7awmhwxc0ptge6c6qw6l42n4luhggpv3sfkq2';
  const hyphenated = formatWithHyphens(compact);
  assert.ok(hyphenated.startsWith('nk1-ys9qqq-'));
  assert.equal(normalize(hyphenated), compact, 'hyphens are ignored on input');
});
