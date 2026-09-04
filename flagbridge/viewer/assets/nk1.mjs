// nk1 — the Docking Code codec for the console's DOCK screen PREVIEW (§9.5).
//
// A pure ES module: Bech32 (BIP-173) over the frozen nk1 byte layout, with decode
// reporting the FAILING CHARACTER POSITION (never auto-correcting a secret) and a
// PREVIEW that shows endpoint + scope hint + fingerprint phrase but NEVER the
// credential bytes. The browser DOCK screen and `node --test` both import it.
//
// Contract note: `nostromo-wire` (w2, S3.1) is the authoritative Rust codec shared
// by broker mint + console decode; THIS module is the browser-side twin. Both must
// agree on §9.5's frozen layout and the BIP-173 worked-example vector. If w2's
// published vectors diverge, the §9.5 vector is the tiebreaker and this is corrected.
//
// Byte layout (35 bytes IPv4 / 47 bytes IPv6), §9.5:
//   [0]      ver:3 | flags:5   ver=1; bit0 V6, bit1 RESERVED(=0), bit2 CTRL, bit3 XO, bit4 reserved
//   [1..]    addr               4 bytes (IPv4) or 16 (IPv6)
//   [..]     port               2 bytes; a broker-family port 891N is refused
//   [..]     pin                12 bytes = sha256(SPKI)[:12]
//   [..]     cred               16 bytes = the durable console credential (SECRET)

const CHARSET = 'qpzry9x8gf2tvdw0s3jn54khce6mua7l';
const CHARSET_REV = (() => {
  const m = new Map();
  for (let i = 0; i < CHARSET.length; i++) m.set(CHARSET[i], i);
  return m;
})();
const GEN = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3];
const HRP = 'nk';
const NK_VERSION = 1;

function polymod(values) {
  let chk = 1;
  for (const v of values) {
    const b = chk >> 25;
    chk = ((chk & 0x1ffffff) << 5) ^ v;
    for (let i = 0; i < 5; i++) if ((b >> i) & 1) chk ^= GEN[i];
  }
  return chk >>> 0;
}

function hrpExpand(hrp) {
  const out = [];
  for (let i = 0; i < hrp.length; i++) out.push(hrp.charCodeAt(i) >> 5);
  out.push(0);
  for (let i = 0; i < hrp.length; i++) out.push(hrp.charCodeAt(i) & 31);
  return out;
}

function verifyChecksum(hrp, data) {
  return polymod(hrpExpand(hrp).concat(data)) === 1;
}

function createChecksum(hrp, data) {
  const values = hrpExpand(hrp).concat(data).concat([0, 0, 0, 0, 0, 0]);
  const mod = polymod(values) ^ 1;
  const out = [];
  for (let i = 0; i < 6; i++) out.push((mod >> (5 * (5 - i))) & 31);
  return out;
}

// General bit regrouping (BIP-173 reference). Returns null on an invalid group or
// non-zero padding when `pad` is false.
function convertBits(data, from, to, pad) {
  let acc = 0;
  let bits = 0;
  const ret = [];
  const maxv = (1 << to) - 1;
  for (const value of data) {
    if (value < 0 || value >> from !== 0) return null;
    acc = ((acc << from) | value) >>> 0;
    bits += from;
    while (bits >= to) {
      bits -= to;
      ret.push((acc >> bits) & maxv);
    }
  }
  if (pad) {
    if (bits > 0) ret.push((acc << (to - bits)) & maxv);
  } else if (bits >= from || ((acc << (to - bits)) & maxv)) {
    return null;
  }
  return ret;
}

/** Strip the display hyphens/spaces and lower-case. Returns the compact string. */
export function normalize(code) {
  return String(code).replace(/[\s-]/g, '').toLowerCase();
}

