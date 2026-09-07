//! `console-auth` — the NOSTROMO console authorization seam (owned by w2).
//!
//! The security-critical middle layer between a paired console and a ship,
//! extracted so the enforcement lives in one reviewable, testable place
//! (MASTER_PLAN §9.4.2 H9, §9.8 T18). It is consumed by the bridge today (w2,
//! S4.2) and by fleetd later (decision 5). Pure logic — no async, no HTTP, no
//! wall clock: the transport and a monotonic millisecond clock are supplied by
//! the caller, this crate decides.
//!
//! It provides, in one place, the six things a console request must clear:
//! 1. [`Scope`] — view / control / xo capability.
//! 2. [`PeerCache`] — the bridge's 1 Hz snapshot, authoritative for 30 s then
//!    **fail-closed** ([`CacheLookup::Stale`] → `503 broker-unreachable`).
//! 3. [`InputBody`] / [`ControlBody`] — typed bodies that carry neither
//!    `allow_controller` nor `origin`; serde drops every client-supplied field.
//! 4. Server-side [`Origin`] + `allow_controller`, set from the peer record.
//! 5. [`validate_text`] / [`NamedKey`] — the byte whitelist (printable text or a
//!    named key, never a raw escape).
//! 6. The control-window + XO-confirm gate ([`authorize_input`] /
//!    [`authorize_control`]).

#![forbid(unsafe_code)]

mod body;
mod peer;
mod scope;

pub use body::{validate_text, ControlBody, InputBody, NamedKey, TextReject, MAX_TEXT_BYTES};
pub use peer::{CacheLookup, PeerCache, PeerRecord, DEFAULT_TTL_MS};
pub use scope::Scope;

use serde::Serialize;

/// Who authored an injected send — stamped **server-side** from the peer record,
/// never from the request body. Copied into the broker `AuditRow` and used as the
/// bus-feed `from` (`console:<label>`), replacing the misattribution to the
/// active controller (H7).
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Origin {
    pub kind: OriginKind,
    pub client_id: String,
    pub label: String,
    pub ip: String,
}

/// A human at the console, or (later) the Flag XO agent. A console send is always
/// `Human` — the AI never types (DIRECTIVE / decision 2).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum OriginKind {
    Human,
    Agent,
}

/// Build the server-side origin for a console send from its peer record.
pub fn origin_for(peer: &PeerRecord, ip: &str) -> Origin {
    Origin {
        kind: OriginKind::Human,
        client_id: peer.client_id.clone(),
        label: peer.label.clone(),
        ip: ip.to_string(),
    }
}

/// Why a console request was refused. Each maps to a distinct HTTP status the
/// bridge returns, so the console can render the right state.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DenyReason {
    /// `view` scope may not type. → 403 `view-scope`.
    ViewScope,
    /// Unknown, revoked or expired credential within a fresh cache. → 401.
    Unpaired,
    /// The cache is stale (broker unreachable > TTL); fail closed. → 503
    /// `broker-unreachable`, rendered `Degraded` — never a revoke.
    BrokerUnreachable,
    /// The ship's control window is closed; the console degrades to view. → 403
    /// `control-window-closed`.
    ControlWindowClosed,
    /// Typing into the XO needs the second-arm confirm. → 403 `xo-confirm-required`.
    XoConfirmRequired,
    /// The text failed the byte whitelist (control char / too long). → 400.
    ByteWhitelist(TextReject),
}

/// A send the crate has authorized. `allow_controller` and `origin` are set here,
/// server-side; the bridge forwards exactly these to the broker.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AllowedSend {
    /// True iff the target is the XO (controller-role) pane — set server-side
    /// from the resolved target, never from the client body.
    pub allow_controller: bool,
    /// Server-side provenance.
    pub origin: Origin,
    /// Echoed for the caller's convenience.
    pub target_is_xo: bool,
}

