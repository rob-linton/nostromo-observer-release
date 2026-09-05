//! Machine identity for the Flag Bridge (MASTER_PLAN H1 / S2.1, spec §9.6.1).
//!
//! `GET /identity` lets a console tell one ship from another: a stable
//! `instance_id` (UUIDv5 of the host's machine-id ‖ login, so a cloned mirror
//! that regenerates its machine-id self-heals to a fresh id), the `login`
//! (getpwuid — matches `id -un`), the `hostname` (gethostname — matches
//! `$(hostname)`), the fleet-unique `callsign`, and the broker `version` stamped
//! with the git SHA at build time. Display words (XO/Crew) are the console's job,
//! so there is deliberately **no** `role_display` field here.

use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::Path;
use std::sync::OnceLock;
use uuid::Uuid;

/// The host machine-id (`/etc/machine-id`, then the dbus copy), falling back to
/// the hostname so `instance_id` is still stable per host if neither exists.
pub fn machine_id() -> String {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_IDENTITY").as_deref() == Ok("1")) { return "review-machine".into(); }
    for p in ["/etc/machine-id", "/var/lib/dbus/machine-id"] {
        if let Ok(s) = std::fs::read_to_string(p) {
            let t = s.trim();
            if !t.is_empty() {
                return t.to_string();
            }
        }
    }
    hostname()
}

/// The current login name via `getpwuid(getuid())` (matches `id -un`), falling
/// back to `$USER` / `$LOGNAME`.
pub fn login() -> String {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_IDENTITY").as_deref() == Ok("1")) { return "reviewer".into(); }
    unsafe {
        let pw = libc::getpwuid(libc::getuid());
        if !pw.is_null() {
            let name = (*pw).pw_name;
            if !name.is_null() {
                if let Ok(s) = std::ffi::CStr::from_ptr(name).to_str() {
                    if !s.is_empty() {
                        return s.to_string();
                    }
                }
            }
        }
    }
    std::env::var("USER")
        .or_else(|_| std::env::var("LOGNAME"))
        .unwrap_or_default()
}

/// The host name via `gethostname(2)` (matches `$(hostname)`), falling back to
/// `$HOSTNAME`.
pub fn hostname() -> String {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_IDENTITY").as_deref() == Ok("1")) { return "review-host".into(); }
    let mut buf = [0u8; 256];
    let rc = unsafe { libc::gethostname(buf.as_mut_ptr() as *mut libc::c_char, buf.len()) };
    if rc == 0 {
        let end = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
        if let Ok(s) = std::str::from_utf8(&buf[..end]) {
            let s = s.trim();
            if !s.is_empty() {
                return s.to_string();
            }
        }
    }
    std::env::var("HOSTNAME").unwrap_or_default()
}