/** Group a compact `nk1...` string for display: `nk1` then every 6 chars hyphenated. */
export function formatWithHyphens(compact) {
  const s = normalize(compact);
  if (!s.startsWith('nk1')) return s;
  const head = 'nk1';
  const rest = s.slice(3);
  const groups = [];
  for (let i = 0; i < rest.length; i += 6) groups.push(rest.slice(i, i + 6));
  return [head, ...groups].join('-');
}

/**
 * Low-level Bech32 decode. Returns `{hrp, data}` (data = 5-bit values INCLUDING the
 * 6 checksum symbols) or `{error}` with a character `position` (index in the compact
 * string) when locatable. Never throws.
 */
export function bech32Decode(code) {
  const s = normalize(code);
  if (s.length < 8) return { error: 'too-short' };
  if (s.length > 90) return { error: 'too-long' };
  const pos = s.lastIndexOf('1');
  if (pos < 1) return { error: 'no-separator' };
  const hrp = s.slice(0, pos);
  const dataPart = s.slice(pos + 1);
  if (dataPart.length < 6) return { error: 'no-checksum' };
  const data = [];
  for (let i = 0; i < dataPart.length; i++) {
    const v = CHARSET_REV.get(dataPart[i]);
    if (v === undefined) {
      return { error: 'invalid-char', position: pos + 1 + i, char: dataPart[i] };
    }
    data.push(v);
  }
  if (!verifyChecksum(hrp, data)) {
    return { error: 'checksum', position: locateSingleError(hrp, dataPart) };
  }
  return { hrp, data };
}

/**
 * Try to locate a single mistyped character by substitution search — so the DOCK
 * screen can point at the wrong character. Returns the compact-string index or null
 * (multiple errors / not locatable). Never mutates or "fixes" the code.
 */
function locateSingleError(hrp, dataPart) {
  const base = hrp.length + 1; // offset of dataPart in the compact string
  for (let i = 0; i < dataPart.length; i++) {
    for (const c of CHARSET) {
      if (c === dataPart[i]) continue;
      const trial = dataPart.slice(0, i) + c + dataPart.slice(i + 1);
      const vals = [];
      let ok = true;
      for (const ch of trial) {
        const v = CHARSET_REV.get(ch);
        if (v === undefined) {
          ok = false;
          break;
        }
        vals.push(v);
      }
      if (ok && verifyChecksum(hrp, vals)) return base + i;
    }
  }
  return null;
}

function ipv4(bytes) {
  return bytes.join('.');
}
function ipv6(bytes) {
  const parts = [];
  for (let i = 0; i < 16; i += 2) {
    parts.push(((bytes[i] << 8) | bytes[i + 1]).toString(16));
  }
  // Minimal formatting (no `::` compression); enough for a preview line.
  return parts.join(':');
}

/**
 * Decode a Docking Code to its fields. Returns `{ok:true, fields}` or
 * `{ok:false, error, position?}`. `fields.cred` is the SECRET credential — callers
 * that render (the PREVIEW) MUST use {@link previewOf}, which strips it.
 */
