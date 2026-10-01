//! Per-account Max-plan usage tracking + global account failover.
//!
//! Two capabilities, one module:
//!
//! 1. **Usage readout** (read-only): a background poller reads the OAuth token
//!    from `~/.nostromo-review-agent/.credentials.json`, calls the (undocumented, beta)
//!    `GET /api/oauth/usage` endpoint, and derives a per-account
//!    [`AccountUsage`] (5-hour + weekly utilization + reset times). Accounts are
//!    deduped by their real account identity (from `GET /api/oauth/profile`) so
//!    several logins that resolve to the same account collapse to one row. The
//!    result is broadcast to the controller's NOSTROMO-LINK sidebar.
//!
//! 2. **Account failover** (Phase 2): when the active account crosses a
//!    threshold on the 5h or weekly window, swap the shared credentials file to
//!    an account with headroom. Claude Code 2.1.235 re-reads the file on each
//!    token acquisition, so every running session transparently moves to the new
//!    account at its next turn (in-flight turns are unaffected). Default MANUAL:
//!    the poller only *suggests* a swap; the operator taps to confirm. Automatic
//!    mode performs it. Writes use Claude's own `proper-lockfile` mkdir-lock at
//!    `${configDir}.lock` (an `flock` would NOT interlock).
//!
//! ## Safety invariants (see the `/account-usage` skill / the plan)
//! - Determine the active login FRESH every cycle; **never refresh the active
//!   account** (that would rotate Claude Code's live token dead). Only refresh
//!   *inactive* accounts, whose refresh token the vault alone holds.
//! - The vault ([`Vault`], `~/.nostromo-review-term/usage-accounts.json`, 0600) holds
//!   secrets and is NEVER serialized outward. [`AccountUsage`] carries only
//!   derived numbers + labels.

use crate::state::{observer_term_dir, AppState};
use crate::time_util::now_millis;

use arc_swap::ArcSwap;
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::time::Duration;

// ---- constants -----------------------------------------------------------

const USAGE_URL: &str = "https://api.anthropic.com/api/oauth/usage";
const PROFILE_URL: &str = "https://api.anthropic.com/api/oauth/profile";
/// Refresh endpoint: console is the classic host (still answers); platform is
/// the newer one. We try console first, platform as fallback.
const TOKEN_URL_PRIMARY: &str = "https://console.anthropic.com/v1/oauth/token";
const TOKEN_URL_FALLBACK: &str = "https://platform.claude.com/v1/oauth/token";
/// Claude Code's public OAuth client id (unanimous across community sources).
const OAUTH_CLIENT_ID: &str = "review-client";
/// Beta header required on the resource endpoints (usage/profile). NOT sent on
/// the token endpoint.
const OAUTH_BETA: &str = "oauth-2025-04-20";
/// A browser-ish UA — the token host Cloudflare-blocks obviously-headless UAs.
const USER_AGENT: &str = "claude-cli/2.1.235 (nostromo-usage)";

/// proper-lockfile default staleness: an existing lock dir older than this is
/// assumed abandoned and stolen. Matches proper-lockfile's 10s default.
const LOCK_STALE_MS: i64 = 10_000;
const LOCK_MAX_TRIES: u32 = 6;

// ---- config --------------------------------------------------------------

#[derive(Clone, Debug, Deserialize)]
#[serde(default)]
pub struct UsageConfig {
    /// Master enable for the whole feature (poller + panel).
    pub enabled: bool,
    /// How often to poll the usage endpoint. The endpoint itself rate-limits, so
    /// keep this modest (default 180s).
    pub usage_poll_interval_secs: u64,
    /// Refresh an inactive account's access token when it's within this many
    /// seconds of expiry (default 40 min).
    pub refresh_margin_secs: i64,
    /// Override the active-login credentials path. When absent, computed from
    /// `CLAUDE_SECURESTORAGE_CONFIG_DIR` / `CLAUDE_CONFIG_DIR` / `$HOME/.claude`.
    pub credential_path: Option<String>,
    /// Additional credential files to scan (rarely needed in the single-login
    /// model — the active file is auto-captured).
    pub extra_credential_paths: Vec<String>,
    /// Per-account display-label overrides, keyed by `account_key` (account uuid).
    pub labels: BTreeMap<String, String>,
    /// Failover: swap when the active account crosses this utilization percent
    /// on any `swap_windows` window.
    pub swap_threshold_pct: f64,
    /// Which windows arm the failover trigger.
    pub swap_windows: Vec<String>,
    /// Minimum seconds between swaps (anti-thrash).
    pub swap_cooldown_secs: i64,
    /// DEFAULT for the auto-swap toggle, used only when `autoswap` is absent.
    /// False (manual). Settable in the file or via `NOSTROMO_USAGE_AUTOSWAP`.
    pub autoswap_default: bool,
    /// The EXPLICIT auto-swap setting, written by `POST /usage/autoswap`.
    ///
    /// This is the durable half of the toggle and the reason it survives a
    /// restart. Until 2026-09-07 the POST set only the runtime `AtomicBool`,
    /// which `state.rs` seeds from `autoswap_default` at startup — so every
    /// broker restart silently reverted auto-swap to off, with no log line the
    /// operator would see. The failover the operator had just asked for was
    /// quietly gone, and the only tell was a panel that read `false` again.
    ///
    /// It is `Option<bool>` rather than a plain bool ON PURPOSE: it must be
    /// possible to distinguish "the operator explicitly set this" from "nobody
    /// ever touched it". `Some(_)` always beats `autoswap_default`, so an
    /// explicit runtime choice can never be silently overwritten on a later read
    /// by a default sitting in the file or the environment.
    pub autoswap: Option<bool>,
    /// Failover: accounts whose email is in this list are chosen **last** as a
    /// swap target — the selector only picks one when no other eligible account
    /// is available (applies to BOTH the prime and the relieve priorities). Use
    /// it for a personal login you don't want the fleet to burn through — e.g.
    /// one with MCP servers authorised against it, where hitting the cap forces
    /// a painful manual re-login on your own machine. Case-insensitive; empty by
    /// default (no account is deprioritised).
    pub prefer_last_emails: Vec<String>,
}

impl Default for UsageConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            usage_poll_interval_secs: 180,
            refresh_margin_secs: 40 * 60,
            credential_path: None,
            extra_credential_paths: Vec::new(),
            labels: BTreeMap::new(),
            swap_threshold_pct: 90.0,
            swap_windows: vec!["five_hour".into(), "seven_day".into()],
            swap_cooldown_secs: 900,
            autoswap_default: false,
            autoswap: None,
            prefer_last_emails: Vec::new(),
        }
    }
}

impl UsageConfig {
    fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("usage-config.json"))
    }

    /// Load config from `~/.nostromo-review-term/usage-config.json`, falling back to
    /// defaults, then apply env overrides. A corrupt file is treated as
    /// defaults — usage config is convenience state, never worth crashing over.
    pub fn load() -> Self {
        let mut cfg = match Self::path()
            .ok()
            .and_then(|p| std::fs::read_to_string(p).ok())
        {
            Some(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("usage-config.json unreadable ({e}); using defaults");
                Self::default()
            }),
            None => Self::default(),
        };
        if let Ok(v) = std::env::var("NOSTROMO_USAGE_ENABLED") {
            cfg.enabled = matches!(v.as_str(), "1" | "true" | "yes" | "on");
        }
        if let Ok(v) = std::env::var("NOSTROMO_USAGE_POLL_SECS") {
            if let Ok(n) = v.parse::<u64>() {
                cfg.usage_poll_interval_secs = n.max(10);
            }
        }
        // Env sets the DEFAULT, never the explicit value: a `.env` line is how the
        // operator says "start this way", while `POST /usage/autoswap` is how they
        // say "be this way now". If env clobbered `autoswap`, enabling failover at
        // runtime on a box whose .env said `0` would silently revert on the next
        // restart — the exact bug this whole change exists to remove.
        if let Ok(v) = std::env::var("NOSTROMO_USAGE_AUTOSWAP") {
            cfg.autoswap_default = matches!(v.as_str(), "1" | "true" | "yes" | "on");
        }
        cfg
    }

    /// The value the runtime toggle starts at: the explicit setting when one has
    /// been written, otherwise the default.
    pub fn effective_autoswap(&self) -> bool {
        self.autoswap.unwrap_or(self.autoswap_default)
    }

    /// Persist the auto-swap setting to `usage-config.json`.
    ///
    /// A SURGICAL MERGE, not a serialize-and-overwrite. `UsageConfig` is
    /// `Deserialize`-only and the real file is operator-authored: it carries
    /// `_comment` keys and hand-tuned fields that no round-trip through this
    /// struct would preserve. So the file is read as a raw `Value`, exactly one
    /// key is set, and everything else is written back byte-for-byte — the same
    /// discipline the hook installer uses on `settings.json`.
    ///
    /// Atomic (`.tmp` + rename) so a crash mid-write cannot leave a truncated
    /// config that `load()` would silently treat as defaults — which would turn
    /// auto-swap off without anyone noticing, again.
    pub fn persist_autoswap(enabled: bool) -> anyhow::Result<PathBuf> {
        let path = Self::path()?;
        Self::persist_autoswap_at(&path, enabled)?;
        Ok(path)
    }

    /// The path-taking half, so tests exercise the REAL merge/atomic-write code
    /// against a temp dir instead of `~/.nostromo-review-term`. Mutating
    /// `NOSTROMO_REVIEW_OBSERVER_TERM_DIR` from a test would be process-global and race every
    /// other test in the binary — and a test that clobbered the operator's live
    /// `usage-config.json` would destroy hand-tuned settings to prove a point.
    pub fn persist_autoswap_at(path: &std::path::Path, enabled: bool) -> anyhow::Result<()> {
        let mut doc: serde_json::Value = match std::fs::read_to_string(path) {
            Ok(s) if !s.trim().is_empty() => serde_json::from_str(&s)
                .map_err(|e| anyhow::anyhow!("{} is not valid JSON: {e}", path.display()))?,
            _ => serde_json::json!({}),
        };
        if !doc.is_object() {
            anyhow::bail!("{} is not a JSON object", path.display());
        }
        doc["autoswap"] = serde_json::Value::Bool(enabled);

        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension("json.tmp");
        let body = serde_json::to_string_pretty(&doc)?;
        std::fs::write(&tmp, body.as_bytes())?;
        // Keep the operator's own permissions when the file already exists; a
        // config they made group-readable should not silently change mode.
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(path)
                .map(|m| m.permissions().mode() & 0o777)
                .unwrap_or(0o600);
            std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(mode))?;
        }
        std::fs::rename(&tmp, path)?;
        Ok(())
    }

    fn credential_path(&self) -> PathBuf {
        if let Some(p) = &self.credential_path {
            return expand_tilde(p);
        }
        claude_config_dir().join(".credentials.json")
    }
}

/// Claude Code's config dir, computed the same way the binary does:
/// `CLAUDE_SECURESTORAGE_CONFIG_DIR` (creds-only override) → `CLAUDE_CONFIG_DIR`
/// → `$HOME/.claude`.
fn claude_config_dir() -> PathBuf {
    if let Ok(p) = std::env::var("NOSTROMO_REVIEW_SECURE_DIR") {
        return PathBuf::from(p);
    }
    if let Ok(p) = std::env::var("NOSTROMO_REVIEW_AGENT_DIR") {
        return PathBuf::from(p);
    }
    let home = std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_default();
    home.join(".nostromo-review-agent")
}

fn expand_tilde(p: &str) -> PathBuf {
    if let Some(rest) = p.strip_prefix("~/") {
        if let Some(home) = std::env::var_os("HOME") {
            return PathBuf::from(home).join(rest);
        }
    }
    PathBuf::from(p)
}

