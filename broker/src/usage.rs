//! Display-only usage schema for the terminal protocol. The local broker has no
//! account provider, so its HTTP and WebSocket snapshots are always empty.

use serde::{Deserialize, Serialize};

/// One rate-limit window (5h or weekly).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct UsageWindow {
    /// Utilization as a PERCENT (0..100). The endpoint returns e.g. `10.0` = 10%.
    pub utilization: f64,
    /// When this window resets, epoch ms (parsed from the endpoint's ISO string).
    pub resets_at_ms: Option<i64>,
    /// False when the endpoint answered `null` for this window: no window is open (nothing
    /// used in it yet), so `utilization` 0.0 means "no window", not a measured 0 %. Readers
    /// show it as such. Failover math is unchanged (no window = nothing used).
    #[serde(default = "window_open_default")]
    pub open: bool,
}

fn window_open_default() -> bool {
    true
}

#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum UsageState {
    /// Freshly fetched this cycle.
    Fresh,
    /// Last fetch failed / token near expiry; showing last-known.
    Stale,
    /// The last call errored (auth/network); showing last-known if any.
    Error,
    /// The refresh token is dead/expired — the operator must log into this
    /// account again to re-seed it.
    NeedsLogin,
}

/// The per-account, deduped, outward-facing usage record. Serialized to the
/// term over `ServerToTerm::UsageFeed` and exposed at `GET /usage`. Contains
/// NO tokens — only derived numbers + labels.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct AccountUsage {
    /// Stable dedup key = account uuid from `/api/oauth/profile`.
    pub account_key: String,
    /// Human label: config override → display name → email → key prefix.
    pub label: String,
    pub email: Option<String>,
    pub five_hour: UsageWindow,
    pub seven_day: UsageWindow,
    pub subscription_type: String,
    /// True when this is the account currently in the live credentials file.
    pub is_active: bool,
    /// False when the operator has excluded this account from auto-swap target
    /// selection (manual ACTIVATE still works). Positive sense for the UI.
    pub auto_enabled: bool,
    /// When these numbers were last successfully refreshed, epoch ms.
    pub updated_at_ms: i64,
    pub state: UsageState,
    /// Epoch ms before which the poller will not ask the usage endpoint about this account,
    /// because its last request got a 429. 0 = not rate-limited. While it is set the row is
    /// `Stale` and carries its last-known numbers, so a reader should show "rate-limited,
    /// next try <this time>" rather than "never measured".
    #[serde(default)]
    pub rate_limited_until_ms: i64,
    /// Backoff in seconds, or 0 when the account is not rate-limited.
    #[serde(default)]
    pub retry_after_secs: i64,
    /// True while the account is on the operator's no-poll list (`usage-nopoll.json`): the
    /// poller sends it no request, refresh or credentials read, and the row keeps its last
    /// numbers (as `Stale`). A reader shows "paused (no-poll)", never "frozen".
    #[serde(default)]
    pub nopoll: bool,
    /// When the no-poll entry runs out, epoch ms; `None` = until removed (or not listed).
    #[serde(default)]
    pub nopoll_until_ms: Option<i64>,
    /// The operator's reason for the no-poll entry, if one was given.
    #[serde(default)]
    pub nopoll_reason: Option<String>,
    /// True when the poller cannot read this account's usage from the usage endpoint, because
    /// the credential it would use is the account's LONG-LIVED token (inference scope only; the
    /// endpoint answers 403). No usage request or refresh is sent for it. Its numbers, if any,
    /// come from its own turns (`usage_source: "stream"`); otherwise a reader shows
    /// "usage unknown", never STALE or frozen.
    #[serde(default)]
    pub usage_unmeasurable: bool,
    /// When the account's long-lived token stops being used, epoch ms (`None` = it has none).
    #[serde(default)]
    pub token_expires_at_ms: Option<i64>,
    /// Where the numbers came from: `None` = the usage endpoint (or none); `"stream"` = a turn's
    /// `rate_limit_event` taken while this account was active (weekly window only).
    #[serde(default)]
    pub usage_source: Option<String>,
    /// The stream reading's status (`allowed`, `allowed_warning`, `rejected`), when
    /// `usage_source` is `"stream"`.
    #[serde(default)]
    pub usage_status: Option<String>,
    /// Cap mark in epoch milliseconds, or 0 if unmarked.
    #[serde(default)]
    pub capped_until_ms: i64,
}
