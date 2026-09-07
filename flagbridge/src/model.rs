//! The fleet model: the types a [`crate::adapter::HarnessAdapter`] produces and
//! the console renders. §9.4.3 (fleet model per ship) and §9.6 (Mission schema).
//!
//! Only the fields S5.1 needs (identity, summary essentials, roster, health,
//! pairing record) are typed here; the full attention/XO-state model is S5.2.

use serde::{Deserialize, Serialize};

/// A console credential secret (`nkc1_`-style bearer, or the raw code credential).
///
/// Wrapped so it never lands in a `Debug`/`Display`/log line by accident — §9.8
/// T4/T10 and the denylist forbid writing credentials to logs. Read the bytes
/// only through [`Secret::expose`] at the point of use.
#[derive(Clone, PartialEq, Eq)]
pub struct Secret(String);

impl Secret {
    pub fn new(s: impl Into<String>) -> Self {
        Secret(s.into())
    }
    /// The only way to read the secret — named so call sites are auditable.
    pub fn expose(&self) -> &str {
        &self.0
    }
    pub fn is_empty(&self) -> bool {
        self.0.is_empty()
    }
}

impl std::fmt::Debug for Secret {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        // Never print the bytes. Length only, so a leak in a log is obvious as
        // `Secret(len=..)` rather than the credential itself.
        write!(f, "Secret(len={})", self.0.len())
    }
}

/// Console capability on a ship, honestly stated (§9.5 "Scopes"). `Control` is
/// security-equivalent to XO access; the boundary is the ship's control window,
/// not this label.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Scope {
    View,
    Control,
    /// The console's own view of an XO-scoped credential (second-arm typing).
    Xo,
}

/// A ship's durable console record (§9.4.3 "Fleet model per ship" · §9.5 pairing).
///
/// The `pin` starts as the 12-byte prefix carried in the Docking Code and is
/// widened to the full 32-byte SPKI hash after first contact. The credential is
/// the console's bearer from `POST /pair` onward; in release builds it lives in
/// the OS keychain, never in this struct at rest — S5.7.
#[derive(Clone, Debug)]
pub struct PairingRecord {
    /// The ship's console endpoint, `host:port` on the WireGuard range. Bootstrap
    /// value from the Docking Code; the console follows `identity.console.advertised`
    /// on reconnect, so a v3 endpoint move does not break the record (§9.4.3).
    pub endpoint: String,
    /// SPKI hash to pin against — 12 bytes from the code, 32 after first contact.
    pub pin: Vec<u8>,
    /// The console-generated stable id; the same id re-presenting a code is an
    /// idempotent re-pair, a different id is `403 cred-bound-elsewhere` (§9.5).
    pub client_id: String,
    /// The console's bearer credential.
    pub credential: Secret,
    /// Display-only (never affects the wire): per-ship colour, nickname, order.
    pub colour: Option<String>,
    pub nickname: Option<String>,
    pub order: i32,
}

/// `nostromo.identity/1` (§9.4.2 H1). Tolerant: unknown fields ignored, missing
/// ones defaulted, so an old broker (or a partial fake ship) never fails the parse.
#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Identity {
    #[serde(default)]
    pub schema: String,
    #[serde(default)]
    pub instance_id: String,
    #[serde(default)]
    pub login: String,
    #[serde(default)]
    pub hostname: String,
    #[serde(default)]
    pub callsign: Option<String>,
    #[serde(default)]
    pub session_index: Option<i64>,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub now_ms: i64,
}

/// `nostromo.harness-summary/1` (§9.6). S5.1 keeps the whole document as a raw
/// value plus the handful of fields health-derivation and the FLEET card need;
/// the full typed schema is S5.2. `generated_at`/`state`/`name` drive staleness
/// and the card, so they are pulled out and validated on parse.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Summary {
    #[serde(default)]
    pub schema: String,
    /// rfc3339 with colon offset. Age drives `Degraded` (older than three ticks).
    #[serde(default)]
    pub generated_at: String,
    #[serde(default)]
    pub generator: String,
    #[serde(default)]
    pub plan: PlanSummary,
    /// The full document, so nothing is lost before the S5.2 typed model exists.
    #[serde(flatten)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

/// The `plan` block of the Mission summary (subset used by the FLEET card).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct PlanSummary {
    #[serde(default)]
    pub loaded: bool,
    #[serde(default)]
    pub dialect: String,
    /// ACTIVE PROGRAM title. `NO PLAN LOADED` when `loaded == false` (§9.7 MISSION).
    #[serde(default)]
    pub name: String,
    /// `IN_FLIGHT | COMPLETE | NONE | UNKNOWN` from the `PLAN_STATE:` oracle.
    #[serde(default)]
    pub state: String,
    #[serde(default)]
    pub master_plan_sha: String,
    #[serde(default)]
    pub summary: String,
    /// The remaining plan fields the MISSION drawer (mission.mjs) renders — `dod`, `steps`,
    /// `goal`, `live_status_delta`, `operator_gates`, … — preserved verbatim so the
    /// console's parse of the ship's summary isn't lossy. NOT part of the frozen wire; it's
    /// the console's own model, round-tripped to the browser via `/api/ships/:id`.
    #[serde(flatten)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