// ---- wire / display shape (SAFE — no secrets) ----------------------------

/// One rate-limit window (5h or weekly).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct UsageWindow {
    /// Utilization as a PERCENT (0..100). The endpoint returns e.g. `10.0` = 10%.
    pub utilization: f64,
    /// When this window resets, epoch ms (parsed from the endpoint's ISO string).
    pub resets_at_ms: Option<i64>,
}

impl UsageWindow {
    fn empty() -> Self {
        Self {
            utilization: 0.0,
            resets_at_ms: None,
        }
    }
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
}

pub type UsageStore = ArcSwap<Vec<AccountUsage>>;

// ---- vault (persisted, holds SECRETS — never serialized outward) ---------

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
pub struct VaultEntry {
    pub account_key: String,
    #[serde(default)]
    pub email: Option<String>,
    #[serde(default)]
    pub display_name: Option<String>,
    /// The full `claudeAiOauth` object exactly as Claude Code stores it, so a
    /// swap can write it back faithfully. SECRET.
    #[serde(default)]
    pub raw_oauth: serde_json::Value,
    #[serde(default)]
    pub expires_at_ms: i64,
    #[serde(default)]
    pub refresh_token_expires_at_ms: i64,
    #[serde(default)]
    pub subscription_type: String,
    #[serde(default)]
    pub last_seen_active_ms: i64,
    #[serde(default)]
    pub last_ok_ms: i64,
    /// Operator opt-out: when true, auto-swap never selects this account as a
    /// failover target (it's still usable via manual ACTIVATE). Stored in the
    /// negative sense so the derived `Default`/absent-in-JSON value (false =
    /// NOT excluded = enabled) keeps every account in the pool by default.
    #[serde(default)]
    pub excluded_from_auto: bool,
}

impl VaultEntry {
    fn access_token(&self) -> Option<String> {
        self.raw_oauth
            .get("accessToken")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
    }
    fn refresh_token(&self) -> Option<String> {
        self.raw_oauth
            .get("refreshToken")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
    }
}

#[derive(Clone, Debug, Serialize, Deserialize, Default)]
pub struct Vault {
    #[serde(default)]
    pub accounts: BTreeMap<String, VaultEntry>,
    /// When the last account swap completed, epoch ms. 0 = never swapped.
    ///
    /// THIS LIVES HERE RATHER THAN IN `usage-config.json`, and the distinction is the
    /// point. `usage-config.json` is OPERATOR-AUTHORED: a human edits it, keeps comments
    /// in it, and may hand-pin `autoswap` there. Writing a machine timestamp into that
    /// file would churn it on every swap and race a hand edit against a broker write.
    /// `autoswap` belongs there because it IS a configuration choice someone might set;
    /// a swap timestamp is not a choice anyone would make — it is derived runtime state.
    ///
    /// The vault is already this subsystem's broker-owned store: same module, 0600,
    /// atomic (tmp + fsync + rename), loaded at startup, and already written DURING the
    /// swap itself. So the timestamp rides an existing write — no new file, no new IO
    /// path, no new failure mode.
    ///
    /// `#[serde(default)]` so a vault written before this field loads as 0 = never
    /// swapped, which is exactly the old behaviour.
    #[serde(default)]
    pub last_swap_ms: i64,
}

impl Vault {
    fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("usage-accounts.json"))
    }

    pub fn load() -> Self {
        match Self::path()
            .ok()
            .and_then(|p| std::fs::read_to_string(p).ok())
        {
            Some(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("usage-accounts.json unreadable ({e}); starting empty");
                Self::default()
            }),
            None => Self::default(),
        }
    }

    /// Atomic 0600 persist (tmp + fsync + rename), mirroring `LayoutStore::save`.
    pub fn save(&self) -> anyhow::Result<()> {
        let path = Self::path()?;
        let dir = path
            .parent()
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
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

    /// `save()` with the failure REPORTED instead of swallowed.
    ///
    /// Every call site discarded the Result — five of them — so a persist failure
    /// (read-only dir, full disk, wrong ownership) was completely invisible: the change took
    /// effect in memory, the ACCOUNTS panel redrew as though it had stuck, and the next
    /// restart quietly reverted it. That is the same shape as the auto-swap bug one row up in
    /// the same panel, so this is a shared helper rather than a fix at the one site that
    /// happened to get noticed.
    ///
    /// Returns whether it reached disk, so a caller able to tell the operator can.
    pub fn save_or_warn(&self, what: &str) -> bool {
        match self.save() {
            Ok(()) => true,
            Err(e) => {
                tracing::warn!(
                    context = %what,
                    error = %e,
                    "usage vault NOT persisted — this change will revert at the next broker restart"
                );
                false
            }
        }
    }
}

// ---- credentials-file parsing --------------------------------------------

#[derive(Debug, Deserialize)]
struct CredsFile {
    #[serde(rename = "claudeAiOauth")]
    claude_ai_oauth: serde_json::Value,
}

/// The subset of `claudeAiOauth` we read directly. Never serialized outward.
struct OAuthView {
    access_token: String,
    expires_at_ms: i64,
    refresh_token_expires_at_ms: i64,
    subscription_type: String,
    raw: serde_json::Value,
}

fn read_creds(path: &std::path::Path) -> Option<OAuthView> {
    let s = std::fs::read_to_string(path).ok()?;
    let parsed: CredsFile = serde_json::from_str(&s).ok()?;
    let raw = parsed.claude_ai_oauth;
    let access_token = raw.get("accessToken")?.as_str()?.to_string();
    if access_token.is_empty() {
        return None;
    }
    Some(OAuthView {
        access_token,
        expires_at_ms: raw.get("expiresAt").and_then(|v| v.as_i64()).unwrap_or(0),
        refresh_token_expires_at_ms: raw
            .get("refreshTokenExpiresAt")
            .and_then(|v| v.as_i64())
            .unwrap_or(0),
        subscription_type: raw
            .get("subscriptionType")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string(),
        raw,
    })
}

// ---- HTTP responses ------------------------------------------------------

#[derive(Debug, Deserialize)]
struct UsageResponse {
    #[serde(default)]
    five_hour: Option<WindowRaw>,
    #[serde(default)]
    seven_day: Option<WindowRaw>,
}

#[derive(Debug, Deserialize)]
struct WindowRaw {
    #[serde(default)]
    utilization: Option<f64>,
    #[serde(default)]
    resets_at: Option<String>,
}

impl WindowRaw {
    fn to_window(&self) -> UsageWindow {
        UsageWindow {
            utilization: self.utilization.unwrap_or(0.0),
            resets_at_ms: self.resets_at.as_deref().and_then(parse_rfc3339_ms),
        }
    }
}

#[derive(Debug, Deserialize)]
struct ProfileResponse {
    #[serde(default)]
    account: Option<ProfileAccount>,
}

#[derive(Debug, Deserialize)]
struct ProfileAccount {
    #[serde(default)]
    uuid: Option<String>,
    #[serde(default)]
    email: Option<String>,
    #[serde(default)]
    display_name: Option<String>,
    #[serde(default)]
    full_name: Option<String>,
}

#[derive(Debug, Deserialize)]
struct RefreshResponse {
    access_token: String,
    #[serde(default)]
    refresh_token: Option<String>,
    #[serde(default)]
    expires_in: Option<i64>,
}

/// Parse an ISO-8601 / RFC3339 timestamp (with fractional seconds + offset, as
/// the usage endpoint returns) into epoch milliseconds.
fn parse_rfc3339_ms(s: &str) -> Option<i64> {
    let dt = time::OffsetDateTime::parse(s, &time::format_description::well_known::Rfc3339).ok()?;
    Some((dt.unix_timestamp_nanos() / 1_000_000) as i64)
}

// ---- HTTP client ---------------------------------------------------------

pub fn build_client() -> reqwest::Client {
    reqwest::Client::builder()
        .user_agent(USER_AGENT)
        .timeout(Duration::from_secs(15))
        .build()
        .unwrap_or_default()
}

async fn fetch_usage(
    client: &reqwest::Client,
    access_token: &str,
) -> anyhow::Result<UsageResponse> {
    let resp = client
        .get(USAGE_URL)
        .bearer_auth(access_token)
        .header("anthropic-beta", OAUTH_BETA)
        .send()
        .await?;
    if !resp.status().is_success() {
        anyhow::bail!("usage endpoint {}", resp.status());
    }
    Ok(resp.json::<UsageResponse>().await?)
}

async fn fetch_profile(
    client: &reqwest::Client,
    access_token: &str,
) -> anyhow::Result<ProfileAccount> {
    let resp = client
        .get(PROFILE_URL)
        .bearer_auth(access_token)
        .header("anthropic-beta", OAUTH_BETA)
        .send()
        .await?;
    if !resp.status().is_success() {
        anyhow::bail!("profile endpoint {}", resp.status());
    }
    let p = resp.json::<ProfileResponse>().await?;
    p.account
        .ok_or_else(|| anyhow::anyhow!("profile: no account"))
}

/// Refresh an access token from a refresh token. Tries the primary (console)
/// host, then the fallback (platform). On success returns the refreshed
/// response; the caller MUST persist any rotated `refresh_token`.
async fn refresh_access(
    client: &reqwest::Client,
    refresh_token: &str,
) -> anyhow::Result<RefreshResponse> {
    let body = serde_json::json!({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": std::env::var("NOSTROMO_REVIEW_CLIENT_ID").unwrap_or_else(|_| OAUTH_CLIENT_ID.to_owned()),
    });
    let mut last_err = anyhow::anyhow!("no attempt");
    for url in [TOKEN_URL_PRIMARY, TOKEN_URL_FALLBACK] {
        match client.post(url).json(&body).send().await {
            Ok(resp) => {
                let status = resp.status();
                if status.is_success() {
                    return Ok(resp.json::<RefreshResponse>().await?);
                }
                // 400 invalid_grant = a dead/rotated refresh token: no point
                // trying the other host with the same token.
                if status == reqwest::StatusCode::BAD_REQUEST {
                    anyhow::bail!("refresh invalid_grant ({url})");
                }
                last_err = anyhow::anyhow!("refresh {status} ({url})");
            }
            Err(e) => last_err = anyhow::anyhow!("refresh transport {e} ({url})"),
        }
    }
    Err(last_err)
}

// ---- account identity ----------------------------------------------------

struct Identity {
    account_key: String,
    email: Option<String>,
    display_name: Option<String>,
}

fn account_from_profile(p: ProfileAccount) -> Option<Identity> {
    let account_key = p.uuid?;
    Some(Identity {
        account_key,
        email: p.email,
        display_name: p.display_name.or(p.full_name),
    })
}

fn label_for(cfg: &UsageConfig, entry: &VaultEntry) -> String {
    if let Some(l) = cfg.labels.get(&entry.account_key) {
        return l.clone();
    }
    // Email is the account identity the operator recognizes — prefer it over the
    // display name (which is often just a first name and ambiguous across
    // accounts). Config override still wins above.
    if let Some(e) = &entry.email {
        if !e.is_empty() {
            return e.clone();
        }
    }
    if let Some(d) = &entry.display_name {
        if !d.is_empty() {
            return d.clone();
        }
    }
    // Short key prefix as a last resort.
    entry.account_key.chars().take(8).collect()
}

// ---- the poller ----------------------------------------------------------

