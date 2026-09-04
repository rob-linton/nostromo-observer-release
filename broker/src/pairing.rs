//! Broker-owned pairing store — the Docking Code credential lifecycle (MASTER_PLAN
//! H3 / S3.2, spec §9.5). This module (S3.2a) is the **store + core operations**:
//! mint (record `sha256(cred)`, never the cred), first-use binding, idempotent
//! re-pair, `cred-bound-elsewhere`, expiry, renew, revoke, control window, and the
//! active-clients view the bridge caches at 1 Hz. The caller-class HTTP routes
//! (term mint token vs `bridge.token` vs the broker bearer) + audit are S3.2b.
//!
//! The security invariants that live here:
//! - the plaintext `cred` NEVER touches the store — only `sha256(cred)` (compared
//!   constant-time);
//! - a code binds to the FIRST `client_id` that consumes it; a different one is
//!   refused `cred-bound-elsewhere`, the same one is an idempotent re-pair;
//! - an unused code expires (`unbound_until`); a bound credential lives 90 days
//!   sliding; a revoked client is refused.

// The store's API is wired into the caller-class HTTP routes in S3.2b; allow the
// interim unused-until-wired surface.
#![allow(dead_code)]

use crate::state::observer_term_dir;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Default validity of an UNUSED (unbound) code, and the ceiling (§9.5).
pub const UNBOUND_DEFAULT_SECS: i64 = 10 * 60;
pub const UNBOUND_MAX_SECS: i64 = 24 * 60 * 60;
/// A bound credential lives 90 days, sliding forward on use.
pub const BOUND_TTL_MS: i64 = 90 * 24 * 60 * 60 * 1000;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Scope {
    View,
    Control,
    Xo,
}

/// A minted-but-maybe-unconsumed Docking Code (the ship holds only `cred_sha256`).
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Code {
    pub kid: String,
    pub cred_sha256: String,
    pub scope: Scope,
    pub label: String,
    /// An unused code expires at this wall-clock ms.
    pub unbound_until: i64,
    /// The `client_id` this code bound to on first use, or `None` while unbound.
    pub bound_client: Option<String>,
    pub created_at: i64,
}

/// A paired console.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Client {
    pub client_id: String,
    pub label: String,
    pub scope: Scope,
    pub kid: String,
    /// 90-day sliding expiry (bumped on each successful consume/re-pair).
    pub expires_at: i64,
    pub last_seen: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub last_ip: Option<String>,
    pub revoked: bool,
    /// Control window: `control` may type only while `now < control_window_until`.
    /// Defaults to the credential expiry (open for the life of the credential,
    /// operator decision 2026-09-04); a closed window (past ms) degrades to view.
    pub control_window_until: i64,
    pub created_at: i64,
}

#[derive(Debug, Default, Serialize, Deserialize)]
pub struct PairingStore {
    #[serde(default)]
    pub codes: Vec<Code>,
    #[serde(default)]
    pub clients: Vec<Client>,
}

/// Outcome of a successful `consume`.
#[derive(Debug, Clone, PartialEq)]
pub struct ConsumeOk {
    pub client_id: String,
    pub scope: Scope,
    pub expires_at: i64,
    /// True on the very first bind (a later same-client consume is an idempotent re-pair).
    pub first_bind: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ConsumeError {
    /// No matching code, or the unused code expired → `410 cred-expired`.
    Expired,
    /// Bound to a different console → `403 cred-bound-elsewhere` (the loud tell).
    BoundElsewhere,
    /// The bound client was revoked → `401`.
    Revoked,
}

/// Constant-time string compare (the stored value is a hash, but §9.5 mandates a
/// constant-time compare of `sha256(cred)`).
fn ct_eq(a: &str, b: &str) -> bool {
    let (a, b) = (a.as_bytes(), b.as_bytes());
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn rand_id(prefix: &str) -> String {
    use rand::RngCore;
    let mut b = [0u8; 8];
    rand::thread_rng().fill_bytes(&mut b);
    format!("{prefix}{}", hex::encode(b))
}

impl PairingStore {
    pub fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("pairing.json"))
    }