/// The outcome of an authorization decision.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Authorization {
    Allow(AllowedSend),
    Deny(DenyReason),
}

/// Resolve a cache lookup to a live peer or the matching denial.
/// `Stale → BrokerUnreachable` (503), `Fresh(None) → Unpaired` (401).
pub fn resolve_peer(lookup: CacheLookup) -> Result<PeerRecord, DenyReason> {
    match lookup {
        CacheLookup::Stale => Err(DenyReason::BrokerUnreachable),
        CacheLookup::Fresh(None) => Err(DenyReason::Unpaired),
        CacheLookup::Fresh(Some(p)) => Ok(p),
    }
}

/// The authorization gates shared by input and control sends, in precedence
/// order: liveness → scope → control window → XO confirm.
fn gate(
    peer: &PeerRecord,
    target_is_xo: bool,
    confirm: bool,
    now_ms: u64,
) -> Result<(), DenyReason> {
    if !peer.is_live(now_ms) {
        return Err(DenyReason::Unpaired);
    }
    if !peer.scope.can_type() {
        return Err(DenyReason::ViewScope);
    }
    if !peer.control_window_open(now_ms) {
        return Err(DenyReason::ControlWindowClosed);
    }
    if target_is_xo && !confirm {
        return Err(DenyReason::XoConfirmRequired);
    }
    Ok(())
}

/// Authorize a console **text** send. Runs the gates, then the byte whitelist,
/// and on success returns the server-side `allow_controller` + `origin`.
///
/// `target_is_xo` is the resolved target pane's role == controller; `confirm` is
/// the console's second-arm flag; `ip` is the peer's source address.
pub fn authorize_input(
    peer: &PeerRecord,
    body: &InputBody,
    target_is_xo: bool,
    confirm: bool,
    ip: &str,
    now_ms: u64,
) -> Authorization {
    if let Err(d) = gate(peer, target_is_xo, confirm, now_ms) {
        return Authorization::Deny(d);
    }
    if let Err(reject) = validate_text(&body.text) {
        return Authorization::Deny(DenyReason::ByteWhitelist(reject));
    }
    Authorization::Allow(AllowedSend {
        allow_controller: target_is_xo,
        origin: origin_for(peer, ip),
        target_is_xo,
    })
}

/// Authorize a console **control-key** send (a [`NamedKey`], inherently
/// whitelisted). Same gates as [`authorize_input`], no text to validate.
pub fn authorize_control(
    peer: &PeerRecord,
    _body: &ControlBody,
    target_is_xo: bool,
    confirm: bool,
    ip: &str,
    now_ms: u64,
) -> Authorization {
    if let Err(d) = gate(peer, target_is_xo, confirm, now_ms) {
        return Authorization::Deny(d);
    }
    Authorization::Allow(AllowedSend {
        allow_controller: target_is_xo,
        origin: origin_for(peer, ip),
        target_is_xo,
    })
}

/// Authorize a console **ship-level usage control** (activate an account / toggle
/// auto-swap). This is NOT a pane send: there is no target pane, no text, and no XO —
/// so it runs only the liveness → scope → control-window gates (a `view` peer is refused
/// exactly like typing, and the control window must be open), never the XO-confirm.
/// The console's own second-arm confirm is a separate UX gate on the console side.
pub fn authorize_usage(peer: &PeerRecord, ip: &str, now_ms: u64) -> Authorization {
    if let Err(d) = gate(peer, false, false, now_ms) {
        return Authorization::Deny(d);
    }
    Authorization::Allow(AllowedSend {
        allow_controller: false,
        origin: origin_for(peer, ip),
        target_is_xo: false,
    })
}

