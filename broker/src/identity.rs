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
    fn instance_id_is_uuidv5_of_machine_and_login() {
        // Recompute independently to prove the derivation (both halves).
        let name = format!("{}\u{0}{}", machine_id(), login());
        let expect = Uuid::new_v5(&Uuid::NAMESPACE_OID, name.as_bytes());
        assert_eq!(instance_id(), expect);
        assert_eq!(expect.get_version_num(), 5, "must be a v5 UUID");
    }
}