    pub fn load() -> Self {
        let Ok(path) = Self::path() else {
            return Self::default();
        };
        match std::fs::read_to_string(&path) {
            Ok(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("pairing.json unreadable ({e}); starting empty");
                Self::default()
            }),
            Err(_) => Self::default(),
        }
    }

    /// Atomic persist (`.tmp` + fsync + rename, 0600) — a `consume` that cannot be
    /// persisted must NOT return 200 (§9.5: 503 instead), so callers check the result.
    pub fn save(&self) -> anyhow::Result<()> {
        use std::io::Write;
        let path = Self::path()?;
        let dir = path.parent().map(PathBuf::from).unwrap_or_else(|| PathBuf::from("."));
        std::fs::create_dir_all(&dir)?;
        let tmp = path.with_extension("json.tmp");
        let json = serde_json::to_string_pretty(self)?;
        {
            let mut opts = std::fs::OpenOptions::new();
            opts.write(true).create(true).truncate(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            let mut f = opts.open(&tmp)?;
            f.write_all(json.as_bytes())?;
            f.sync_all()?;
        }
        std::fs::rename(&tmp, &path)?;
        Ok(())
    }

    /// Mint a code recording only `cred_sha256`. `validity_secs` is clamped to
    /// `[UNBOUND_DEFAULT_SECS, UNBOUND_MAX_SECS]`. Returns the `kid`.
    pub fn mint(
        &mut self,
        cred_sha256: &str,
        scope: Scope,
        label: &str,
        validity_secs: i64,
        now: i64,
    ) -> String {
        let secs = validity_secs.clamp(UNBOUND_DEFAULT_SECS, UNBOUND_MAX_SECS);
        let kid = rand_id("k_");
        self.codes.push(Code {
            kid: kid.clone(),
            cred_sha256: cred_sha256.to_string(),
            scope,
            label: label.to_string(),
            unbound_until: now + secs * 1000,
            bound_client: None,
            created_at: now,
        });
        kid
    }

    fn client_mut(&mut self, client_id: &str) -> Option<&mut Client> {
        self.clients.iter_mut().find(|c| c.client_id == client_id)
    }

    pub fn client(&self, client_id: &str) -> Option<&Client> {
        self.clients.iter().find(|c| c.client_id == client_id)
    }

    /// Consume a credential (first-use binding, §9.5). The `cred_sha256` is
    /// `sha256(cred)` computed by the caller; the plaintext cred never reaches here.
    pub fn consume(
        &mut self,
        cred_sha256: &str,
        client_id: &str,
        label: &str,
        ip: Option<&str>,
        now: i64,
    ) -> Result<ConsumeOk, ConsumeError> {
        // Find the code by constant-time hash match.
        let idx = self
            .codes
            .iter()
            .position(|c| ct_eq(&c.cred_sha256, cred_sha256))
            .ok_or(ConsumeError::Expired)?;
        let (scope, kid, bound) = {
            let c = &self.codes[idx];
            (c.scope, c.kid.clone(), c.bound_client.clone())
        };
        match bound {
            None => {
                // Unbound: it must not have expired.
                if self.codes[idx].unbound_until < now {
                    return Err(ConsumeError::Expired);
                }
                // First-use bind.
                self.codes[idx].bound_client = Some(client_id.to_string());
                let expires_at = now + BOUND_TTL_MS;
                self.clients.push(Client {
                    client_id: client_id.to_string(),
                    label: label.to_string(),
                    scope,
                    kid,
                    expires_at,
                    last_seen: now,
                    last_ip: ip.map(|s| s.to_string()),
                    revoked: false,
                    // Open for the life of the credential (decision 2026-09-04).
                    control_window_until: expires_at,
                    created_at: now,
                });
                Ok(ConsumeOk { client_id: client_id.to_string(), scope, expires_at, first_bind: true })
            }
            Some(bound_id) if bound_id == client_id => {
                // Idempotent re-pair: bump the sliding expiry + last_seen, unless revoked.
                let expires_at = now + BOUND_TTL_MS;
                let c = self.client_mut(client_id).ok_or(ConsumeError::Expired)?;
                if c.revoked {
                    return Err(ConsumeError::Revoked);
                }
                c.last_seen = now;
                c.last_ip = ip.map(|s| s.to_string());
                c.expires_at = expires_at;
                if c.control_window_until >= now {
                    c.control_window_until = expires_at; // keep an open window open-for-life
                }
                Ok(ConsumeOk { client_id: client_id.to_string(), scope: c.scope, expires_at, first_bind: false })
            }
            Some(_) => Err(ConsumeError::BoundElsewhere),
        }
    }

    /// Rotate a bound client's credential (`renew`, §9.5). Never changes scope.
    /// The old `cred_sha256` is replaced, so the printed code is dead.
    pub fn renew(&mut self, client_id: &str, new_cred_sha256: &str, now: i64) -> Result<i64, String> {
        let kid = {
            let c = self.client(client_id).ok_or("unknown-client")?;
            if c.revoked {
                return Err("revoked".to_string());
            }
            c.kid.clone()
        };
        let expires_at = now + BOUND_TTL_MS;
        if let Some(code) = self.codes.iter_mut().find(|c| c.kid == kid) {
            code.cred_sha256 = new_cred_sha256.to_string();
        }
        if let Some(c) = self.client_mut(client_id) {
            c.expires_at = expires_at;
            c.last_seen = now;
        }
        Ok(expires_at)
    }

    /// Open/close the control window for a client (`control-window {hours}`;
    /// `hours == 0` closes it → degrades to view). Returns the new `until` ms.
    pub fn set_control_window(&mut self, client_id: &str, hours: i64, now: i64) -> Result<i64, String> {
        let until = if hours <= 0 { now } else { now + hours * 3600 * 1000 };
        let c = self.client_mut(client_id).ok_or("unknown-client")?;
        c.control_window_until = until;
        Ok(until)
    }

    pub fn revoke_client(&mut self, client_id: &str) -> bool {
        if let Some(c) = self.client_mut(client_id) {
            c.revoked = true;
            true
        } else {
            false
        }
    }

    /// Revoke a code by kid (also revokes its bound client, if any).
    pub fn revoke_code(&mut self, kid: &str) -> bool {
        let bound = self.codes.iter().find(|c| c.kid == kid).and_then(|c| c.bound_client.clone());
        let removed = {
            let before = self.codes.len();
            self.codes.retain(|c| c.kid != kid);
            self.codes.len() != before
        };
        if let Some(cid) = bound {
            self.revoke_client(&cid);
        }
        removed
    }

    /// The bridge's 1 Hz cache view: live (non-revoked, non-expired) bound clients
    /// with the hash + scope + control-window + expiry it enforces on. Never the cred.
    pub fn active_clients(&self, now: i64) -> Vec<serde_json::Value> {
        self.clients
            .iter()
            .filter(|c| !c.revoked && c.expires_at > now)
            .map(|c| {
                let cred_sha256 = self
                    .codes
                    .iter()
                    .find(|k| k.kid == c.kid)
                    .map(|k| k.cred_sha256.clone())
                    .unwrap_or_default();
                serde_json::json!({
                    "client_id": c.client_id,
                    "cred_sha256": cred_sha256,
                    "scope": c.scope,
                    "control_open": c.control_window_until > now,
                    "expires_at": c.expires_at,
                    "label": c.label,
                })
            })
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: i64 = 1_000_000_000_000;
    fn h(s: &str) -> String {
        // A stand-in "sha256(cred)" — the store only ever sees the hash.
        format!("hash-of-{s}")
    }

    fn minted() -> (PairingStore, String) {
        let mut s = PairingStore::default();
        s.mint(&h("credA"), Scope::Control, "laptop", UNBOUND_DEFAULT_SECS, NOW);
        (s, h("credA"))
    }

    #[test]
    fn first_use_binds_then_idempotent_rebind_then_bound_elsewhere() {
        let (mut s, cred) = minted();
        // First console binds.
        let a = s.consume(&cred, "client-1", "laptop", Some("192.0.2.105"), NOW + 1000).unwrap();
        assert!(a.first_bind && a.scope == Scope::Control);
        // Same client re-presents -> idempotent re-pair (NOT a new bind).
        let b = s.consume(&cred, "client-1", "laptop", Some("192.0.2.105"), NOW + 2000).unwrap();
        assert!(!b.first_bind, "same client_id is an idempotent re-pair");
        assert_eq!(s.clients.len(), 1, "no duplicate client");
        // A DIFFERENT console is refused cred-bound-elsewhere.
        assert_eq!(
            s.consume(&cred, "client-2", "phone", None, NOW + 3000),
            Err(ConsumeError::BoundElsewhere)
        );
    }

    #[test]
    fn unused_code_expires() {
        let (mut s, cred) = minted();
        let after = NOW + UNBOUND_DEFAULT_SECS * 1000 + 1;
        assert_eq!(s.consume(&cred, "client-1", "l", None, after), Err(ConsumeError::Expired));
    }

    #[test]
    fn wrong_cred_is_expired_not_a_panic() {
        let (mut s, _cred) = minted();
        assert_eq!(s.consume(&h("nope"), "client-1", "l", None, NOW + 1), Err(ConsumeError::Expired));
    }

    #[test]
    fn revoked_client_cannot_reconsume() {
        let (mut s, cred) = minted();
        s.consume(&cred, "client-1", "l", None, NOW + 1).unwrap();
        assert!(s.revoke_client("client-1"));
        assert_eq!(s.consume(&cred, "client-1", "l", None, NOW + 2), Err(ConsumeError::Revoked));
    }

    #[test]
    fn renew_rotates_cred_keeps_scope_and_kills_old_code() {
        let (mut s, cred) = minted();
        s.consume(&cred, "client-1", "l", None, NOW + 1).unwrap();
        let scope_before = s.client("client-1").unwrap().scope;
        s.renew("client-1", &h("credB"), NOW + 5000).unwrap();
        // Old cred no longer consumes (its hash was replaced).
        assert_eq!(s.consume(&cred, "client-1", "l", None, NOW + 6000), Err(ConsumeError::Expired));
        // New cred re-pairs the same client idempotently.
        let r = s.consume(&h("credB"), "client-1", "l", None, NOW + 7000).unwrap();
        assert!(!r.first_bind && r.scope == scope_before, "scope unchanged by renew");
    }

    #[test]
    fn control_window_open_by_default_closeable() {
        let (mut s, cred) = minted();
        s.consume(&cred, "client-1", "l", None, NOW + 1).unwrap();
        // Bound control cred → window open for life.
        assert!(s.client("client-1").unwrap().control_window_until > NOW + 1);
        // Close it.
        s.set_control_window("client-1", 0, NOW + 10).unwrap();
        assert!(s.client("client-1").unwrap().control_window_until <= NOW + 10, "closed");
        // Reopen for 2h.
        let until = s.set_control_window("client-1", 2, NOW + 20).unwrap();
        assert_eq!(until, NOW + 20 + 2 * 3600 * 1000);
    }

    #[test]
    fn active_clients_excludes_revoked_and_expired_never_leaks_cred() {
        let (mut s, cred) = minted();
        s.consume(&cred, "client-1", "l", None, NOW + 1).unwrap();
        let live = s.active_clients(NOW + 2);
        assert_eq!(live.len(), 1);
        // Carries the hash + scope + control flag, never a plaintext cred field.
        let v = &live[0];
        assert!(v.get("cred_sha256").is_some() && v.get("cred").is_none());
        // Revoked drops out.
        s.revoke_client("client-1");
        assert!(s.active_clients(NOW + 3).is_empty());
    }

    #[test]
    fn validity_is_clamped() {
        let mut s = PairingStore::default();
        s.mint(&h("x"), Scope::View, "l", 999_999, NOW); // above max
        assert_eq!(s.codes[0].unbound_until, NOW + UNBOUND_MAX_SECS * 1000);
        s.mint(&h("y"), Scope::View, "l", 1, NOW); // below default
        assert_eq!(s.codes[1].unbound_until, NOW + UNBOUND_DEFAULT_SECS * 1000);
    }
}
