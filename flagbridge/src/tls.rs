//! TLS for the secure live path (S5.7, once w2's bridge serves TLS — #257).
//!
//! Two halves:
//! - **Ship-side pinned-cert client** ([`pinned_client_config`]): the adapter dials
//!   the bridge over `https`/`wss` with a rustls config whose custom verifier checks
//!   `sha256(served-SPKI)[:pin.len()] == pin` — the Docking Code pin (§9.5). The pin
//!   IS the trust anchor (SSH-style TOFU): no CA/hostname check, but the handshake
//!   signature is still verified against the pinned key. A mismatched pin fails the
//!   TLS handshake, so a bad pin refuses the connection **before** any HTTP request —
//!   the credential never leaves.
//! - **Console browser-facing identity** ([`load_or_generate_identity`]): a P-256
//!   self-signed cert the daemon serves on 8930, mirroring the broker's H2 identity
//!   (broker/src/identity.rs) — pin = `sha256(public_key_der())[:12]`.
//!
//! Provider: ring (not aws-lc-rs), matching the broker/bridge, installed once.

use std::path::Path;
use std::sync::Arc;

use sha2::{Digest, Sha256};

/// Install the ring crypto provider as the process default (idempotent). Every
/// rustls config builder needs a provider; ring matches the broker/bridge.
pub fn ensure_ring_provider() {
    use std::sync::Once;
    static ONCE: Once = Once::new();
    ONCE.call_once(|| {
        let _ = rustls::crypto::ring::default_provider().install_default();
    });
}

/// The DER-encoded SubjectPublicKeyInfo of an X.509 certificate — the same bytes the
/// broker hashes for the pin (rcgen `KeyPair::public_key_der()`), extracted from the
/// SERVED cert so the two agree (verified in `spki_matches_rcgen` below).
pub fn spki_from_cert_der(der: &[u8]) -> Option<Vec<u8>> {
    let (_, cert) = x509_parser::parse_x509_certificate(der).ok()?;
    Some(cert.public_key().raw.to_vec())
}

/// `sha256(SPKI DER)` — 32 bytes. The pin is its first 12 (§9.5).
pub fn spki_sha256(spki_der: &[u8]) -> [u8; 32] {
    Sha256::digest(spki_der).into()
}

/// A rustls verifier that trusts a server iff `sha256(SPKI)[:pin.len()] == pin`.
#[derive(Debug)]
struct PinnedVerifier {
    pin: Vec<u8>,
    provider: Arc<rustls::crypto::CryptoProvider>,
}