/// A browser-facing pane roster row, namespaced to a ship. Mirrors
/// `bridge::fanout::PaneSummary` plus the H6 additive fields (`topic`, `model`,
/// `cwd`, …), all optional so an old bridge that omits them still parses.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct PaneSummary {
    pub id: String,
    #[serde(default)]
    pub label: String,
    /// The FROZEN wire value `controller`/`worker`. The console maps it to the
    /// display words XO/Crew; it never rewrites this field (§3 decision 3).
    #[serde(default)]
    pub role: String,
    #[serde(default)]
    pub ready: bool,
    #[serde(default)]
    pub paused: bool,
    #[serde(default)]
    pub user_active: bool,
    #[serde(default = "default_true")]
    pub connected: bool,
    #[serde(default)]
    pub idle_for_secs: i64,
    #[serde(default)]
    pub cols: u16,
    #[serde(default)]
    pub rows: u16,
    #[serde(default)]
    pub headless: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub headless_state: Option<String>,
    // H6 additive fields (present only against a new broker+bridge).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub topic: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cwd: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub started_at_ms: Option<i64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub console_active_by: Option<String>,
}

fn default_true() -> bool {
    true
}

/// A paired console on a ship, from `GET /api/pairing/clients/active` — the DOCK /
/// SETTINGS paired-consoles list (§9.7). The bridge strips `cred_sha256` before
/// serving; the console never sees another console's hash.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConsoleRecord {
    pub client_id: String,
    #[serde(default)]
    pub label: String,
    /// `view` | `control` | `xo`.
    #[serde(default)]
    pub scope: String,
    /// Whether the ship's control window is currently open for this console.
    #[serde(default)]
    pub control_open: bool,
    /// ms epoch (broker clock); 90-day sliding once bound.
    #[serde(default)]
    pub expires_at: Option<i64>,
}

/// A connected console/viewer row from the `clients` envelope.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ClientInfo {
    pub id: u64,
    #[serde(default)]
    pub ip: String,
    #[serde(default)]
    pub since_ms: i64,
}

/// One Max-usage window (5h or 7d) as the ship's bridge serves it: a percent
/// utilization (0..100) and, when known, the epoch-ms instant it resets. Mirrors
/// the broker's `UsageWindow` after the bridge's derive-only projection.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AccountWindowView {
    #[serde(default)]
    pub utilization: f64,
    #[serde(default)]
    pub resets_at_ms: Option<i64>,
}

/// One account's derived usage row, exactly as the ship's bridge `/api/usage`
/// serves it (H10: the bridge strips `account_key` + `email` before this reaches
/// the console, so neither is present here). This is the per-account row the
/// ACCOUNTS panel renders — the remote analogue of the term's NOSTROMO-LINK panel.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AccountUsageView {
    #[serde(default)]
    pub label: Option<String>,
    #[serde(default)]
    pub five_hour: AccountWindowView,
    #[serde(default)]
    pub seven_day: AccountWindowView,
    #[serde(default)]
    pub subscription_type: Option<String>,
    /// The account currently in the ship's live credentials file (the active marker).
    #[serde(default)]
    pub is_active: bool,
    /// Auto-swap eligibility (positive sense): false = excluded from auto target
    /// selection (a manual ACTIVATE still works). Rendered as ENABLED/DISABLED.
    #[serde(default)]
    pub auto_enabled: bool,
    #[serde(default)]
    pub updated_at_ms: Option<i64>,
    /// `fresh` / `stale` / `error` / `needs_login` (snake_case from the broker's
    /// `UsageState`). Kept as a string — the console only branches on it for a chip.
    #[serde(default)]
    pub state: Option<String>,
}

/// Derived numbers only — the console never holds a ship's usage-vault tokens (§9.8).
///
/// The first three fields are the legacy per-tile summary (kept for the wall tile's
/// 5h/wk bar; the bridge does not emit them, so they stay `None` and the frontend
/// derives the per-tile bar from the active account instead). `autoswap` + `accounts`
/// are the full per-account panel data the bridge's `derive_usage` already serves —
/// previously discarded here, now captured so the ACCOUNTS panel can render it.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct UsageView {
    #[serde(default)]
    pub five_hour_pct: Option<i64>,
    #[serde(default)]
    pub weekly_pct: Option<i64>,
    #[serde(default)]
    pub resets_at: Option<String>,
    /// Fleet-wide auto-swap mode for this ship (AUTO vs MANUAL). `None` until the
    /// bridge has answered once.
    #[serde(default)]
    pub autoswap: Option<bool>,
    /// Per-account usage rows (active first is not guaranteed — the frontend marks
    /// the active one). Empty until the ship's broker has answered `/usage`.
    #[serde(default)]
    pub accounts: Vec<AccountUsageView>,
}

