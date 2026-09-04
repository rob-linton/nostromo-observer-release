//! The bridge's peer cache — a snapshot of the ship's live console records.
//!
//! Federation state lives in the broker (MASTER_PLAN decision 5); the bridge
//! polls `GET /pairing/clients/active` at 1 Hz and holds the result here. The
//! cache is **authoritative for [`PeerCache::ttl_ms`] (default 30 s) after its
//! last refresh, then fails closed** with [`CacheLookup::Stale`] — the bridge
//! renders that as `Degraded`, never as a revoke, so a momentary broker outage
//! never silently drops enforcement (H9, §9.8).
//!
//! All times are monotonic milliseconds supplied by the caller, so the logic is
//! deterministic and clock-injection is trivial in tests.

use crate::scope::Scope;
use std::collections::HashMap;

/// One live console as the ship knows it (the subset the bridge needs to
/// authorize a request; keyed in the cache by the credential hash the
/// `Authorization: Bearer nkc1_…` maps to).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PeerRecord {
    /// Console-generated stable id (survives a keychain loss; idempotent re-pair).
    pub client_id: String,
    /// Human label shown in the traffic log (`console:<label>`).
    pub label: String,
    /// The ship-authoritative scope.
    pub scope: Scope,
    /// Ship-side revocation — an immediate hard stop.
    pub revoked: bool,
    /// Sliding expiry (90-day once bound), monotonic ms. `None` = no expiry
    /// known to the cache (treated as not-expired).
    pub expires_at_ms: Option<u64>,
    /// Control window close time, monotonic ms. `None` = open for the life of
    /// the credential (operator decision 2026-09-04); a closed window degrades
    /// the console to view.
    pub control_window_until_ms: Option<u64>,
}

impl PeerRecord {
    /// A live peer is neither revoked nor past its expiry.
    pub fn is_live(&self, now_ms: u64) -> bool {
        !self.revoked && self.expires_at_ms.map(|e| now_ms < e).unwrap_or(true)
    }

    /// Is the control window open? `None` (open-for-life) or a future close time.
    pub fn control_window_open(&self, now_ms: u64) -> bool {
        self.control_window_until_ms
            .map(|u| now_ms < u)
            .unwrap_or(true)
    }
}

/// Result of a cache lookup.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CacheLookup {
    /// Within the TTL: `Some(record)` when known-live, `None` when unknown or
    /// revoked (the bridge answers 401).
    Fresh(Option<PeerRecord>),
    /// Beyond the TTL — the broker snapshot is too old to trust. The bridge
    /// fails closed with `503 broker-unreachable` (rendered `Degraded`).
    Stale,
}

/// Default authoritative window for a cache snapshot.
pub const DEFAULT_TTL_MS: u64 = 30_000;

/// The bridge's 1 Hz snapshot of live console records.
#[derive(Debug, Clone)]
pub struct PeerCache {
    by_cred: HashMap<String, PeerRecord>,
    last_refresh_ms: Option<u64>,
    ttl_ms: u64,
}

impl PeerCache {
    /// A cache with [`DEFAULT_TTL_MS`]. It starts **stale** (never refreshed), so
    /// the bridge fails closed until its first successful poll.
    pub fn new() -> Self {
        Self::with_ttl(DEFAULT_TTL_MS)
    }

    pub fn with_ttl(ttl_ms: u64) -> Self {
        Self {
            by_cred: HashMap::new(),
            last_refresh_ms: None,
            ttl_ms,
        }
    }

    /// Replace the snapshot from a fresh broker poll. `records` is keyed by the
    /// credential hash the bearer maps to (`cred_sha256`, hex).
    pub fn refresh(&mut self, records: Vec<(String, PeerRecord)>, now_ms: u64) {
        self.by_cred = records.into_iter().collect();
        self.last_refresh_ms = Some(now_ms);
    }

    /// True once the last refresh is older than the TTL (or never refreshed).
    ///
    /// A **rewound clock** (`now_ms < last_refresh_ms`) is treated as stale: the
    /// snapshot's true age is then unknowable, so a fail-closed cache must NOT
    /// read it as fresh (a plain `saturating_sub` would saturate to 0 = fresh and
    /// keep enforcing a credential the broker may already have revoked). This
    /// keeps the cache safe even if the caller's clock is not truly monotonic
    /// (e.g. a wall-clock source stepped by NTP).
    pub fn is_stale(&self, now_ms: u64) -> bool {
        match self.last_refresh_ms {
            None => true,
            Some(t) => now_ms < t || now_ms - t > self.ttl_ms,
        }
    }

