//! The Docking-Code pin check (§9.5 "Pair"). Structured so a mismatch is a pure,
//! synchronous decision the adapter makes **before** it sends the credential —
//! the credential can never leak to an impostor ship (§9.8 T6).
//!
//! The pin is `sha256(SPKI DER)[..n]`: 12 bytes from the Docking Code, widened to
//! the full 32 from the pinned server after first contact. Real TLS (fetching the
//! peer SPKI during the handshake) is S5.7; here the SPKI arrives through the
//! injectable [`CertSource`] so the control flow is tested end-to-end without a
//! premature TLS dependency (the S4.6 MSRV check gates that).

use async_trait::async_trait;
use sha2::{Digest, Sha256};

/// The full SHA-256 over a DER-encoded SubjectPublicKeyInfo.
pub fn spki_sha256(spki_der: &[u8]) -> [u8; 32] {
    let mut h = Sha256::new();
    h.update(spki_der);
    h.finalize().into()
}

/// A pin verification failure.
#[derive(Debug, thiserror::Error, PartialEq, Eq)]
pub enum PinMismatch {
    #[error("empty pin (no bytes to check against)")]
    EmptyPin,
    #[error("pin longer than a sha-256 digest")]
    PinTooLong,
    #[error("harness identity mismatch")]
    Mismatch,
}

/// Check the server's SPKI against a pinned prefix. `expected_pin` may be the
/// 12-byte code prefix or the full 32-byte hash; either way the first
/// `expected_pin.len()` bytes must match. The compare is constant-time over the
/// prefix so a partial-match timing signal can't localise the pin.
pub fn verify_pin(spki_der: &[u8], expected_pin: &[u8]) -> Result<(), PinMismatch> {
    if expected_pin.is_empty() {
        return Err(PinMismatch::EmptyPin);
    }
    let full = spki_sha256(spki_der);
    if expected_pin.len() > full.len() {
        return Err(PinMismatch::PinTooLong);
    }
    if constant_time_eq(&full[..expected_pin.len()], expected_pin) {
        Ok(())
    } else {
        Err(PinMismatch::Mismatch)
    }
}

/// A byte-slice equality that does not short-circuit. Both slices are the same
/// length by construction at the call site; a length difference is still handled
/// (and reported as unequal) without leaking which byte differed.
fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff: u8 = 0;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

/// A source of the server's TLS SPKI. In production this is fetched during the
/// pinned TLS handshake to the endpoint (S5.7); in tests it is injected so the
/// pin-check control flow — including "mismatch aborts before `/pair`" — is
/// exercised deterministically.
#[async_trait]
pub trait CertSource: Send + Sync {
    async fn peer_spki(&self, endpoint: &str) -> Result<Vec<u8>, CertError>;
}

#[derive(Debug, thiserror::Error)]
pub enum CertError {
    #[error("tls: {0}")]
    Tls(String),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_full_and_prefix() {
        let spki = b"a fake spki der blob";
        let full = spki_sha256(spki);
        // Full 32-byte pin matches.
        assert!(verify_pin(spki, &full).is_ok());
        // 12-byte code prefix matches.
        assert!(verify_pin(spki, &full[..12]).is_ok());
    }

    #[test]
    fn rejects_wrong_spki_and_degenerate_pins() {
        let full = spki_sha256(b"the real ship");
        // A different server's SPKI: first 12 bytes must not match (overwhelmingly).
        assert_eq!(
            verify_pin(b"an impostor ship", &full[..12]),
            Err(PinMismatch::Mismatch)
        );
        assert_eq!(verify_pin(b"x", &[]), Err(PinMismatch::EmptyPin));
        assert_eq!(verify_pin(b"x", &[0u8; 33]), Err(PinMismatch::PinTooLong));
    }
}