/// Fleet-unique callsign from `NOSTROMO_CALLSIGN` (required for `ask_operator` and
/// mint; a ship without one reports `callsign: null` as a severity-1 item).
pub fn callsign() -> Option<String> {
    std::env::var("NOSTROMO_CALLSIGN")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

/// The per-host session index (1-9) if the deployment set it.
pub fn session_index() -> Option<u32> {
    std::env::var("NOSTROMO_SESSION_INDEX")
        .ok()
        .and_then(|s| s.trim().parse::<u32>().ok())
}

/// `instance_id` = UUIDv5(machine-id ‖ login), re-derived on every start.
pub fn instance_id() -> Uuid {
    let name = format!("{}\u{0}{}", machine_id(), login());
    Uuid::new_v5(&Uuid::NAMESPACE_OID, name.as_bytes())
}

/// Broker version: the crate version plus the git SHA stamped by `build.rs`.
pub fn version() -> String {
    format!("{}+{}", env!("CARGO_PKG_VERSION"), env!("BROKER_GIT_SHA"))
}

/// The static (host-fact) half of the identity document — no `AppState` needed,
/// so it is directly unit-testable. The route handler merges the live fields
/// (XO pane state, slot counts, `now_ms`).
pub fn machine_facts_json() -> Value {
    json!({
        "schema": "nostromo.identity/1",
        "instance_id": instance_id().to_string(),
        "login": login(),
        "hostname": hostname(),
        "callsign": callsign(),
        "session_index": session_index(),
        "version": version(),
    })
}

// ---- Console TLS identity (H2 / S2.2) ---------------------------------------

/// The console TLS identity (H2 / S2.2): the **pin material** derived from a P-256
/// self-signed cert. The cert + private key themselves are **persisted to disk** at
/// `~/.nostromo-review-term/console-identity.{key,crt}` (key 0600), because the party that
/// serves TLS is the **bridge**, which loads those files directly
/// (`bridge/src/main.rs` → `RustlsConfig::from_pem_file(console-identity.{crt,key})`,
/// S4.2/H9) — the broker never binds TLS. So this struct carries only the SPKI hash,
/// the 12-byte pin and the fingerprint phrase (all exposed at `/identity.console`); the
/// PEM is never held in-struct and is **never** serialized outward.
#[derive(Clone)]
pub struct ConsoleIdentity {
    /// Full 32-byte SHA-256 of the SPKI DER, hex — `/identity.console.pin_sha256_spki`.
    pub spki_sha256_hex: String,
    /// First 12 bytes (24 hex) — the pin carried in the Docking Code (§9.5).
    pub pin_hex: String,
    /// Five words for the Captain to eyeball that the console reached the right ship.
    pub fingerprint_phrase: String,
}

/// 64-word list for the fingerprint phrase (short, distinct). The phrase is an
/// eyeball aid, not the security boundary — the pin is — so a modest list mapped
/// 1 byte → 1 word (mod 64) is sufficient and deterministic on both sides.
const FP_WORDS: [&str; 64] = [
    "amber", "anchor", "apple", "arrow", "atlas", "azure", "basin", "beacon",
    "birch", "bison", "bolt", "brass", "cabin", "cedar", "cinder", "cobalt",
    "comet", "coral", "crane", "delta", "diode", "dune", "ember", "falcon",
    "fern", "flint", "forge", "frost", "gale", "granite", "harbor", "hazel",
    "helix", "iris", "ivory", "jade", "kite", "lagoon", "lark", "lever",
    "lotus", "maple", "marble", "meadow", "nectar", "nimbus", "onyx", "opal",
    "orbit", "otter", "petal", "pilot", "quartz", "quill", "raven", "reef",
    "rune", "sable", "spruce", "tidal", "umber", "vault", "willow", "zephyr",
];

fn fingerprint_phrase(spki_sha256: &[u8]) -> String {
    spki_sha256
        .iter()
        .take(5)
        .map(|b| FP_WORDS[(*b as usize) % FP_WORDS.len()])
        .collect::<Vec<_>>()
        .join(" ")
}

fn write_file_mode(path: &Path, bytes: &[u8], mode: u32) -> anyhow::Result<()> {
    use std::io::Write;
    let mut opts = std::fs::OpenOptions::new();
    opts.write(true).create(true).truncate(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(mode);
    }
    let mut f = opts.open(path)?;
    f.write_all(bytes)?;
    f.sync_all()?;
    Ok(())
}

/// Load the console identity from `<dir>/console-identity.{key,crt}`, generating a
/// fresh P-256 self-signed pair (once) if absent. The key is written 0600.
pub fn load_or_generate_console_identity(dir: &Path) -> anyhow::Result<ConsoleIdentity> {
    let key_path = dir.join("console-identity.key");
    let crt_path = dir.join("console-identity.crt");
    // Only the KEY is needed here (to compute the SPKI pin). The cert + key are persisted
    // to disk on first generation — that on-disk write is the load-bearing side effect,
    // since the BRIDGE serves TLS by reading `console-identity.{crt,key}` directly.
    let key_pem = if key_path.exists() && crt_path.exists() {
        std::fs::read_to_string(&key_path)?
    } else {
        std::fs::create_dir_all(dir)?;
        let ck = rcgen::generate_simple_self_signed(vec!["nostromo-console".to_string()])
            .map_err(|e| anyhow::anyhow!("generate console TLS identity: {e}"))?;
        let cert_pem = ck.cert.pem();
        let key_pem = ck.key_pair.serialize_pem();
        write_file_mode(&key_path, key_pem.as_bytes(), 0o600)?;
        write_file_mode(&crt_path, cert_pem.as_bytes(), 0o644)?;
        key_pem
    };
    // Recompute the SPKI hash from the key pair (works for both fresh and loaded).
    let key_pair =
        rcgen::KeyPair::from_pem(&key_pem).map_err(|e| anyhow::anyhow!("parse console key: {e}"))?;
    let spki_der = key_pair.public_key_der();
    let digest = Sha256::digest(&spki_der);
    let spki_sha256_hex = hex::encode(digest);
    let pin_hex = spki_sha256_hex[..24].to_string();
    let fingerprint_phrase = fingerprint_phrase(&digest);
    Ok(ConsoleIdentity {
        spki_sha256_hex,
        pin_hex,
        fingerprint_phrase,
    })
}

static CONSOLE_IDENTITY: OnceLock<Option<ConsoleIdentity>> = OnceLock::new();

/// The process-wide console identity, generated/loaded once. `None` only if the
/// broker dir is unwritable (then `/identity.console` is omitted, never a crash).
pub fn console_identity() -> Option<&'static ConsoleIdentity> {
    CONSOLE_IDENTITY
        .get_or_init(|| {
            let dir = crate::state::observer_term_dir().ok()?;
            match load_or_generate_console_identity(&dir) {
                Ok(ci) => Some(ci),
                Err(e) => {
                    tracing::error!("console TLS identity unavailable: {e}");
                    None
                }
            }
        })
        .as_ref()
}

