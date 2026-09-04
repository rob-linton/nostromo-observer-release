// dock.mjs — the DOCK screen pairing flow (§9.7 "DOCK screen" / §9.5 "Pair"):
// paste/scan → checksum → PREVIEW (endpoint, scope hint, fingerprint phrase; nothing
// sent) → CONNECT & PAIR → RESULT (OPEN SHIP) or a DISTINCT in-place error. Pure
// state machine; the Rust BridgeAdapter.connect() does the pin check + /pair, the
// DOM drives the flow. node --test covers the states + the error copy.

import { decodeDockingCode, previewOf } from './nk1.mjs';

/** Distinct copy for a decode failure (§9.7: "checksum failed at char N", …). */
export function decodeErrorCopy(d) {
  switch (d.error) {
    case 'checksum':
      return d.position != null ? `checksum failed at character ${d.position + 1}` : 'checksum failed';
    case 'invalid-char':
      return `invalid character at ${d.position + 1}`;
    case 'broker-port':
      return `port ${d.port} is a broker port (loopback-only) — use the ship's bridge port`;
    case 'reserved-flag':
      return 'unsupported code (a reserved flag is set)';
    default:
      return 'not a valid Docking Code';
  }
}

/** Distinct copy for a /pair failure (§9.7 / §9.5). */
export function pairErrorCopy(error) {
  switch (error) {
    case 'pin-mismatch':
    case 'PinMismatch':
      return 'harness identity mismatch — refused, nothing sent';
    case 'cred-bound-elsewhere':
    case 'BoundElsewhere':
      return "code already used — mint a new one and check the ship's paired-console list";
    case 'cred-expired':
    case 'Expired':
      return 'code expired — mint a new one';
    case 'revoked':
    case 'unauthorized':
    case 'Unauthorized':
      return 'credential revoked';
    case 'unreachable':
    case 'transport':
    case 'Transport':
      return 'unreachable — are you on the VPN?';
    default:
      return `pairing failed${error ? ': ' + error : ''}`;
  }
}

/** The DOCK flow state machine. States: idle → preview → pairing → paired | error. */
export class DockFlow {
  constructor() {
    this.reset();
  }

  reset() {
    this.state = 'idle';
    this.decoded = null;
    this.preview = null;
    this.error = null;
    this.errorAt = null;
    return { state: this.state };
  }

  /** Paste/scan a code → decode. On a decode error, an in-place error with a copy
   *  (and a character position where locatable); nothing is sent. On success, the
   *  PREVIEW (endpoint, scope hint, fingerprint phrase) — still nothing sent. */
  paste(code) {
    const d = decodeDockingCode(code);
    if (!d.ok) {
      this.state = 'error';
      this.error = decodeErrorCopy(d);
      this.errorAt = d.position != null ? d.position : null;
      this.decoded = null;
      this.preview = null;
      return { state: this.state, error: this.error, position: this.errorAt };
    }
    this.decoded = d;
    this.preview = previewOf(d);
    this.state = 'preview';
    this.error = null;
    this.errorAt = null;
    return { state: this.state, preview: this.preview };
  }

  /** CONNECT & PAIR — hands off to the Rust connect() (pin check + /pair). */
  confirmPair() {
    if (this.state !== 'preview') return { ok: false, state: this.state };
    this.state = 'pairing';
    return { ok: true, state: this.state };
  }

  /** The pairing result from connect(): `{ok:true,...}` → paired (OPEN SHIP);
   *  `{ok:false, error}` → a distinct in-place error. */
  onPairResult(result) {
    if (result && result.ok) {
      this.state = 'paired';
      this.error = null;
      return { state: this.state, openShip: true };
    }
    this.state = 'error';
    this.error = pairErrorCopy(result && result.error);
    return { state: this.state, error: this.error };
  }
}