/// The scope a cookie (password) session gets. On a non-loopback bind the default
/// is [`Scope::View`] (closing the path where any password holder could type into
/// the XO, H9); on loopback it defaults to [`Scope::Control`]. An explicit
/// `BRIDGE_COOKIE_SCOPE` always wins.
pub fn cookie_scope(configured: Option<Scope>, is_loopback: bool) -> Scope {
    configured.unwrap_or(if is_loopback {
        Scope::Control
    } else {
        Scope::View
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn peer(scope: Scope) -> PeerRecord {
        PeerRecord {
            client_id: "cid-42".into(),
            label: "captain-laptop".into(),
            scope,
            revoked: false,
            expires_at_ms: None,
            control_window_until_ms: None,
        }
    }

    fn input(text: &str) -> InputBody {
        InputBody {
            text: text.into(),
            press_enter: false,
            submit: true,
        }
    }

    #[test]
    fn resolve_peer_maps_cache_states() {
        assert_eq!(
            resolve_peer(CacheLookup::Stale),
            Err(DenyReason::BrokerUnreachable)
        );
        assert_eq!(
            resolve_peer(CacheLookup::Fresh(None)),
            Err(DenyReason::Unpaired)
        );
        assert!(resolve_peer(CacheLookup::Fresh(Some(peer(Scope::Control)))).is_ok());
    }

    #[test]
    fn view_scope_cannot_type_crew_or_xo() {
        let p = peer(Scope::View);
        assert_eq!(
            authorize_input(&p, &input("ls"), false, false, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::ViewScope)
        );
        assert_eq!(
            authorize_control(
                &p,
                &ControlBody {
                    key: NamedKey::CtrlC
                },
                false,
                false,
                "192.0.2.50",
                1000
            ),
            Authorization::Deny(DenyReason::ViewScope)
        );
    }

    #[test]
    fn usage_control_is_view_refused_control_allowed_and_window_gated() {
        // view scope may not activate an account / toggle auto-swap
        assert_eq!(
            authorize_usage(&peer(Scope::View), "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::ViewScope)
        );
        // control + xo scope may, and the origin is stamped server-side
        for scope in [Scope::Control, Scope::Xo] {
            match authorize_usage(&peer(scope), "192.0.2.105", 1000) {
                Authorization::Allow(a) => {
                    assert!(
                        !a.allow_controller,
                        "usage control never targets the XO pane"
                    );
                    assert!(!a.target_is_xo);
                    assert_eq!(a.origin.client_id, "cid-42");
                    assert_eq!(a.origin.ip, "192.0.2.105");
                }
                other => panic!("expected Allow for {scope:?}, got {other:?}"),
            }
        }
        // a closed control window degrades even a control peer to refused (same as typing)
        let mut closed = peer(Scope::Control);
        closed.control_window_until_ms = Some(500); // window ended at t=500, now=1000
        assert_eq!(
            authorize_usage(&closed, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::ControlWindowClosed)
        );
    }

    #[test]
    fn control_types_into_crew_and_stamps_origin_server_side() {
        let p = peer(Scope::Control);
        match authorize_input(&p, &input("git status"), false, false, "192.0.2.50", 1000) {
            Authorization::Allow(a) => {
                assert!(!a.allow_controller, "crew send is not allow_controller");
                assert_eq!(a.origin.kind, OriginKind::Human);
                assert_eq!(a.origin.client_id, "cid-42");
                assert_eq!(a.origin.label, "captain-laptop");
                assert_eq!(a.origin.ip, "192.0.2.50");
                assert!(!a.target_is_xo);
            }
            other => panic!("expected Allow, got {other:?}"),
        }
    }

    #[test]
    fn xo_requires_confirm_then_sets_allow_controller() {
        let p = peer(Scope::Control);
        // Into the XO without confirm → refused.
        assert_eq!(
            authorize_input(&p, &input("continue"), true, false, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::XoConfirmRequired)
        );
        // With the second-arm confirm → allowed AND allow_controller set server-side.
        match authorize_input(&p, &input("continue"), true, true, "192.0.2.50", 1000) {
            Authorization::Allow(a) => {
                assert!(a.allow_controller && a.target_is_xo);
                assert_eq!(a.origin.label, "captain-laptop");
            }
            other => panic!("expected Allow, got {other:?}"),
        }
    }

    #[test]
    fn closed_control_window_degrades_even_for_xo_scope() {
        let mut p = peer(Scope::Xo);
        p.control_window_until_ms = Some(500); // closed at t=500
        assert_eq!(
            authorize_input(&p, &input("ls"), false, false, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::ControlWindowClosed)
        );
        // Re-open (window in the future) → allowed again.
        p.control_window_until_ms = Some(5000);
        assert!(matches!(
            authorize_input(&p, &input("ls"), false, false, "192.0.2.50", 1000),
            Authorization::Allow(_)
        ));
    }

    #[test]
    fn revoked_peer_is_unpaired_even_if_cache_passed_it() {
        let mut p = peer(Scope::Control);
        p.revoked = true;
        assert_eq!(
            authorize_input(&p, &input("ls"), false, false, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::Unpaired)
        );
    }

    #[test]
    fn byte_whitelist_runs_after_gates() {
        let p = peer(Scope::Control);
        // A valid crew send with an escape sequence in the text → refused by the whitelist.
        match authorize_input(&p, &input("clear\x1b[2J"), false, false, "192.0.2.50", 1000) {
            Authorization::Deny(DenyReason::ByteWhitelist(TextReject::ControlChar { .. })) => {}
            other => panic!("expected ByteWhitelist deny, got {other:?}"),
        }
        // But a VIEW client sending the same garbage is denied on scope first
        // (auth gate precedes payload validation).
        assert_eq!(
            authorize_input(
                &peer(Scope::View),
                &input("clear\x1b[2J"),
                false,
                false,
                "1.1.1.1",
                10
            ),
            Authorization::Deny(DenyReason::ViewScope)
        );
    }

    #[test]
    fn control_key_into_xo_needs_confirm() {
        let p = peer(Scope::Control);
        let cc = ControlBody {
            key: NamedKey::CtrlC,
        };
        assert_eq!(
            authorize_control(&p, &cc, true, false, "192.0.2.50", 1000),
            Authorization::Deny(DenyReason::XoConfirmRequired)
        );
        assert!(matches!(
            authorize_control(&p, &cc, true, true, "192.0.2.50", 1000),
            Authorization::Allow(a) if a.allow_controller
        ));
    }

    #[test]
    fn cookie_scope_defaults() {
        assert_eq!(
            cookie_scope(None, false),
            Scope::View,
            "non-loopback default is view"
        );
        assert_eq!(
            cookie_scope(None, true),
            Scope::Control,
            "loopback default is control"
        );
        assert_eq!(
            cookie_scope(Some(Scope::Xo), false),
            Scope::Xo,
            "explicit config wins"
        );
    }

    #[test]
    fn origin_serializes_with_lowercase_kind() {
        let o = origin_for(&peer(Scope::Control), "192.0.2.105");
        let v = serde_json::to_value(&o).unwrap();
        assert_eq!(v["kind"], "human");
        assert_eq!(v["client_id"], "cid-42");
        assert_eq!(v["ip"], "192.0.2.105");
    }

    #[test]
    fn full_flow_from_cache_to_allow() {
        // Exercise the whole path a bridge input request takes.
        let mut cache = PeerCache::with_ttl(30_000);
        cache.refresh(vec![("credhashX".into(), peer(Scope::Control))], 1_000);
        let peer = resolve_peer(cache.lookup("credhashX", 5_000)).expect("live peer");
        let auth = authorize_input(&peer, &input("git pull"), false, false, "192.0.2.50", 5_000);
        assert!(matches!(auth, Authorization::Allow(a) if !a.allow_controller));
        // 40s later the cache is stale → fail closed regardless of the peer.
        assert_eq!(
            resolve_peer(cache.lookup("credhashX", 41_001)),
            Err(DenyReason::BrokerUnreachable)
        );
    }
}
