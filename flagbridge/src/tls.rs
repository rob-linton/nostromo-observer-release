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

/// Generate the console TLS identity as a **CA + browser-valid leaf chain**, not a single
/// self-signed leaf. Two requirements collide in a single self-signed cert:
/// - the **browser** needs a well-formed leaf (real CN, validity ≤ 398 days, CA:FALSE,
///   keyUsage=digitalSignature, EKU=serverAuth) — else Chrome shows `NET::ERR_CERT_INVALID`
///   with **no proceed link**;
/// - the **flagxo `claude` MCP client** trusts the endpoint via `NODE_EXTRA_CA_CERTS`, and
///   Node requires that trust anchor to be a **CA** — a `CA:FALSE` leaf there fails
///   `UNABLE_TO_VERIFY_LEAF_SIGNATURE`.
///
/// So we mint a private self-signed **CA** (the flagxo's trust anchor) and a **leaf** signed
/// by it (browser-valid, `CA:FALSE`, loopback SANs), and serve the leaf+CA fullchain. The
/// browser gets `ERR_CERT_AUTHORITY_INVALID` (untrusted issuer, but a proceed link); the
/// flagxo pins the CA (`console-ca.crt`) and validates the leaf → chain → CA.
pub fn load_or_generate_identity(dir: &Path) -> std::io::Result<ConsoleIdentity> {
    let crt = dir.join("console.crt"); // served leaf+CA fullchain
    let key = dir.join("console.key"); // leaf private key
    let ca_crt = dir.join("console-ca.crt"); // CA cert — the flagxo trust anchor
    let (cert_pem, key_pem, leaf_key) = if crt.exists() && key.exists() && ca_crt.exists() {
        let cert_pem = std::fs::read_to_string(&crt)?;
        let key_pem = std::fs::read_to_string(&key)?;
        let leaf_key = rcgen::KeyPair::from_pem(&key_pem)
            .map_err(|e| std::io::Error::other(format!("bad console key: {e}")))?;
        (cert_pem, key_pem, leaf_key)
    } else {
        let now = time::OffsetDateTime::now_utc();
        let not_before = now - time::Duration::hours(1); // small backdate for clock skew
        let not_after = now + time::Duration::days(397); // < 398-day browser cap

        // --- the CA (self-signed trust anchor the flagxo pins) ---
        let mut ca_params = rcgen::CertificateParams::new(Vec::<String>::new())
            .map_err(|e| std::io::Error::other(e.to_string()))?;
        let mut ca_dn = rcgen::DistinguishedName::new();
        ca_dn.push(rcgen::DnType::CommonName, "nostromo-flag-ca");
        ca_params.distinguished_name = ca_dn;
        ca_params.not_before = not_before;
        ca_params.not_after = not_after;
        ca_params.is_ca = rcgen::IsCa::Ca(rcgen::BasicConstraints::Unconstrained);
        ca_params.key_usages = vec![
            rcgen::KeyUsagePurpose::DigitalSignature,
            rcgen::KeyUsagePurpose::KeyCertSign,
            rcgen::KeyUsagePurpose::CrlSign,
        ];
        let ca_key =
            rcgen::KeyPair::generate().map_err(|e| std::io::Error::other(e.to_string()))?;
        let ca_cert = ca_params
            .self_signed(&ca_key)
            .map_err(|e| std::io::Error::other(e.to_string()))?;

        // --- the browser-valid leaf (served), signed by the CA. rcgen `new()` auto-detects
        //     IP vs DNS SANs; loopback IPs avoid ERR_TLS_CERT_ALTNAME_INVALID on 127.0.0.1. ---
        // Loopback SANs are always present (the box's own health checks / VNC-localhost keep
        // working). When the console is bound to a VPN address (FLAGBRIDGE_BIND=<wg-ip>:8930)
        // the browser hits https://<wg-ip>:8930 and, once the console CA is trusted, the cert
        // must carry that IP as a SAN or the handshake fails ERR_TLS_CERT_ALTNAME_INVALID. So
        // append the bind host and any explicit FLAGBRIDGE_TLS_SANS (comma-separated) here.
        let mut sans: Vec<String> = vec![
            "nostromo-flag".to_string(),
            "localhost".to_string(),
            "127.0.0.1".to_string(),
            "::1".to_string(),
        ];
        let mut extra: Vec<String> = Vec::new();
        if let Ok(bind) = std::env::var("FLAGBRIDGE_BIND") {
            if let Some((host, _)) = bind.rsplit_once(':') {
                extra.push(host.trim_matches(|c| c == '[' || c == ']').to_string());
            }
        }
        if let Ok(list) = std::env::var("FLAGBRIDGE_TLS_SANS") {
            extra.extend(list.split(',').map(|s| s.trim().to_string()));
        }
        for v in extra {
            if !v.is_empty()
                && !matches!(
                    v.as_str(),
                    "0.0.0.0" | "::" | "127.0.0.1" | "localhost" | "::1" | "nostromo-flag"
                )
                && !sans.contains(&v)
            {
                sans.push(v);
            }
        }
        let mut leaf_params = rcgen::CertificateParams::new(sans)
            .map_err(|e| std::io::Error::other(e.to_string()))?;
        let mut leaf_dn = rcgen::DistinguishedName::new();
        leaf_dn.push(rcgen::DnType::CommonName, "nostromo-flag");
        leaf_params.distinguished_name = leaf_dn;
        leaf_params.not_before = not_before;
        leaf_params.not_after = not_after;
        leaf_params.is_ca = rcgen::IsCa::ExplicitNoCa; // basicConstraints CA:FALSE
        leaf_params.key_usages = vec![rcgen::KeyUsagePurpose::DigitalSignature];
        leaf_params.extended_key_usages = vec![rcgen::ExtendedKeyUsagePurpose::ServerAuth];
        let leaf_key =
            rcgen::KeyPair::generate().map_err(|e| std::io::Error::other(e.to_string()))?;
        let leaf_cert = leaf_params
            .signed_by(&leaf_key, &ca_cert, &ca_key)
            .map_err(|e| std::io::Error::other(e.to_string()))?;

        let ca_pem = ca_cert.pem();
        let leaf_pem = leaf_cert.pem();
        let key_pem = leaf_key.serialize_pem();
        // Served fullchain = leaf THEN issuer CA (order matters for TLS).
        let cert_pem = format!("{leaf_pem}{ca_pem}");
        write_0600(&key, key_pem.as_bytes())?;
        std::fs::write(&crt, cert_pem.as_bytes())?;
        std::fs::write(&ca_crt, ca_pem.as_bytes())?; // public CA (0644) — flagxo trust anchor
        (cert_pem, key_pem, leaf_key)
    };
    // Pin is the served LEAF's SPKI (the first cert in the fullchain).
    let spki = leaf_key.public_key_der();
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

    /// Regression (the BROWSER half, not just the pinning client): the generated console
    /// identity is a browser-acceptable leaf — a real Subject CN, validity ≤ 398 days,
    /// basicConstraints CA:FALSE, keyUsage=digitalSignature, EKU=serverAuth, loopback SANs.
    /// The old blank-DN / 1975→4096-validity / no-basicConstraints cert was
    /// NET::ERR_CERT_INVALID in Chrome; the flagxo MCP client missed it because pinning the
    /// exact cert bytes ignores DN + validity.
    #[test]
    fn generated_console_cert_is_browser_valid() {
        use x509_parser::extensions::GeneralName;
        let dir = tempfile::tempdir().unwrap();
        let id = load_or_generate_identity(dir.path()).unwrap();
        let pem = x509_parser::pem::parse_x509_pem(id.cert_pem.as_bytes())
            .unwrap()
            .1;
        let cert = pem.parse_x509().unwrap();

        // Real Subject CN (not blank).
        let cn = cert
            .subject()
            .iter_common_name()
            .next()
            .and_then(|a| a.as_str().ok())
            .expect("Subject CN present");
        assert_eq!(cn, "nostromo-flag", "Subject CN must be set");

        // Validity positive and ≤ 398 days.
        let v = cert.validity();
        let span_days = (v.not_after.timestamp() - v.not_before.timestamp()) / 86_400;
        assert!(
            span_days > 0 && span_days <= 398,
            "validity {span_days}d must be 1..=398"
        );

        // basicConstraints CA:FALSE.
        let bc = cert
            .basic_constraints()
            .unwrap()
            .expect("basicConstraints present");
        assert!(!bc.value.ca, "must be CA:FALSE");

        // keyUsage digitalSignature.
        let ku = cert.key_usage().unwrap().expect("keyUsage present");
        assert!(
            ku.value.digital_signature(),
            "keyUsage must include digitalSignature"
        );

        // extendedKeyUsage serverAuth.
        let eku = cert
            .extended_key_usage()
            .unwrap()
            .expect("extendedKeyUsage present");
        assert!(eku.value.server_auth, "EKU must include serverAuth");

        // Loopback SAN preserved.
        let san = cert
            .subject_alternative_name()
            .unwrap()
            .expect("SAN present");
        let has_loopback = san
            .value
            .general_names
            .iter()
            .any(|g| matches!(g, GeneralName::IPAddress(b) if *b == [127u8, 0, 0, 1]));
        assert!(has_loopback, "SAN must include IP 127.0.0.1");

        // The flagxo-trust half: console-ca.crt is a real CA (CA:TRUE), so NODE_EXTRA_CA_CERTS
        // can validate the leaf. A CA:FALSE anchor fails UNABLE_TO_VERIFY_LEAF_SIGNATURE.
        let ca_pem = std::fs::read(dir.path().join("console-ca.crt")).unwrap();
        let ca = x509_parser::pem::parse_x509_pem(&ca_pem).unwrap().1;
        let ca_cert = ca.parse_x509().unwrap();
        let ca_bc = ca_cert
            .basic_constraints()
            .unwrap()
            .expect("CA basicConstraints present");
        assert!(ca_bc.value.ca, "the trust-anchor CA must be CA:TRUE");
        // The served fullchain carries BOTH the leaf and the CA.
        assert_eq!(
            id.cert_pem.matches("BEGIN CERTIFICATE").count(),
            2,
            "served cert_pem is the leaf+CA fullchain"
        );
    }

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
