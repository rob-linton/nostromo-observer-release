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
    /// How the code was minted: `"term"` (the term panel) or `"cli"` (nostromo-dock).
    /// Defaulted to `"term"` when absent so pairing.json files written before this
    /// field deserialize cleanly (w3-flagged minted_via gap, 2026-09-04).
    #[serde(default = "default_minted_via")]
    pub minted_via: String,
}

fn default_minted_via() -> String {
    "term".to_string()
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

#[derive(Debug, Default, Clone, Serialize, Deserialize)]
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
        minted_via: &str,
    ) -> String {
        self.prune(now); // bound the store; drop lapsed codes/clients (S3.2c)
        let secs = validity_secs.clamp(UNBOUND_DEFAULT_SECS, UNBOUND_MAX_SECS);
        // Normalize to the closed set {term, cli}; anything else is treated as "term"
        // so a malformed caller can never inject an arbitrary label into the record.
        let via = if minted_via == "cli" { "cli" } else { "term" };
        let kid = rand_id("k_");
        self.codes.push(Code {
            kid: kid.clone(),
            cred_sha256: cred_sha256.to_string(),
            scope,
            label: label.to_string(),
            unbound_until: now + secs * 1000,
            bound_client: None,
            created_at: now,
            minted_via: via.to_string(),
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
        // Self-clean expired/revoked records first so consume's view matches
        // active_clients' `expires_at > now` view (adversarial review, S3.2c).
        self.prune(now);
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
        let expires_at = now + BOUND_TTL_MS;
        match bound {
            None => {
                // Unbound: it must not have expired.
                if self.codes[idx].unbound_until < now {
                    return Err(ConsumeError::Expired);
                }
                // First-use bind.
                self.codes[idx].bound_client = Some(client_id.to_string());
                // Dedupe on client_id: a re-issued code for an existing device id
                // UPDATES that row in place (never a duplicate — else DELETE
                // /pairing/clients/:id would leave a live twin; review S3.2c).
                if let Some(c) = self.clients.iter_mut().find(|c| c.client_id == client_id) {
                    c.label = label.to_string();
                    c.scope = scope;
                    c.kid = kid;
                    c.expires_at = expires_at;
                    c.last_seen = now;
                    c.last_ip = ip.map(|s| s.to_string());
                    c.revoked = false;
                    c.control_window_until = expires_at;
                } else {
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
                }
                Ok(ConsumeOk { client_id: client_id.to_string(), scope, expires_at, first_bind: true })
            }
            Some(bound_id) if bound_id == client_id => {
                // Idempotent re-pair: bump the sliding expiry, unless revoked OR
                // already expired — an expired bound cred must NOT be resurrected
                // (confirmed HIGH, adversarial review S3.2c). A lapsed cred needs a
                // fresh mint, mirroring the unbound_until check + active_clients.
                let c = self.client_mut(client_id).ok_or(ConsumeError::Expired)?;
                if c.revoked {
                    return Err(ConsumeError::Revoked);
                }
                if c.expires_at < now {
                    return Err(ConsumeError::Expired);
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
            // An expired bound cred cannot be renewed — it needs a fresh mint
            // (adversarial review S3.2c; same gap as consume's re-pair branch).
            if c.expires_at < now {
                return Err("expired".to_string());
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

    /// Revoke a paired console — ALL rows sharing the id (a re-issued code can
    /// have created more than one before the S3.2c dedupe; revoking the first
    /// alone left a live twin, adversarial review S3.2c).
    pub fn revoke_client(&mut self, client_id: &str) -> bool {
        let mut any = false;
        for c in self.clients.iter_mut().filter(|c| c.client_id == client_id) {
            c.revoked = true;
            any = true;
        }
        any
    }

    /// Drop expired/revoked records so the store cannot grow without bound and so
    /// `consume`'s view matches `active_clients` (adversarial review S3.2c): remove
    /// revoked + expired clients, expired unbound codes, and codes whose bound
    /// client is gone.
    pub fn prune(&mut self, now: i64) {
        // Drop EXPIRED clients; KEEP revoked-but-not-yet-expired so `consume` can
        // still return `Revoked` (a clear signal) — `active_clients` already
        // excludes revoked from the bridge cache, so a revoked console is 401'd at
        // once while the record lingers for the signal, then prunes at expiry.
        self.clients.retain(|c| c.expires_at > now);
        let live: std::collections::HashSet<String> =
            self.clients.iter().map(|c| c.client_id.clone()).collect();
        self.codes.retain(|code| match &code.bound_client {
            None => code.unbound_until >= now,
            Some(cid) => live.contains(cid),
        });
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
        s.mint(&h("credA"), Scope::Control, "laptop", UNBOUND_DEFAULT_SECS, NOW, "term");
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

    // ---- S3.2c regression tests (from the adversarial bypass review) ----

    #[test]
    fn expired_bound_cred_is_not_resurrected() {
        // HIGH: an expired 90-day cred must NOT be revived by re-presenting it.
        let after_expiry = NOW + 1 + BOUND_TTL_MS + 1;

        // consume: re-present past expiry -> Expired (not a silent revive to +90d).
        // (Doubly defended: consume's prune removes the lapsed client+code, AND the
        // re-pair branch has its own expires_at guard.)
        let (mut s, cred) = minted();
        s.consume(&cred, "client-1", "l", None, NOW + 1).unwrap();
        assert_eq!(
            s.consume(&cred, "client-1", "l", None, after_expiry),
            Err(ConsumeError::Expired)
        );

        // renew's OWN expiry guard: on a fresh store (renew does not prune), the
        // client is present-but-expired and renew still refuses it.
        let (mut s2, cred2) = minted();
        s2.consume(&cred2, "client-1", "l", None, NOW + 1).unwrap();
        assert_eq!(s2.renew("client-1", &h("new"), after_expiry), Err("expired".to_string()));
    }

    #[test]
    fn first_bind_dedupes_client_id_no_live_twin() {
        // A re-issued code for the SAME device id updates the row in place, so
        // revoke_client fully revokes (no live twin).
        let mut s = PairingStore::default();
        s.mint(&h("c1"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term");
        s.consume(&h("c1"), "laptop", "l", None, NOW + 1).unwrap();
        // Operator re-issues a fresh code; the console consumes it as the SAME id.
        s.mint(&h("c2"), Scope::Control, "l", UNBOUND_DEFAULT_SECS, NOW + 2, "term");
        s.consume(&h("c2"), "laptop", "l", None, NOW + 3).unwrap();
        assert_eq!(s.clients.iter().filter(|c| c.client_id == "laptop").count(), 1, "no duplicate row");
        assert_eq!(s.client("laptop").unwrap().scope, Scope::Control, "row updated to the new code");
        // Revoking once fully revokes; the console drops out of the bridge cache.
        assert!(s.revoke_client("laptop"));
        assert!(s.active_clients(NOW + 4).is_empty(), "no live twin survives revoke");
    }

    #[test]
    fn revoke_client_revokes_all_matching_rows() {
        // Defensive: even if legacy data has two rows with one id, revoke hits both.
        let mut s = PairingStore::default();
        for (k, id) in [("c1", "dup"), ("c2", "dup")] {
            s.mint(&h(k), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term");
            // push a second row manually (pre-dedupe shape)
            s.clients.push(Client {
                client_id: id.into(), label: "l".into(), scope: Scope::View, kid: h(k),
                expires_at: NOW + BOUND_TTL_MS, last_seen: NOW, last_ip: None, revoked: false,
                control_window_until: NOW + BOUND_TTL_MS, created_at: NOW,
            });
        }
        assert_eq!(s.clients.len(), 2);
        assert!(s.revoke_client("dup"));
        assert!(s.clients.iter().all(|c| c.revoked), "ALL rows revoked, no live twin");
    }

    #[test]
    fn prune_bounds_growth_but_keeps_revoked_signal() {
        let mut s = PairingStore::default();
        s.mint(&h("stale"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term"); // unbound code
        s.mint(&h("old"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term");
        s.consume(&h("old"), "gone", "l", None, NOW + 1).unwrap(); // bound client "gone"
        s.mint(&h("rev"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term");
        s.consume(&h("rev"), "revd", "l", None, NOW + 1).unwrap();
        s.revoke_client("revd"); // revoked-but-live

        // T1: past the UNBOUND code's expiry but well within the 90-day bound TTL.
        let t1 = NOW + UNBOUND_DEFAULT_SECS * 1000 + 5;
        s.prune(t1);
        assert_eq!(
            s.codes.iter().filter(|c| c.bound_client.is_none()).count(),
            0,
            "expired unbound code pruned"
        );
        assert!(s.client("gone").is_some() && s.client("revd").is_some(), "bound clients still within TTL are kept");
        // The revoked client still gives a clear Revoked (not silently gone).
        assert_eq!(s.consume(&h("rev"), "revd", "l", None, t1 + 1), Err(ConsumeError::Revoked));
        // active_clients already excludes the revoked one from the bridge cache.
        assert!(s.active_clients(t1).iter().all(|c| c["client_id"] != "revd"));

        // Far future: every bound cred lapses -> everything prunes away.
        s.prune(NOW + BOUND_TTL_MS + 10);
        assert!(s.clients.is_empty() && s.codes.is_empty(), "all lapsed records pruned");
    }

    #[test]
    fn validity_is_clamped() {
        let mut s = PairingStore::default();
        s.mint(&h("x"), Scope::View, "l", 999_999, NOW, "term"); // above max
        assert_eq!(s.codes[0].unbound_until, NOW + UNBOUND_MAX_SECS * 1000);
        s.mint(&h("y"), Scope::View, "l", 1, NOW, "term"); // below default
        assert_eq!(s.codes[1].unbound_until, NOW + UNBOUND_DEFAULT_SECS * 1000);
    }

    #[test]
    fn minted_via_is_recorded_and_normalized() {
        let mut s = PairingStore::default();
        s.mint(&h("a"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "cli");
        s.mint(&h("b"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "term");
        s.mint(&h("c"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "");
        s.mint(&h("d"), Scope::View, "l", UNBOUND_DEFAULT_SECS, NOW, "garbage");
        assert_eq!(s.codes[0].minted_via, "cli");
        assert_eq!(s.codes[1].minted_via, "term");
        // Anything outside {term, cli} normalizes to "term" — no arbitrary label lands.
        assert_eq!(s.codes[2].minted_via, "term");
        assert_eq!(s.codes[3].minted_via, "term");
    }

    #[test]
    fn code_without_minted_via_deserializes_as_term() {
        // A pairing.json written before the field must load cleanly (serde default).
        let json = r#"{"codes":[{"kid":"k_x","cred_sha256":"aa","scope":"view",
            "label":"l","unbound_until":1,"bound_client":null,"created_at":0}],
            "clients":[]}"#;
        let store: PairingStore = serde_json::from_str(json).expect("legacy pairing.json loads");
        assert_eq!(store.codes[0].minted_via, "term");
    }
}