    /// Look up a peer by its credential hash, failing closed past the TTL.
    /// A revoked record within the TTL reads as `Fresh(None)` (→ 401).
    pub fn lookup(&self, cred_sha256: &str, now_ms: u64) -> CacheLookup {
        if self.is_stale(now_ms) {
            return CacheLookup::Stale;
        }
        match self.by_cred.get(cred_sha256) {
            Some(r) if r.is_live(now_ms) => CacheLookup::Fresh(Some(r.clone())),
            _ => CacheLookup::Fresh(None),
        }
    }
}

impl Default for PeerCache {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn rec(scope: Scope) -> PeerRecord {
        PeerRecord {
            client_id: "cid-1".into(),
            label: "captain-laptop".into(),
            scope,
            revoked: false,
            expires_at_ms: None,
            control_window_until_ms: None,
        }
    }

    #[test]
    fn unrefreshed_cache_is_stale_fails_closed() {
        let c = PeerCache::new();
        assert!(c.is_stale(0));
        assert_eq!(c.lookup("h", 0), CacheLookup::Stale);
    }

    #[test]
    fn fresh_within_ttl_then_stale_after() {
        let mut c = PeerCache::with_ttl(30_000);
        c.refresh(vec![("hashA".into(), rec(Scope::Control))], 1_000);
        // 29s later: still authoritative.
        match c.lookup("hashA", 30_000) {
            CacheLookup::Fresh(Some(r)) => assert_eq!(r.scope, Scope::Control),
            other => panic!("expected Fresh(Some), got {other:?}"),
        }
        // Unknown cred within TTL → Fresh(None) (401), NOT Stale.
        assert_eq!(c.lookup("nope", 30_000), CacheLookup::Fresh(None));
        // 30.001s after refresh → stale, fail closed.
        assert_eq!(c.lookup("hashA", 31_002), CacheLookup::Stale);
    }

    #[test]
    fn revoked_and_expired_read_as_fresh_none() {
        let mut c = PeerCache::with_ttl(30_000);
        let mut revoked = rec(Scope::Control);
        revoked.revoked = true;
        let mut expired = rec(Scope::Control);
        expired.client_id = "cid-2".into();
        expired.expires_at_ms = Some(5_000);
        c.refresh(
            vec![("revoked".into(), revoked), ("expired".into(), expired)],
            1_000,
        );
        assert_eq!(c.lookup("revoked", 2_000), CacheLookup::Fresh(None));
        // expired at 5_000; at 6_000 it is not live (but still within the 30s TTL).
        assert_eq!(c.lookup("expired", 6_000), CacheLookup::Fresh(None));
        // before expiry it IS live.
        assert!(matches!(
            c.lookup("expired", 4_000),
            CacheLookup::Fresh(Some(_))
        ));
    }

    #[test]
    fn rewound_clock_fails_closed() {
        // A cache refreshed at t=1_000_000; the clock then steps backwards.
        // The snapshot's age is unknowable, so it must read Stale, never Fresh —
        // otherwise a revoked credential keeps being enforced (fail-open bug).
        let mut c = PeerCache::with_ttl(30_000);
        c.refresh(vec![("X".into(), rec(Scope::Control))], 1_000_000);
        assert!(c.is_stale(0), "rewound clock must be stale");
        assert_eq!(c.lookup("X", 0), CacheLookup::Stale);
        // A tiny rewind (one ms before the refresh) is also stale.
        assert!(c.is_stale(999_999));
        // Forward-in-window still fresh (sanity: the fix didn't break the happy path).
        assert!(matches!(
            c.lookup("X", 1_020_000),
            CacheLookup::Fresh(Some(_))
        ));
    }

    #[test]
    fn control_window_open_semantics() {
        let mut open = rec(Scope::Control); // None => open for life
        assert!(open.control_window_open(10_000_000));
        open.control_window_until_ms = Some(5_000);
        assert!(open.control_window_open(4_999));
        assert!(!open.control_window_open(5_000));
        assert!(!open.control_window_open(9_999));
    }
}