impl rustls::client::danger::ServerCertVerifier for PinnedVerifier {
    fn verify_server_cert(
        &self,
        end_entity: &rustls::pki_types::CertificateDer<'_>,
        _intermediates: &[rustls::pki_types::CertificateDer<'_>],
        _server_name: &rustls::pki_types::ServerName<'_>,
        _ocsp: &[u8],
        _now: rustls::pki_types::UnixTime,
    ) -> Result<rustls::client::danger::ServerCertVerified, rustls::Error> {
        let spki = spki_from_cert_der(end_entity.as_ref())
            .ok_or_else(|| rustls::Error::General("cannot extract SPKI from cert".into()))?;
        let digest = spki_sha256(&spki);
        if self.pin.is_empty() || self.pin.len() > digest.len() {
            return Err(rustls::Error::General("bad pin length".into()));
        }
        if digest[..self.pin.len()] != self.pin[..] {
            return Err(rustls::Error::General(
                "harness identity mismatch (pin)".into(),
            ));
        }
        Ok(rustls::client::danger::ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(
        &self,
        message: &[u8],
        cert: &rustls::pki_types::CertificateDer<'_>,
        dss: &rustls::DigitallySignedStruct,
    ) -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls12_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn verify_tls13_signature(
        &self,
        message: &[u8],
        cert: &rustls::pki_types::CertificateDer<'_>,
        dss: &rustls::DigitallySignedStruct,
    ) -> Result<rustls::client::danger::HandshakeSignatureValid, rustls::Error> {
        rustls::crypto::verify_tls13_signature(
            message,
            cert,
            dss,
            &self.provider.signature_verification_algorithms,
        )
    }

    fn supported_verify_schemes(&self) -> Vec<rustls::SignatureScheme> {
        self.provider
            .signature_verification_algorithms
            .supported_schemes()
    }
}

/// A rustls `ClientConfig` pinned to `pin` (12 or 32 bytes) — the ship-side transport.
pub fn pinned_client_config(pin: &[u8]) -> rustls::ClientConfig {
    ensure_ring_provider();
    let provider = Arc::new(rustls::crypto::ring::default_provider());
    let verifier = Arc::new(PinnedVerifier {
        pin: pin.to_vec(),
        provider: provider.clone(),
    });
    rustls::ClientConfig::builder_with_provider(provider)
        .with_safe_default_protocol_versions()
        .expect("ring supports the default protocol versions")
        .dangerous()
        .with_custom_certificate_verifier(verifier)
        .with_no_client_auth()
}

/// The console's browser-facing TLS identity (PEM cert + key) and its pin, loaded
/// from `dir` or generated once (P-256 self-signed, mirroring broker H2). The key is
/// 0600; only the pin is ever surfaced.
pub struct ConsoleIdentity {
    pub cert_pem: String,
    pub key_pem: String,
    /// `sha256(public_key_der())[:12]`, hex (24 chars) — the console's pin.
    pub pin_hex: String,
}

pub fn load_or_generate_identity(dir: &Path) -> std::io::Result<ConsoleIdentity> {
    let crt = dir.join("console.crt");
    let key = dir.join("console.key");
    let (cert_pem, key_pem, key_pair) = if crt.exists() && key.exists() {
        let cert_pem = std::fs::read_to_string(&crt)?;
        let key_pem = std::fs::read_to_string(&key)?;
        let key_pair = rcgen::KeyPair::from_pem(&key_pem)
            .map_err(|e| std::io::Error::other(format!("bad console key: {e}")))?;
        (cert_pem, key_pem, key_pair)
    } else {
        // SANs include the loopback IP + `localhost` so a TLS client verifying the
        // hostname (e.g. the flagxo `claude` MCP client dialing https://127.0.0.1:8930/mcp
        // with this cert as NODE_EXTRA_CA_CERTS) passes altname verification — without
        // them Node fails ERR_TLS_CERT_ALTNAME_INVALID on the loopback console endpoint.
        // rcgen's `new()` auto-detects IP vs DNS entries.
        let mut params = rcgen::CertificateParams::new(vec![
            "nostromo-flag".to_string(),
            "localhost".to_string(),
            "127.0.0.1".to_string(),
            "::1".to_string(),
        ])
        .map_err(|e| std::io::Error::other(e.to_string()))?;
        params.distinguished_name = rcgen::DistinguishedName::new();
        let key_pair =
            rcgen::KeyPair::generate().map_err(|e| std::io::Error::other(e.to_string()))?;
        let cert = params
            .self_signed(&key_pair)
            .map_err(|e| std::io::Error::other(e.to_string()))?;
        let cert_pem = cert.pem();
        let key_pem = key_pair.serialize_pem();
        write_0600(&key, key_pem.as_bytes())?;
        std::fs::write(&crt, cert_pem.as_bytes())?;
        (cert_pem, key_pem, key_pair)
    };
    let spki = key_pair.public_key_der();
    let pin_hex = hex::encode(spki_sha256(&spki))[..24].to_string();
    Ok(ConsoleIdentity {
        cert_pem,
        key_pem,
        pin_hex,
    })
}

fn write_0600(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    let mut f = std::fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(path)?;
    f.write_all(bytes)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Independent-oracle cross-check (DIRECTIVE #2): the SPKI extracted from the
    /// served CERT must equal rcgen's `public_key_der()` (what the broker pins), so a
    /// client that hashes the served SPKI computes the SAME pin the broker minted.
    #[test]
    fn spki_from_served_cert_matches_rcgen_public_key_der() {
        let key_pair = rcgen::KeyPair::generate().unwrap();
        let params = rcgen::CertificateParams::new(vec!["ship".to_string()]).unwrap();
        let cert = params.self_signed(&key_pair).unwrap();
        let cert_der = cert.der().as_ref().to_vec();

        let from_cert = spki_from_cert_der(&cert_der).expect("extract SPKI");
        let from_key = key_pair.public_key_der();
        assert_eq!(
            spki_sha256(&from_cert),
            spki_sha256(&from_key),
            "served-cert SPKI hash == rcgen public_key_der hash (the broker's pin basis)"
        );
    }

    #[test]
    fn pinned_config_builds() {
        // Building exercises the ring provider install + the custom verifier chain;
        // a panic here would mean the provider/verifier wiring is wrong.
        let cfg = pinned_client_config(&[0u8; 12]);
        assert!(
            cfg.alpn_protocols.is_empty(),
            "no ALPN configured by default"
        );
    }
}