/// Background task: poll usage for every known account each interval, dedup by
/// account, broadcast to the fleet, and (Phase 2) suggest/perform failover.
pub async fn run_poller(state: AppState) {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_ACCOUNTS").as_deref() == Ok("1")) { return; }
    if !state.usage_config.enabled {
        tracing::info!("usage poller disabled (usage_config.enabled=false)");
        return;
    }
    let interval_secs = state.usage_config.usage_poll_interval_secs.max(10);
    let mut ticker = tokio::time::interval(Duration::from_secs(interval_secs));
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    // Cache access_token → identity so we don't call /profile every cycle for a
    // token we already resolved (identity is stable; the token rotates ~8h).
    let mut ident_cache: std::collections::HashMap<String, Identity> =
        std::collections::HashMap::new();
    // First tick fires immediately — poll right away so the panel populates.
    loop {
        ticker.tick().await;
        if let Err(e) = run_cycle(&state, &mut ident_cache).await {
            tracing::warn!("usage poll cycle error: {e}");
        }
    }
}

async fn run_cycle(
    state: &AppState,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
) -> anyhow::Result<()> {
    // 1. FRESH read of the active login + auto-capture into the vault.
    let active_key = capture_active(state, ident_cache).await;

    // 2. Poll usage for every known account, deduped by account_key.
    let keys: Vec<String> = {
        let vault = state.usage_vault.lock().await;
        vault.accounts.keys().cloned().collect()
    };

    let mut results: Vec<AccountUsage> = Vec::new();
    for key in keys {
        let is_active = active_key.as_deref() == Some(key.as_str());
        let usage = poll_one(state, &key, is_active, ident_cache).await;
        results.push(usage);
    }
    // Deterministic order: active first, then by label (shared with the instant
    // post-swap update so the ordering never jumps between the two).
    sort_accounts(&mut results);

    state.usage.store(std::sync::Arc::new(results.clone()));
    broadcast_usage_feed(state);

    // 3. Phase 2 — failover suggestion / auto-swap.
    maybe_swap(state, &results, active_key.as_deref()).await;

    Ok(())
}

/// Read the live credentials file fresh, resolve its account identity, and
/// upsert it into the vault (the active account always gets the freshest
/// tokens). Returns the active `account_key`, or None if no readable login.
async fn capture_active(
    state: &AppState,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
) -> Option<String> {
    let cfg = &state.usage_config;
    let creds = read_creds(&cfg.credential_path())?;
    let ident = resolve_identity(&state.usage_http, &creds.access_token, ident_cache).await?;
    let account_key = ident.account_key.clone();

    let mut vault = state.usage_vault.lock().await;
    let entry = vault
        .accounts
        .entry(account_key.clone())
        .or_insert_with(VaultEntry::default);
    entry.account_key = account_key.clone();
    entry.raw_oauth = creds.raw.clone();
    entry.expires_at_ms = creds.expires_at_ms;
    entry.refresh_token_expires_at_ms = creds.refresh_token_expires_at_ms;
    entry.subscription_type = creds.subscription_type.clone();
    entry.last_seen_active_ms = now_millis();
    if entry.email.is_none() {
        entry.email = ident.email.clone();
    }
    if entry.display_name.is_none() {
        entry.display_name = ident.display_name.clone();
    }
    vault.save_or_warn("poll cycle: active-account capture");
    Some(account_key)
}

/// Resolve an access token to a stable account identity, caching the result.
async fn resolve_identity(
    client: &reqwest::Client,
    access_token: &str,
    cache: &mut std::collections::HashMap<String, Identity>,
) -> Option<Identity> {
    if let Some(id) = cache.get(access_token) {
        return Some(Identity {
            account_key: id.account_key.clone(),
            email: id.email.clone(),
            display_name: id.display_name.clone(),
        });
    }
    let acct = fetch_profile(client, access_token).await.ok()?;
    let ident = account_from_profile(acct)?;
    cache.insert(
        access_token.to_string(),
        Identity {
            account_key: ident.account_key.clone(),
            email: ident.email.clone(),
            display_name: ident.display_name.clone(),
        },
    );
    Some(ident)
}

/// Poll usage for a single vaulted account. Uses the file token for the active
/// account (never refreshes it); refreshes inactive accounts when near expiry.
async fn poll_one(
    state: &AppState,
    account_key: &str,
    is_active: bool,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
) -> AccountUsage {
    let cfg = &state.usage_config;
    let client = &state.usage_http;

    // Snapshot the vault entry (label/last-known) without holding the lock over
    // the network calls.
    let (entry, mut token) = {
        let vault = state.usage_vault.lock().await;
        let entry = vault.accounts.get(account_key).cloned().unwrap_or_default();
        let token = entry.access_token();
        (entry, token)
    };
    let last_known = last_known_usage(state, account_key).await;

    // Decide which token to use.
    let mut needs_login = false;
    if is_active {
        // Active account: use the file's token directly (never refresh here).
        if let Some(creds) = read_creds(&cfg.credential_path()) {
            token = Some(creds.access_token);
        }
    } else {
        // Inactive: refresh if the cached access token is missing or near expiry.
        let near_expiry = entry.expires_at_ms <= now_millis() + cfg.refresh_margin_secs * 1000;
        if token.is_none() || near_expiry {
            // Belt-and-braces: re-read the live file and resolve its identity
            // RIGHT NOW — if this account just became the active login (operator
            // switched mid-cycle), never refresh it; use the file token.
            let live = read_creds(&cfg.credential_path());
            let live_key = match &live {
                Some(c) => resolve_identity(client, &c.access_token, ident_cache)
                    .await
                    .map(|i| i.account_key),
                None => None,
            };
            if live_key.as_deref() == Some(account_key) {
                token = live.map(|c| c.access_token);
            } else if let Some(rt) = entry.refresh_token() {
                match refresh_access(client, &rt).await {
                    Ok(r) => {
                        persist_refresh(state, account_key, &r).await;
                        token = Some(r.access_token);
                    }
                    Err(e) => {
                        tracing::debug!("refresh failed for {account_key}: {e}");
                        needs_login = true;
                    }
                }
            } else {
                needs_login = true;
            }
        }
    }

    let label = label_for(cfg, &entry);
    let email = entry.email.clone();
    let subscription_type = entry.subscription_type.clone();
    let auto_enabled = !entry.excluded_from_auto;

    if needs_login {
        return AccountUsage {
            account_key: account_key.to_string(),
            label,
            email,
            five_hour: last_known
                .as_ref()
                .map(|u| u.five_hour.clone())
                .unwrap_or_else(UsageWindow::empty),
            seven_day: last_known
                .as_ref()
                .map(|u| u.seven_day.clone())
                .unwrap_or_else(UsageWindow::empty),
            subscription_type,
            is_active,
            auto_enabled,
            updated_at_ms: entry.last_ok_ms,
            state: UsageState::NeedsLogin,
        };
    }

    let Some(token) = token else {
        return degraded(
            account_key,
            label,
            email,
            subscription_type,
            is_active,
            auto_enabled,
            &last_known,
        );
    };

    match fetch_usage(client, &token).await {
        Ok(u) => {
            let five = u
                .five_hour
                .map(|w| w.to_window())
                .unwrap_or_else(UsageWindow::empty);
            let seven = u
                .seven_day
                .map(|w| w.to_window())
                .unwrap_or_else(UsageWindow::empty);
            let now = now_millis();
            {
                let mut vault = state.usage_vault.lock().await;
                if let Some(e) = vault.accounts.get_mut(account_key) {
                    e.last_ok_ms = now;
                }
                vault.save_or_warn("poll cycle: per-account usage refresh");
            }
            AccountUsage {
                account_key: account_key.to_string(),
                label,
                email,
                five_hour: five,
                seven_day: seven,
                subscription_type,
                is_active,
                auto_enabled,
                updated_at_ms: now,
                state: UsageState::Fresh,
            }
        }
        Err(e) => {
            tracing::debug!("usage fetch failed for {account_key}: {e}");
            degraded(
                account_key,
                label,
                email,
                subscription_type,
                is_active,
                auto_enabled,
                &last_known,
            )
        }
    }
}

/// Apply a successful refresh to the vault: patch the account's stored
/// `raw_oauth` with the new access token, rotated refresh token, and new expiry,
/// then persist. Shared by the poller and `perform_swap`.
async fn persist_refresh(state: &AppState, account_key: &str, r: &RefreshResponse) {
    let mut vault = state.usage_vault.lock().await;
    if let Some(e) = vault.accounts.get_mut(account_key) {
        if let Some(obj) = e.raw_oauth.as_object_mut() {
            obj.insert(
                "accessToken".into(),
                serde_json::Value::String(r.access_token.clone()),
            );
            if let Some(new_rt) = &r.refresh_token {
                obj.insert(
                    "refreshToken".into(),
                    serde_json::Value::String(new_rt.clone()),
                );
            }
            if let Some(exp) = r.expires_in {
                let new_exp = now_millis() + exp * 1000;
                obj.insert(
                    "expiresAt".into(),
                    serde_json::Value::Number(new_exp.into()),
                );
                e.expires_at_ms = new_exp;
            }
        }
    }
    vault.save_or_warn("manual swap");
}

#[allow(clippy::too_many_arguments)]
fn degraded(
    account_key: &str,
    label: String,
    email: Option<String>,
    subscription_type: String,
    is_active: bool,
    auto_enabled: bool,
    last_known: &Option<AccountUsage>,
) -> AccountUsage {
    AccountUsage {
        account_key: account_key.to_string(),
        label,
        email,
        five_hour: last_known
            .as_ref()
            .map(|u| u.five_hour.clone())
            .unwrap_or_else(UsageWindow::empty),
        seven_day: last_known
            .as_ref()
            .map(|u| u.seven_day.clone())
            .unwrap_or_else(UsageWindow::empty),
        subscription_type,
        is_active,
        auto_enabled,
        updated_at_ms: last_known.as_ref().map(|u| u.updated_at_ms).unwrap_or(0),
        state: UsageState::Stale,
    }
}

async fn last_known_usage(state: &AppState, account_key: &str) -> Option<AccountUsage> {
    state
        .usage
        .load()
        .iter()
        .find(|u| u.account_key == account_key)
        .cloned()
}

// ---- broadcast -----------------------------------------------------------

/// Push the current usage snapshot to EVERY connected pane (the term renders it
/// only in the controller window). Modeled on `bus::broadcast_global_feed`:
/// synchronous, non-blocking `try_send`, per-pane errors ignored.
/// Set the auto-swap toggle **and** write it down, for every caller.
///
/// There are two ways an operator flips failover: `POST /usage/autoswap`, and tapping
/// AUTO/MANUAL in the term's ACCOUNTS panel — which arrives as a `SetAutoSwap` WS frame.
/// PR #435 taught the HTTP route to persist and left the WS handler setting the atomic
/// alone, so the path with an actual button on it was still the unpersisted one: the
/// operator taps AUTO, the panel lights up, and the next broker restart silently reverts
/// it. That is the same bug #435 set out to remove, surviving in the half nobody tested.
///
/// Both callers now come through here, so a third one cannot reintroduce the split by
/// forgetting a line. Returns `(persisted, error)` — a failed write is REPORTED, never
/// swallowed, because "on until the next restart" and "on" are different promises. The
/// toggle takes effect either way; a read-only config dir degrades to the old behaviour
/// rather than refusing the operator outright.
pub fn apply_autoswap(state: &AppState, enabled: bool) -> (bool, Option<String>) {
    state.usage_autoswap.store(enabled, Ordering::Relaxed);
    match UsageConfig::persist_autoswap(enabled) {
        Ok(path) => {
            tracing::info!(enabled, path = %path.display(), "usage autoswap persisted");
            (true, None)
        }
        Err(e) => {
            tracing::warn!(
                enabled,
                error = %e,
                "usage autoswap set at runtime but NOT persisted — it will revert on restart"
            );
            (false, Some(e.to_string()))
        }
    }
}

pub fn broadcast_usage_feed(state: &AppState) {
    let accounts = (*state.usage.load_full()).clone();
    let autoswap = state.usage_autoswap.load(Ordering::Relaxed);
    let feed = crate::registry::ServerToTerm::UsageFeed { accounts, autoswap };
    for pane in state.registry.iter() {
        let _ = pane.try_send(feed.clone());
    }
}