/// Link health of a ship (§9.4.3). Not reported by the ship — derived on the
/// console from the heartbeat, the broker flag and the summary age.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Health {
    /// Bridge and broker up; `rtt` from ping/pong, `path` direct/hub when known.
    Online { rtt_ms: u32, path: LinkPath },
    /// Bridge up but broker offline, or the summary is older than three ticks.
    Degraded,
    /// The bridge socket is down; 0.5→15 s backoff (never a re-pair prompt).
    LinkLost { since_ms: i64 },
    /// The ship refused our credential — no silent retry loop, one probe/minute.
    Unpaired { reason: UnpairReason },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LinkPath {
    Direct,
    Hub,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum UnpairReason {
    Revoked,
    Expired,
    PinMismatch,
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The load-bearing PR1 data path: the console's `UsageView` must capture the FULL per-account
    /// array the ship's bridge `derive_usage` serves (previously discarded — only the never-emitted
    /// top-level pct fields were read, so the ACCOUNTS panel had no data). This fixture is exactly
    /// the shape `bridge/src/main.rs::derive_usage` emits: `{autoswap, accounts:[…]}`, derived
    /// numbers only (no `account_key` / `email`).
    #[test]
    fn usage_view_captures_the_bridge_per_account_shape() {
        let bridge_json = serde_json::json!({
            "autoswap": true,
            "accounts": [
                {
                    "label": "primary",
                    "five_hour": { "utilization": 42.0, "resets_at_ms": 1_700_000_000_000_i64 },
                    "seven_day": { "utilization": 71.5, "resets_at_ms": 1_700_500_000_000_i64 },
                    "subscription_type": "max_20x",
                    "is_active": true,
                    "auto_enabled": true,
                    "updated_at_ms": 1_699_999_000_000_i64,
                    "state": "fresh"
                },
                {
                    "label": "backup",
                    "five_hour": { "utilization": 0.0, "resets_at_ms": null },
                    "seven_day": { "utilization": 0.0, "resets_at_ms": null },
                    "subscription_type": "max_5x",
                    "is_active": false,
                    "auto_enabled": false,
                    "updated_at_ms": 1_699_998_000_000_i64,
                    "state": "needs_login"
                }
            ]
        });

        let uv: UsageView =
            serde_json::from_value(bridge_json).expect("deserialize bridge /api/usage");
        assert_eq!(uv.autoswap, Some(true));
        assert_eq!(uv.accounts.len(), 2);

        let a = &uv.accounts[0];
        assert_eq!(a.label.as_deref(), Some("primary"));
        assert_eq!(a.five_hour.utilization, 42.0);
        assert_eq!(a.five_hour.resets_at_ms, Some(1_700_000_000_000));
        assert_eq!(a.seven_day.utilization, 71.5);
        assert!(a.is_active);
        assert!(a.auto_enabled);
        assert_eq!(a.state.as_deref(), Some("fresh"));

        let b = &uv.accounts[1];
        assert!(!b.is_active);
        assert!(!b.auto_enabled);
        assert_eq!(b.state.as_deref(), Some("needs_login"));
        assert_eq!(b.five_hour.resets_at_ms, None);

        // and it re-serializes those fields onward to the console frontend (the drill reads
        // `ship.usage.accounts` / `.autoswap`).
        let back = serde_json::to_value(&uv).unwrap();
        assert_eq!(back["autoswap"], serde_json::json!(true));
        assert_eq!(back["accounts"][0]["is_active"], serde_json::json!(true));
        assert_eq!(
            back["accounts"][1]["state"],
            serde_json::json!("needs_login")
        );
    }

    /// The legacy per-tile summary stays absent (the bridge never emits it) — proving the panel
    /// data is additive and the old fields default cleanly rather than erroring.
    #[test]
    fn usage_view_tolerates_the_bridge_omitting_the_legacy_pct_fields() {
        let uv: UsageView =
            serde_json::from_value(serde_json::json!({ "autoswap": false, "accounts": [] }))
                .unwrap();
        assert_eq!(uv.five_hour_pct, None);
        assert_eq!(uv.weekly_pct, None);
        assert_eq!(uv.autoswap, Some(false));
        assert!(uv.accounts.is_empty());
    }
}