/// The `/identity.console` sub-document (H2): the SPKI hash, the 12-byte pin, and
/// the fingerprint phrase. **Never** the key or cert PEM.
pub fn console_json_of(ci: &ConsoleIdentity) -> Value {
    json!({
        "pin_sha256_spki": ci.spki_sha256_hex,
        "pin": ci.pin_hex,
        "fingerprint_phrase": ci.fingerprint_phrase,
    })
}

/// `console` field for the identity document, or `null` if unavailable.
pub fn console_json() -> Value {
    console_identity().map(console_json_of).unwrap_or(Value::Null)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn machine_facts_shape_and_stability() {
        let a = machine_facts_json();
        // Schema pin.
        assert_eq!(a["schema"], json!("nostromo.identity/1"));
        // login matches the helper (and, on a real box, `id -un`).
        assert_eq!(a["login"], json!(login()));
        assert_eq!(a["hostname"], json!(hostname()));
        // instance_id is a valid UUID and deterministic across calls (stable
        // across restarts on the same host+login).
        let id = a["instance_id"].as_str().expect("instance_id string");
        assert!(Uuid::parse_str(id).is_ok(), "instance_id must be a UUID");
        assert_eq!(machine_facts_json()["instance_id"], a["instance_id"], "instance_id stable");
        // version carries the git SHA (or the `unknown` fallback), never empty.
        let v = a["version"].as_str().expect("version string");
        assert!(v.contains('+') && !v.ends_with('+'), "version has crate+sha: {v}");
        // No display word leaks into the wire document.
        assert!(a.get("role_display").is_none(), "identity carries no role_display");
    }

    #[test]
    fn console_identity_generates_stable_pin_phrase_and_0600_key() {
        let dir = tempfile::tempdir().unwrap();
        let a = load_or_generate_console_identity(dir.path()).unwrap();
        // Full SPKI SHA-256 is 64 hex; the pin is its first 24 (12 bytes).
        assert_eq!(a.spki_sha256_hex.len(), 64, "full SPKI hash is 32 bytes");
        assert_eq!(a.pin_hex.len(), 24, "pin is 12 bytes");
        assert!(a.spki_sha256_hex.starts_with(&a.pin_hex), "pin is the hash prefix");
        // Real cert + key material is persisted ON DISK — the artifact the bridge serves
        // TLS from (bridge/src/main.rs RustlsConfig::from_pem_file), NOT held in-struct.
        let crt = std::fs::read_to_string(dir.path().join("console-identity.crt")).unwrap();
        let key = std::fs::read_to_string(dir.path().join("console-identity.key")).unwrap();
        assert!(crt.contains("BEGIN CERTIFICATE"), "cert persisted on disk");
        assert!(key.contains("PRIVATE KEY"), "key persisted on disk");
        // Five-word fingerprint phrase.
        assert_eq!(a.fingerprint_phrase.split_whitespace().count(), 5);
        // Idempotent: a second call LOADS the same identity (stable pin across reload).
        let b = load_or_generate_console_identity(dir.path()).unwrap();
        assert_eq!(a.spki_sha256_hex, b.spki_sha256_hex, "identity stable across reload");
        assert_eq!(a.fingerprint_phrase, b.fingerprint_phrase);
        // The served /identity.console never leaks the key or cert PEM.
        let served = console_json_of(&a).to_string();
        assert!(served.contains("pin_sha256_spki") && served.contains("fingerprint_phrase"));
        assert!(!served.contains("PRIVATE KEY") && !served.contains("BEGIN CERTIFICATE"),
            "console json must not carry key/cert material");
        // Key file is 0600.
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let m = std::fs::metadata(dir.path().join("console-identity.key"))
                .unwrap()
                .permissions()
                .mode();
            assert_eq!(m & 0o777, 0o600, "console key is 0600");
        }
    }

    #[test]
    fn instance_id_is_uuidv5_of_machine_and_login() {
        // Recompute independently to prove the derivation (both halves).
        let name = format!("{}\u{0}{}", machine_id(), login());
        let expect = Uuid::new_v5(&Uuid::NAMESPACE_OID, name.as_bytes());
        assert_eq!(instance_id(), expect);
        assert_eq!(expect.get_version_num(), 5, "must be a v5 UUID");
    }
}