// ---- Phase 2: failover ---------------------------------------------------

fn max_util_over_windows(u: &AccountUsage, windows: &[String]) -> f64 {
    let mut m = 0.0f64;
    for w in windows {
        let v = match w.as_str() {
            "five_hour" => u.five_hour.utilization,
            "seven_day" => u.seven_day.utilization,
            _ => 0.0,
        };
        if v > m {
            m = v;
        }
    }
    m
}

/// Pick the auto-swap target for the current snapshot, or `None` for "no swap".
/// Eligible = not the active account, measured THIS cycle (`UsageState::Fresh`),
/// and not operator-DISABLED (`auto_enabled`). A Stale / Error / NeedsLogin
/// account is never a target: its numbers are last-known at best, and right
/// after a broker restart an unmeasured account carries an EMPTY window whose
/// 0% weekly would otherwise read as "freshly reset" (on 2026-09-26 10:16 that
/// primed the fleet onto an account at 90% weekly; escalation
/// tick1006:autoswap-primes-unmeasured). The caller also drops every account
/// that cannot refresh its own token (see `auto_swap_candidates`). Two
/// priorities:
///
/// 1. **PRIME a freshly-reset account.** If any eligible account has its WEEKLY
///    (7d) window at 0%, swap to it IMMEDIATELY — even while the active account
///    is well under the threshold. A Max weekly window starts ticking from the
///    first use after a reset (not from the reset instant), so touching a 0%
///    account as soon as its cap resets starts its clock while it holds a full
///    weekly allowance (and staggers the fleet's reset times). Among several,
///    the one with the most 5h headroom wins.
/// 2. **RELIEVE the active account.** Otherwise, only when the active account is
///    at/over the threshold, pick the MOST-EMPTY eligible account still below
///    the threshold (lowest max utilization = most % free). As accounts fill
///    past the threshold they drop out, so successive swaps work up from
///    most-empty to least-empty automatically. A DEAD active login (NeedsLogin)
///    is relieved whatever its last-known utilization, and if every eligible
///    account is at/over the threshold the most-empty one below 100% is taken,
///    because any live login beats a dead one.
///
/// **5-hour headroom outranks weekly headroom** (escalation
/// tick2252:failover-picked-89pct-account). "Most empty" is the MAX of the 5h
/// and weekly utilizations, so an account at 0% 5h / 82% weekly scores 82 and
/// loses to any account whose 5h is anywhere below 82, however close to the cap.
/// On 2026-09-28 12:37Z the fleet was moved onto account07@example.com (78% 5h
/// / 63% weekly at 12:29, 89% 5h five minutes after the swap) instead of
/// account06@example.com (0% 5h / 82% weekly), and the 900 s cooldown then held it
/// there at 89-94% for 18 minutes. So in BOTH priorities a candidate whose 5h
/// window is within [`FIVE_HOUR_HEADROOM_MARGIN_PCT`] of the threshold is chosen
/// only when no candidate with real 5h headroom exists; among candidates on the
/// same side of that line the old ordering (weekly headroom included) stands.
/// When every candidate is near its 5h cap, the relieve still happens (the
/// pre-fix behaviour): the active account is already at/over the threshold, and
/// a candidate below it has strictly more runway than staying put.
///
/// Across BOTH priorities, an account whose email is in `prefer_last_emails` is
/// deprioritised: it is compared as a primary sort key so a non-preferred-last
/// account always wins when one is eligible, and such an account is picked only
/// as a last resort (see `UsageConfig::prefer_last_emails`). The 5h-headroom
/// test is the next key, so it orders accounts within each of those two groups.
fn select_swap_target<'a>(
    results: &'a [AccountUsage],
    active_key: &str,
    threshold: f64,
    windows: &[String],
    prefer_last_emails: &[String],
) -> Option<&'a AccountUsage> {
    let eligible = |u: &&AccountUsage| {
        u.account_key != active_key && u.state == UsageState::Fresh && u.auto_enabled
    };

    // 1. Prime any freshly-reset (0% weekly) account, regardless of the active
    //    account's utilization. Non-prefer-last accounts win over prefer-last
    //    ones; within a tier, most 5h headroom wins. A 0%-weekly account whose
    //    5h window is near the cap is not primed while the active account is
    //    healthy (it would be swapped straight off again); it can still be a
    //    relieve target below.
    if let Some(t) = results
        .iter()
        .filter(eligible)
        .filter(|u| u.seven_day.utilization <= 0.0)
        .filter(|u| !near_five_hour_cap(u, threshold))
        .min_by(|a, b| {
            is_prefer_last(a, prefer_last_emails)
                .cmp(&is_prefer_last(b, prefer_last_emails))
                .then_with(|| {
                    a.five_hour
                        .utilization
                        .partial_cmp(&b.five_hour.utilization)
                        .unwrap_or(std::cmp::Ordering::Equal)
                })
        })
    {
        return Some(t);
    }

    // 2. Relieve the active account when it is at/over the threshold, OR when its
    //    login is dead (NeedsLogin). A revoked active account keeps its last-known
    //    utilization, so the threshold test alone never fires: on 2026-09-25 the
    //    active login was revoked at 45% and the whole fleet sat on it for 16 h
    //    while two fresh reserves were available (escalation panel7c9e:K0).
    let active = results.iter().find(|u| u.account_key == active_key);
    let active_dead = active.is_some_and(|a| a.state == UsageState::NeedsLogin);
    let active_util = active
        .map(|a| max_util_over_windows(a, windows))
        .unwrap_or(0.0);
    if !active_dead && active_util < threshold {
        return None;
    }
    let below = pick_most_empty(
        results,
        &eligible,
        windows,
        prefer_last_emails,
        threshold,
        threshold,
    );
    if below.is_some() || !active_dead {
        return below;
    }
    // Dead active login and every eligible reserve is at/over the threshold: any
    // live login beats a dead one (operator 2026-09-24: include accounts even if
    // they are over 90%). Only a fully capped (100%) reserve is skipped.
    pick_most_empty(
        results,
        &eligible,
        windows,
        prefer_last_emails,
        100.0,
        threshold,
    )
}

/// How far below the swap threshold a candidate's 5-HOUR utilization must be
/// for it to count as having real 5h headroom (percentage points). With the
/// default 90% threshold, a candidate at 75% or more is "near its 5h cap".
///
/// Sized from the 2026-09-28 burn: the fleet moved an active account's 5h
/// window by roughly 0.4-0.65 points a minute (account_org.aus 76% -> 85% -> 90%
/// from 12:15Z to 12:37Z; account_beta 89% -> 94% from 12:42Z to 12:54Z), about
/// 6-10 points across one 900 s swap cooldown. A 15-point
/// margin keeps a new target below the threshold for the whole cooldown with
/// room to spare, so the fleet can move again when the cooldown ends rather
/// than sitting on a capped account.
const FIVE_HOUR_HEADROOM_MARGIN_PCT: f64 = 15.0;

/// Whether `u`'s 5h window is at, over or within
/// [`FIVE_HOUR_HEADROOM_MARGIN_PCT`] of `threshold`.
fn near_five_hour_cap(u: &AccountUsage, threshold: f64) -> bool {
    u.five_hour.utilization >= threshold - FIVE_HOUR_HEADROOM_MARGIN_PCT
}

/// The most-empty account among `results` that passes `eligible` and sits below
/// `ceiling`. Sort keys, in order: non-prefer-last before prefer-last; an
/// account with real 5h headroom (see [`near_five_hour_cap`], judged against
/// `threshold`) before one near its 5h cap; then the lowest max utilization.
fn pick_most_empty<'a>(
    results: &'a [AccountUsage],
    eligible: &dyn Fn(&&AccountUsage) -> bool,
    windows: &[String],
    prefer_last_emails: &[String],
    ceiling: f64,
    threshold: f64,
) -> Option<&'a AccountUsage> {
    results
        .iter()
        .filter(|u| eligible(u))
        .filter(|u| max_util_over_windows(u, windows) < ceiling)
        .min_by(|a, b| {
            is_prefer_last(a, prefer_last_emails)
                .cmp(&is_prefer_last(b, prefer_last_emails))
                .then_with(|| {
                    near_five_hour_cap(a, threshold).cmp(&near_five_hour_cap(b, threshold))
                })
                .then_with(|| {
                    max_util_over_windows(a, windows)
                        .partial_cmp(&max_util_over_windows(b, windows))
                        .unwrap_or(std::cmp::Ordering::Equal)
                })
        })
}

/// Whether `u`'s email is in the operator's "use last" list (case-insensitive).
/// Such an account is only chosen as a swap target when no other eligible
/// account is available.
fn is_prefer_last(u: &AccountUsage, prefer_last_emails: &[String]) -> bool {
    u.email
        .as_deref()
        .is_some_and(|e| prefer_last_emails.iter().any(|p| p.eq_ignore_ascii_case(e)))
}

/// The accounts automatic failover may move the fleet onto: the active account
/// (so the relieve check can read its utilization) plus every account whose
/// vault entry holds a refresh token.
///
/// An account without one — an access token lent by another host through
/// `sync-claude-accounts` — works only until that token expires, and the broker
/// cannot renew it. On 2026-09-25 auto-failover moved the whole fleet onto such
/// an account; its token then expired and every pane sat on 401 for 17 h
/// (escalation panel222b:K0). A manual `/usage/swap` still reaches any account.
fn auto_swap_candidates(
    results: &[AccountUsage],
    active_key: &str,
    refresh_capable: &std::collections::HashSet<String>,
) -> Vec<AccountUsage> {
    results
        .iter()
        .filter(|u| u.account_key == active_key || refresh_capable.contains(&u.account_key))
        .cloned()
        .collect()
}

/// The vault accounts holding a non-empty refresh token.
fn refresh_capable_keys(
    accounts: &BTreeMap<String, VaultEntry>,
) -> std::collections::HashSet<String> {
    accounts
        .iter()
        .filter(|(_, e)| e.refresh_token().is_some_and(|t| !t.is_empty()))
        .map(|(k, _)| k.clone())
        .collect()
}

/// Evaluate the failover trigger. In manual mode we only surface a suggestion
/// (via the log); in auto mode we perform the swap (cooldown-gated).
async fn maybe_swap(state: &AppState, results: &[AccountUsage], active_key: Option<&str>) {
    let cfg = &state.usage_config;
    let Some(active_key) = active_key else { return };
    let refresh_capable = {
        let vault = state.usage_vault.lock().await;
        refresh_capable_keys(&vault.accounts)
    };
    let candidates = auto_swap_candidates(results, active_key, &refresh_capable);
    let Some(target) = select_swap_target(
        &candidates,
        active_key,
        cfg.swap_threshold_pct,
        &cfg.swap_windows,
        &cfg.prefer_last_emails,
    ) else {
        return;
    };
    let target_key = target.account_key.clone();
    let target_label = target.label.clone();
    let priming = target.seven_day.utilization <= 0.0;

    if !state.usage_autoswap.load(Ordering::Relaxed) {
        tracing::info!(
            "manual mode — swap to {} suggested ({})",
            target_label,
            if priming {
                "prime 0% weekly"
            } else {
                "relieve active"
            }
        );
        return;
    }

    // Cooldown gate (anti-thrash). Now persisted, so it survives a restart.
    let now = now_millis();
    let last = state.usage_last_swap_ms.load(Ordering::Relaxed);
    if cooldown_blocks(last, now, cfg.swap_cooldown_secs) {
        return;
    }
    match perform_swap(state, &target_key).await {
        Ok(()) => tracing::info!(
            "auto-swapped active account → {} ({})",
            target_key,
            if priming {
                "prime 0% weekly"
            } else {
                "relieve active"
            }
        ),
        Err(e) => tracing::warn!("auto-swap failed: {e}"),
    }
}