export function decodeDockingCode(code) {
  const d = bech32Decode(code);
  if (d.error) return { ok: false, error: d.error, position: d.position ?? null, char: d.char };
  if (d.hrp !== HRP) return { ok: false, error: 'wrong-prefix', hrp: d.hrp };
  const payload = convertBits(d.data.slice(0, d.data.length - 6), 5, 8, false);
  if (!payload) return { ok: false, error: 'bad-padding' };

  const b0 = payload[0];
  const ver = b0 >> 5;
  if (ver !== NK_VERSION) return { ok: false, error: 'unsupported-version', version: ver };
  const flags = b0 & 0x1f;
  if (flags & 0x02) return { ok: false, error: 'reserved-flag' }; // bit1 must be 0 (§9.5)
  const v6 = (flags & 0x01) === 1;
  const ctrl = ((flags >> 2) & 1) === 1;
  const xo = ((flags >> 3) & 1) === 1;

  const addrLen = v6 ? 16 : 4;
  const expected = 1 + addrLen + 2 + 12 + 16;
  if (payload.length !== expected) {
    return { ok: false, error: 'bad-length', length: payload.length, expected };
  }
  let o = 1;
  const addrBytes = payload.slice(o, o + addrLen);
  o += addrLen;
  const port = (payload[o] << 8) | payload[o + 1];
  o += 2;
  if (port >= 8910 && port <= 8919) {
    // The broker is loopback-only; a broker-family port must never be dialled (§9.5).
    return { ok: false, error: 'broker-port', port };
  }
  const pin = payload.slice(o, o + 12);
  o += 12;
  const cred = payload.slice(o, o + 16);

  const host = v6 ? ipv6(addrBytes) : ipv4(addrBytes);
  const scopeHint = xo ? 'xo' : ctrl ? 'control' : 'view';
  return {
    ok: true,
    fields: {
      version: ver,
      v6,
      host,
      port,
      endpoint: v6 ? `[${host}]:${port}` : `${host}:${port}`,
      scopeHint,
      pin: Uint8Array.from(pin),
      cred: Uint8Array.from(cred), // SECRET — never render; used only to /pair
      // The full decoded byte layout — used to cross-check w2's nostromo-wire
      // codec byte-for-byte. Contains the credential; never rendered (previewOf strips it).
      payload: Uint8Array.from(payload),
    },
  };
}

/** The PREVIEW shape the DOCK screen renders — endpoint, scope hint, pin fingerprint,
 *  and a five-word phrase. Deliberately OMITS the credential (§9.5 / §9.8 T10). */
export function previewOf(decoded) {
  if (!decoded.ok) return decoded;
  const f = decoded.fields;
  return {
    ok: true,
    endpoint: f.endpoint,
    scopeHint: f.scopeHint,
    pinHex: toHex(f.pin),
    phrase: fingerprintPhrase(f.pin),
    v6: f.v6,
    credPresent: f.cred.length === 16,
  };
}

/** Encode fields back to a Docking Code (round-trip / test-vector support). */
export function encodeDockingCode(fields) {
  const v6 = !!fields.v6;
  const flags =
    (v6 ? 0x01 : 0) | (fields.scopeHint === 'control' || fields.scopeHint === 'xo' ? 0x04 : 0) | (fields.scopeHint === 'xo' ? 0x08 : 0);
  const b0 = ((NK_VERSION & 0x07) << 5) | (flags & 0x1f);
  const addr = v6 ? fields.addr16 : fields.addr4;
  const payload = [b0, ...addr, (fields.port >> 8) & 0xff, fields.port & 0xff, ...fields.pin, ...fields.cred];
  const data = convertBits(payload, 8, 5, true);
  const checksum = createChecksum(HRP, data);
  const combined = data.concat(checksum);
  let out = HRP + '1';
  for (const d of combined) out += CHARSET[d];
  return out;
}

// The five-word fingerprint phrase — RECONCILED with the broker's H2 identity
// (broker/src/identity.rs `fingerprint_phrase` + `FP_WORDS`, #233). SHARED CONTRACT:
// the ship computes it from the FIRST 5 bytes of sha256(SPKI), each byte % 64; the
// Docking Code's `pin` is the first 12 bytes of that same hash, so this PREVIEW
// (which has the pin) reproduces the SAME words the ship shows — the eyeball match.
// This 64-word list is copied verbatim from broker/src/identity.rs FP_WORDS; if the
// broker's list ever changes, this MUST change with it (the cross-check test guards it).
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
export function fingerprintPhrase(bytes) {
  const words = [];
  for (let i = 0; i < 5; i++) {
    words.push(FP_WORDS[(bytes[i] ?? 0) % FP_WORDS.length]);
  }
  return words.join(' ');
}

export function toHex(bytes) {
  let s = '';
  for (const b of bytes) s += b.toString(16).padStart(2, '0');
  return s;
}

export const _internal = { polymod, verifyChecksum, createChecksum, convertBits, bech32Decode, CHARSET };