/// Is the anti-thrash cooldown currently blocking a swap?
///
/// This was an inline expression until the timestamp became persistent. Persisting it
/// introduced two states that could not previously exist, and both of them fail toward
/// BLOCKING a legitimate swap — the dangerous direction — so each is handled explicitly
/// rather than falling out of the arithmetic:
///
/// * **A stamp older than the window is simply EXPIRED.** That is the natural reading and
///   it already fell out of `elapsed < window`, but it is now load-bearing: after a long
///   shutdown the broker reads a timestamp from days ago, and it must not refuse to swap.
///   Enforcing a cooldown across a restart is the fix; enforcing it forever is a new bug.
///
/// * **A stamp in the FUTURE does not block.** `now - last` goes negative and compares
///   less-than, so the naive expression would block — potentially for as long as the skew
///   lasts. This happens when the clock is set back (NTP correction, a VM restored from a
///   snapshot) or when `usage-accounts.json` is copied between boxes. Refusing every swap
///   until wall-clock catches up would be a silent, self-inflicted outage of failover, so
///   a future stamp is treated as no cooldown and reported.
///
/// `cooldown_secs <= 0` disables the gate outright, and the multiply saturates so a
/// nonsense config cannot wrap into a negative window.
pub fn cooldown_blocks(last_swap_ms: i64, now_ms: i64, cooldown_secs: i64) -> bool {
    let elapsed = now_ms.saturating_sub(last_swap_ms);
    if last_swap_ms > 0 && cooldown_secs > 0 && elapsed < 0 {
        tracing::warn!(
            last_swap_ms,
            now_ms,
            "last swap is stamped in the FUTURE — clock moved back, or the vault came from \
             another host. Treating the cooldown as expired rather than blocking failover."
        );
    }
    cooldown_remaining_ms(last_swap_ms, now_ms, cooldown_secs) > 0
}

/// How much of the cooldown is left, in ms. `0` means nothing is blocking.
///
/// `cooldown_blocks` is defined as `remaining > 0`, so the number the ACCOUNTS panel shows
/// and the decision the poller makes are the SAME computation. Two expressions of one rule
/// is how a UI comes to read "0s remaining" while the gate still refuses — and that
/// divergence would be invisible, because nothing compares them.
///
/// Pure: no logging, because `GET /usage` calls this on every poll and a warning on that
/// path would be emitted continuously for as long as a clock skew lasted.
pub fn cooldown_remaining_ms(last_swap_ms: i64, now_ms: i64, cooldown_secs: i64) -> i64 {
    if last_swap_ms <= 0 || cooldown_secs <= 0 {
        return 0;
    }
    let elapsed = now_ms.saturating_sub(last_swap_ms);
    if elapsed < 0 {
        return 0; // a stamp from the future: see cooldown_blocks
    }
    let window = cooldown_secs.saturating_mul(1000);
    if elapsed < window {
        window - elapsed
    } else {
        0
    }
}

/// Stamp the anti-thrash cooldown, in memory AND on disk.
///
/// The in-memory store alone is what made the cooldown forgettable: every restart seeded
/// it to 0, so a broker that had just swapped came back believing it never had, and would
/// swap again immediately — precisely the thrash the window exists to prevent, on the one
/// occasion the box is least stable.
async fn record_swap_now(state: &AppState) {
    let now = now_millis();
    state.usage_last_swap_ms.store(now, Ordering::Relaxed);
    let mut vault = state.usage_vault.lock().await;
    vault.last_swap_ms = now;
    vault.save_or_warn("account swap: anti-thrash cooldown timestamp");
}

/// Swap the live credentials file to `target_key`'s account, under Claude's own
/// mkdir-lock, so every running session moves to it at its next turn. Callable
/// from the poller (auto) and the route/WS handlers (manual).
pub async fn perform_swap(state: &AppState, target_key: &str) -> anyhow::Result<()> {
    let cfg = &state.usage_config;
    let client = &state.usage_http;

    // 1. Make sure the target has a fresh access token (it's inactive → safe to
    //    refresh). We refresh outside the lock to keep the lock window tiny.
    {
        let entry = {
            let vault = state.usage_vault.lock().await;
            vault.accounts.get(target_key).cloned()
        };
        let Some(entry) = entry else {
            anyhow::bail!("unknown target account {target_key}");
        };
        let near_expiry = entry.expires_at_ms <= now_millis() + cfg.refresh_margin_secs * 1000;
        if near_expiry {
            let Some(rt) = entry.refresh_token() else {
                anyhow::bail!("target {target_key} has no refresh token — needs login");
            };
            let r = refresh_access(client, &rt).await?;
            persist_refresh(state, target_key, &r).await;
        }
    }

    // 2. Under Claude's mkdir-lock: capture the outgoing account fresh, then
    //    atomically write the target's credentials.
    let creds_path = cfg.credential_path();
    let config_dir = claude_config_dir();
    let target_oauth = {
        let vault = state.usage_vault.lock().await;
        vault
            .accounts
            .get(target_key)
            .map(|e| e.raw_oauth.clone())
            .ok_or_else(|| anyhow::anyhow!("target vanished from vault"))?
    };

    let lock = ClaudeLock::acquire(&config_dir)?;

    // Capture the outgoing active account's freshest tokens into the vault
    // BEFORE overwriting (so we never lose its rotated refresh token).
    if let Some(outgoing) = read_creds(&creds_path) {
        // We can only key it if we already know its identity; if not, we still
        // keep the previous vault entry for it (captured while it was active).
        let mut ident_cache = std::collections::HashMap::new();
        if let Some(ident) =
            resolve_identity(client, &outgoing.access_token, &mut ident_cache).await
        {
            let mut vault = state.usage_vault.lock().await;
            let e = vault
                .accounts
                .entry(ident.account_key.clone())
                .or_insert_with(VaultEntry::default);
            e.account_key = ident.account_key.clone();
            e.raw_oauth = outgoing.raw.clone();
            e.expires_at_ms = outgoing.expires_at_ms;
            e.refresh_token_expires_at_ms = outgoing.refresh_token_expires_at_ms;
            e.subscription_type = outgoing.subscription_type.clone();
            vault.save_or_warn("account swap");
        }
    }

    // Write the target credentials atomically at 0600.
    let new_file = serde_json::json!({ "claudeAiOauth": target_oauth });
    write_creds_atomic(&creds_path, &new_file)?;
    drop(lock);

    record_swap_now(state).await;
    // IMMEDIATE feedback: flip `is_active` on the current snapshot + rebroadcast
    // so the panel's "active" tag jumps to the new account (and its ACTIVATE
    // button disappears) right away, instead of looking dead until the next
    // usage poll (up to `usage_poll_interval_secs` later — the "clicking does
    // nothing" symptom). The next poll re-derives everything from the live file
    // and confirms.
    mark_active_now(state, target_key);
    tracing::info!("swapped credentials → account {target_key}");
    Ok(())
}

/// Flip `is_active` on the current usage snapshot to `active_key`, re-sort the
/// SAME way the poll does (active first, then by label), and rebroadcast — so the
/// just-activated account jumps to the top immediately instead of staying wherever
/// it was until the next poll (which looked "weird": active account at the bottom).
fn mark_active_now(state: &AppState, active_key: &str) {
    let mut v = (*state.usage.load_full()).clone();
    for a in v.iter_mut() {
        a.is_active = a.account_key == active_key;
    }
    sort_accounts(&mut v);
    state.usage.store(std::sync::Arc::new(v));
    broadcast_usage_feed(state);
}

/// Set an account's auto-swap eligibility (the ENABLED/DISABLED toggle): persist
/// `excluded_from_auto` in the vault, then flip `auto_enabled` on the current
/// snapshot + rebroadcast so the pill updates instantly (ahead of the next poll).
pub async fn set_account_auto(state: &AppState, account_key: &str, enabled: bool) {
    {
        let mut vault = state.usage_vault.lock().await;
        match vault.accounts.get_mut(account_key) {
            Some(e) => e.excluded_from_auto = !enabled,
            // Without this, an unknown key would persist an unchanged vault, rebroadcast, and
            // look exactly like success: the panel shows the new state and the next poll
            // silently undoes it.
            None => tracing::warn!(
                account_key,
                "set_account_auto: no such account in the vault — nothing was changed"
            ),
        }
        vault.save_or_warn("ACCOUNTS panel: per-account ENABLED/DISABLED toggle");
    }
    let mut v = (*state.usage.load_full()).clone();
    for a in v.iter_mut() {
        if a.account_key == account_key {
            a.auto_enabled = enabled;
        }
    }
    state.usage.store(std::sync::Arc::new(v));
    broadcast_usage_feed(state);
}

/// The canonical account ordering: active first, then alphabetical by label.
/// Shared by the poll cycle and `mark_active_now` so the list order never jumps
/// between an instant swap update and the next full poll.
fn sort_accounts(v: &mut [AccountUsage]) {
    v.sort_by(|a, b| {
        b.is_active
            .cmp(&a.is_active)
            .then_with(|| a.label.cmp(&b.label))
    });
}

fn write_creds_atomic(path: &std::path::Path, value: &serde_json::Value) -> anyhow::Result<()> {
    // `with_extension` yields a sibling tmp file in the same directory, so the
    // rename is atomic on the same filesystem.
    let tmp = path.with_extension("json.nostromo.tmp");
    let json = serde_json::to_string(value)?;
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
    std::fs::rename(&tmp, path)?;
    Ok(())
}

/// A cooperating replica of Claude Code's `proper-lockfile` mutex: an atomic
/// `mkdir` of `${configDir}.lock`. `flock` would NOT interlock with Claude's
/// refresh (orthogonal lock domains), so we must use the same mkdir directory.
struct ClaudeLock {
    path: PathBuf,
}

impl ClaudeLock {
    fn acquire(config_dir: &std::path::Path) -> anyhow::Result<Self> {
        // proper-lockfile uses `${realpath(configDir)}.lock`.
        let canon = std::fs::canonicalize(config_dir).unwrap_or_else(|_| config_dir.to_path_buf());
        let mut s = canon.into_os_string();
        s.push(".lock");
        let path = PathBuf::from(s);
        for attempt in 0..LOCK_MAX_TRIES {
            match std::fs::create_dir(&path) {
                Ok(()) => return Ok(Self { path }),
                Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                    // Steal a stale lock (older than LOCK_STALE_MS).
                    if let Ok(md) = std::fs::metadata(&path) {
                        if let Ok(modified) = md.modified() {
                            if let Ok(age) = modified.elapsed() {
                                if age.as_millis() as i64 > LOCK_STALE_MS {
                                    let _ = std::fs::remove_dir(&path);
                                    continue;
                                }
                            }
                        }
                    }
                    // Back off (1s + attempt jitter) and retry.
                    std::thread::sleep(Duration::from_millis(300 + 200 * attempt as u64));
                }
                Err(e) => return Err(e.into()),
            }
        }
        anyhow::bail!("could not acquire claude credential lock at {:?}", path)
    }
}

impl Drop for ClaudeLock {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir(&self.path);
    }
}

// ---- tests ---------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    const USAGE_SAMPLE: &str = include_str!("../tests/fixtures/oauth_usage.sample.json");
    const PROFILE_SAMPLE: &str = include_str!("../tests/fixtures/oauth_profile.sample.json");

    #[test]
    fn parses_synthetic_usage_response() {
        let u: UsageResponse = serde_json::from_str(USAGE_SAMPLE).expect("deserialize usage");
        let five = u.five_hour.expect("five_hour present").to_window();
        // utilization is a percent (0..100), resets_at parses to epoch ms.
        assert!(five.utilization >= 0.0 && five.utilization <= 100.0);
        assert!(five.resets_at_ms.is_some());
        let seven = u.seven_day.expect("seven_day present").to_window();
        assert!(seven.resets_at_ms.is_some());
    }

    #[test]
    fn parses_synthetic_profile_response() {
        let p: ProfileResponse = serde_json::from_str(PROFILE_SAMPLE).expect("deserialize profile");
        let acct = account_from_profile(p.account.expect("account")).expect("identity");
        assert!(!acct.account_key.is_empty(), "account_key = uuid");
    }

    #[test]
    fn parses_rfc3339_with_micros_and_offset() {
        let ms = parse_rfc3339_ms("2026-08-19T12:19:59.694650+00:00").expect("parse");
        assert!(ms > 1_700_000_000_000, "epoch ms in the right ballpark");
    }

    #[test]
    fn account_usage_never_serializes_a_token() {
        // The outward shape must NEVER contain access/refresh tokens.
        let u = AccountUsage {
            account_key: "acc-uuid".into(),
            label: "primary".into(),
            email: Some("x@example.com".into()),
            five_hour: UsageWindow {
                utilization: 10.0,
                resets_at_ms: Some(1_787_000_000_000),
            },
            seven_day: UsageWindow::empty(),
            subscription_type: "max".into(),
            is_active: true,
            auto_enabled: true,
            updated_at_ms: 1_787_000_000_000,
            state: UsageState::Fresh,
        };
        let s = serde_json::to_string(&u).unwrap();
        assert!(!s.contains("accessToken") && !s.contains("access_token"));
        assert!(!s.contains("refreshToken") && !s.contains("refresh_token"));
        assert!(!s.contains("sk-ant"));
    }

    #[test]
    fn vault_entry_reads_tokens_from_raw_oauth() {
        let mut e = VaultEntry::default();
        e.raw_oauth = serde_json::json!({
            "accessToken": "synthetic-account-access",
            "refreshToken": "synthetic-account-refresh",
        });
        assert_eq!(e.access_token().as_deref(), Some("synthetic-account-access"));
        assert_eq!(e.refresh_token().as_deref(), Some("synthetic-account-refresh"));
    }

    #[test]
    fn label_prefers_config_override_then_email_then_display() {
        let mut cfg = UsageConfig::default();
        let mut e = VaultEntry {
            account_key: concat!("abcdef12", "34567890").into(),
            display_name: Some("Reviewer".into()),
            email: Some("reviewer@example.com".into()),
            ..Default::default()
        };
        // Email wins over the display name by default.
        assert_eq!(label_for(&cfg, &e), "reviewer@example.com");
        // Config override still wins above email.
        cfg.labels
            .insert(concat!("abcdef12", "34567890").into(), "primary".into());
        assert_eq!(label_for(&cfg, &e), "primary");
        cfg.labels.clear();
        // No email → fall back to the display name.
        e.email = None;
        assert_eq!(label_for(&cfg, &e), "Reviewer");
        // Neither → short key prefix.
        e.display_name = None;
        assert_eq!(label_for(&cfg, &e), "abcdef12");
    }

    fn mk_usage(key: &str, active: bool) -> AccountUsage {
        AccountUsage {
            account_key: key.into(),
            label: key.into(),
            email: None,
            five_hour: UsageWindow::empty(),
            seven_day: UsageWindow::empty(),
            subscription_type: "max".into(),
            is_active: active,
            auto_enabled: true,
            updated_at_ms: 0,
            state: UsageState::Fresh,
        }
    }

    #[tokio::test]
    async fn mark_active_now_moves_the_flag_to_exactly_one_account() {
        let state = crate::state::AppState::for_test();
        state.usage.store(std::sync::Arc::new(vec![
            mk_usage("a", true),
            mk_usage("b", false),
            mk_usage("c", false),
        ]));
        // Swap makes "b" active — the old active "a" must drop the flag, and
        // exactly one account ends up active (the UI's "active" tag + which row
        // shows an ACTIVATE button both derive from this).
        mark_active_now(&state, "b");
        let v = state.usage.load_full();
        // Exactly one active, and it is sorted to the TOP (the just-activated
        // account jumps to the front, not left wherever it was).
        assert_eq!(v.iter().filter(|x| x.is_active).count(), 1);
        assert!(v[0].is_active, "active account is first");
        assert_eq!(v[0].account_key, "b");
        assert!(!v[1].is_active && !v[2].is_active);
    }

    // (key, 5h%, 7d%, active, state, auto_enabled)
    fn mk_acct(
        k: &str,
        five: f64,
        seven: f64,
        active: bool,
        st: UsageState,
        auto: bool,
    ) -> AccountUsage {
        AccountUsage {
            account_key: k.into(),
            label: k.into(),
            email: None,
            five_hour: UsageWindow {
                utilization: five,
                resets_at_ms: None,
            },
            seven_day: UsageWindow {
                utilization: seven,
                resets_at_ms: None,
            },
            subscription_type: "max".into(),
            is_active: active,
            auto_enabled: auto,
            updated_at_ms: 0,
            state: st,
        }
    }

    #[test]
    fn auto_failover_skips_accounts_without_a_refresh_token() {
        // panel222b:K0: a borrowed account (access token only) must never be an
        // automatic target, even when it is the most empty or freshly reset.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let own = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": "r"}),
            ..Default::default()
        };
        let lent = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a"}),
            ..Default::default()
        };
        let blank = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": ""}),
            ..Default::default()
        };
        let mut vault = BTreeMap::new();
        vault.insert("active".to_string(), own.clone());
        vault.insert("own".to_string(), own);
        vault.insert("lent".to_string(), lent);
        vault.insert("blank".to_string(), blank);
        let rc = refresh_capable_keys(&vault);
        assert!(rc.contains("own") && rc.contains("active"));
        assert!(!rc.contains("lent") && !rc.contains("blank"));

        let results = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("lent", 0.0, 0.0, false, UsageState::Fresh, true),
            mk_acct("blank", 1.0, 1.0, false, UsageState::Fresh, true),
            mk_acct("own", 40.0, 40.0, false, UsageState::Fresh, true),
        ];
        // Unfiltered, the borrowed 0%-weekly account wins (the 09-25 failure).
        let raw = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(raw.account_key, "lent");
        let c = auto_swap_candidates(&results, "active", &rc);
        let t = select_swap_target(&c, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "own");

        // With only borrowed reserves there is no automatic target at all.
        let only = vec![results[0].clone(), results[1].clone(), results[2].clone()];
        let c2 = auto_swap_candidates(&only, "active", &rc);
        assert!(select_swap_target(&c2, "active", 90.0, &w, &[]).is_none());
    }

    #[test]
    fn auto_failover_never_primes_an_unmeasured_or_stale_account() {
        // tick1006:autoswap-primes-unmeasured: right after a broker restart an
        // account whose first fetch failed is Stale with an EMPTY window (0%
        // weekly). It must not read as "freshly reset", and a Stale account
        // must not be a relieve target either.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("unmeasured", 0.0, 0.0, false, UsageState::Stale, true),
        ];
        assert!(select_swap_target(&results, "active", 90.0, &w, &[]).is_none());

        let hot = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("unmeasured", 0.0, 0.0, false, UsageState::Stale, true),
            mk_acct("measured", 60.0, 60.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&hot, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "measured");
    }

    #[test]
    fn auto_failover_skips_an_account_whose_last_call_errored() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("errored", 5.0, 0.0, false, UsageState::Error, true),
            mk_acct("ok", 50.0, 50.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "ok");
    }

    #[test]
    fn relieve_picks_lowest_util_skipping_capped_needslogin_disabled() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("b", 60.0, 60.0, false, UsageState::Fresh, true),
            mk_acct("c", 20.0, 20.0, false, UsageState::Fresh, true),
            mk_acct("dead", 5.0, 5.0, false, UsageState::NeedsLogin, true),
            // Lowest util but DISABLED — must be skipped.
            mk_acct("excluded", 1.0, 1.0, false, UsageState::Fresh, false),
        ];
        // No 0%-weekly account, active over threshold → relieve to the
        // most-empty eligible = "c" (20%), never the NeedsLogin/DISABLED ones.
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "c");
    }

    #[test]
    fn dead_active_below_threshold_is_relieved() {
        // The 2026-09-25 outage shape: the active login was revoked (NeedsLogin)
        // at 45%, two fresh reserves were available, and the old code returned
        // None for 16 h because 45 < 90 (escalation panel7c9e:K0).
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 45.0, 65.0, true, UsageState::NeedsLogin, true),
            mk_acct("account_beta", 0.0, 60.0, false, UsageState::Fresh, true),
            mk_acct("account_delta", 1.0, 66.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "account_beta");
    }

    #[test]
    fn dead_active_takes_a_reserve_over_threshold_but_not_a_capped_one() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 10.0, 20.0, true, UsageState::NeedsLogin, true),
            mk_acct("capped", 100.0, 100.0, false, UsageState::Fresh, true),
            mk_acct("high", 20.0, 93.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "high");
    }

    #[test]
    fn dead_active_with_no_live_reserve_does_not_swap() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 10.0, 20.0, true, UsageState::NeedsLogin, true),
            mk_acct("dead2", 5.0, 5.0, false, UsageState::NeedsLogin, true),
            mk_acct("capped", 100.0, 100.0, false, UsageState::Fresh, true),
            mk_acct("off", 1.0, 1.0, false, UsageState::Fresh, false),
        ];
        assert!(select_swap_target(&results, "active", 90.0, &w, &[]).is_none());
    }

    #[test]
    fn healthy_active_never_falls_back_to_an_over_threshold_reserve() {
        // The over-threshold fallback is for a DEAD active only: a live active
        // over the threshold with every reserve also over it stays put.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("high", 20.0, 93.0, false, UsageState::Fresh, true),
        ];
        assert!(select_swap_target(&results, "active", 90.0, &w, &[]).is_none());
    }

    #[test]
    fn no_swap_when_active_healthy_and_no_fresh_weekly() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("b", 20.0, 25.0, false, UsageState::Fresh, true),
        ];
        // Active well under threshold and no 0%-weekly account → no swap.
        assert!(select_swap_target(&results, "active", 90.0, &w, &[]).is_none());
    }

    #[test]
    fn primes_zero_weekly_account_even_when_active_is_healthy() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            // Freshly reset (7d = 0%) — must be primed immediately even though
            // the active account is healthy.
            mk_acct("fresh", 5.0, 0.0, false, UsageState::Fresh, true),
            mk_acct("other", 10.0, 10.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "fresh", "0%-weekly account is primed first");
    }

    #[test]
    fn prime_respects_eligibility_and_5h_tiebreak() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 10.0, 10.0, true, UsageState::Fresh, true),
            // 0%-weekly but DISABLED — not primed.
            mk_acct("fresh_disabled", 1.0, 0.0, false, UsageState::Fresh, false),
            // 0%-weekly but NeedsLogin — not primed.
            mk_acct("fresh_dead", 1.0, 0.0, false, UsageState::NeedsLogin, true),
            // Two eligible 0%-weekly: more 5h headroom (lower 5h) wins.
            mk_acct("fresh_hi5h", 70.0, 0.0, false, UsageState::Fresh, true),
            mk_acct("fresh_lo5h", 15.0, 0.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "fresh_lo5h");
    }

    #[test]
    fn prefer_last_email_deprioritised_in_relieve() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let prefer = vec!["account07@example.com".to_string()];
        let mut results = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            // Personal account: LOWEST util (would normally win relieve), but it
            // must be used last. Email cased differently to prove case-insensitivity.
            mk_acct("personal", 5.0, 5.0, false, UsageState::Fresh, true),
            mk_acct("b", 30.0, 30.0, false, UsageState::Fresh, true),
        ];
        results[1].email = Some("ACCOUNT07@EXAMPLE.COM".into());
        let t = select_swap_target(&results, "active", 90.0, &w, &prefer).unwrap();
        assert_eq!(
            t.account_key, "b",
            "prefer-last account skipped while another is eligible"
        );

        // When the personal account is the ONLY eligible one, it is the target.
        let mut only = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("personal", 5.0, 5.0, false, UsageState::Fresh, true),
        ];
        only[1].email = Some("account07@example.com".into());
        let t2 = select_swap_target(&only, "active", 90.0, &w, &prefer).unwrap();
        assert_eq!(
            t2.account_key, "personal",
            "prefer-last chosen only as a last resort"
        );
    }

    /// tick2252:failover-picked-89pct-account. The 2026-09-28 12:37Z shape:
    /// active account_org.aus at 90% 5h; account07@example.com near its 5h cap
    /// (78% at 12:29, 89% by 12:42); account06@example.com at 0% 5h / 82%
    /// weekly; account03@example.com at 0% 5h / 91% weekly. The account with
    /// 5h headroom must win for every near-cap 5h value the account_beta account
    /// could have held at 12:37, including the 89% reported afterwards.
    #[test]
    fn relieve_prefers_5h_headroom_over_weekly_headroom_2237_case() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        for account_beta_5h in [75.0, 78.0, 80.0, 81.0, 82.0, 85.0, 89.0] {
            let results = vec![
                mk_acct("account_org.aus", 90.0, 55.0, true, UsageState::Fresh, true),
                mk_acct("account_beta", account_beta_5h, 64.0, false, UsageState::Fresh, true),
                mk_acct("account_gamma", 0.0, 82.0, false, UsageState::Fresh, true),
                mk_acct("account_delta", 0.0, 91.0, false, UsageState::Fresh, true),
            ];
            let t = select_swap_target(&results, "account_org.aus", 90.0, &w, &[]).unwrap();
            assert_eq!(
                t.account_key, "account_gamma",
                "account_beta at {account_beta_5h}% 5h must lose to account_gamma at 0% 5h / 82% weekly"
            );
        }
    }

    #[test]
    fn near_5h_cap_loses_even_with_far_better_weekly_headroom() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 93.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("near", 76.0, 10.0, false, UsageState::Fresh, true),
            mk_acct("roomy", 10.0, 85.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "roomy");
    }

    #[test]
    fn weekly_headroom_still_orders_candidates_that_all_have_5h_headroom() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 93.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("a", 70.0, 30.0, false, UsageState::Fresh, true),
            mk_acct("b", 0.0, 85.0, false, UsageState::Fresh, true),
        ];
        // Both have real 5h headroom (< 75): the old most-empty rule stands,
        // max(70,30)=70 beats max(0,85)=85.
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "a");
    }

    #[test]
    fn five_hour_headroom_boundary_is_threshold_minus_margin() {
        let a = mk_acct("a", 74.9, 0.0, false, UsageState::Fresh, true);
        let b = mk_acct("b", 75.0, 0.0, false, UsageState::Fresh, true);
        assert!(!near_five_hour_cap(&a, 90.0));
        assert!(near_five_hour_cap(&b, 90.0));
        // The margin follows a configured threshold.
        let c = mk_acct("c", 64.9, 0.0, false, UsageState::Fresh, true);
        let d = mk_acct("d", 65.0, 0.0, false, UsageState::Fresh, true);
        assert!(!near_five_hour_cap(&c, 80.0));
        assert!(near_five_hour_cap(&d, 80.0));
    }

    /// Every candidate near its 5h cap: keep the pre-fix behaviour and relieve
    /// to the most-empty one below the threshold. The active account is
    /// already at/over the threshold, so any candidate below it has more
    /// runway than staying put.
    #[test]
    fn all_candidates_near_5h_cap_still_relieve_to_the_most_empty() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 92.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("a", 85.0, 40.0, false, UsageState::Fresh, true),
            mk_acct("b", 80.0, 70.0, false, UsageState::Fresh, true),
            // Over the threshold on the weekly: still never a target.
            mk_acct("c", 0.0, 95.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "b");
    }

    /// The headroom preference never resurrects an unusable account: a 0% 5h
    /// account that is Stale, errored, logged out, disabled or lent (no
    /// refresh token) is still skipped, and the near-cap fresh one is taken.
    #[test]
    fn headroom_preference_keeps_unusable_candidates_excluded() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 91.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("near", 85.0, 60.0, false, UsageState::Fresh, true),
            mk_acct("stale", 0.0, 10.0, false, UsageState::Stale, true),
            mk_acct("errored", 0.0, 10.0, false, UsageState::Error, true),
            mk_acct("dead", 0.0, 10.0, false, UsageState::NeedsLogin, true),
            mk_acct("off", 0.0, 10.0, false, UsageState::Fresh, false),
            mk_acct("lent", 0.0, 10.0, false, UsageState::Fresh, true),
        ];
        let own = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": "r"}),
            ..Default::default()
        };
        let lent = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a"}),
            ..Default::default()
        };
        let mut vault = BTreeMap::new();
        for k in ["active", "near", "stale", "errored", "dead", "off"] {
            vault.insert(k.to_string(), own.clone());
        }
        vault.insert("lent".to_string(), lent);
        let c = auto_swap_candidates(&results, "active", &refresh_capable_keys(&vault));
        let t = select_swap_target(&c, "active", 90.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "near");
    }

    #[test]
    fn prime_skips_a_zero_weekly_account_near_its_5h_cap() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("fresh_near", 80.0, 0.0, false, UsageState::Fresh, true),
        ];
        assert!(select_swap_target(&results, "active", 90.0, &w, &[]).is_none());
    }

    /// Order of keys: the operator's prefer-last list first, then 5h headroom.
    #[test]
    fn prefer_last_still_outranks_5h_headroom() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let prefer = vec!["personal@example.com".to_string()];
        let mut results = vec![
            mk_acct("active", 92.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("personal", 0.0, 5.0, false, UsageState::Fresh, true),
            mk_acct("near", 80.0, 40.0, false, UsageState::Fresh, true),
        ];
        results[1].email = Some("personal@example.com".into());
        let t = select_swap_target(&results, "active", 90.0, &w, &prefer).unwrap();
        assert_eq!(t.account_key, "near");
    }

    #[test]
    fn prefer_last_email_deprioritised_in_prime() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let prefer = vec!["account07@example.com".to_string()];
        let mut results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            // Personal 0%-weekly with the MOST 5h headroom (lowest 5h) — would win
            // the prime tiebreak, but must be primed last.
            mk_acct("personal", 1.0, 0.0, false, UsageState::Fresh, true),
            mk_acct("b", 50.0, 0.0, false, UsageState::Fresh, true),
        ];
        results[1].email = Some("account07@example.com".into());
        let t = select_swap_target(&results, "active", 90.0, &w, &prefer).unwrap();
        assert_eq!(
            t.account_key, "b",
            "prefer-last not primed while another 0%-weekly account exists"
        );

        // Only the personal account is 0%-weekly → it is primed (last resort).
        let mut only = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("personal", 1.0, 0.0, false, UsageState::Fresh, true),
            mk_acct("other", 10.0, 10.0, false, UsageState::Fresh, true),
        ];
        only[1].email = Some("account07@example.com".into());
        let t2 = select_swap_target(&only, "active", 90.0, &w, &prefer).unwrap();
        assert_eq!(t2.account_key, "personal");
    }

    #[test]
    fn config_deserializes_prefer_last_and_ignores_comment_keys() {
        let json = r#"{
            "_comment": "ignored",
            "prefer_last_emails": ["account07@example.com"]
        }"#;
        let cfg: UsageConfig = serde_json::from_str(json).expect("config parses");
        assert_eq!(cfg.prefer_last_emails, vec!["account07@example.com"]);
        // Unspecified fields fall back to defaults (container #[serde(default)]).
        assert_eq!(cfg.swap_threshold_pct, 90.0);
        assert!(!cfg.autoswap_default);
        // Absent field defaults to empty (existing configs stay valid).
        let empty: UsageConfig = serde_json::from_str("{}").unwrap();
        assert!(empty.prefer_last_emails.is_empty());
        // An untouched install must still start OFF.
        assert!(!empty.effective_autoswap());
    }

    /// The SHIPPED example config must actually deserialize. An example that does
    /// not parse is worse than none: an operator copies it to
    /// `~/.nostromo-review-term/usage-config.json`, `load()` logs a warning they never
    /// see and silently falls back to defaults — which for this field means
    /// failover quietly off, the very failure being fixed here.
    #[test]
    fn shipped_example_config_parses() {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("repo root")
            .join("usage-config.example.json");
        let raw = std::fs::read_to_string(&path)
            .unwrap_or_else(|e| panic!("cannot read {}: {e}", path.display()));
        let cfg: UsageConfig = serde_json::from_str(&raw)
            .unwrap_or_else(|e| panic!("{} does not deserialize: {e}", path.display()));
        // The example documents both keys; `autoswap: null` must mean "unset",
        // not "false", or the explicit-beats-default rule would be undermined by
        // the example itself.
        assert_eq!(
            cfg.autoswap, None,
            "example's `autoswap: null` must be None"
        );
        assert!(!cfg.effective_autoswap());
        // Non-vacuity: prove we parsed the real file and not an empty object.
        assert!(
            raw.contains("NOSTROMO_USAGE_AUTOSWAP"),
            "example must document the env var"
        );
        assert_eq!(cfg.swap_cooldown_secs, 900);
    }

    /// The precedence rule that makes the toggle durable: an EXPLICIT setting
    /// always beats the default, so a value written by `POST /usage/autoswap`
    /// cannot be silently overwritten on a later read by a default sitting in the
    /// file or the environment.
    #[test]
    fn effective_autoswap_prefers_explicit_over_default() {
        let mut cfg = UsageConfig::default();

        // Nobody ever set it -> the default decides. This is the pre-2026-09-07
        // behaviour and it must be preserved for untouched installs.
        assert!(!cfg.effective_autoswap(), "default false when unset");
        cfg.autoswap_default = true;
        assert!(cfg.effective_autoswap(), "default true when unset");

        // Explicit ON over a default of OFF: the operator enabled failover at
        // runtime. This is the case that was being lost at every restart.
        cfg.autoswap_default = false;
        cfg.autoswap = Some(true);
        assert!(
            cfg.effective_autoswap(),
            "explicit true must beat default false"
        );

        // Explicit OFF over a default of ON: equally load-bearing. An operator who
        // turns failover OFF at runtime must not have a `.env` default turn it back
        // on at the next restart.
        cfg.autoswap_default = true;
        cfg.autoswap = Some(false);
        assert!(
            !cfg.effective_autoswap(),
            "explicit false must beat default true"
        );
    }

    /// The persisted value must round-trip through the SAME deserializer
    /// `load()` uses — writing a key nothing reads back would be a toggle that
    /// still evaporates, just with more ceremony.
    /// No vault persist may have its result discarded.
    ///
    /// All five `vault.save()` call sites were `let _ = vault.save();`, and `Vault::save`
    /// logged nothing on any error path — so a failed write (read-only dir, full disk, wrong
    /// ownership) was invisible at every one of them. The operator's change took effect in
    /// memory, the panel redrew as though it had stuck, and the next restart reverted it with
    /// no trace anywhere. That is the auto-swap bug's shape, one row down the same panel.
    ///
    /// NON-VACUITY: this counts the reporting calls rather than only asserting the absence of
    /// the bad pattern. An absence-only assertion passes trivially if every call site is
    /// deleted or the file is renamed — a guard that reports success precisely when it has
    /// stopped working.
    #[test]
    fn no_vault_save_result_is_discarded() {
        // Scan PRODUCTION code only. This file includes itself, and the assertion messages
        // below necessarily quote the very pattern they forbid — so a naive whole-file scan
        // matches its own prose and fails on a clean tree. (It did, first run.) A test module
        // may also legitimately construct the pattern in a fixture.
        const WHOLE: &str = include_str!("usage.rs");
        let src = WHOLE
            .split_once("\n#[cfg(test)]")
            .map(|(prod, _)| prod)
            .expect(
                "usage.rs no longer has a #[cfg(test)] module — this guard cannot split \
                     production code from tests and would scan its own assertion messages",
            );
        let src_owned = src.to_string();
        let src: &str = &src_owned;

        assert!(
            src.contains("pub fn save_or_warn"),
            "the reporting wrapper is gone; this guard has stopped measuring anything"
        );
        let reporting = src.matches("save_or_warn(\"").count();
        assert!(
            reporting >= 5,
            "expected at least 5 reporting persist call sites, found {reporting}. Either a call \
             site was removed or this guard's premise has dried up — check which before \
             lowering the number."
        );
        assert!(
            !src.contains("let _ = vault.save()"),
            "a vault persist discards its Result. A failed write is then invisible: the change \
             takes effect in memory, the panel redraws as if it stuck, and the next broker \
             restart silently reverts it. Use save_or_warn(<what>) instead."
        );
    }

    /// The cooldown window itself: blocks inside it, not at or past the boundary.
    #[test]
    fn cooldown_blocks_inside_the_window_only() {
        let last = 1_000_000i64;
        let win = 900i64; // seconds, the shipped default
        assert!(
            cooldown_blocks(last, last, win),
            "an instant after the swap"
        );
        assert!(
            cooldown_blocks(last, last + 899_999, win),
            "1ms before the window closes"
        );
        assert!(
            !cooldown_blocks(last, last + 900_000, win),
            "exactly at the boundary the window is over"
        );
        assert!(
            !cooldown_blocks(last, last + 900_001, win),
            "past the boundary"
        );
    }

    /// A cooldown older than the window is EXPIRED, not sticky.
    ///
    /// This is the reverse hazard of persisting the stamp: a broker that was down for a day
    /// reads a day-old timestamp, and must not refuse to swap because of it. Enforcing the
    /// cooldown across a restart is the fix; enforcing it forever would be a new bug that
    /// disables failover exactly when a long outage has made it most needed.
    #[test]
    fn a_cooldown_older_than_the_window_does_not_block() {
        let day = 24 * 60 * 60 * 1000i64;
        assert!(!cooldown_blocks(1_000_000, 1_000_000 + day, 900));
        assert!(!cooldown_blocks(1_000_000, 1_000_000 + 365 * day, 900));
    }

    /// Never swapped, or the gate disabled, never blocks.
    #[test]
    fn no_prior_swap_and_a_disabled_gate_never_block() {
        assert!(!cooldown_blocks(0, 5_000_000, 900), "0 = never swapped");
        assert!(
            !cooldown_blocks(-1, 5_000_000, 900),
            "a nonsense negative stamp"
        );
        assert!(
            !cooldown_blocks(4_999_000, 5_000_000, 0),
            "cooldown disabled"
        );
        assert!(
            !cooldown_blocks(4_999_000, 5_000_000, -900),
            "a nonsense negative window"
        );
    }

    /// A stamp in the FUTURE must not block.
    ///
    /// The naive `now - last < window` blocks here, because the difference is negative and
    /// every negative is less than the window — so a clock set back (NTP correction, a VM
    /// restored from a snapshot) or a vault copied from another host would silently disable
    /// failover until wall-clock caught up. That state could not arise while the stamp lived
    /// only in memory; persisting it created it, so it is handled explicitly.
    #[test]
    fn a_future_stamp_does_not_block() {
        let now = 5_000_000i64;
        assert!(
            !cooldown_blocks(now + 1, now, 900),
            "one ms into the future"
        );
        assert!(
            !cooldown_blocks(now + 365 * 24 * 3600 * 1000, now, 900),
            "a year of skew"
        );
        // And prove the naive expression really would have blocked, so this test is
        // measuring a difference rather than restating an obvious truth.
        let last = now + 60_000;
        assert!(
            now - last < 900 * 1000,
            "the old inline expression blocks on a future stamp"
        );
    }

    /// An enormous configured window cannot wrap into a negative one.
    #[test]
    fn an_absurd_cooldown_saturates_rather_than_wrapping() {
        assert!(
            cooldown_blocks(1, 2, i64::MAX),
            "saturating_mul keeps the window positive"
        );
    }

    /// The decision and the readout must never disagree.
    ///
    /// `cooldown_blocks` is written as `remaining > 0`, so this cannot fail today — which is
    /// the point of asserting it: the next person who "optimises" the gate back into its own
    /// inline expression reintroduces the possibility of a panel that reads 0s remaining
    /// while the poller still refuses to swap, and nothing else would compare them.
    #[test]
    fn the_gate_and_the_readout_agree_everywhere() {
        let last = 1_000_000i64;
        let mut checked = 0;
        for win in [0i64, 1, 900, 86_400] {
            for offset in [-60_000i64, -1, 0, 1, 899_999, 900_000, 900_001, 86_400_000] {
                let now = last + offset;
                assert_eq!(
                    cooldown_blocks(last, now, win),
                    cooldown_remaining_ms(last, now, win) > 0,
                    "disagreement at window={win}s offset={offset}ms"
                );
                checked += 1;
            }
        }
        // NON-VACUITY: a loop that iterated nothing would pass silently, and both directions
        // must actually occur or the assertion is only ever checking one of them.
        assert_eq!(checked, 32, "the comparison grid shrank");
        assert!(
            cooldown_blocks(last, last + 1, 900),
            "the blocking case is reachable"
        );
        assert!(
            !cooldown_blocks(last, last + 900_001, 900),
            "the clear case is reachable"
        );
    }

    /// The vault carries the stamp across a save/load, and a vault written before this
    /// field existed still loads — as 0, which is exactly the old behaviour.
    #[test]
    fn vault_round_trips_the_swap_stamp_and_tolerates_older_files() {
        let mut v = Vault::default();
        v.last_swap_ms = 1_788_000_000_000;
        let json = serde_json::to_string(&v).unwrap();
        let back: Vault = serde_json::from_str(&json).unwrap();
        assert_eq!(
            back.last_swap_ms, 1_788_000_000_000,
            "the stamp survives a round trip"
        );

        let old_file = r#"{"accounts":{}}"#;
        let old: Vault = serde_json::from_str(old_file).unwrap();
        assert_eq!(
            old.last_swap_ms, 0,
            "a pre-existing vault loads as never-swapped"
        );
    }

    /// Every path that flips auto-swap must go through `apply_autoswap`, which persists.
    ///
    /// PR #435 taught the HTTP route to write the setting down and left the WebSocket handler
    /// setting the atomic alone — so the ACCOUNTS panel, the path with an actual button on it,
    /// still reverted on restart. A behavioural test would not catch the NEXT caller that
    /// forgets, because the forgetting happens at the call site, so this guards the seam.
    ///
    /// NON-VACUITY: a source scan that matches nothing passes trivially, which is precisely
    /// how a guard stops working without anyone noticing. So each file must still contain its
    /// handler marker; if a handler is renamed or moved, this FAILS loudly rather than
    /// quietly measuring an empty premise.
    #[test]
    fn every_autoswap_write_path_persists() {
        const WS: &str = include_str!("ws.rs");
        const ROUTES: &str = include_str!("routes.rs");

        for (name, src, marker) in [
            ("ws.rs", WS, "TermToServer::SetAutoSwap"),
            ("routes.rs", ROUTES, "async fn usage_autoswap"),
        ] {
            assert!(
                src.len() > 1000,
                "{name}: source is {} bytes — this guard is scanning nothing",
                src.len()
            );
            assert!(
                src.contains(marker),
                "{name}: handler marker {marker:?} is gone. Either the handler moved or it was \
                 renamed; this guard has stopped measuring the thing it was written for. Point \
                 it at the new marker rather than deleting it."
            );
            assert!(
                !src.contains("usage_autoswap.store("),
                "{name} writes state.usage_autoswap directly instead of calling \
                 usage::apply_autoswap. That is the #435 gap reopening: the toggle takes effect \
                 at runtime and is never written down, so the operator's choice silently \
                 reverts at the next broker restart."
            );
            assert!(
                src.contains("apply_autoswap"),
                "{name} no longer routes through apply_autoswap"
            );
        }
    }

    #[test]
    fn persist_autoswap_round_trips_and_preserves_operator_keys() {
        let dir = std::env::temp_dir().join(format!(
            "nostromo-usage-cfg-{}-{}",
            std::process::id(),
            now_millis()
        ));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("usage-config.json");

        // An operator-authored file: comment keys and hand-tuned settings that a
        // serialize-and-overwrite would destroy (UsageConfig is Deserialize-only,
        // so a round-trip through the struct cannot reproduce them).
        std::fs::write(
            &path,
            r#"{
  "_comment": "hand written, must survive",
  "_comment_prefer_last": "also must survive",
  "prefer_last_emails": ["account07@example.com"],
  "swap_threshold_pct": 77
}"#,
        )
        .unwrap();

        UsageConfig::persist_autoswap_at(&path, true).unwrap();
        let raw = std::fs::read_to_string(&path).unwrap();
        let doc: serde_json::Value = serde_json::from_str(&raw).unwrap();

        assert_eq!(doc["autoswap"], serde_json::json!(true));
        assert_eq!(doc["_comment"], "hand written, must survive");
        assert_eq!(doc["_comment_prefer_last"], "also must survive");
        assert_eq!(doc["prefer_last_emails"][0], "account07@example.com");
        assert_eq!(doc["swap_threshold_pct"], serde_json::json!(77));

        // Round-trip through the real deserializer, and confirm the effective
        // value is what a restart would seed the AtomicBool with.
        let cfg: UsageConfig = serde_json::from_str(&raw).unwrap();
        assert_eq!(cfg.autoswap, Some(true));
        assert!(cfg.effective_autoswap(), "a restart would start ON");

        // Toggling back off must also persist, and must not resurrect the default.
        UsageConfig::persist_autoswap_at(&path, false).unwrap();
        let cfg: UsageConfig =
            serde_json::from_str(&std::fs::read_to_string(&path).unwrap()).unwrap();
        assert_eq!(cfg.autoswap, Some(false));
        assert!(!cfg.effective_autoswap(), "a restart would start OFF");

        // No config file at all: create one rather than failing, so a fresh box
        // can enable failover without hand-authoring a config first.
        let fresh = dir.join("fresh").join("usage-config.json");
        UsageConfig::persist_autoswap_at(&fresh, true).unwrap();
        let cfg: UsageConfig =
            serde_json::from_str(&std::fs::read_to_string(&fresh).unwrap()).unwrap();
        assert_eq!(cfg.autoswap, Some(true));

        // No .tmp left behind by the atomic rename.
        assert!(
            !path.with_extension("json.tmp").exists(),
            "tmp must be renamed away"
        );

        std::fs::remove_dir_all(&dir).ok();
    }

    #[tokio::test]
    async fn set_account_auto_toggles_the_flag_on_the_snapshot() {
        let state = crate::state::AppState::for_test();
        state
            .usage
            .store(std::sync::Arc::new(vec![mk_usage("a", false)]));
        set_account_auto(&state, "a", false).await;
        assert!(!state.usage.load_full()[0].auto_enabled, "disabled");
        set_account_auto(&state, "a", true).await;
        assert!(state.usage.load_full()[0].auto_enabled, "re-enabled");
    }
}
