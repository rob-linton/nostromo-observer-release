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
//! - **A 429 from the usage endpoint silences that account until its Retry-After
//!   has passed** (operator rule, 2026-10-04): no usage request, no refresh, no
//!   credentials read. The instant is persisted in the vault so a restart does
//!   not re-ask. See [`retry_after_backoff_secs`] and the gate at the top of
//!   `poll_one`.
//! - **An account on the operator's no-poll list ([`NoPollList`],
//!   `~/.nostromo-review-term/usage-nopoll.json`) is not polled at all** (operator, 10 Dec 2026):
//!   re-read every cycle, matched by email or account_key, `until_ms` null = until removed.
//!   Same silence as a 429 (no request, refresh or credentials read), the active account
//!   included; its row keeps its last numbers as `Stale`, marked `nopoll`.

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

/// Backoff after a 429 whose `Retry-After` is missing or unreadable: ten minutes. The values
/// seen from this endpoint were 415 s, 1172 s and 1782 s, and asking again too early is what
/// made the 1172 s grow to 1782 s (2026-10-01), so a guess errs long rather than short. Ten
/// minutes is still short enough that a lost header costs only a few skipped readings.
pub const DEFAULT_RETRY_AFTER_SECS: u64 = 600;
/// Ceiling on the doubling backoff for a 429 that gives no usable wait (`Retry-After: 0`, missing
/// or unreadable): 600 s, then 1200 s, then this, until a good answer resets it. The endpoint
/// answers almost every 429 with `Retry-After: 0` and "Please try again later", and re-asking on
/// the next 180 s cycle kept the busiest accounts refused for hours (2026-11-07: 686 of 695
/// refusals said 0; operator3 went 163 min and operator6 91 min without a reading).
pub const ESCALATED_RETRY_AFTER_MAX_SECS: u64 = 1800;
/// Ceiling on any usage backoff, parsed from a header or restored from the vault, so one bad
/// header (or a vault copied from a host whose clock is ahead) cannot stop the poller from
/// measuring an account for a day.
pub const MAX_RETRY_AFTER_SECS: u64 = 6 * 3600;
/// Random extra wait added to a Retry-After, in ms (1-5 s), so the retry does not land on the
/// exact second the server's window opens.
const RETRY_AFTER_JITTER_MIN_MS: i64 = 1_000;
const RETRY_AFTER_JITTER_MAX_MS: i64 = 5_000;

// ---- config --------------------------------------------------------------

#[derive(Clone, Debug, Deserialize)]
#[serde(default)]
pub struct UsageConfig {
    /// Master enable for the whole feature (poller + panel).
    pub enabled: bool,
    /// How often to poll the usage endpoint. The endpoint itself rate-limits, so
    /// keep this modest (default 180s). Only the ACTIVE account is asked every cycle;
    /// spares follow `spare_poll_interval_secs`.
    pub usage_poll_interval_secs: u64,
    /// How old a spare (inactive) account's good reading may get before the poller asks
    /// again (default 720 s, under the 15 min the usage tools call stale). A spare's numbers
    /// move only when someone uses it, and every host that shares an account polls it too:
    /// on 2026-11-08 asking all 13 accounts every 180 s drew ~26 refusals an hour, all with
    /// `Retry-After: 0`, and left most spares unmeasured for 10-30 min at a time. At most
    /// `ceil(spares x interval / this)` due spares are asked per cycle, oldest reading first,
    /// so the requests spread over the cycles instead of arriving as one burst.
    pub spare_poll_interval_secs: u64,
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
    /// Failover, final pre-cap tier (Captain, 11 Dec 2026): once no usable reserve is
    /// under `swap_threshold_pct`, swap when the active account reaches THIS percent to
    /// the reserve with the most headroom still under it, so the fleet moves BEFORE the
    /// active account caps rather than at 100% (default 98). Every account is run to
    /// `swap_threshold_pct` first; only then are the last points above it used. This
    /// tier is not held by `swap_cooldown_secs` (see `SwapTier::bypasses_cooldown`).
    pub swap_final_threshold_pct: f64,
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
    /// Long-lived tokens (operator, 23 Dec 2026): when the ACTIVE account runs on its browser
    /// login and that login's refresh token expires within this many seconds, and the account
    /// holds a usable long-lived token, the broker moves the live file onto the account's own
    /// long-lived token (the same account, so nothing else changes). Default 2 h.
    pub long_lived_handover_secs: i64,
    /// How long a cap mark lasts when nothing says the WEEKLY window is spent (no `resets_at_ms`
    /// in the `POST /usage/capped` body, and no weekly reading that is itself capped). A stop
    /// may be a shorter window's, so the mark is short: the account's next turn reports its
    /// own weekly reading, and a `rejected` one marks it until the weekly reset. Default 5 h.
    pub cap_mark_default_secs: i64,
    /// A `rate_limit_event` that arrives within this many seconds of a swap is not credited to
    /// the new active account: a turn already in flight at the swap may still report the old
    /// one. Default 90 s.
    pub stream_quiet_after_swap_secs: i64,
    /// Account switches with the lanes (operator, 23 Dec 2026; `account_switch.rs`): how long a
    /// planned switch waits for every lane to confirm its checkpoint before it writes the sign-in
    /// file anyway. Short, so no lane holds a switch past the final threshold. Default 180 s.
    pub checkpoint_timeout_secs: i64,
    /// "Switch coming": the lanes are asked to update their checkpoints when the active account
    /// reaches `swap_threshold_pct` minus this (or reads `allowed_warning`). Default 2 points.
    pub checkpoint_announce_margin_pct: f64,
    /// Periodic checkpoint request to every lane (for unplanned switches), in seconds; 0 = off.
    /// Default 3600.
    pub checkpoint_interval_secs: i64,
    /// The PRIME rule: move onto any eligible account whose weekly window reads 0%, even while
    /// the active account is well under the threshold. OFF by default (operator's checkpoint
    /// order, 23 Dec 2026: "prefer keeping each active workstream on its originating account
    /// until a natural handover point"; after a mass cap reset it would switch once per
    /// cooldown through every account). Off, a switch happens only at the swap line, at a cap,
    /// off a dead login, or by hand.
    pub prime_zero_weekly: bool,
    /// Test-only endpoint overrides (never read from the file): the profile endpoint and the
    /// refresh endpoints. `None` = the real hosts.
    #[serde(skip)]
    pub profile_url: Option<String>,
    #[serde(skip)]
    pub token_urls: Option<Vec<String>>,
    /// Test-only: the remote-hands map (`remote-map.conf`). `None` = `$NOSTROMO_REMOTE_MAP`, else
    /// `~/.nostromo-review-term/remote/remote-map.conf` (under test: no map).
    #[serde(skip)]
    pub remote_map_path: Option<String>,
}

impl Default for UsageConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            usage_poll_interval_secs: 180,
            spare_poll_interval_secs: 720,
            refresh_margin_secs: 40 * 60,
            credential_path: None,
            extra_credential_paths: Vec::new(),
            labels: BTreeMap::new(),
            // 95 (operator, 23 Dec 2026: "make the swap threshold 95%"); it was 90.
            swap_threshold_pct: 95.0,
            swap_final_threshold_pct: 98.0,
            swap_windows: vec!["five_hour".into(), "seven_day".into()],
            swap_cooldown_secs: 900,
            autoswap_default: false,
            autoswap: None,
            prefer_last_emails: Vec::new(),
            long_lived_handover_secs: 2 * 3600,
            cap_mark_default_secs: 5 * 3600,
            stream_quiet_after_swap_secs: 90,
            checkpoint_timeout_secs: 180,
            checkpoint_announce_margin_pct: 2.0,
            checkpoint_interval_secs: 3600,
            prime_zero_weekly: false,
            profile_url: None,
            token_urls: None,
            remote_map_path: None,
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
        if let Ok(v) = std::env::var("NOSTROMO_USAGE_SPARE_POLL_SECS") {
            if let Ok(n) = v.parse::<u64>() {
                cfg.spare_poll_interval_secs = n;
            }
        }
        // A spare is never asked more often than the active account.
        cfg.spare_poll_interval_secs = cfg
            .spare_poll_interval_secs
            .max(cfg.usage_poll_interval_secs);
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

    /// The config dir whose `${dir}.lock` guards the credentials file: the file's own
    /// directory when `credential_path` is set (so a test's temp file never takes the real
    /// `~/.claude.lock`), else Claude Code's config dir.
    fn lock_dir(&self) -> PathBuf {
        if self.credential_path.is_some() {
            if let Some(d) = self.credential_path().parent() {
                return d.to_path_buf();
            }
        }
        claude_config_dir()
    }

    fn profile_url(&self) -> &str {
        self.profile_url.as_deref().unwrap_or(PROFILE_URL)
    }

    fn token_urls(&self) -> Vec<String> {
        self.token_urls
            .clone()
            .unwrap_or_else(|| vec![TOKEN_URL_PRIMARY.into(), TOKEN_URL_FALLBACK.into()])
    }

    fn remote_map_file(&self) -> Option<PathBuf> {
        if let Some(p) = &self.remote_map_path {
            return Some(PathBuf::from(p));
        }
        if cfg!(test) {
            return None;
        }
        if let Some(p) = std::env::var_os("NOSTROMO_REMOTE_MAP").filter(|p| !p.is_empty()) {
            return Some(PathBuf::from(p));
        }
        std::env::var_os("HOME")
            .map(|h| PathBuf::from(h).join(".nostromo-review-term/remote/remote-map.conf"))
    }
}

/// Whether a lane whose working folder is `cwd` runs its `claude` on a remote VM: the same
/// longest-prefix rule as the remote-hands wrapper (`tools/nostromo-remote/bin/claude`) over
/// `remote-map.conf` (`<local-cwd-prefix> <user@host> [remote-cwd-prefix]`, `#` comments),
/// checked against the folder and its physical path. No map, or an unreadable one, means local,
/// as the wrapper reads it.
pub fn cwd_runs_remote(map: &str, cwd: &str) -> bool {
    let phys = std::fs::canonicalize(cwd)
        .ok()
        .map(|p| p.to_string_lossy().into_owned());
    map.lines().any(|line| {
        let line = line.trim();
        if line.starts_with('#') {
            return false;
        }
        let mut it = line.split_whitespace();
        let (Some(prefix), Some(_host)) = (it.next(), it.next()) else {
            return false;
        };
        let prefix = if prefix == "/" {
            "/"
        } else {
            prefix.trim_end_matches('/')
        };
        std::iter::once(cwd)
            .chain(phys.as_deref())
            .any(|p| prefix == "/" || p == prefix || p.starts_with(&format!("{prefix}/")))
    })
}

/// Whether a pane runs on a remote VM's token (remote hands) rather than this box's live
/// credentials file. Its turns' usage readings belong to the VM's account, which lags the box's
/// active account by minutes to hours, so they are never credited to the box's.
pub fn pane_runs_remote(cfg: &UsageConfig, cwd: &str) -> bool {
    cfg.remote_map_file()
        .and_then(|p| std::fs::read_to_string(p).ok())
        .is_some_and(|m| cwd_runs_remote(&m, cwd))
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
    /// False when the endpoint answered `null` for this window: no window is open (nothing
    /// used in it yet), so `utilization` 0.0 means "no window", not a measured 0 %. Readers
    /// show it as such. Failover math is unchanged (no window = nothing used).
    #[serde(default = "window_open_default")]
    pub open: bool,
}

fn window_open_default() -> bool {
    true
}

impl UsageWindow {
    fn empty() -> Self {
        Self {
            utilization: 0.0,
            resets_at_ms: None,
            open: true,
        }
    }

    /// The endpoint answered `null` for this window.
    fn absent() -> Self {
        Self {
            utilization: 0.0,
            resets_at_ms: None,
            open: false,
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
    /// Epoch ms before which the poller will not ask the usage endpoint about this account,
    /// because its last request got a 429. 0 = not rate-limited. While it is set the row is
    /// `Stale` and carries its last-known numbers, so a reader should show "rate-limited,
    /// next try <this time>" rather than "never measured".
    #[serde(default)]
    pub rate_limited_until_ms: i64,
    /// The backoff that 429 set, in seconds: the server's Retry-After, or
    /// [`DEFAULT_RETRY_AFTER_SECS`] when it sent none we could read, capped at
    /// [`MAX_RETRY_AFTER_SECS`]. 0 when not rate-limited.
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
    /// Cap mark (see `VaultEntry::capped_until_ms`); 0 = not marked.
    #[serde(default)]
    pub capped_until_ms: i64,
}

pub type UsageStore = ArcSwap<Vec<AccountUsage>>;

// ---- the operator's no-poll list (`usage-nopoll.json`) -----------------------

/// One no-poll entry. `until_ms: None` holds until the operator removes it.
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct NoPollEntry {
    #[serde(default)]
    pub until_ms: Option<i64>,
    #[serde(default)]
    pub reason: String,
    #[serde(default)]
    pub added_at_ms: i64,
    #[serde(default)]
    pub added_by: String,
}

impl NoPollEntry {
    /// In force at `now_ms`: no expiry, or an expiry still ahead. An expired entry is ignored
    /// exactly as if it were absent.
    pub fn in_force(&self, now_ms: i64) -> bool {
        self.until_ms.is_none_or(|u| u > now_ms)
    }
}

/// The operator's per-account no-poll list, `~/.nostromo-review-term/usage-nopoll.json`:
/// `{"accounts": {"<email or account_key>": NoPollEntry}}`. Re-read at the start of every poll
/// cycle, so an add or a remove takes effect on the next cycle without a restart. It replaces
/// `NOSTROMO_USAGE_ENABLED=0`, which stopped polling for every account to quiet one (operator,
/// 10 Dec 2026). Operator state, like `usage-config.json`; it holds no secrets.
#[derive(Clone, Debug, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct NoPollList {
    #[serde(default)]
    pub accounts: BTreeMap<String, NoPollEntry>,
}

/// The last load problem logged, so a missing-then-corrupt file warns once per change rather
/// than every cycle.
static NOPOLL_LAST_WARN: std::sync::Mutex<Option<String>> = std::sync::Mutex::new(None);
/// Serialises the read-modify-write of the file between concurrent HTTP writers.
static NOPOLL_WRITE_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

impl NoPollList {
    pub fn path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("usage-nopoll.json"))
    }

    /// Strict load: a missing (or empty) file is an empty list; an unreadable or unparsable
    /// one is an error naming the problem.
    pub fn load_at(path: &std::path::Path) -> Result<Self, String> {
        match std::fs::read_to_string(path) {
            Ok(s) if s.trim().is_empty() => Ok(Self::default()),
            Ok(s) => serde_json::from_str(&s)
                .map_err(|e| format!("{} is not a valid no-poll list: {e}", path.display())),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(Self::default()),
            Err(e) => Err(format!("{} unreadable: {e}", path.display())),
        }
    }

    /// The poller's load: any problem reads as an EMPTY list (nobody skipped, never everyone
    /// skipped, never a crash), warned once per distinct problem.
    pub fn load_or_warn(path: &std::path::Path) -> Self {
        let (list, problem) = match Self::load_at(path) {
            Ok(l) => (l, None),
            Err(e) => (Self::default(), Some(e)),
        };
        let mut last = NOPOLL_LAST_WARN.lock().unwrap_or_else(|p| p.into_inner());
        if *last != problem {
            if let Some(p) = &problem {
                tracing::warn!("usage no-poll list ignored, polling every account: {p}");
            }
            *last = problem;
        }
        list
    }

    /// The in-force entry naming this account by its key or (case-insensitively) its email.
    pub fn matching(
        &self,
        account_key: &str,
        email: Option<&str>,
        now_ms: i64,
    ) -> Option<(&str, &NoPollEntry)> {
        self.accounts
            .iter()
            .filter(|(_, e)| e.in_force(now_ms))
            .find(|(name, _)| {
                name.as_str() == account_key
                    || email.is_some_and(|m| name.trim().eq_ignore_ascii_case(m.trim()))
            })
            .map(|(n, e)| (n.as_str(), e))
    }

    /// Atomic write: a unique temp file at 0600, then rename.
    pub fn save_at(&self, path: &std::path::Path) -> anyhow::Result<()> {
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension(format!("json.{}.{}.tmp", std::process::id(), now_millis()));
        let body = serde_json::to_string_pretty(self)?;
        {
            let mut opts = std::fs::OpenOptions::new();
            opts.write(true).create_new(true);
            #[cfg(unix)]
            {
                use std::os::unix::fs::OpenOptionsExt;
                opts.mode(0o600);
            }
            let mut f = opts.open(&tmp)?;
            f.write_all(body.as_bytes())?;
            f.sync_all()?;
        }
        if let Err(e) = std::fs::rename(&tmp, path) {
            let _ = std::fs::remove_file(&tmp);
            return Err(e.into());
        }
        Ok(())
    }

    /// Add or replace the entry `name` and drop expired entries, under the write lock.
    /// Refuses (Err) when the file on disk is unparsable, so a hand edit is never overwritten.
    pub fn add_at(
        path: &std::path::Path,
        name: &str,
        entry: NoPollEntry,
        now_ms: i64,
    ) -> anyhow::Result<Self> {
        let _g = NOPOLL_WRITE_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let mut list = Self::load_at(path).map_err(|e| anyhow::anyhow!(e))?;
        list.accounts.retain(|_, e| e.in_force(now_ms));
        // One entry per account: a differently-cased name for it is replaced, not duplicated.
        list.accounts.retain(|n, _| !n.eq_ignore_ascii_case(name));
        list.accounts.insert(name.to_string(), entry);
        list.save_at(path)?;
        Ok(list)
    }

    /// Remove every entry whose name is one of `names` (case-insensitive) and drop expired
    /// entries. Returns the names removed (in force or not) and the list as written.
    pub fn remove_at(
        path: &std::path::Path,
        names: &[String],
        now_ms: i64,
    ) -> anyhow::Result<(Vec<String>, Self)> {
        let _g = NOPOLL_WRITE_LOCK.lock().unwrap_or_else(|p| p.into_inner());
        let mut list = Self::load_at(path).map_err(|e| anyhow::anyhow!(e))?;
        let removed: Vec<String> = list
            .accounts
            .keys()
            .filter(|n| {
                names
                    .iter()
                    .any(|m| n.trim().eq_ignore_ascii_case(m.trim()))
            })
            .cloned()
            .collect();
        for n in &removed {
            list.accounts.remove(n);
        }
        list.accounts.retain(|_, e| e.in_force(now_ms));
        list.save_at(path)?;
        Ok((removed, list))
    }
}

/// Resolve an operator-typed account (an email, case-insensitive, or an account_key) against
/// the vault. Returns `(account_key, email)`.
pub async fn resolve_known_account(
    state: &AppState,
    ident: &str,
) -> Option<(String, Option<String>)> {
    let ident = ident.trim();
    let vault = state.usage_vault.lock().await;
    vault
        .accounts
        .iter()
        .find(|(k, e)| {
            k.as_str() == ident
                || e.email
                    .as_deref()
                    .is_some_and(|m| m.trim().eq_ignore_ascii_case(ident))
        })
        .map(|(k, e)| (k.clone(), e.email.clone()))
}

/// The row for an account on the no-poll list: its last row kept (a `Fresh` one becomes
/// `Stale`, so failover never takes it as a current reading), toggles refreshed, and marked.
fn nopoll_row(
    account_key: &str,
    label: String,
    entry: &VaultEntry,
    is_active: bool,
    prev: Option<&AccountUsage>,
    np: &NoPollEntry,
) -> AccountUsage {
    let mut u = match prev {
        Some(p) => p.clone(),
        None => degraded(
            account_key,
            label.clone(),
            entry.email.clone(),
            entry.subscription_type.clone(),
            is_active,
            !entry.excluded_from_auto,
            &None,
        ),
    };
    if u.state == UsageState::Fresh {
        u.state = UsageState::Stale;
    }
    u.label = label;
    u.auto_enabled = !entry.excluded_from_auto;
    u.is_active = is_active;
    u.nopoll = true;
    u.nopoll_until_ms = np.until_ms;
    u.nopoll_reason = Some(np.reason.clone()).filter(|r| !r.trim().is_empty());
    u
}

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
    /// The usage endpoint's 429 backoff for this account: epoch ms before which `poll_one`
    /// sends it no usage request (and neither refreshes its token nor reads the credentials
    /// file for it). 0 = none. Persisted here for the same reason as `Vault::last_swap_ms`:
    /// it is broker-derived runtime state that is still true after a restart, and nobody else
    /// would tell the broker again, so a restart would otherwise re-ask at once. Not a secret.
    #[serde(default)]
    pub rate_limited_until_ms: i64,
    /// The seconds that backoff was set for (see `AccountUsage::retry_after_secs`).
    #[serde(default)]
    pub retry_after_secs: i64,
    /// The account's LONG-LIVED inference-only token (`claude setup-token`, one year), loaded by
    /// `POST /usage/import-long-lived` (operator, 23 Dec 2026). Its own field, NEVER inside
    /// `raw_oauth`: capture writes `raw_oauth` from the live file every poll, so a token kept
    /// there would be overwritten by (or would overwrite) a browser login for the same account.
    /// SECRET (the token); `None` = the account has none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub long_lived: Option<LongLivedToken>,
    /// Cap mark for the cap-driven fallback: epoch ms before which this account is "capped
    /// until reset" and is no failover target (set by `POST /usage/capped` on a rate_limit stop,
    /// or by a `rejected` stream reading). 0 = not marked. Not a secret.
    #[serde(default)]
    pub capped_until_ms: i64,
    /// When the last refresh of this account's BROWSER login failed, epoch ms (0 = never, or a
    /// newer login was captured since). Read only for an account that also holds a usable
    /// long-lived token: such an account stops POSTing a dead refresh token every cycle.
    #[serde(default)]
    pub browser_refresh_failed_ms: i64,
    /// The account's last WEEKLY reading taken from a turn's `rate_limit_event` while it was the
    /// active account (the only usage signal a long-lived token can give: it has no
    /// `user:profile` scope for the usage endpoint). Kept as its value until `resets_at_ms`
    /// passes. Not a secret.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stream_reading: Option<StreamReading>,
}

/// A long-lived (one-year, inference-only) token for one account. `Debug` never prints the token.
#[derive(Clone, Serialize, Deserialize, Default, PartialEq, Eq)]
pub struct LongLivedToken {
    /// SECRET.
    pub access_token: String,
    /// When the operator minted it, epoch ms (from the SSM description or first version).
    #[serde(default)]
    pub minted_ms: i64,
    /// When the broker stops using it, epoch ms: mint + 365 d - 7 d, so the broker reads
    /// "expired" a week before the server does.
    #[serde(default)]
    pub expires_ms: i64,
}

impl std::fmt::Debug for LongLivedToken {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("LongLivedToken")
            .field("access_token", &"<redacted>")
            .field("minted_ms", &self.minted_ms)
            .field("expires_ms", &self.expires_ms)
            .finish()
    }
}

impl LongLivedToken {
    /// Present and not past `expires_ms`. The ONLY test that admits a long-lived account as a
    /// failover target or a swap credential (never `refreshToken == ""`).
    pub fn usable(&self, now_ms: i64) -> bool {
        !self.access_token.is_empty() && self.expires_ms > now_ms
    }

    /// The credentials-file object for this token, in the shape Claude Code reads (measured by
    /// the observer, 23 Dec: such a file runs real turns and is left unchanged by them).
    fn creds_object(&self, entry: &VaultEntry) -> serde_json::Value {
        let mut o = serde_json::json!({
            "accessToken": self.access_token,
            "refreshToken": "",
            "expiresAt": self.expires_ms,
            "scopes": ["user:inference"],
        });
        let sub = entry
            .raw_oauth
            .get("subscriptionType")
            .and_then(|v| v.as_str())
            .map(str::to_string)
            .filter(|s| !s.is_empty())
            .or_else(|| Some(entry.subscription_type.clone()).filter(|s| !s.is_empty()));
        if let Some(s) = sub {
            o["subscriptionType"] = serde_json::Value::String(s);
        }
        if let Some(t) = entry
            .raw_oauth
            .get("rateLimitTier")
            .filter(|v| !v.is_null())
        {
            o["rateLimitTier"] = t.clone();
        }
        o
    }
}

/// One weekly reading from a turn's `rate_limit_event` (`rate_limit_info.unifiedWindows.seven_day`).
#[derive(Clone, Debug, Serialize, Deserialize, Default, PartialEq)]
pub struct StreamReading {
    /// Weekly utilisation as a PERCENT (0..100), like the usage endpoint's.
    pub seven_day_pct: f64,
    /// When the weekly window resets, epoch ms.
    #[serde(default)]
    pub resets_at_ms: Option<i64>,
    /// `allowed`, `allowed_warning` or `rejected` (as the event says it).
    #[serde(default)]
    pub status: String,
    /// When the broker took the reading, epoch ms.
    #[serde(default)]
    pub at_ms: i64,
}

impl StreamReading {
    /// Still the account's value: its window has not reset yet. A reading with no reset time
    /// counts for at most seven days.
    pub fn valid(&self, now_ms: i64) -> bool {
        match self.resets_at_ms {
            Some(r) => r > now_ms,
            None => now_ms.saturating_sub(self.at_ms) < 7 * 24 * 3600 * 1000,
        }
    }
    /// The event said the account is refused (or it reads 100%).
    pub fn capped(&self) -> bool {
        self.status == "rejected" || self.seven_day_pct >= 100.0
    }
}

impl VaultEntry {
    fn access_token(&self) -> Option<String> {
        self.raw_oauth
            .get("accessToken")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .filter(|s| !s.is_empty())
    }
    /// The browser login's refresh token. An EMPTY one is None: a long-lived or lent credential
    /// object carries `refreshToken: ""`, and no refresh POST may ever carry an empty token.
    fn refresh_token(&self) -> Option<String> {
        self.raw_oauth
            .get("refreshToken")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string())
            .filter(|s| !s.is_empty())
    }
    /// The long-lived token, when present and unexpired.
    fn usable_long_lived(&self, now_ms: i64) -> Option<&LongLivedToken> {
        self.long_lived.as_ref().filter(|l| l.usable(now_ms))
    }
    /// Whether a live access token is this entry's long-lived token.
    fn is_long_lived_token(&self, token: &str) -> bool {
        self.long_lived
            .as_ref()
            .is_some_and(|l| !l.access_token.is_empty() && l.access_token == token)
    }
}

/// Which of an entry's credentials a live access token is.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum CredKind {
    /// The browser login (`raw_oauth.accessToken`).
    Browser,
    /// The long-lived token (`long_lived.access_token`).
    LongLived,
}

/// Identity by LOCAL MATCH (operator plan a'', 23 Dec): the vault entry whose browser or
/// long-lived access token equals `token`. A long-lived token cannot read the profile endpoint
/// (403, no `user:profile` scope), so this is the only way the broker can name it.
fn match_local(accounts: &BTreeMap<String, VaultEntry>, token: &str) -> Option<(String, CredKind)> {
    if token.is_empty() {
        return None;
    }
    for (k, e) in accounts {
        if e.is_long_lived_token(token) {
            return Some((k.clone(), CredKind::LongLived));
        }
    }
    for (k, e) in accounts {
        if e.access_token().as_deref() == Some(token) {
            return Some((k.clone(), CredKind::Browser));
        }
    }
    None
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
    /// Where `save()` writes. `None` (always, outside tests) = the real
    /// `~/.nostromo-review-term/usage-accounts.json`. Never serialized.
    ///
    /// Tests set a throwaway path through [`Vault::for_test`]. Before this existed, any test
    /// that reached `save_or_warn` on `AppState::for_test()` (e.g. `set_account_auto`) wrote
    /// its EMPTY test vault over the operator's live vault whenever `cargo test` ran without
    /// `NOSTROMO_REVIEW_OBSERVER_TERM_DIR` set, and a broker restart before the next poll re-saved it would
    /// have lost every inactive account's refresh token.
    #[serde(skip)]
    pub save_path: Option<PathBuf>,
}

impl Vault {
    fn default_path() -> anyhow::Result<PathBuf> {
        Ok(observer_term_dir()?.join("usage-accounts.json"))
    }

    pub fn load() -> Self {
        match Self::default_path() {
            Ok(p) => Self::load_from(&p),
            Err(_) => Self::default(),
        }
    }

    /// `load()` from an explicit path (the restart round-trip test reads back the file a
    /// previous "broker" wrote).
    pub fn load_from(path: &std::path::Path) -> Self {
        match std::fs::read_to_string(path).ok() {
            Some(s) => serde_json::from_str(&s).unwrap_or_else(|e| {
                tracing::warn!("usage-accounts.json unreadable ({e}); starting empty");
                Self::default()
            }),
            None => Self::default(),
        }
    }

    /// An empty vault whose `save()` goes to a unique throwaway file, never the live vault.
    #[cfg(test)]
    pub fn for_test() -> Self {
        static SEQ: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
        let n = SEQ.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir()
            .join(format!("nostromo-usage-vault-test-{}", std::process::id()))
            .join(format!("usage-accounts-{n}.json"));
        Self {
            save_path: Some(path),
            ..Self::default()
        }
    }

    /// Atomic 0600 persist (tmp + fsync + rename), mirroring `LayoutStore::save`.
    pub fn save(&self) -> anyhow::Result<()> {
        let path = match &self.save_path {
            Some(p) => p.clone(),
            None => Self::default_path()?,
        };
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
            open: true,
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

/// Why a usage request produced no numbers. A 429 is its own case because it changes what
/// the poller may do next: nothing, for that account, until the Retry-After has passed.
#[derive(Debug)]
enum UsageFetchError {
    /// HTTP 429. `retry_after` is the raw `Retry-After` value when the server sent one that
    /// is valid header text; `None` otherwise.
    RateLimited {
        retry_after: Option<String>,
        /// The response's `request-id`, for matching the refusal with the server's records.
        request_id: Option<String>,
        /// Every rate-limit or retry header the server sent, then the body, clipped. The
        /// broker used to keep only Retry-After (always 0 on this endpoint), so the log could
        /// not say what the server actually answered.
        detail: String,
    },
    Other(anyhow::Error),
}

impl std::fmt::Display for UsageFetchError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::RateLimited { retry_after, .. } => write!(
                f,
                "usage endpoint 429 Too Many Requests (Retry-After {})",
                retry_after.as_deref().unwrap_or("missing")
            ),
            Self::Other(e) => write!(f, "{e}"),
        }
    }
}

impl From<reqwest::Error> for UsageFetchError {
    fn from(e: reqwest::Error) -> Self {
        Self::Other(e.into())
    }
}

/// Longest slice of a 429 body kept for the log line.
const RATE_LIMIT_BODY_MAX_CHARS: usize = 400;

fn header_text(resp: &reqwest::Response, name: &str) -> Option<String> {
    resp.headers()
        .get(name)
        .and_then(|v| v.to_str().ok())
        .map(|s| s.to_string())
}

/// The headers worth logging from a refusal: anything naming a rate limit or a retry. Server
/// text, never a credential (the request's own Authorization header is not in a response).
fn rate_limit_headers(resp: &reqwest::Response) -> String {
    resp.headers()
        .iter()
        .filter(|(k, _)| {
            let k = k.as_str();
            k.contains("ratelimit") || k.contains("rate-limit") || k.contains("retry")
        })
        .map(|(k, v)| format!("{}={}", k.as_str(), v.to_str().unwrap_or("<binary>")))
        .collect::<Vec<_>>()
        .join(" ")
}

fn clip_body(body: &str) -> String {
    body.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .chars()
        .take(RATE_LIMIT_BODY_MAX_CHARS)
        .collect()
}

async fn fetch_usage(
    client: &reqwest::Client,
    usage_url: &str,
    access_token: &str,
) -> Result<(UsageResponse, Option<String>), UsageFetchError> {
    let resp = client
        .get(usage_url)
        .bearer_auth(access_token)
        .header("anthropic-beta", OAUTH_BETA)
        .send()
        .await?;
    let status = resp.status();
    let request_id = header_text(&resp, "request-id");
    if status == reqwest::StatusCode::TOO_MANY_REQUESTS {
        let retry_after = header_text(&resp, reqwest::header::RETRY_AFTER.as_str());
        let headers = rate_limit_headers(&resp);
        let body = resp.text().await.unwrap_or_default();
        let detail = format!("headers[{headers}] body[{}]", clip_body(&body));
        return Err(UsageFetchError::RateLimited {
            retry_after,
            request_id,
            detail,
        });
    }
    if !status.is_success() {
        let body = resp.text().await.unwrap_or_default();
        return Err(UsageFetchError::Other(anyhow::anyhow!(
            "usage endpoint {status} request_id={} body[{}]",
            request_id.as_deref().unwrap_or("none"),
            clip_body(&body)
        )));
    }
    Ok((resp.json::<UsageResponse>().await?, request_id))
}

/// Seconds from `now_ms` until the server says to retry, from a `Retry-After` value
/// (RFC 9110 §10.2.3): `delta-seconds`, or an HTTP-date in any of the three forms RFC 9110
/// requires a recipient to accept. `None` when the value is neither (empty, negative,
/// fractional, a malformed date). A date already in the past is `Some(0)`: the server says
/// "now", and the poll interval is the floor anyway. A delta too long for a `u64` saturates;
/// it is absurdly large, not unreadable, and the caller caps it.
fn parse_retry_after_secs(value: &str, now_ms: i64) -> Option<u64> {
    let v = value.trim();
    if v.is_empty() {
        return None;
    }
    if v.bytes().all(|b| b.is_ascii_digit()) {
        return Some(v.parse::<u64>().unwrap_or(u64::MAX));
    }
    let when = httpdate::parse_http_date(v).ok()?;
    let when_ms =
        i64::try_from(when.duration_since(std::time::UNIX_EPOCH).ok()?.as_millis()).ok()?;
    let delta_ms = when_ms.saturating_sub(now_ms);
    if delta_ms <= 0 {
        return Some(0);
    }
    // Round up: a date 0.4 s ahead still means "not yet".
    Some(((delta_ms + 999) / 1000) as u64)
}

/// The backoff, in seconds, to apply after a 429 whose `Retry-After` header is `header`, when
/// the account's previous backoff (since its last good answer) was `prev_secs` (0 for none):
/// a positive parsed value capped at [`MAX_RETRY_AFTER_SECS`]. A 429 that gives no usable wait
/// (missing, unreadable, or 0 / a date already past, which is what this endpoint sends with
/// "Please try again later") is still a refusal, so it backs off [`DEFAULT_RETRY_AFTER_SECS`],
/// doubling on each further refusal up to [`ESCALATED_RETRY_AFTER_MAX_SECS`].
fn retry_after_backoff_secs(header: Option<&str>, now_ms: i64, prev_secs: u64) -> u64 {
    match header.and_then(|h| parse_retry_after_secs(h, now_ms)) {
        Some(secs) if secs > 0 => secs.min(MAX_RETRY_AFTER_SECS),
        _ if prev_secs >= DEFAULT_RETRY_AFTER_SECS => prev_secs
            .saturating_mul(2)
            .min(ESCALATED_RETRY_AFTER_MAX_SECS),
        _ => DEFAULT_RETRY_AFTER_SECS,
    }
}

/// The "do not poll before" instant for a backoff of `secs` plus `jitter_ms`, never more than
/// [`MAX_RETRY_AFTER_SECS`] past `now_ms` (so a fresh stamp is never one the restore-time
/// cap in [`effective_backoff_until_ms`] would cut).
fn backoff_until_ms(now_ms: i64, secs: u64, jitter_ms: i64) -> i64 {
    let max_ms = (MAX_RETRY_AFTER_SECS as i64) * 1000;
    let want_ms = (secs.min(MAX_RETRY_AFTER_SECS) as i64) * 1000 + jitter_ms.max(0);
    now_ms.saturating_add(want_ms.min(max_ms))
}

/// The backoff a stored stamp still imposes at `now_ms`: 0 when there is none or it has
/// passed; the stamp itself when it is within [`MAX_RETRY_AFTER_SECS`]; otherwise exactly
/// `now + MAX_RETRY_AFTER_SECS`. The caller persists a cut stamp, so the cap is applied once
/// and the backoff then runs out; capping afresh every cycle would never let it expire.
pub fn effective_backoff_until_ms(stored_until_ms: i64, now_ms: i64) -> i64 {
    if stored_until_ms <= now_ms {
        return 0;
    }
    let cap = now_ms.saturating_add((MAX_RETRY_AFTER_SECS as i64) * 1000);
    stored_until_ms.min(cap)
}

/// Epoch ms as local RFC 3339 for log lines ("until 2026-10-05T00:41:12+11:00").
fn fmt_local_ms(ms: i64) -> String {
    time::OffsetDateTime::from_unix_timestamp_nanos(ms as i128 * 1_000_000)
        .ok()
        .and_then(|t| {
            t.to_offset(crate::time_util::local_offset())
                .format(&time::format_description::well_known::Rfc3339)
                .ok()
        })
        .unwrap_or_else(|| ms.to_string())
}

async fn fetch_profile(
    client: &reqwest::Client,
    profile_url: &str,
    access_token: &str,
) -> anyhow::Result<ProfileAccount> {
    let resp = client
        .get(profile_url)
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
    token_urls: &[String],
    refresh_token: &str,
) -> anyhow::Result<RefreshResponse> {
    // Never POST an empty refresh token (a long-lived or lent credential object carries
    // `refreshToken: ""`; `VaultEntry::refresh_token` already filters it, this is the backstop).
    if refresh_token.is_empty() {
        anyhow::bail!("no refresh token");
    }
    let body = serde_json::json!({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": std::env::var("NOSTROMO_REVIEW_CLIENT_ID").unwrap_or_else(|_| OAUTH_CLIENT_ID.to_owned()),
    });
    let mut last_err = anyhow::anyhow!("no attempt");
    for url in token_urls.iter().map(String::as_str) {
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
    /// `Some` when the token was matched against the vault (which credential it is); `None`
    /// when the profile endpoint named it.
    local: Option<CredKind>,
}

fn account_from_profile(p: ProfileAccount) -> Option<Identity> {
    let account_key = p.uuid?;
    Some(Identity {
        account_key,
        email: p.email,
        display_name: p.display_name.or(p.full_name),
        local: None,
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

/// One account as `plan_polls` sees it.
#[derive(Clone, Debug)]
struct PollCandidate {
    key: String,
    is_active: bool,
    /// When this account last got a good answer, epoch ms (0 = never).
    last_ok_ms: i64,
    /// A 429 back-off is in force. `poll_one` sends no request for it, so it costs nothing.
    rate_limited: bool,
    /// Last cycle's row for it is a real measurement (`Fresh`).
    has_fresh_row: bool,
    /// Last cycle's row came from its long-lived token (`usage_unmeasurable`): `poll_one` sends
    /// no usage request for it, so it costs nothing and is no spare.
    token_only: bool,
}

/// The accounts `run_cycle` hands to `poll_one` this cycle; every other account keeps last
/// cycle's good row. Always polled: the active account, an account in a 429 back-off (the
/// gate in `poll_one` answers it with no request), and any account without a good row (never
/// measured, or its last request failed), and an account whose row comes from its long-lived
/// token (no request either; counted as a spare, its never-moving `last_ok_ms` took every slot
/// of the spares that can be asked, 28 Dec 2026). A spare with a good row is due once its reading is
/// `spare_secs` old, and at most `ceil(spares x interval_secs / spare_secs)` due spares are
/// polled per cycle, oldest reading first, so they spread across cycles.
fn plan_polls(
    candidates: &[PollCandidate],
    now_ms: i64,
    interval_secs: u64,
    spare_secs: u64,
) -> std::collections::HashSet<String> {
    let mut out = std::collections::HashSet::new();
    let mut due: Vec<&PollCandidate> = Vec::new();
    let mut spares = 0u64;
    for c in candidates {
        if c.is_active || c.rate_limited || !c.has_fresh_row || c.token_only {
            out.insert(c.key.clone());
            continue;
        }
        spares += 1;
        if now_ms.saturating_sub(c.last_ok_ms) >= (spare_secs as i64).saturating_mul(1000) {
            due.push(c);
        }
    }
    let spare_secs = spare_secs.max(1);
    let budget = (spares * interval_secs).div_ceil(spare_secs).max(1) as usize;
    due.sort_by_key(|c| c.last_ok_ms);
    for c in due.into_iter().take(budget) {
        out.insert(c.key.clone());
    }
    out
}

async fn run_cycle(
    state: &AppState,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
) -> anyhow::Result<()> {
    // 0. The operator's no-poll list, re-read EVERY cycle so an add or remove needs no restart.
    //    Missing or unparsable = empty (nobody skipped), warned once per change.
    let nopoll = match NoPollList::path() {
        Ok(p) => NoPollList::load_or_warn(&p),
        Err(_) => NoPollList::default(),
    };

    // 1. FRESH read of the active login + auto-capture into the vault.
    let active_key = capture_active(state, ident_cache).await;

    // 2. Poll usage for every known account, deduped by account_key.
    let results = cycle_rows(
        state,
        active_key.as_deref(),
        &nopoll,
        ident_cache,
        USAGE_URL,
    )
    .await;

    state.usage.store(std::sync::Arc::new(results.clone()));
    broadcast_usage_feed(state);

    // 3. Phase 2 — failover suggestion / auto-swap.
    maybe_swap(state, &results, active_key.as_deref()).await;

    // 4. The periodic lane checkpoint request (for unplanned switches).
    crate::account_switch::maybe_periodic(state).await;

    Ok(())
}

/// Step 2 of a cycle: one row per vaulted account. An account on the no-poll list keeps its
/// last row, marked, and gets NO request, refresh or credentials read (the active one too);
/// the rest go through `plan_polls` and `poll_one`. `usage_url` is [`USAGE_URL`] in
/// production; tests point it at a local fake.
async fn cycle_rows(
    state: &AppState,
    active_key: Option<&str>,
    nopoll: &NoPollList,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
    usage_url: &str,
) -> Vec<AccountUsage> {
    let keys: Vec<String> = {
        let vault = state.usage_vault.lock().await;
        vault.accounts.keys().cloned().collect()
    };

    // 2a. Which accounts to ask this cycle (see `plan_polls`): the active one always, spares
    //     only when their good reading is older than `spare_poll_interval_secs`, a few per
    //     cycle. The rest keep their last good row, unchanged except for label and toggles.
    let now = now_millis();
    let prev = state.usage.load_full();
    let (candidates, entries, paused) = {
        let vault = state.usage_vault.lock().await;
        // 2a'. The no-poll list, by key or email: these accounts leave the plan entirely, so
        //      they take no share of the spare budget and reach no request path.
        let paused: std::collections::HashMap<String, NoPollEntry> = keys
            .iter()
            .filter_map(|k| {
                let email = vault.accounts.get(k).and_then(|e| e.email.as_deref());
                nopoll
                    .matching(k, email, now)
                    .map(|(_, np)| (k.clone(), np.clone()))
            })
            .collect();
        let candidates: Vec<PollCandidate> = keys
            .iter()
            .filter(|k| !paused.contains_key(*k))
            .map(|k| {
                let e = vault.accounts.get(k);
                PollCandidate {
                    key: k.clone(),
                    is_active: active_key == Some(k.as_str()),
                    last_ok_ms: e.map(|e| e.last_ok_ms).unwrap_or(0),
                    rate_limited: e.is_some_and(|e| e.rate_limited_until_ms > now),
                    has_fresh_row: prev
                        .iter()
                        .any(|u| &u.account_key == k && u.state == UsageState::Fresh),
                    token_only: prev
                        .iter()
                        .any(|u| &u.account_key == k && u.usage_unmeasurable),
                }
            })
            .collect();
        let entries: std::collections::HashMap<String, VaultEntry> = keys
            .iter()
            .filter_map(|k| vault.accounts.get(k).map(|e| (k.clone(), e.clone())))
            .collect();
        (candidates, entries, paused)
    };
    let to_poll = plan_polls(
        &candidates,
        now,
        state.usage_config.usage_poll_interval_secs,
        state.usage_config.spare_poll_interval_secs,
    );

    let mut results: Vec<AccountUsage> = Vec::new();
    for key in keys {
        let is_active = active_key == Some(key.as_str());
        if let Some(np) = paused.get(&key) {
            let entry = entries.get(&key).cloned().unwrap_or_default();
            tracing::debug!(
                account_key = %key,
                until_ms = ?np.until_ms,
                "usage no-poll list: not polling this account"
            );
            let mut row = nopoll_row(
                &key,
                label_for(&state.usage_config, &entry),
                &entry,
                is_active,
                prev.iter().find(|u| u.account_key == key),
                np,
            );
            annotate_row(&mut row, &entry, now);
            results.push(row);
            continue;
        }
        let held = if to_poll.contains(&key) {
            None
        } else {
            prev.iter().find(|u| u.account_key == key).cloned()
        };
        let usage = match held {
            Some(mut u) => {
                if let Some(e) = entries.get(&key) {
                    u.label = label_for(&state.usage_config, e);
                    u.auto_enabled = !e.excluded_from_auto;
                }
                u.is_active = is_active;
                // Off the no-poll list now: the held row is no longer paused.
                u.nopoll = false;
                u.nopoll_until_ms = None;
                u.nopoll_reason = None;
                u
            }
            None => poll_one(state, &key, is_active, ident_cache, usage_url).await,
        };
        let mut usage = usage;
        if let Some(e) = entries.get(&key) {
            annotate_row(&mut usage, e, now);
        }
        results.push(usage);
    }
    // Deterministic order: active first, then by label (shared with the instant
    // post-swap update so the ordering never jumps between the two).
    sort_accounts(&mut results);
    // An account the operator removed while this cycle was polling must not come
    // back in the panel until the next cycle: keep only keys still in the vault.
    {
        let vault = state.usage_vault.lock().await;
        results.retain(|u| vault.accounts.contains_key(&u.account_key));
    }
    results
}

/// Read the live credentials file fresh, resolve its account identity, and
/// upsert it into the vault (the active account always gets the freshest
/// tokens). Returns the active `account_key`, or None if no readable login.
///
/// A live file holding an account's LONG-LIVED token is named by local match and only marks
/// the account active: it is never copied into `raw_oauth`, and `long_lived` is never touched.
async fn capture_active(
    state: &AppState,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
) -> Option<String> {
    let cfg = &state.usage_config;
    let creds = read_creds(&cfg.credential_path())?;
    let ident = resolve_identity(state, &creds.access_token, ident_cache).await?;
    let account_key = ident.account_key.clone();

    let mut vault = state.usage_vault.lock().await;
    if ident.local == Some(CredKind::LongLived) {
        if let Some(e) = vault.accounts.get_mut(&account_key) {
            e.last_seen_active_ms = now_millis();
        }
        vault.save_or_warn("poll cycle: active account on its long-lived token");
        return Some(account_key);
    }
    let entry = vault
        .accounts
        .entry(account_key.clone())
        .or_insert_with(VaultEntry::default);
    entry.account_key = account_key.clone();
    capture_browser_login(entry, &creds);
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

/// Copy a live BROWSER login into an entry's `raw_oauth` (never its `long_lived`). A new login
/// (a different access token) clears the entry's refresh-failure mark.
fn capture_browser_login(entry: &mut VaultEntry, creds: &OAuthView) {
    if entry.access_token().as_deref() != Some(creds.access_token.as_str()) {
        entry.browser_refresh_failed_ms = 0;
    }
    entry.raw_oauth = creds.raw.clone();
    entry.expires_at_ms = creds.expires_at_ms;
    entry.refresh_token_expires_at_ms = creds.refresh_token_expires_at_ms;
    entry.subscription_type = creds.subscription_type.clone();
}

/// Resolve an access token to a stable account identity: LOCAL MATCH against the vault first
/// (a browser or long-lived token the vault holds), then the cache, then the profile endpoint.
/// A long-lived token has no `user:profile` scope, so the endpoint would answer 403 for it.
async fn resolve_identity(
    state: &AppState,
    access_token: &str,
    cache: &mut std::collections::HashMap<String, Identity>,
) -> Option<Identity> {
    {
        let vault = state.usage_vault.lock().await;
        if let Some((k, kind)) = match_local(&vault.accounts, access_token) {
            let e = &vault.accounts[&k];
            return Some(Identity {
                account_key: k.clone(),
                email: e.email.clone(),
                display_name: e.display_name.clone(),
                local: Some(kind),
            });
        }
    }
    if let Some(id) = cache.get(access_token) {
        return Some(Identity {
            account_key: id.account_key.clone(),
            email: id.email.clone(),
            display_name: id.display_name.clone(),
            local: None,
        });
    }
    let acct = fetch_profile(
        &state.usage_http,
        state.usage_config.profile_url(),
        access_token,
    )
    .await
    .ok()?;
    let ident = account_from_profile(acct)?;
    cache.insert(
        access_token.to_string(),
        Identity {
            account_key: ident.account_key.clone(),
            email: ident.email.clone(),
            display_name: ident.display_name.clone(),
            local: None,
        },
    );
    Some(ident)
}

/// Poll usage for a single vaulted account. Uses the file token for the active
/// account (never refreshes it); refreshes inactive accounts when near expiry.
/// `usage_url` is [`USAGE_URL`] in production; tests point it at a local fake.
async fn poll_one(
    state: &AppState,
    account_key: &str,
    is_active: bool,
    ident_cache: &mut std::collections::HashMap<String, Identity>,
    usage_url: &str,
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

    // 0. The 429 backoff gate. It sits ABOVE all token handling, so a rate-limited account
    //    gets no usage request, no refresh and no credentials read until its Retry-After has
    //    passed, on the active path (file token) and the inactive path (refresh) alike.
    //    Operator rule 2026-10-04; on 2026-10-01 asking every 180 s through a 429 grew the
    //    Retry-After from 1172 s to 1782 s and kept the active account unmeasured for hours.
    let now = now_millis();
    let until = effective_backoff_until_ms(entry.rate_limited_until_ms, now);
    if until != entry.rate_limited_until_ms {
        // Expired (→ 0) or cut back to the 6 h cap: write the corrected stamp down, so a cut
        // stamp runs out instead of being re-cut forever and the file says what is in force.
        if until > 0 {
            tracing::warn!(
                account = %label_for(cfg, &entry),
                stored_until_ms = entry.rate_limited_until_ms,
                until = %fmt_local_ms(until),
                until_ms = until,
                "usage 429 backoff was stamped more than {MAX_RETRY_AFTER_SECS} s ahead (a bad \
                 Retry-After, a clock moved back, or a vault from another host); cut to the cap"
            );
        }
        let mut vault = state.usage_vault.lock().await;
        if let Some(e) = vault.accounts.get_mut(account_key) {
            e.rate_limited_until_ms = until;
            if until == 0 {
                e.retry_after_secs = 0;
            } else {
                e.retry_after_secs = e.retry_after_secs.min(MAX_RETRY_AFTER_SECS as i64);
            }
        }
        vault.save_or_warn("poll cycle: usage 429 backoff expired or capped");
    }
    if until > 0 {
        tracing::debug!(
            account_key,
            until_ms = until,
            "usage 429 backoff in force; not polling this account"
        );
        // Stale with last-known numbers, exactly as a failed fetch reads: failover never
        // treats it as a measured (let alone 0%) account.
        let mut u = degraded(
            account_key,
            label_for(cfg, &entry),
            entry.email.clone(),
            entry.subscription_type.clone(),
            is_active,
            !entry.excluded_from_auto,
            &last_known,
        );
        u.rate_limited_until_ms = until;
        u.retry_after_secs = entry.retry_after_secs.min(MAX_RETRY_AFTER_SECS as i64);
        return u;
    }

    // Decide which token to use.
    let mut needs_login = false;
    // The credential this account runs on is its LONG-LIVED token: inference scope only, so the
    // usage endpoint cannot be asked (403). No usage request and no refresh for it.
    let mut long_lived_cred = false;
    let ll_usable = entry.usable_long_lived(now_millis()).is_some();
    if is_active {
        // Active account: use the file's token directly (never refresh here).
        if let Some(creds) = read_creds(&cfg.credential_path()) {
            if entry.is_long_lived_token(&creds.access_token) {
                long_lived_cred = true;
            } else {
                token = Some(creds.access_token);
            }
        }
    } else {
        // Inactive: refresh if the cached access token is missing or near expiry.
        let near_expiry = entry.expires_at_ms <= now_millis() + cfg.refresh_margin_secs * 1000;
        if token.is_none() || near_expiry {
            // Belt-and-braces: re-read the live file and resolve its identity
            // RIGHT NOW — if this account just became the active login (operator
            // switched mid-cycle), never refresh it; use the file token.
            let live = read_creds(&cfg.credential_path());
            let now = now_millis();
            let browser_dead = entry.refresh_token().is_none()
                || entry.browser_refresh_failed_ms > 0
                || (entry.refresh_token_expires_at_ms > 0
                    && entry.refresh_token_expires_at_ms <= now);
            // An account that lives on its long-lived token has nothing to refresh, so the live
            // file is matched against the vault only: no profile request is spent on it, however
            // many such accounts a cycle holds and whatever the live file's token is.
            let live_key = match &live {
                Some(c) if ll_usable && browser_dead => {
                    let vault = state.usage_vault.lock().await;
                    match_local(&vault.accounts, &c.access_token).map(|(k, _)| k)
                }
                Some(c) => resolve_identity(state, &c.access_token, ident_cache)
                    .await
                    .map(|i| i.account_key),
                None => None,
            };
            if live_key.as_deref() == Some(account_key) {
                match live {
                    Some(c) if entry.is_long_lived_token(&c.access_token) => long_lived_cred = true,
                    Some(c) => token = Some(c.access_token),
                    None => {}
                }
            } else if ll_usable && browser_dead {
                // No live browser login to refresh: the long-lived token carries the account.
                long_lived_cred = true;
            } else if let Some(rt) = entry.refresh_token() {
                match refresh_access(client, &cfg.token_urls(), &rt).await {
                    Ok(r) => {
                        persist_refresh(state, account_key, &r).await;
                        token = Some(r.access_token);
                    }
                    Err(e) => {
                        tracing::debug!("refresh failed for {account_key}: {e}");
                        {
                            let mut vault = state.usage_vault.lock().await;
                            if let Some(v) = vault.accounts.get_mut(account_key) {
                                v.browser_refresh_failed_ms = now;
                            }
                            vault.save_or_warn("poll cycle: browser refresh failed");
                        }
                        if ll_usable {
                            long_lived_cred = true;
                        } else {
                            needs_login = true;
                        }
                    }
                }
            } else {
                needs_login = true;
            }
        }
    }

    if long_lived_cred {
        return long_lived_row(
            account_key,
            label_for(cfg, &entry),
            &entry,
            is_active,
            now_millis(),
        );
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
            rate_limited_until_ms: 0,
            retry_after_secs: 0,
            nopoll: false,
            nopoll_until_ms: None,
            nopoll_reason: None,
            usage_unmeasurable: false,
            token_expires_at_ms: None,
            usage_source: None,
            usage_status: None,
            capped_until_ms: 0,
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

    match fetch_usage(client, usage_url, &token).await {
        Ok((u, request_id)) => {
            let five = u
                .five_hour
                .map(|w| w.to_window())
                .unwrap_or_else(UsageWindow::absent);
            let seven = u
                .seven_day
                .map(|w| w.to_window())
                .unwrap_or_else(UsageWindow::absent);
            tracing::info!(
                account = %label,
                active = is_active,
                request_id = request_id.as_deref().unwrap_or("none"),
                five_hour = %fmt_window(&five),
                seven_day = %fmt_window(&seven),
                "usage endpoint answered 200"
            );
            let now = now_millis();
            {
                let mut vault = state.usage_vault.lock().await;
                if let Some(e) = vault.accounts.get_mut(account_key) {
                    e.last_ok_ms = now;
                    // A measurement ends any backoff.
                    e.rate_limited_until_ms = 0;
                    e.retry_after_secs = 0;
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
                rate_limited_until_ms: 0,
                retry_after_secs: 0,
                nopoll: false,
                nopoll_until_ms: None,
                nopoll_reason: None,
                usage_unmeasurable: false,
                token_expires_at_ms: None,
                usage_source: None,
                usage_status: None,
                capped_until_ms: 0,
            }
        }
        Err(UsageFetchError::RateLimited {
            retry_after,
            request_id,
            detail,
        }) => {
            use rand::Rng;
            let now = now_millis();
            // `entry` is the snapshot taken before the gate above cleared an expired backoff
            // in the vault, so it still holds the last backoff (0 after a good answer).
            let prev_secs = u64::try_from(entry.retry_after_secs).unwrap_or(0);
            let secs = retry_after_backoff_secs(retry_after.as_deref(), now, prev_secs);
            let jitter_ms =
                rand::thread_rng().gen_range(RETRY_AFTER_JITTER_MIN_MS..=RETRY_AFTER_JITTER_MAX_MS);
            let until = backoff_until_ms(now, secs, jitter_ms);
            {
                let mut vault = state.usage_vault.lock().await;
                if let Some(e) = vault.accounts.get_mut(account_key) {
                    e.rate_limited_until_ms = until;
                    e.retry_after_secs = secs as i64;
                }
                vault.save_or_warn("poll cycle: usage 429 backoff");
            }
            // WARN, not debug: this is the line that says why an account reads unmeasured.
            // The header is server text, not a credential; it is clipped only to bound the line.
            let header: String = retry_after
                .as_deref()
                .unwrap_or("missing")
                .chars()
                .take(64)
                .collect();
            tracing::warn!(
                account = %label,
                active = is_active,
                retry_after = %header,
                request_id = request_id.as_deref().unwrap_or("none"),
                response = %detail,
                backoff_secs = secs,
                until = %fmt_local_ms(until),
                until_ms = until,
                "usage endpoint answered 429 for this account; no usage request for it until {}",
                fmt_local_ms(until)
            );
            let mut u = degraded(
                account_key,
                label,
                email,
                subscription_type,
                is_active,
                auto_enabled,
                &last_known,
            );
            u.rate_limited_until_ms = until;
            u.retry_after_secs = secs as i64;
            u
        }
        Err(e) => {
            // WARN: a non-429 failure also leaves the row unmeasured, and the operator must be
            // able to see what the server said (2026-11-08).
            tracing::warn!(account = %label, "usage fetch failed: {e}");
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

/// `54%` for a measured window, `none` for a window the endpoint answered `null` for.
fn fmt_window(w: &UsageWindow) -> String {
    if w.open {
        format!("{:.0}%", w.utilization)
    } else {
        "none".to_string()
    }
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
        // The 429 paths set these on the returned row; every other degraded read has none.
        rate_limited_until_ms: 0,
        retry_after_secs: 0,
        nopoll: false,
        nopoll_until_ms: None,
        nopoll_reason: None,
        usage_unmeasurable: false,
        token_expires_at_ms: None,
        usage_source: None,
        usage_status: None,
        capped_until_ms: 0,
    }
}

/// The row for an account whose credential is its long-lived token: the poller sends it no
/// usage request. With a valid stream reading (taken from its own turns while it was active,
/// kept until its weekly reset passes) the row is a real weekly measurement (`Fresh`,
/// `usage_source: "stream"`, no 5h window); without one its usage is unknown (`Stale`, empty
/// windows), and only the cap-driven fallback may pick it.
fn long_lived_row(
    account_key: &str,
    label: String,
    entry: &VaultEntry,
    is_active: bool,
    now_ms: i64,
) -> AccountUsage {
    let mut u = degraded(
        account_key,
        label,
        entry.email.clone(),
        entry.subscription_type.clone(),
        is_active,
        !entry.excluded_from_auto,
        &None,
    );
    u.five_hour = UsageWindow::absent();
    u.seven_day = UsageWindow::absent();
    u.usage_unmeasurable = true;
    if let Some(r) = entry.stream_reading.as_ref().filter(|r| r.valid(now_ms)) {
        let pct = if r.capped() {
            r.seven_day_pct.max(100.0)
        } else {
            r.seven_day_pct
        };
        u.seven_day = UsageWindow {
            utilization: pct,
            resets_at_ms: r.resets_at_ms,
            open: true,
        };
        u.state = UsageState::Fresh;
        u.updated_at_ms = r.at_ms;
        u.usage_source = Some("stream".into());
        u.usage_status = Some(r.status.clone()).filter(|s| !s.is_empty());
    }
    annotate_row(&mut u, entry, now_ms);
    u
}

/// The long-lived token's expiry and the cap mark, on every row (neither is a secret).
fn annotate_row(u: &mut AccountUsage, entry: &VaultEntry, now_ms: i64) {
    u.token_expires_at_ms = entry
        .long_lived
        .as_ref()
        .filter(|l| !l.access_token.is_empty())
        .map(|l| l.expires_ms);
    u.capped_until_ms = if entry.capped_until_ms > now_ms {
        entry.capped_until_ms
    } else {
        0
    };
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
///    because any live login beats a dead one. Likewise a CAPPED active login
///    (100% on either window) with no eligible account below the threshold
///    moves to the eligible account with the most headroom on both windows
///    that is not itself capped.
/// 3. **FINAL PRE-CAP tier** (Captain, 11 Dec 2026: "if you switch to an account
///    at 90%, you need to swap again at 95% first, as often you will hit your cap
///    before you can change at 99% and everything blocks. Run all the accounts to
///    95%, before going past 95% and getting the last remaining token usage").
///    When no eligible account is below `threshold` and the active account is at
///    or over `final_threshold` (default 98), swap BEFORE the cap to the eligible
///    account with the most headroom (both windows) that is still below
///    `final_threshold` and not itself capped. The account left behind is at or
///    over `final_threshold`, so this tier can never swap back onto it. The 100%
///    capped relief above stays as the last resort when no reserve is below
///    `final_threshold`.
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
#[cfg(test)]
fn select_swap_target<'a>(
    results: &'a [AccountUsage],
    active_key: &str,
    threshold: f64,
    final_threshold: f64,
    windows: &[String],
    prefer_last_emails: &[String],
) -> Option<&'a AccountUsage> {
    select_swap(
        results,
        active_key,
        threshold,
        final_threshold,
        windows,
        prefer_last_emails,
    )
    .map(|(t, _)| t)
}

/// Which rule of [`select_swap`] chose the target. It names the swap in the log and
/// decides whether the anti-thrash cooldown may hold it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum SwapTier {
    /// A 0%-weekly account, primed to start its weekly clock.
    Prime,
    /// The active account is at/over the threshold (or dead) and a reserve is below it.
    Relieve,
    /// No reserve below the threshold; the active account is at/over the final
    /// pre-cap threshold, and the target is still below it.
    FinalPreCap,
    /// No reserve below the threshold and none chosen by the final tier: a dead or
    /// capped (100%) active login moves to the most-headroom reserve.
    LastResort,
    /// No measured reserve qualifies and the active account must move (dead, capped, cap-marked
    /// or over the threshold): a long-lived reserve with no reading yet (operator, 23 Dec 2026).
    /// `capped` = the active account can do no work (capped or dead).
    LongLivedFallback { capped: bool },
}

impl SwapTier {
    /// The reason logged with the swap. The pre-existing tiers keep their strings.
    fn why(self) -> &'static str {
        match self {
            SwapTier::Prime => "prime 0% weekly",
            SwapTier::Relieve => "relieve active",
            SwapTier::FinalPreCap => {
                "final pre-cap: active at/over the final threshold; no reserve under threshold"
            }
            SwapTier::LastResort => "relieve capped active; no reserve under threshold",
            SwapTier::LongLivedFallback { .. } => {
                "cap-driven fallback: a long-lived reserve with no reading yet"
            }
        }
    }

    /// Whether this swap goes ahead even while the anti-thrash cooldown is running.
    ///
    /// Only the final pre-cap tier does. The fleet burns an active account's 5h window
    /// by about 0.4-0.65 points a minute (see [`FIVE_HOUR_HEADROOM_MARGIN_PCT`]), so the
    /// 900 s cooldown is 6-10 points: an account swapped onto at 95% can pass 98% and
    /// cap inside the window, which is the block the Captain described. The tier cannot
    /// thrash: it fires only from an account at/over the final threshold onto one below
    /// it, so each bypass uses up one reserve's last band and never swaps back.
    /// The long-lived fallback off a CAPPED or dead active account does too: that account does no
    /// work, so waiting out the cooldown only loses time, and each move marks or measures the
    /// account it leaves, so it cannot swap back onto it.
    fn bypasses_cooldown(self) -> bool {
        matches!(
            self,
            SwapTier::FinalPreCap | SwapTier::LongLivedFallback { capped: true }
        )
    }
}

/// Whether the poller may perform a swap of `tier` now, given the anti-thrash cooldown.
fn swap_allowed_now(tier: SwapTier, last_swap_ms: i64, now_ms: i64, cooldown_secs: i64) -> bool {
    tier.bypasses_cooldown() || !cooldown_blocks(last_swap_ms, now_ms, cooldown_secs)
}

/// [`select_swap_target`]'s rules, returning the tier that chose the target as well (priming on,
/// as the rules' own tests read them; the poller goes through [`select_swap_with`]).
#[cfg(test)]
fn select_swap<'a>(
    results: &'a [AccountUsage],
    active_key: &str,
    threshold: f64,
    final_threshold: f64,
    windows: &[String],
    prefer_last_emails: &[String],
) -> Option<(&'a AccountUsage, SwapTier)> {
    select_swap_with(
        results,
        active_key,
        threshold,
        final_threshold,
        windows,
        prefer_last_emails,
        true,
    )
}

/// [`select_swap`] with the PRIME rule switchable (`UsageConfig::prime_zero_weekly`).
fn select_swap_with<'a>(
    results: &'a [AccountUsage],
    active_key: &str,
    threshold: f64,
    final_threshold: f64,
    windows: &[String],
    prefer_last_emails: &[String],
    prime: bool,
) -> Option<(&'a AccountUsage, SwapTier)> {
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
        .filter(|_| prime)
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
        return Some((t, SwapTier::Prime));
    }

    // 2. Relieve the active account when it is at/over the threshold, OR when its
    //    login is dead (NeedsLogin). A revoked active account keeps its last-known
    //    utilization, so the threshold test alone never fires: on 2026-09-25 the
    //    active login was revoked at 45% and the whole fleet sat on it for 16 h
    //    while two fresh reserves were available (escalation panel7c9e:K0).
    let active = results.iter().find(|u| u.account_key == active_key);
    let active_dead = active.is_some_and(|a| a.state == UsageState::NeedsLogin);
    let active_capped = active.is_some_and(is_capped);
    let active_util = active
        .map(|a| max_util_over_windows(a, windows))
        .unwrap_or(0.0);
    if !active_dead && !active_capped && active_util < threshold {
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
    if let Some(t) = below {
        return Some((t, SwapTier::Relieve));
    }
    if active_dead {
        // Dead active login and every eligible reserve is at/over the threshold: any
        // live login beats a dead one (operator 2026-09-24: include accounts even if
        // they are over 90%). Only a fully capped (100%) reserve is skipped.
        return pick_most_empty(
            results,
            &eligible,
            windows,
            prefer_last_emails,
            100.0,
            threshold,
        )
        .map(|t| (t, SwapTier::LastResort));
    }
    if active_util >= final_threshold {
        // 3. FINAL PRE-CAP tier (Captain, 11 Dec 2026). Every usable reserve is already
        //    at/over the threshold, so the fleet has run every account to it; now take
        //    the last points above it, but move BEFORE the active account caps: the
        //    reserve with the most headroom across both windows that is still below the
        //    final threshold and not capped on either window.
        if let Some(t) = results
            .iter()
            .filter(|u| eligible(u))
            .filter(|u| !is_capped(u))
            .filter(|u| max_util_over_windows(u, windows) < final_threshold)
            .min_by(|a, b| {
                is_prefer_last(a, prefer_last_emails)
                    .cmp(&is_prefer_last(b, prefer_last_emails))
                    .then_with(|| {
                        max_util_all_windows(a)
                            .partial_cmp(&max_util_all_windows(b))
                            .unwrap_or(std::cmp::Ordering::Equal)
                    })
            })
        {
            return Some((t, SwapTier::FinalPreCap));
        }
    }
    if active_capped {
        // CAPPED active login (100% on either window) and every eligible reserve is
        // at/over the threshold: a reserve at 91% still has work in it and the active
        // has none. On 2026-10-14 operator2 hit 100% weekly with 7 reserves at or
        // above 90%, auto-swap on, and the fleet sat still until the XO hand-swapped
        // (escalation failover-stuck-all-reserves-at-threshold). Take the reserve with
        // the most headroom across BOTH windows, never one that is itself capped. A
        // live active between the threshold and 100% still stays put.
        return results
            .iter()
            .filter(|u| eligible(u))
            .filter(|u| !is_capped(u))
            .min_by(|a, b| {
                is_prefer_last(a, prefer_last_emails)
                    .cmp(&is_prefer_last(b, prefer_last_emails))
                    .then_with(|| {
                        max_util_all_windows(a)
                            .partial_cmp(&max_util_all_windows(b))
                            .unwrap_or(std::cmp::Ordering::Equal)
                    })
            })
            .map(|t| (t, SwapTier::LastResort));
    }
    None
}

/// The higher of the 5h and weekly utilizations, whatever `swap_windows` says.
fn max_util_all_windows(u: &AccountUsage) -> f64 {
    u.five_hour.utilization.max(u.seven_day.utilization)
}

/// Whether `u` is at its cap (100%) on either window, so it can do no work now.
fn is_capped(u: &AccountUsage) -> bool {
    max_util_all_windows(u) >= 100.0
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

/// The vault accounts holding a USABLE long-lived token (present, unexpired). Admitted as
/// failover targets by that explicit kind plus expiry only, never by `refreshToken == ""`
/// (a lent short-lived token also has none; panel222b:K0).
fn long_lived_keys(
    accounts: &BTreeMap<String, VaultEntry>,
    now_ms: i64,
) -> std::collections::HashSet<String> {
    accounts
        .iter()
        .filter(|(_, e)| e.usable_long_lived(now_ms).is_some())
        .map(|(k, _)| k.clone())
        .collect()
}

/// The accounts failover may move onto: refresh-capable, or holding a usable long-lived token.
fn swappable_keys(
    accounts: &BTreeMap<String, VaultEntry>,
    now_ms: i64,
) -> std::collections::HashSet<String> {
    let mut s = refresh_capable_keys(accounts);
    s.extend(long_lived_keys(accounts, now_ms));
    s
}

/// The failover candidates with the cap marks applied: a cap-marked reserve is dropped, and a
/// cap-marked active account reads 100% weekly so the capped rules fire for it.
fn candidates_with_marks(
    results: &[AccountUsage],
    active_key: &str,
    swappable: &std::collections::HashSet<String>,
    now_ms: i64,
) -> Vec<AccountUsage> {
    auto_swap_candidates(results, active_key, swappable)
        .into_iter()
        .filter(|u| u.account_key == active_key || u.capped_until_ms <= now_ms)
        .map(|mut u| {
            if u.account_key == active_key && u.capped_until_ms > now_ms {
                u.seven_day.utilization = u.seven_day.utilization.max(100.0);
            }
            u
        })
        .collect()
}

/// Whether the active account must move even with no measured reserve to take: it is dead
/// (NeedsLogin), capped (100%, a `rejected` reading, or a cap mark), or at/over the threshold on
/// a real reading.
fn active_needs_relief(c: &[AccountUsage], active_key: &str, cfg: &UsageConfig) -> bool {
    let Some(a) = c.iter().find(|u| u.account_key == active_key) else {
        return false;
    };
    a.state == UsageState::NeedsLogin
        || is_capped(a)
        || (a.state == UsageState::Fresh
            && max_util_over_windows(a, &cfg.swap_windows) >= cfg.swap_threshold_pct)
}

/// The cap-driven FALLBACK (operator, 23 Dec 2026): a long-lived reserve with NO reading yet
/// (its usage unknown), not cap-marked, auto-enabled, never the active one. Round robin: the
/// account least recently active goes first (prefer-last accounts last).
fn pick_long_lived_fallback(
    results: &[AccountUsage],
    active_key: &str,
    accounts: &BTreeMap<String, VaultEntry>,
    prefer_last_emails: &[String],
    now_ms: i64,
) -> Option<String> {
    results
        .iter()
        .filter(|u| u.account_key != active_key && u.auto_enabled)
        .filter(|u| u.state != UsageState::Fresh && u.state != UsageState::NeedsLogin)
        .filter_map(|u| accounts.get(&u.account_key).map(|e| (u, e)))
        .filter(|(_, e)| e.usable_long_lived(now_ms).is_some() && e.capped_until_ms <= now_ms)
        .min_by(|(ua, ea), (ub, eb)| {
            is_prefer_last(ua, prefer_last_emails)
                .cmp(&is_prefer_last(ub, prefer_last_emails))
                .then(ea.last_seen_active_ms.cmp(&eb.last_seen_active_ms))
                .then(ua.account_key.cmp(&ub.account_key))
        })
        .map(|(u, _)| u.account_key.clone())
}

/// The whole target choice: the existing rules over measured accounts (browser logins read
/// from the usage endpoint and long-lived ones read from their own turns), then the cap-driven
/// fallback onto a long-lived reserve with no reading when the active account must move.
/// Returns the target and the tier that chose it.
fn choose_target(
    results: &[AccountUsage],
    active_key: &str,
    accounts: &BTreeMap<String, VaultEntry>,
    cfg: &UsageConfig,
    now_ms: i64,
) -> Option<(String, SwapTier)> {
    let swappable = swappable_keys(accounts, now_ms);
    let candidates = candidates_with_marks(results, active_key, &swappable, now_ms);
    if let Some((t, tier)) = select_swap_with(
        &candidates,
        active_key,
        cfg.swap_threshold_pct,
        cfg.swap_final_threshold_pct,
        &cfg.swap_windows,
        &cfg.prefer_last_emails,
        cfg.prime_zero_weekly,
    ) {
        return Some((t.account_key.clone(), tier));
    }
    if !active_needs_relief(&candidates, active_key, cfg) {
        return None;
    }
    let capped = candidates
        .iter()
        .find(|u| u.account_key == active_key)
        .is_some_and(|a| is_capped(a) || a.state == UsageState::NeedsLogin);
    pick_long_lived_fallback(
        results,
        active_key,
        accounts,
        &cfg.prefer_last_emails,
        now_ms,
    )
    .map(|k| (k, SwapTier::LongLivedFallback { capped }))
}

/// The ACTIVE account runs on its browser login, that login's refresh token expires within
/// `long_lived_handover_secs`, and the account holds a usable long-lived token: move the live
/// file onto the account's own long-lived token before the login lapses.
fn handover_due(
    results: &[AccountUsage],
    active_key: &str,
    accounts: &BTreeMap<String, VaultEntry>,
    cfg: &UsageConfig,
    now_ms: i64,
) -> bool {
    let Some(e) = accounts.get(active_key) else {
        return false;
    };
    let on_browser = results
        .iter()
        .any(|u| u.account_key == active_key && u.is_active && !u.usage_unmeasurable);
    on_browser
        && e.usable_long_lived(now_ms).is_some()
        && e.refresh_token_expires_at_ms > 0
        && e.refresh_token_expires_at_ms <= now_ms + cfg.long_lived_handover_secs * 1000
}

/// Evaluate the failover trigger. In manual mode we only surface a suggestion
/// (via the log); in auto mode we perform the swap (cooldown-gated).
async fn maybe_swap(state: &AppState, results: &[AccountUsage], active_key: Option<&str>) {
    let cfg = &state.usage_config;
    let Some(active_key) = active_key else { return };
    // A switch sequence (checkpoint, swap, resume) is already running: let it finish.
    if crate::account_switch::in_progress(state) {
        return;
    }
    let now = now_millis();
    let accounts = {
        let vault = state.usage_vault.lock().await;
        vault.accounts.clone()
    };
    // "Switch coming": at the announce line the lanes update their checkpoints, so the switch at
    // the threshold finds them written (account_switch.rs).
    if let Some(active) = results.iter().find(|u| u.account_key == active_key) {
        crate::account_switch::maybe_announce(state, active).await;
    }

    // 0. The handover onto the active account's own long-lived token. The same account, so it
    //    is not a failover: it runs in manual mode too and does not start the cooldown.
    if handover_due(results, active_key, &accounts, cfg, now) {
        match perform_swap_with(state, active_key, SwapCred::LongLived, false).await {
            Ok(()) => tracing::info!(
                "active account {active_key}: browser login expires soon; moved onto its own \
                 long-lived token"
            ),
            Err(e) => tracing::warn!("long-lived handover failed: {e}"),
        }
        return;
    }

    let Some((target_key, tier)) = choose_target(results, active_key, &accounts, cfg, now) else {
        return;
    };
    let why = tier.why();
    let target_label = results
        .iter()
        .find(|u| u.account_key == target_key)
        .map(|u| u.label.clone())
        .unwrap_or_else(|| target_key.clone());

    if !state.usage_autoswap.load(Ordering::Relaxed) {
        tracing::info!("manual mode — swap to {} suggested ({})", target_label, why);
        return;
    }

    // Cooldown gate (anti-thrash). Now persisted, so it survives a restart. The final
    // pre-cap tier is not held by it (see `SwapTier::bypasses_cooldown`), nor is a move off a
    // capped or dead active account onto a long-lived reserve.
    let last = state.usage_last_swap_ms.load(Ordering::Relaxed);
    if !swap_allowed_now(tier, last, now, cfg.swap_cooldown_secs) {
        return;
    }
    if tier.bypasses_cooldown() && cooldown_blocks(last, now, cfg.swap_cooldown_secs) {
        tracing::info!(
            "swap to {} goes ahead inside the anti-thrash cooldown ({})",
            target_label,
            why
        );
    }
    // A move before the cap is a PLANNED switch: the lanes checkpoint first (up to
    // `checkpoint_timeout_secs`), then the file is written, then they are told to resume. At the
    // final threshold, or off a capped or dead account, nothing waits. In the background, so the
    // poller is never held by the lanes.
    let planned = matches!(
        tier,
        SwapTier::Prime | SwapTier::Relieve | SwapTier::LongLivedFallback { capped: false }
    );
    tracing::info!(
        planned,
        "auto-swap active account → {} ({}): starting the switch sequence",
        target_key,
        why
    );
    crate::account_switch::spawn_switch(state, target_key, planned, why.to_string());
}

/// What `POST /usage/capped` did.
#[derive(Debug, Serialize)]
pub struct CappedOutcome {
    pub active: String,
    pub capped_until_ms: i64,
    pub target: Option<String>,
    pub swapped: bool,
    pub why: Option<String>,
    pub error: Option<String>,
}

/// The cap-driven switch for an account whose usage cannot be read (operator, 23 Dec 2026):
/// the outside guard saw the XO stop on a rate_limit error. Mark the ACTIVE account capped until
/// `resets_at_ms` (else, when its weekly reading is itself capped, that reading's reset; else
/// `cap_mark_default_secs` from now)
/// and swap to the best target (the normal rules first, then a long-lived reserve with no
/// reading, round robin). An explicit caller's action, like `/usage/swap`: it does not wait for
/// AUTO mode or the cooldown.
pub async fn mark_active_capped(
    state: &AppState,
    resets_at_ms: Option<i64>,
) -> anyhow::Result<CappedOutcome> {
    let cfg = &state.usage_config;
    let now = now_millis();
    let snapshot = (*state.usage.load_full()).clone();
    let active = snapshot
        .iter()
        .find(|u| u.is_active)
        .map(|u| u.account_key.clone())
        .ok_or_else(|| anyhow::anyhow!("no active account in the usage snapshot"))?;
    let (until, accounts) = {
        let mut vault = state.usage_vault.lock().await;
        let e = vault
            .accounts
            .get_mut(&active)
            .ok_or_else(|| anyhow::anyhow!("active account is not in the vault"))?;
        // The weekly reset only when the weekly reading itself says the week is spent: a stop
        // can be a shorter window's, and a weekly mark would hold the account for days.
        let from_reading = e
            .stream_reading
            .as_ref()
            .filter(|r| r.valid(now) && r.capped())
            .and_then(|r| r.resets_at_ms);
        let from_row = snapshot
            .iter()
            .find(|u| u.account_key == active)
            .filter(|u| u.seven_day.utilization >= 100.0)
            .and_then(|u| u.seven_day.resets_at_ms)
            .filter(|r| *r > now);
        let until = resets_at_ms
            .filter(|r| *r > now)
            .or(from_reading)
            .or(from_row)
            .unwrap_or(now + cfg.cap_mark_default_secs * 1000);
        e.capped_until_ms = until;
        vault.save_or_warn("usage capped: cap mark on the active account");
        (until, vault.accounts.clone())
    };
    tracing::warn!(
        account = %active,
        until = %fmt_local_ms(until),
        "active account marked capped until reset (rate_limit stop reported)"
    );
    let mut rows = snapshot;
    for u in rows.iter_mut() {
        if u.account_key == active {
            u.capped_until_ms = until;
        }
    }
    state.usage.store(std::sync::Arc::new(rows.clone()));
    let mut out = CappedOutcome {
        active: active.clone(),
        capped_until_ms: until,
        target: None,
        swapped: false,
        why: None,
        error: None,
    };
    if let Some((t, tier)) = choose_target(&rows, &active, &accounts, cfg, now) {
        out.target = Some(t.clone());
        out.why = Some(tier.why().to_string());
        // Unplanned (the account is already capped): swap now, then tell the lanes to resume
        // from their periodic checkpoints.
        match crate::account_switch::switch(state, &t, false, tier.why()).await {
            Ok(_) => out.swapped = true,
            Err(e) => out.error = Some(e.to_string()),
        }
    } else {
        broadcast_usage_feed(state);
    }
    Ok(out)
}

// ---- long-lived token import (`POST /usage/import-long-lived`) --------------------------

/// mint + 365 d - 7 d: the broker stops using a token a week before the server would.
pub const LONG_LIVED_LIFETIME_MS: i64 = (365 - 7) * 24 * 3600 * 1000;

/// What an import did. Carries no token: only a short sha256 prefix so the loader can check
/// the broker holds exactly the bytes it sent.
#[derive(Debug, Serialize, PartialEq, Eq)]
pub struct ImportOutcome {
    pub account_key: String,
    pub email: Option<String>,
    pub minted_ms: i64,
    pub expires_ms: i64,
    /// False when the entry already held this token with these dates.
    pub changed: bool,
    pub token_sha256_prefix: String,
}

/// Why an import was refused. The text never contains the token.
#[derive(Debug, PartialEq, Eq)]
pub enum ImportRefused {
    UnknownAccount(String),
    BadToken,
    BadDates,
}

/// The first 12 hex digits of the token's sha256.
pub fn token_fingerprint(token: &str) -> String {
    use sha2::Digest;
    hex::encode(sha2::Sha256::digest(token.as_bytes()))
        .chars()
        .take(12)
        .collect()
}

/// Store `token` as `account`'s long-lived token (operator, 23 Dec 2026). `account` is an email
/// (case-insensitive) or account_key that is ALREADY in the vault: an account is never created
/// here, so a token can only be filed against an account the broker has seen sign in. Idempotent.
/// Never touches `raw_oauth`, the live credentials file, or any other account.
pub async fn import_long_lived(
    state: &AppState,
    account: &str,
    token: &str,
    minted_ms: i64,
    expires_ms: Option<i64>,
) -> Result<ImportOutcome, ImportRefused> {
    if !cfg!(test) && !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_ACCOUNTS").as_deref() == Ok("1")) { return Err(ImportRefused::BadToken); }
    let token = token.trim();
    if token.len() < 20 || token.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err(ImportRefused::BadToken);
    }
    // A sane mint day: after 2025 and not in the future (one day of clock slack).
    if minted_ms < 1_735_689_600_000 || minted_ms > now_millis() + 24 * 3600 * 1000 {
        return Err(ImportRefused::BadDates);
    }
    let expires_ms = expires_ms.unwrap_or(minted_ms + LONG_LIVED_LIFETIME_MS);
    if expires_ms <= minted_ms {
        return Err(ImportRefused::BadDates);
    }
    let Some((key, email)) = resolve_known_account(state, account).await else {
        return Err(ImportRefused::UnknownAccount(account.trim().to_string()));
    };
    let new = LongLivedToken {
        access_token: token.to_string(),
        minted_ms,
        expires_ms,
    };
    let changed = {
        let mut vault = state.usage_vault.lock().await;
        let Some(e) = vault.accounts.get_mut(&key) else {
            return Err(ImportRefused::UnknownAccount(account.trim().to_string()));
        };
        let changed = e.long_lived.as_ref() != Some(&new);
        if changed {
            e.long_lived = Some(new);
            vault.save_or_warn("usage: long-lived token import");
        }
        changed
    };
    tracing::info!(
        account = %email.clone().unwrap_or_else(|| key.clone()),
        changed,
        expires = %fmt_local_ms(expires_ms),
        "long-lived token imported"
    );
    Ok(ImportOutcome {
        account_key: key,
        email,
        minted_ms,
        expires_ms,
        changed,
        token_sha256_prefix: token_fingerprint(token),
    })
}

// ---- usage from a turn's `rate_limit_event` (operator, 23 Dec 2026) ----------------------

/// The weekly reading in one stream-json `rate_limit_event` line, if it carries one:
/// `rate_limit_info.unifiedWindows.seven_day {utilization, resetsAt, status}` (measured by the
/// observer on a long-lived token, 23 Dec: `utilization` is a FRACTION, 0.27 = 27%). An older
/// flat shape (`rate_limit_info.rateLimitType == "seven_day"` with the same keys) is read too.
/// `resetsAt` may be epoch seconds, epoch ms or an RFC 3339 string. Anything else is `None`.
pub fn parse_rate_limit_event(v: &serde_json::Value) -> Option<(f64, Option<i64>, String)> {
    if v.get("type").and_then(|t| t.as_str()) != Some("rate_limit_event") {
        return None;
    }
    let info = v.get("rate_limit_info")?;
    let w = info
        .get("unifiedWindows")
        .and_then(|u| u.get("seven_day"))
        .filter(|w| w.is_object())
        .or_else(|| {
            (info.get("rateLimitType").and_then(|t| t.as_str()) == Some("seven_day"))
                .then_some(info)
        })?;
    let util = w.get("utilization").and_then(|u| u.as_f64())?;
    if !util.is_finite() || util < 0.0 {
        return None;
    }
    let pct = (util * 100.0 * 100.0).round() / 100.0;
    let resets = w.get("resetsAt").and_then(|r| match r {
        serde_json::Value::Number(n) => n.as_f64().map(|x| {
            if x > 1e11 {
                x as i64
            } else {
                (x * 1000.0) as i64
            }
        }),
        serde_json::Value::String(t) => parse_rfc3339_ms(t).or_else(|| {
            t.parse::<f64>().ok().map(|x| {
                if x > 1e11 {
                    x as i64
                } else {
                    (x * 1000.0) as i64
                }
            })
        }),
        _ => None,
    });
    // The WEEKLY window's own status only: an event-level status may be another window's (a
    // shorter window's `rejected` must never cap-mark the weekly one).
    let status = w
        .get("status")
        .and_then(|s| s.as_str())
        .unwrap_or("")
        .chars()
        .take(32)
        .collect();
    Some((pct, resets, status))
}

/// Credit one stream reading to the ACTIVE account (the one in the live credentials file is
/// the one every turn runs on). Ignored within `stream_quiet_after_swap_secs` of a swap (a
/// turn in flight at the swap may report the old account). Stores it in the vault (the row is
/// rebuilt from it each cycle, and failover reads it through the same threshold rules), marks
/// a `rejected` account capped until its reset, and logs the warning at 95% or on
/// `allowed_warning`. Returns whether it was credited.
pub async fn ingest_rate_limit_event(state: &AppState, v: &serde_json::Value) -> bool {
    let Some((pct, resets_at_ms, status)) = parse_rate_limit_event(v) else {
        return false;
    };
    let cfg = &state.usage_config;
    let now = now_millis();
    let last_swap = state.usage_last_swap_ms.load(Ordering::Relaxed);
    if last_swap > 0
        && now >= last_swap
        && now - last_swap < cfg.stream_quiet_after_swap_secs * 1000
    {
        tracing::debug!("rate_limit_event within the post-swap quiet time; not credited");
        return false;
    }
    let Some(active) = state
        .usage
        .load()
        .iter()
        .find(|u| u.is_active)
        .map(|u| (u.account_key.clone(), u.label.clone()))
    else {
        return false;
    };
    let reading = StreamReading {
        seven_day_pct: pct,
        resets_at_ms,
        status: status.clone(),
        at_ms: now,
    };
    {
        let mut vault = state.usage_vault.lock().await;
        let Some(e) = vault.accounts.get_mut(&active.0) else {
            return false;
        };
        if reading.capped() {
            let until = resets_at_ms
                .filter(|r| *r > now)
                .unwrap_or(now + cfg.cap_mark_default_secs * 1000);
            e.capped_until_ms = e.capped_until_ms.max(until);
        }
        e.stream_reading = Some(reading.clone());
        vault.save_or_warn("usage: weekly reading from a turn's rate_limit_event");
    }
    let resets = resets_at_ms.map(fmt_local_ms).unwrap_or_else(|| "?".into());
    if status == "allowed_warning" || reading.capped() || pct >= cfg.swap_threshold_pct {
        tracing::warn!(
            account = %active.1,
            seven_day_pct = pct,
            status = %status,
            resets = %resets,
            "weekly usage is maxing out shortly on the active account (from its own turns); \
             failover swaps at {}%",
            cfg.swap_threshold_pct
        );
    } else {
        tracing::info!(
            account = %active.1,
            seven_day_pct = pct,
            status = %status,
            resets = %resets,
            "weekly usage read from a turn's rate_limit_event"
        );
    }
    true
}

/// What `store_account_reading` stored. No token is in it.
#[derive(Debug, Serialize)]
pub struct ReadingOutcome {
    pub account_key: String,
    pub email: Option<String>,
    pub seven_day_pct: f64,
    pub resets_at_ms: Option<i64>,
    pub status: String,
    pub capped_until_ms: i64,
}

/// Why a reading was refused.
#[derive(Debug, PartialEq, Eq)]
pub enum ReadingRefused {
    UnknownAccount(String),
    BadNumbers,
}

/// Store a weekly reading for a NAMED account, taken from a turn run on that account's own
/// long-lived token (`bin/nostromo-batch-prime.py`; operator, 28 Dec 2026). The broker itself
/// sees a `rate_limit_event` only from the fleet's turns, which are the ACTIVE account's, so a
/// reserve on its long-lived token kept a reading days old or none ("stale" in the panel) while
/// its usage could be read at any time. `account` is an email (case-insensitive) or account_key
/// already in the vault. Numbers only: `seven_day_pct` is a PERCENT (0..100, as the event's
/// fraction x 100), `resets_at_ms` epoch ms and still ahead (a window that has reset is no
/// reading), `status` the weekly window's own. Stored exactly as a reading from the account's
/// own turns (`stream_reading`), so its row and the failover rules read it the same way; a
/// `rejected` one marks the account capped until its reset. Never swaps, never touches a token.
pub async fn store_account_reading(
    state: &AppState,
    account: &str,
    seven_day_pct: f64,
    resets_at_ms: Option<i64>,
    status: &str,
) -> Result<ReadingOutcome, ReadingRefused> {
    let now = now_millis();
    const EIGHT_DAYS_MS: i64 = 8 * 24 * 3600 * 1000;
    if !seven_day_pct.is_finite() || !(0.0..=1000.0).contains(&seven_day_pct) {
        return Err(ReadingRefused::BadNumbers);
    }
    if resets_at_ms.is_some_and(|r| r <= now || r > now + EIGHT_DAYS_MS) {
        return Err(ReadingRefused::BadNumbers);
    }
    let status: String = status
        .chars()
        .filter(|c| c.is_ascii_lowercase() || *c == '_')
        .take(32)
        .collect();
    // An empty name would match a vault entry whose e-mail is empty: it names nobody.
    if account.trim().is_empty() {
        return Err(ReadingRefused::UnknownAccount(String::new()));
    }
    let Some((key, email)) = resolve_known_account(state, account).await else {
        return Err(ReadingRefused::UnknownAccount(
            account.trim().chars().take(120).collect(),
        ));
    };
    let reading = StreamReading {
        seven_day_pct,
        resets_at_ms,
        status: status.clone(),
        at_ms: now,
    };
    let capped_until_ms = {
        let mut vault = state.usage_vault.lock().await;
        let Some(e) = vault.accounts.get_mut(&key) else {
            return Err(ReadingRefused::UnknownAccount(
                account.trim().chars().take(120).collect(),
            ));
        };
        if reading.capped() {
            let until = resets_at_ms
                .unwrap_or(now + state.usage_config.cap_mark_default_secs * 1000);
            e.capped_until_ms = e.capped_until_ms.max(until);
        }
        e.stream_reading = Some(reading);
        let capped = e.capped_until_ms;
        vault.save_or_warn("usage: weekly reading from a turn on the account's own token");
        capped
    };
    tracing::info!(
        account = %email.clone().unwrap_or_else(|| key.clone()),
        seven_day_pct,
        status = %status,
        resets = %resets_at_ms.map(fmt_local_ms).unwrap_or_else(|| "?".into()),
        "weekly usage read from a turn on the account's own token"
    );
    Ok(ReadingOutcome {
        account_key: key,
        email,
        seven_day_pct,
        resets_at_ms,
        status,
        capped_until_ms: if capped_until_ms > now { capped_until_ms } else { 0 },
    })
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

/// Which credential a swap writes.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum SwapCred {
    /// The long-lived token when the account has a usable one and no live browser login with a
    /// fresh reading; otherwise the browser login (`raw_oauth`), as before.
    Auto,
    /// The long-lived token, or refuse (the handover of an active account whose browser login
    /// is about to expire).
    LongLived,
}

/// Swap the live credentials file to `target_key`'s account, under Claude's own
/// mkdir-lock, so every running session moves to it at its next turn. Callable
/// from the poller (auto) and the route/WS handlers (manual).
pub async fn perform_swap(state: &AppState, target_key: &str) -> anyhow::Result<()> {
    perform_swap_with(state, target_key, SwapCred::Auto, true).await
}

/// Whether `target_key`'s current row is a real usage-endpoint reading of its browser login
/// (Fresh and not from the stream): the one case a swap still writes the browser login over a
/// usable long-lived token, so usage stays readable for as long as that login lives.
fn has_fresh_browser_reading(state: &AppState, target_key: &str) -> bool {
    state.usage.load().iter().any(|u| {
        u.account_key == target_key
            && u.state == UsageState::Fresh
            && !u.usage_unmeasurable
            && u.usage_source.is_none()
    })
}

async fn perform_swap_with(
    state: &AppState,
    target_key: &str,
    want: SwapCred,
    stamp_cooldown: bool,
) -> anyhow::Result<()> {
    if !cfg!(test) && !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1") && std::env::var("NOSTROMO_REVIEW_ACCOUNTS").as_deref() == Ok("1")) { anyhow::bail!("review account switching is disabled"); }
    let cfg = &state.usage_config;
    let client = &state.usage_http;
    let now = now_millis();

    let entry = {
        let vault = state.usage_vault.lock().await;
        vault.accounts.get(target_key).cloned()
    };
    let Some(entry) = entry else {
        anyhow::bail!("unknown target account {target_key}");
    };
    let has_ll = entry.usable_long_lived(now).is_some();
    let use_long_lived = match want {
        SwapCred::LongLived => {
            if !has_ll {
                anyhow::bail!("target {target_key} has no usable long-lived token");
            }
            true
        }
        SwapCred::Auto => {
            has_ll
                && !(entry.access_token().is_some() && has_fresh_browser_reading(state, target_key))
        }
    };

    // 1. A browser login: make sure the target has a fresh access token (it's inactive → safe
    //    to refresh). We refresh outside the lock to keep the lock window tiny. A long-lived
    //    token is never refreshed.
    if !use_long_lived {
        let near_expiry = entry.expires_at_ms <= now + cfg.refresh_margin_secs * 1000;
        if near_expiry {
            let Some(rt) = entry.refresh_token() else {
                anyhow::bail!("target {target_key} has no refresh token — needs login");
            };
            let r = refresh_access(client, &cfg.token_urls(), &rt).await?;
            persist_refresh(state, target_key, &r).await;
        }
    }

    // 2. Under Claude's mkdir-lock: capture the outgoing account fresh, then
    //    atomically write the target's credentials.
    let creds_path = cfg.credential_path();
    let lock = ClaudeLock::acquire(&cfg.lock_dir())?;

    // Capture the outgoing active account's freshest tokens into the vault
    // BEFORE overwriting (so we never lose its rotated refresh token). Identity by local match
    // first. A long-lived live file is NOT captured: `raw_oauth` keeps the browser login and
    // `long_lived` is untouched.
    if let Some(outgoing) = read_creds(&creds_path) {
        // We can only key it if we already know its identity; if not, we still
        // keep the previous vault entry for it (captured while it was active).
        let mut ident_cache = std::collections::HashMap::new();
        if let Some(ident) = resolve_identity(state, &outgoing.access_token, &mut ident_cache).await
        {
            if ident.local != Some(CredKind::LongLived) {
                let mut vault = state.usage_vault.lock().await;
                let e = vault
                    .accounts
                    .entry(ident.account_key.clone())
                    .or_insert_with(VaultEntry::default);
                e.account_key = ident.account_key.clone();
                capture_browser_login(e, &outgoing);
                vault.save_or_warn("account swap");
            }
        }
    }

    let target_oauth = {
        let vault = state.usage_vault.lock().await;
        let e = vault
            .accounts
            .get(target_key)
            .ok_or_else(|| anyhow::anyhow!("target vanished from vault"))?;
        if use_long_lived {
            e.long_lived
                .as_ref()
                .ok_or_else(|| anyhow::anyhow!("target's long-lived token vanished"))?
                .creds_object(e)
        } else {
            e.raw_oauth.clone()
        }
    };

    // Write the target credentials atomically at 0600.
    let new_file = serde_json::json!({ "claudeAiOauth": target_oauth });
    write_creds_atomic(&creds_path, &new_file)?;
    drop(lock);

    if stamp_cooldown {
        record_swap_now(state).await;
    }
    // IMMEDIATE feedback: flip `is_active` on the current snapshot + rebroadcast
    // so the panel's "active" tag jumps to the new account (and its ACTIVATE
    // button disappears) right away, instead of looking dead until the next
    // usage poll (up to `usage_poll_interval_secs` later — the "clicking does
    // nothing" symptom). The next poll re-derives everything from the live file
    // and confirms.
    mark_active_now(state, target_key);
    tracing::info!(
        credential = if use_long_lived {
            "long-lived token"
        } else {
            "browser login"
        },
        "swapped credentials → account {target_key}"
    );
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

/// Why [`remove_account`] refused.
#[derive(Debug, PartialEq, Eq)]
pub enum RemoveRefused {
    /// The account is the live login: removing it would only be undone by the
    /// next poll's capture, and the panel must never offer that.
    Active,
    /// No such account in the vault.
    Unknown,
}

/// Forget an inactive account (the ACCOUNTS panel's REMOVE): delete its vault
/// entry, tokens included, persist, drop its row from the snapshot and
/// rebroadcast. Refuses the active account, judged twice: by the snapshot's
/// `is_active` and, fresh, by the credentials file holding this entry's access
/// or refresh token (the operator may have just `/login`ed to it). A removed
/// account returns only if it becomes the live login again or is re-lent
/// (`/sync-claude-accounts`).
pub async fn remove_account(state: &AppState, account_key: &str) -> Result<(), RemoveRefused> {
    if state
        .usage
        .load_full()
        .iter()
        .any(|a| a.account_key == account_key && a.is_active)
    {
        return Err(RemoveRefused::Active);
    }
    let live = read_creds(&state.usage_config.credential_path());
    {
        let mut vault = state.usage_vault.lock().await;
        let Some(entry) = vault.accounts.get(account_key) else {
            return Err(RemoveRefused::Unknown);
        };
        if let Some(live) = &live {
            let live_rt = live.raw.get("refreshToken").and_then(|v| v.as_str());
            let same_access = entry.access_token().as_deref() == Some(live.access_token.as_str());
            let same_refresh = live_rt.is_some() && entry.refresh_token().as_deref() == live_rt;
            if same_access || same_refresh {
                return Err(RemoveRefused::Active);
            }
        }
        vault.accounts.remove(account_key);
        vault.save_or_warn("ACCOUNTS panel: REMOVE");
    }
    let mut v = (*state.usage.load_full()).clone();
    v.retain(|a| a.account_key != account_key);
    state.usage.store(std::sync::Arc::new(v));
    broadcast_usage_feed(state);
    Ok(())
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
                open: true,
            },
            seven_day: UsageWindow::empty(),
            subscription_type: "max".into(),
            is_active: true,
            auto_enabled: true,
            updated_at_ms: 1_787_000_000_000,
            state: UsageState::Fresh,
            rate_limited_until_ms: 1_787_000_415_000,
            retry_after_secs: 415,
            nopoll: true,
            nopoll_until_ms: Some(1_787_000_900_000),
            nopoll_reason: Some("429 storm".into()),
            usage_unmeasurable: false,
            token_expires_at_ms: None,
            usage_source: None,
            usage_status: None,
            capped_until_ms: 0,
        };
        let s = serde_json::to_string(&u).unwrap();
        assert!(!s.contains("accessToken") && !s.contains("access_token"));
        assert!(!s.contains("refreshToken") && !s.contains("refresh_token"));
        assert!(!s.contains("sk-ant"));
    }

    /// The 429 backoff is readable in `GET /usage` (and the term's `usage_feed`) under these
    /// exact names, and a row from an older broker (no such keys) still decodes as "none".
    #[test]
    fn account_usage_exposes_the_rate_limit_fields_by_name() {
        let mut u = mk_usage("a", true);
        u.rate_limited_until_ms = 1_787_000_415_000;
        u.retry_after_secs = 415;
        let v: serde_json::Value = serde_json::to_value(&u).unwrap();
        assert_eq!(
            v["rate_limited_until_ms"],
            serde_json::json!(1_787_000_415_000i64)
        );
        assert_eq!(v["retry_after_secs"], serde_json::json!(415));

        let mut old = v.clone();
        old.as_object_mut().unwrap().remove("rate_limited_until_ms");
        old.as_object_mut().unwrap().remove("retry_after_secs");
        let back: AccountUsage = serde_json::from_value(old).unwrap();
        assert_eq!((back.rate_limited_until_ms, back.retry_after_secs), (0, 0));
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
            rate_limited_until_ms: 0,
            retry_after_secs: 0,
            nopoll: false,
            nopoll_until_ms: None,
            nopoll_reason: None,
            usage_unmeasurable: false,
            token_expires_at_ms: None,
            usage_source: None,
            usage_status: None,
            capped_until_ms: 0,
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
                open: true,
            },
            seven_day: UsageWindow {
                utilization: seven,
                resets_at_ms: None,
                open: true,
            },
            subscription_type: "max".into(),
            is_active: active,
            auto_enabled: auto,
            updated_at_ms: 0,
            state: st,
            rate_limited_until_ms: 0,
            retry_after_secs: 0,
            nopoll: false,
            nopoll_until_ms: None,
            nopoll_reason: None,
            usage_unmeasurable: false,
            token_expires_at_ms: None,
            usage_source: None,
            usage_status: None,
            capped_until_ms: 0,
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
        let raw = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(raw.account_key, "lent");
        let c = auto_swap_candidates(&results, "active", &rc);
        let t = select_swap_target(&c, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "own");

        // With only borrowed reserves there is no automatic target at all.
        let only = vec![results[0].clone(), results[1].clone(), results[2].clone()];
        let c2 = auto_swap_candidates(&only, "active", &rc);
        assert!(select_swap_target(&c2, "active", 90.0, 98.0, &w, &[]).is_none());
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
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());

        let hot = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            mk_acct("unmeasured", 0.0, 0.0, false, UsageState::Stale, true),
            mk_acct("measured", 60.0, 60.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&hot, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());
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
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());
    }

    #[test]
    fn capped_active_with_every_reserve_over_threshold_takes_the_most_headroom() {
        // failover-stuck-all-reserves-at-threshold, 2026-10-14 11:10: operator2 at 100%
        // weekly, autoswap on, every reserve at or above 90%, no swap; the XO hand-swapped.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let mut limited = mk_acct("rate_limited", 0.0, 10.0, false, UsageState::Stale, true);
        limited.rate_limited_until_ms = i64::MAX;
        let results = vec![
            mk_acct("operator2", 40.0, 100.0, true, UsageState::Fresh, true),
            mk_acct("r97", 10.0, 97.0, false, UsageState::Fresh, true),
            mk_acct("r91", 20.0, 91.0, false, UsageState::Fresh, true),
            mk_acct("r94", 5.0, 94.0, false, UsageState::Fresh, true),
            mk_acct("capped", 0.0, 100.0, false, UsageState::Fresh, true),
            // More headroom than any of the above, but none of them is usable.
            mk_acct("dead", 0.0, 5.0, false, UsageState::NeedsLogin, true),
            mk_acct("unmeasured", 0.0, 0.0, false, UsageState::Stale, true),
            limited,
            mk_acct("off", 0.0, 1.0, false, UsageState::Fresh, false),
        ];
        let t = select_swap_target(&results, "operator2", 90.0, 98.0, &w, &[])
            .expect("a capped active account must fail over to the reserve with most headroom");
        assert_eq!(t.account_key, "r91");
    }

    #[test]
    fn capped_active_still_prefers_a_reserve_under_the_threshold() {
        // Unchanged behaviour: with a reserve below the threshold, the old relieve
        // ordering decides, and the over-threshold fallback never runs.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 40.0, 100.0, true, UsageState::Fresh, true),
            mk_acct("r91", 10.0, 91.0, false, UsageState::Fresh, true),
            mk_acct("r85", 50.0, 85.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "r85");
    }

    #[test]
    fn capped_on_a_window_outside_swap_windows_still_fails_over() {
        // 100% on the 5h window stops the account even when only the weekly window
        // arms the threshold trigger.
        let w = vec!["seven_day".to_string()];
        let results = vec![
            mk_acct("active", 100.0, 60.0, true, UsageState::Fresh, true),
            mk_acct("r92", 10.0, 92.0, false, UsageState::Fresh, true),
            // Weekly 91 (most headroom on the armed window) but 5h at its cap.
            mk_acct("capped5h", 100.0, 91.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(
            t.account_key, "r92",
            "never onto a reserve capped on a window"
        );
    }

    #[test]
    fn capped_active_with_no_usable_reserve_does_not_swap() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 40.0, 100.0, true, UsageState::Fresh, true),
            mk_acct("capped", 0.0, 100.0, false, UsageState::Fresh, true),
            mk_acct("dead", 0.0, 5.0, false, UsageState::NeedsLogin, true),
            mk_acct("stale", 0.0, 5.0, false, UsageState::Stale, true),
            mk_acct("off", 0.0, 5.0, false, UsageState::Fresh, false),
        ];
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());
    }

    // ---- Final pre-cap tier (Captain, 11 Dec 2026) --------------------------------------
    // "if you switch to an account at 90%, you need to swap again at 95% first, as often
    // you will hit your cap before you can change at 99% and everything blocks. Run all
    // the accounts to 95%, before going past 95% and getting the last remaining token
    // usage". Runtime config: swap_threshold_pct 95, swap_final_threshold_pct 98.

    /// Normal tier, unchanged: at 95 the fleet moves to the most-empty reserve under 95;
    /// below 95 it stays put, and the final tier never pre-empts a reserve under 95.
    #[test]
    fn pre_cap_normal_tier_swaps_at_95_to_the_most_empty_reserve_under_95() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let reserves = |active5h: f64| {
            vec![
                mk_acct("active", active5h, 60.0, true, UsageState::Fresh, true),
                mk_acct("r94", 10.0, 94.0, false, UsageState::Fresh, true),
                mk_acct("r50", 20.0, 50.0, false, UsageState::Fresh, true),
                mk_acct("r96", 5.0, 96.0, false, UsageState::Fresh, true),
            ]
        };
        let hot = reserves(95.0);
        let (t, tier) = select_swap(&hot, "active", 95.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "r50");
        assert_eq!(tier, SwapTier::Relieve);
        assert!(
            !tier.bypasses_cooldown(),
            "the normal tier keeps the cooldown"
        );

        assert!(select_swap(&reserves(94.9), "active", 95.0, 98.0, &w, &[]).is_none());

        // Active at 98 with a reserve still under 95: the normal tier wins, so every
        // account is run to 95 before any account is taken past it.
        let at98 = reserves(98.0);
        let (t, tier) = select_swap(&at98, "active", 95.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "r50");
        assert_eq!(tier, SwapTier::Relieve);
    }

    /// Final tier: every usable reserve at/over 95 and the active at 98 → swap before the
    /// cap to the usable reserve with the most headroom still under 98.
    #[test]
    fn pre_cap_final_tier_at_98_takes_the_most_headroom_under_98() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let mut limited = mk_acct("rate_limited", 0.0, 10.0, false, UsageState::Stale, true);
        limited.rate_limited_until_ms = i64::MAX;
        let fleet = |active7d: f64| {
            vec![
                mk_acct("active", 40.0, active7d, true, UsageState::Fresh, true),
                mk_acct("r97", 10.0, 97.0, false, UsageState::Fresh, true),
                mk_acct("r95", 30.0, 95.0, false, UsageState::Fresh, true),
                mk_acct("r96", 5.0, 96.0, false, UsageState::Fresh, true),
                // At/over the final threshold: never a final-tier target.
                mk_acct("r98", 0.0, 98.0, false, UsageState::Fresh, true),
                mk_acct("r99", 0.0, 99.5, false, UsageState::Fresh, true),
                // Under 95 weekly but capped on the 5h window: never a target.
                mk_acct("capped5h", 100.0, 50.0, false, UsageState::Fresh, true),
                // More headroom than any of the above, but none of them is usable.
                mk_acct("dead", 0.0, 5.0, false, UsageState::NeedsLogin, true),
                mk_acct("unmeasured", 0.0, 0.0, false, UsageState::Stale, true),
                limited.clone(),
                mk_acct("off", 0.0, 1.0, false, UsageState::Fresh, false),
            ]
        };
        let at98 = fleet(98.0);
        let (t, tier) = select_swap(&at98, "active", 95.0, 98.0, &w, &[])
            .expect("the active at 98 must move before it caps");
        assert_eq!(
            t.account_key, "r95",
            "most headroom across both windows under 98"
        );
        assert_eq!(tier, SwapTier::FinalPreCap);
        assert_eq!(
            select_swap_target(&at98, "active", 95.0, 98.0, &w, &[])
                .unwrap()
                .account_key,
            "r95"
        );

        // Between 95 and 98 with no reserve under 95: stay put and use the account's
        // last points (the Captain: run every account to 95, then past it).
        assert!(select_swap(&fleet(97.9), "active", 95.0, 98.0, &w, &[]).is_none());

        // Never back onto the account it left: once r95 is active and reaches 98, the old
        // active (at 98) is not a target; the next reserve under 98 is.
        let mut next = at98.clone();
        for u in next.iter_mut() {
            u.is_active = u.account_key == "r95";
        }
        next[2].seven_day.utilization = 98.0;
        let (t, tier) = select_swap(&next, "r95", 95.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "r96");
        assert_eq!(tier, SwapTier::FinalPreCap);
    }

    /// No reserve under 98: the final tier does nothing, the active runs on, and only the
    /// 100% capped relief moves it (to the most headroom, never a capped reserve).
    #[test]
    fn pre_cap_no_reserve_under_98_waits_for_the_100_pct_capped_rule() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let fleet = |active7d: f64| {
            vec![
                mk_acct("active", 40.0, active7d, true, UsageState::Fresh, true),
                mk_acct("r99", 10.0, 99.0, false, UsageState::Fresh, true),
                mk_acct("r98", 20.0, 98.5, false, UsageState::Fresh, true),
                mk_acct("capped", 0.0, 100.0, false, UsageState::Fresh, true),
            ]
        };
        assert!(select_swap(&fleet(98.0), "active", 95.0, 98.0, &w, &[]).is_none());
        assert!(select_swap(&fleet(99.9), "active", 95.0, 98.0, &w, &[]).is_none());

        let capped = fleet(100.0);
        let (t, tier) = select_swap(&capped, "active", 95.0, 98.0, &w, &[])
            .expect("a capped active still fails over (the last resort)");
        assert_eq!(t.account_key, "r98");
        assert_eq!(tier, SwapTier::LastResort);
        assert!(!tier.bypasses_cooldown());
    }

    /// The 900 s cooldown would hold an account swapped onto at 95 past its cap (6-10
    /// points per 15 min). The final tier is not held by it; every other tier still is.
    #[test]
    fn pre_cap_final_tier_bypasses_the_cooldown_and_no_other_tier_does() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let last = 1_000_000_000i64;
        let inside = last + 5 * 60 * 1000; // 5 min into a 15 min cooldown
        let after = last + 900 * 1000;
        assert!(
            cooldown_blocks(last, inside, 900),
            "precondition: cooldown running"
        );

        // Swapped onto "b" at 95% five minutes ago; it is now at 98% and every reserve is
        // at/over 95 (the old active "a" is at 95.5 after its own last turns).
        let now_fleet = vec![
            mk_acct("a", 20.0, 95.5, false, UsageState::Fresh, true),
            mk_acct("b", 98.0, 70.0, true, UsageState::Fresh, true),
            mk_acct("c", 10.0, 97.0, false, UsageState::Fresh, true),
        ];
        let (t, tier) = select_swap(&now_fleet, "b", 95.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "a");
        assert_eq!(tier, SwapTier::FinalPreCap);
        assert!(
            swap_allowed_now(tier, last, inside, 900),
            "the final pre-cap swap must not wait out the cooldown"
        );

        for held in [SwapTier::Prime, SwapTier::Relieve, SwapTier::LastResort] {
            assert!(
                !swap_allowed_now(held, last, inside, 900),
                "{held:?} is still held by the cooldown"
            );
            assert!(swap_allowed_now(held, last, after, 900));
        }
        assert!(swap_allowed_now(SwapTier::FinalPreCap, last, after, 900));
        assert!(
            swap_allowed_now(SwapTier::Relieve, 0, inside, 900),
            "never swapped"
        );
    }

    /// An existing config file without the new key still parses, and the tier defaults to
    /// 98; a file that sets it is honoured.
    #[test]
    fn config_without_swap_final_threshold_defaults_to_98() {
        let old: UsageConfig = serde_json::from_str(
            r#"{
                "_comment": "written before the final pre-cap tier existed",
                "swap_threshold_pct": 95,
                "swap_windows": ["five_hour", "seven_day"],
                "swap_cooldown_secs": 900
            }"#,
        )
        .expect("an old config file still parses");
        assert_eq!(old.swap_threshold_pct, 95.0);
        assert_eq!(old.swap_final_threshold_pct, 98.0);
        assert_eq!(UsageConfig::default().swap_final_threshold_pct, 98.0);
        let empty: UsageConfig = serde_json::from_str("{}").unwrap();
        assert_eq!(empty.swap_final_threshold_pct, 98.0);

        let set: UsageConfig =
            serde_json::from_str(r#"{"swap_final_threshold_pct": 97.5}"#).unwrap();
        assert_eq!(set.swap_final_threshold_pct, 97.5);
    }

    #[test]
    fn no_swap_when_active_healthy_and_no_fresh_weekly() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("b", 20.0, 25.0, false, UsageState::Fresh, true),
        ];
        // Active well under threshold and no 0%-weekly account → no swap.
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &prefer).unwrap();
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
        let t2 = select_swap_target(&only, "active", 90.0, 98.0, &w, &prefer).unwrap();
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
            let t = select_swap_target(&results, "account_org.aus", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).unwrap();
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
        let t = select_swap_target(&c, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "near");
    }

    #[test]
    fn prime_skips_a_zero_weekly_account_near_its_5h_cap() {
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let results = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            mk_acct("fresh_near", 80.0, 0.0, false, UsageState::Fresh, true),
        ];
        assert!(select_swap_target(&results, "active", 90.0, 98.0, &w, &[]).is_none());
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &prefer).unwrap();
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
        let t = select_swap_target(&results, "active", 90.0, 98.0, &w, &prefer).unwrap();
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
        let t2 = select_swap_target(&only, "active", 90.0, 98.0, &w, &prefer).unwrap();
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
        // Unspecified fields fall back to defaults (container #[serde(default)]). 95, not 90
        // (operator, 23 Dec 2026: "make the swap threshold 95%").
        assert_eq!(cfg.swap_threshold_pct, 95.0);
        assert_eq!(cfg.swap_final_threshold_pct, 98.0);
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

    #[tokio::test]
    async fn remove_account_forgets_an_inactive_account_and_refuses_the_active_one() {
        let mut state = crate::state::AppState::for_test();
        // Never read the operator's real ~/.nostromo-review-agent/.credentials.json from a test.
        std::sync::Arc::get_mut(&mut state.inner)
            .expect("fresh test state")
            .usage_config
            .credential_path = Some("/nonexistent/nostromo-test/.credentials.json".into());
        {
            let mut v = state.usage_vault.lock().await;
            for k in ["a", "b"] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        raw_oauth: serde_json::json!({"accessToken": format!("at-{k}")}),
                        ..VaultEntry::default()
                    },
                );
            }
        }
        state.usage.store(std::sync::Arc::new(vec![
            mk_usage("a", true),
            mk_usage("b", false),
        ]));

        assert_eq!(
            remove_account(&state, "a").await,
            Err(RemoveRefused::Active)
        );
        assert_eq!(
            remove_account(&state, "zz").await,
            Err(RemoveRefused::Unknown)
        );
        assert!(state.usage_vault.lock().await.accounts.contains_key("a"));

        assert_eq!(remove_account(&state, "b").await, Ok(()));
        let v = state.usage_vault.lock().await;
        assert!(
            !v.accounts.contains_key("b"),
            "vault entry (and its tokens) gone"
        );
        assert!(
            v.accounts.contains_key("a"),
            "the active account is untouched"
        );
        let saved = std::fs::read_to_string(v.save_path.as_ref().unwrap()).unwrap();
        assert!(!saved.contains("at-b"), "the removal is persisted");
        drop(v);
        let snap = state.usage.load_full();
        assert_eq!(snap.len(), 1);
        assert_eq!(snap[0].account_key, "a");
    }

    #[tokio::test]
    async fn remove_account_refuses_the_account_in_the_credentials_file() {
        // The snapshot says inactive, but the live credentials file holds this
        // account's token (the operator just /logged in to it): refuse.
        let dir = std::env::temp_dir().join(format!("nostromo-remove-live-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let creds = dir.join(".credentials.json");
        std::fs::write(
            &creds,
            r#"{"claudeAiOauth":{"accessToken":"at-x","refreshToken":"rt-x","expiresAt":0}}"#,
        )
        .unwrap();
        let mut state = crate::state::AppState::for_test();
        std::sync::Arc::get_mut(&mut state.inner)
            .expect("fresh test state")
            .usage_config
            .credential_path = Some(creds.to_string_lossy().into());
        {
            let mut v = state.usage_vault.lock().await;
            v.accounts.insert(
                "x".into(),
                VaultEntry {
                    account_key: "x".into(),
                    raw_oauth: serde_json::json!({"accessToken": "old", "refreshToken": "rt-x"}),
                    ..VaultEntry::default()
                },
            );
        }
        state
            .usage
            .store(std::sync::Arc::new(vec![mk_usage("x", false)]));
        assert_eq!(
            remove_account(&state, "x").await,
            Err(RemoveRefused::Active)
        );
        assert!(state.usage_vault.lock().await.accounts.contains_key("x"));
        std::fs::remove_dir_all(&dir).ok();
    }

    // ---- 429 backoff: a local fake of api/oauth/usage that counts requests ----------------

    /// What the fake usage endpoint answers. `RateLimited(None)` omits Retry-After.
    #[derive(Clone)]
    enum FakeReply {
        RateLimited(Option<&'static str>),
        Ok,
    }

    struct FakeUsage {
        url: String,
        hits: std::sync::Arc<std::sync::atomic::AtomicUsize>,
        reply: std::sync::Arc<std::sync::Mutex<FakeReply>>,
    }

    impl FakeUsage {
        fn hits(&self) -> usize {
            self.hits.load(Ordering::SeqCst)
        }
        fn set(&self, r: FakeReply) {
            *self.reply.lock().unwrap() = r;
        }
    }

    /// Serve a fake `GET /api/oauth/usage` on 127.0.0.1:<ephemeral>. Every request is counted
    /// BEFORE it is answered, so `hits()` is the number of requests the poller actually sent.
    async fn fake_usage_endpoint(initial: FakeReply) -> FakeUsage {
        use axum::response::IntoResponse;
        let hits = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let reply = std::sync::Arc::new(std::sync::Mutex::new(initial));
        let (h, r) = (hits.clone(), reply.clone());
        let app = axum::Router::new().route(
            "/api/oauth/usage",
            axum::routing::get(move || {
                let (h, r) = (h.clone(), r.clone());
                async move {
                    h.fetch_add(1, Ordering::SeqCst);
                    let now = r.lock().unwrap().clone();
                    match now {
                        FakeReply::RateLimited(Some(ra)) => (
                            axum::http::StatusCode::TOO_MANY_REQUESTS,
                            [(axum::http::header::RETRY_AFTER, ra)],
                            "{\"error\":\"rate_limited\"}",
                        )
                            .into_response(),
                        FakeReply::RateLimited(None) => (
                            axum::http::StatusCode::TOO_MANY_REQUESTS,
                            "{\"error\":\"rate_limited\"}",
                        )
                            .into_response(),
                        FakeReply::Ok => (
                            [(axum::http::header::CONTENT_TYPE, "application/json")],
                            USAGE_SAMPLE,
                        )
                            .into_response(),
                    }
                }
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let _ = axum::serve(listener, app).await;
        });
        FakeUsage {
            url: format!("http://{addr}/api/oauth/usage"),
            hits,
            reply,
        }
    }

    /// A for_test state holding one INACTIVE account whose (fake) access token is a day from
    /// expiry, so `poll_one` neither refreshes it nor reads any credentials file: the only
    /// network call it can make is the usage request to the fake.
    async fn state_with_inactive_account(key: &str) -> crate::state::AppState {
        let state = crate::state::AppState::for_test();
        let mut v = state.usage_vault.lock().await;
        v.accounts.insert(
            key.to_string(),
            VaultEntry {
                account_key: key.to_string(),
                email: Some(format!("{key}@example.com")),
                raw_oauth: serde_json::json!({
                    "accessToken": "fake-access-not-a-token",
                    "refreshToken": "fake-refresh-not-a-token",
                }),
                expires_at_ms: now_millis() + 24 * 3600 * 1000,
                ..Default::default()
            },
        );
        drop(v);
        state
    }

    /// The operator's rule (2026-10-04): on a 429, read the Retry-After and do not ask again
    /// until it has elapsed. The old poller asked again on the very next cycle (and every 180 s
    /// after), which is how Retry-After grew from 1172 s to 1782 s on 2026-10-01.
    #[tokio::test]
    async fn a_429_stops_all_requests_for_that_account_until_retry_after() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(Some("415"))).await;
        let state = state_with_inactive_account("acct").await;
        let mut cache = std::collections::HashMap::new();

        // 1. The first poll asks once and is told 429, Retry-After 415.
        poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1, "the first poll sends exactly one request");

        // 2. The next cycles are inside the 415 s: NO request at all.
        poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(
            fake.hits(),
            1,
            "a rate-limited account must not be asked again before its Retry-After has elapsed"
        );

        // The row says so, and the instant is Retry-After plus 1-5 s of jitter.
        let after = now_millis();
        assert_eq!(u.retry_after_secs, 415);
        assert!(
            u.rate_limited_until_ms >= after + 415_000 - 1_000
                && u.rate_limited_until_ms <= after + 415_000 + 5_000,
            "until {} is not now+415s+jitter (now {after})",
            u.rate_limited_until_ms
        );
        assert_eq!(
            u.state,
            UsageState::Stale,
            "backed off reads Stale, never Fresh"
        );
        // It is in the vault, which is what survives a restart.
        let stored = state.usage_vault.lock().await.accounts["acct"].clone();
        assert_eq!(stored.rate_limited_until_ms, u.rate_limited_until_ms);
        assert_eq!(stored.retry_after_secs, 415);

        // 3. Once the instant has passed (moved into the past here), the next poll asks again,
        //    and a good answer ends the backoff everywhere.
        state
            .usage_vault
            .lock()
            .await
            .accounts
            .get_mut("acct")
            .unwrap()
            .rate_limited_until_ms = now_millis() - 1;
        fake.set(FakeReply::Ok);
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(
            fake.hits(),
            2,
            "a request is sent once the backoff has passed"
        );
        assert_eq!(u.state, UsageState::Fresh);
        assert_eq!((u.rate_limited_until_ms, u.retry_after_secs), (0, 0));
        let stored = state.usage_vault.lock().await.accounts["acct"].clone();
        assert_eq!(
            (stored.rate_limited_until_ms, stored.retry_after_secs),
            (0, 0)
        );
    }

    /// The ACTIVE account's path (file token) honours the same gate: no request, and no read of
    /// the credentials file either, because the gate sits above all token handling.
    #[tokio::test]
    async fn a_backed_off_active_account_is_not_polled_either() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let state = state_with_inactive_account("act").await;
        let until = now_millis() + 60_000;
        {
            let mut v = state.usage_vault.lock().await;
            let e = v.accounts.get_mut("act").unwrap();
            e.rate_limited_until_ms = until;
            e.retry_after_secs = 60;
        }
        let mut cache = std::collections::HashMap::new();
        let u = poll_one(&state, "act", true, &mut cache, &fake.url).await;
        assert_eq!(
            fake.hits(),
            0,
            "the active account is not asked while backed off"
        );
        assert!(u.is_active);
        assert_eq!(u.state, UsageState::Stale);
        assert_eq!((u.rate_limited_until_ms, u.retry_after_secs), (until, 60));
    }

    /// No usable Retry-After: back off for the documented default, not zero and not forever.
    #[tokio::test]
    async fn a_429_without_retry_after_backs_off_for_the_default() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(None)).await;
        let state = state_with_inactive_account("acct").await;
        let mut cache = std::collections::HashMap::new();
        let before = now_millis();
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(u.retry_after_secs, DEFAULT_RETRY_AFTER_SECS as i64);
        assert!(u.rate_limited_until_ms >= before + 600_000 + 1_000);
        assert!(u.rate_limited_until_ms <= now_millis() + 600_000 + 5_000);
        poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1);
    }

    /// What the endpoint actually sends (2026-11-07, 686 of 695 refusals): 429 "Please try
    /// again later" with `Retry-After: 0`. That is a refusal, not "ask now": the old poller
    /// re-asked every 180 s and the busiest accounts stayed refused for hours. Each further
    /// refusal doubles the wait to the 30 min ceiling; a good answer resets it.
    #[tokio::test]
    async fn a_429_with_retry_after_zero_backs_off_and_escalates_until_a_good_answer() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(Some("0"))).await;
        let state = state_with_inactive_account("acct").await;
        let mut cache = std::collections::HashMap::new();
        async fn expire(state: &crate::state::AppState) {
            state
                .usage_vault
                .lock()
                .await
                .accounts
                .get_mut("acct")
                .unwrap()
                .rate_limited_until_ms = now_millis() - 1;
        }

        // 1. "0" backs off the default, and the next cycle sends nothing.
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(u.retry_after_secs, 600, "Retry-After 0 is not a zero wait");
        assert!(u.rate_limited_until_ms > now_millis() + 590_000);
        poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1, "no request inside the back-off");

        // 2. Each further refusal doubles the wait, up to the 30 min ceiling.
        for want in [1200, 1800, 1800] {
            expire(&state).await;
            let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
            assert_eq!(u.retry_after_secs, want);
        }
        assert_eq!(fake.hits(), 4);

        // 3. A good answer resets it: the next "0" starts again at the default.
        expire(&state).await;
        fake.set(FakeReply::Ok);
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(u.state, UsageState::Fresh);
        fake.set(FakeReply::RateLimited(Some("0")));
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(u.retry_after_secs, 600);
        assert_eq!(fake.hits(), 6);
    }

    /// The backoff survives a broker restart: a new broker that loads the vault the old one
    /// wrote sends no request either.
    #[tokio::test]
    async fn a_429_backoff_survives_a_broker_restart() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(Some("1782"))).await;
        let old = state_with_inactive_account("acct").await;
        let mut cache = std::collections::HashMap::new();
        let u = poll_one(&old, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1);
        let written = old.usage_vault.lock().await.save_path.clone().unwrap();

        // "Restart": a fresh state whose vault is read back from the file the old one saved.
        let new = crate::state::AppState::for_test();
        {
            let mut v = new.usage_vault.lock().await;
            let save_path = v.save_path.clone();
            *v = Vault::load_from(&written);
            v.save_path = save_path;
            assert_eq!(
                v.accounts["acct"].rate_limited_until_ms,
                u.rate_limited_until_ms
            );
            assert_eq!(v.accounts["acct"].retry_after_secs, 1782);
        }
        let mut cache = std::collections::HashMap::new();
        let u2 = poll_one(&new, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(
            fake.hits(),
            1,
            "the restarted broker must not re-ask inside the backoff"
        );
        assert_eq!(u2.rate_limited_until_ms, u.rate_limited_until_ms);
        let _ = std::fs::remove_file(&written);
    }

    /// A stamp absurdly far ahead (a bad header, or a vault from a host with a skewed clock) is
    /// cut to 6 h ONCE and written down, so it then runs out; it still sends no request now.
    #[tokio::test]
    async fn an_absurd_persisted_backoff_is_cut_to_six_hours_and_saved() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let state = state_with_inactive_account("acct").await;
        let year = 365 * 24 * 3600 * 1000i64;
        {
            let mut v = state.usage_vault.lock().await;
            let e = v.accounts.get_mut("acct").unwrap();
            e.rate_limited_until_ms = now_millis() + year;
            e.retry_after_secs = 365 * 24 * 3600;
        }
        let mut cache = std::collections::HashMap::new();
        let before = now_millis();
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        let six_h = (MAX_RETRY_AFTER_SECS as i64) * 1000;
        assert_eq!(fake.hits(), 0, "still backed off, just not for a year");
        assert!(u.rate_limited_until_ms >= before + six_h);
        assert!(u.rate_limited_until_ms <= now_millis() + six_h);
        assert_eq!(u.retry_after_secs, MAX_RETRY_AFTER_SECS as i64);
        let (stored, path) = {
            let v = state.usage_vault.lock().await;
            (v.accounts["acct"].clone(), v.save_path.clone().unwrap())
        };
        assert_eq!(
            stored.rate_limited_until_ms, u.rate_limited_until_ms,
            "the cut is saved"
        );
        let on_disk = Vault::load_from(&path);
        assert_eq!(
            on_disk.accounts["acct"].rate_limited_until_ms, u.rate_limited_until_ms,
            "and reaches the file"
        );
        let _ = std::fs::remove_file(&path);
    }

    /// Failover never reads a backed-off account as 0%: it keeps its last-known numbers, it
    /// is Stale (so never a swap target), and an active account kept at a high last-known
    /// figure still has a fresh reserve chosen for it.
    #[tokio::test]
    async fn a_backed_off_account_keeps_last_known_numbers_and_is_never_a_target() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(Some("415"))).await;
        let state = state_with_inactive_account("acct").await;
        let mut seen = mk_acct("acct", 40.0, 0.0, false, UsageState::Fresh, true);
        seen.updated_at_ms = 1_787_000_000_000;
        state.usage.store(std::sync::Arc::new(vec![seen]));
        let mut cache = std::collections::HashMap::new();
        let u = poll_one(&state, "acct", false, &mut cache, &fake.url).await;
        assert_eq!(u.five_hour.utilization, 40.0, "last-known 5h kept");
        assert_eq!(
            u.updated_at_ms, 1_787_000_000_000,
            "measurement time is the old one"
        );
        assert_eq!(u.state, UsageState::Stale);

        // A 0%-weekly last-known reading would be primed if it counted as measured; it must not.
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let healthy = vec![
            mk_acct("active", 30.0, 40.0, true, UsageState::Fresh, true),
            u.clone(),
        ];
        assert!(select_swap_target(&healthy, "active", 90.0, 98.0, &w, &[]).is_none());
        let hot = vec![
            mk_acct("active", 95.0, 50.0, true, UsageState::Fresh, true),
            u,
            mk_acct("fresh", 60.0, 60.0, false, UsageState::Fresh, true),
        ];
        let t = select_swap_target(&hot, "active", 90.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "fresh");
    }

    // ---- Retry-After parsing (pure) ------------------------------------------------------

    const NOW: i64 = 1_791_158_400_000; // 2026-10-05T00:00:00Z

    fn http_date(ms: i64) -> String {
        httpdate::fmt_http_date(std::time::UNIX_EPOCH + std::time::Duration::from_millis(ms as u64))
    }

    #[test]
    fn retry_after_parses_delta_seconds() {
        assert_eq!(parse_retry_after_secs("415", NOW), Some(415));
        assert_eq!(parse_retry_after_secs(" 1172 ", NOW), Some(1172));
        assert_eq!(parse_retry_after_secs("0", NOW), Some(0));
        assert_eq!(retry_after_backoff_secs(Some("1782"), NOW, 0), 1782);
    }

    #[test]
    fn retry_after_zero_or_unusable_escalates_and_a_real_value_is_honoured() {
        let past = http_date(NOW - 60_000);
        for h in [Some("0"), Some(past.as_str()), None, Some("soon")] {
            assert_eq!(
                retry_after_backoff_secs(h, NOW, 0),
                600,
                "{h:?} first refusal"
            );
            assert_eq!(retry_after_backoff_secs(h, NOW, 600), 1200, "{h:?} second");
            assert_eq!(retry_after_backoff_secs(h, NOW, 1200), 1800, "{h:?} third");
            assert_eq!(retry_after_backoff_secs(h, NOW, 1800), 1800, "{h:?} capped");
            assert_eq!(
                retry_after_backoff_secs(h, NOW, 21_600),
                1800,
                "{h:?} after a long one"
            );
        }
        // A positive server value is the server's answer, whatever came before.
        assert_eq!(retry_after_backoff_secs(Some("415"), NOW, 1800), 415);
        assert_eq!(retry_after_backoff_secs(Some("3600"), NOW, 0), 3600);
    }

    #[test]
    fn retry_after_parses_an_http_date_in_all_three_forms() {
        let in_10_min = http_date(NOW + 600_000);
        assert!(in_10_min.ends_with(" GMT"), "IMF-fixdate: {in_10_min}");
        assert_eq!(parse_retry_after_secs(&in_10_min, NOW), Some(600));
        // NOW + 600 s = 2026-10-05T00:10:00Z, a Monday.
        assert_eq!(
            parse_retry_after_secs("Mon, 05 Oct 2026 00:10:00 GMT", NOW),
            Some(600)
        );
        assert_eq!(
            parse_retry_after_secs("Monday, 05-Oct-26 00:10:00 GMT", NOW),
            Some(600)
        );
        assert_eq!(
            parse_retry_after_secs("Mon Oct  5 00:10:00 2026", NOW),
            Some(600)
        );
        // A part second still rounds UP: "not yet" is never read as "now".
        assert_eq!(parse_retry_after_secs(&in_10_min, NOW - 400), Some(601));
        // A date already past means "now", not garbage.
        assert_eq!(
            parse_retry_after_secs(&http_date(NOW - 60_000), NOW),
            Some(0)
        );
        assert_eq!(retry_after_backoff_secs(Some(&in_10_min), NOW, 0), 600);
    }

    #[test]
    fn retry_after_missing_or_garbage_uses_the_default() {
        assert_eq!(DEFAULT_RETRY_AFTER_SECS, 600);
        assert_eq!(retry_after_backoff_secs(None, NOW, 0), 600);
        for bad in [
            "",
            "   ",
            "soon",
            "-5",
            "1.5",
            "415s",
            "Mon, 99 Foo 2026 00:00:00 GMT",
        ] {
            assert_eq!(
                parse_retry_after_secs(bad, NOW),
                None,
                "{bad:?} must not parse"
            );
            assert_eq!(retry_after_backoff_secs(Some(bad), NOW, 0), 600, "{bad:?}");
        }
    }

    #[test]
    fn retry_after_absurd_values_are_capped_at_six_hours() {
        assert_eq!(MAX_RETRY_AFTER_SECS, 21_600);
        assert_eq!(retry_after_backoff_secs(Some("21600"), NOW, 0), 21_600);
        assert_eq!(retry_after_backoff_secs(Some("21601"), NOW, 0), 21_600);
        assert_eq!(retry_after_backoff_secs(Some("999999999"), NOW, 0), 21_600);
        // Too many digits for a u64: absurd, not garbage, so capped rather than defaulted.
        assert_eq!(
            retry_after_backoff_secs(Some("99999999999999999999999"), NOW, 0),
            21_600
        );
        let in_3_days = http_date(NOW + 3 * 24 * 3600 * 1000);
        assert_eq!(retry_after_backoff_secs(Some(&in_3_days), NOW, 0), 21_600);
        // And the instant built from it never passes the cap, jitter included.
        assert_eq!(
            backoff_until_ms(NOW, 21_600, 5_000),
            NOW + 21_600_000,
            "jitter cannot push past the cap"
        );
        assert_eq!(backoff_until_ms(NOW, 415, 3_000), NOW + 418_000);
    }

    #[test]
    fn a_stored_backoff_expires_or_is_capped() {
        let six_h = 21_600_000i64;
        assert_eq!(effective_backoff_until_ms(0, NOW), 0, "none");
        assert_eq!(
            effective_backoff_until_ms(NOW - 1, NOW),
            0,
            "past = expired"
        );
        assert_eq!(
            effective_backoff_until_ms(NOW, NOW),
            0,
            "at the instant = expired"
        );
        assert_eq!(effective_backoff_until_ms(-5, NOW), 0, "nonsense negative");
        assert_eq!(effective_backoff_until_ms(NOW + 1, NOW), NOW + 1);
        assert_eq!(effective_backoff_until_ms(NOW + six_h, NOW), NOW + six_h);
        assert_eq!(
            effective_backoff_until_ms(NOW + six_h + 1, NOW),
            NOW + six_h,
            "capped"
        );
        assert_eq!(
            effective_backoff_until_ms(i64::MAX, NOW),
            NOW + six_h,
            "capped"
        );
        // A fresh stamp is never one the cap would cut (so it is not rewritten next cycle).
        let fresh = backoff_until_ms(NOW, 21_600, 5_000);
        assert_eq!(effective_backoff_until_ms(fresh, NOW), fresh);
    }

    /// The vault carries the backoff through serde, and a vault from before these fields still
    /// loads, as "no backoff".
    #[test]
    fn vault_round_trips_the_usage_backoff_and_tolerates_older_files() {
        let mut v = Vault::default();
        v.accounts.insert(
            "acct".into(),
            VaultEntry {
                account_key: "acct".into(),
                rate_limited_until_ms: NOW + 415_000,
                retry_after_secs: 415,
                ..Default::default()
            },
        );
        let json = serde_json::to_string(&v).unwrap();
        assert!(
            !json.contains("save_path"),
            "the test redirect is never serialized"
        );
        let back: Vault = serde_json::from_str(&json).unwrap();
        assert_eq!(back.accounts["acct"].rate_limited_until_ms, NOW + 415_000);
        assert_eq!(back.accounts["acct"].retry_after_secs, 415);

        let old = r#"{"accounts":{"acct":{"account_key":"acct","raw_oauth":{}}},"last_swap_ms":0}"#;
        let old: Vault = serde_json::from_str(old).unwrap();
        assert_eq!(old.accounts["acct"].rate_limited_until_ms, 0);
        assert_eq!(old.accounts["acct"].retry_after_secs, 0);
    }

    /// A test state never writes the operator's live vault: its saves go to a throwaway file.
    #[tokio::test]
    async fn test_state_vault_saves_to_a_throwaway_file() {
        let state = crate::state::AppState::for_test();
        let path = state.usage_vault.lock().await.save_path.clone();
        let path = path.expect("for_test vault must carry a save_path");
        assert!(path.starts_with(std::env::temp_dir()), "{}", path.display());
        assert!(state.usage_vault.lock().await.save_or_warn("test"));
        assert!(path.exists());
        let _ = std::fs::remove_file(&path);
    }

    // ---- 2026-11-08: spare cadence, refusal detail, null windows ----

    fn cand(k: &str, active: bool, last_ok: i64, limited: bool, fresh: bool) -> PollCandidate {
        PollCandidate {
            key: k.to_string(),
            is_active: active,
            last_ok_ms: last_ok,
            rate_limited: limited,
            has_fresh_row: fresh,
            token_only: false,
        }
    }

    /// 28 Dec 2026: five reserves on their long-lived token (a `Fresh` row from their own turns,
    /// a `last_ok_ms` that never moves) took every spare slot, and the five reserves that can be
    /// asked kept a reading of 17:13 for six hours.
    #[test]
    fn plan_polls_gives_no_spare_slot_to_an_account_read_from_its_token() {
        let now = 100_000_000;
        let mut c: Vec<_> = (0..5)
            .map(|i| cand(&format!("ll{i}"), false, 1_000 + i, false, true))
            .collect();
        for x in c.iter_mut() {
            x.token_only = true;
        }
        c.extend((0..5).map(|i| cand(&format!("b{i}"), false, now - 800_000 - i * 1000, false, true)));
        let p = plan_polls(&c, now, 180, 720);
        // The token-only five are handed to `poll_one` (which sends nothing for them) ...
        for i in 0..5 {
            assert!(p.contains(&format!("ll{i}")), "{p:?}");
        }
        // ... and the budget, ceil(5 x 180 / 720) = 2, goes to the oldest two that can be asked.
        let asked: Vec<_> = p.iter().filter(|k| k.starts_with('b')).collect();
        assert_eq!(asked.len(), 2, "{p:?}");
        assert!(p.contains("b4") && p.contains("b3"), "{p:?}");
        // Red before the fix: with the five counted as spares, no `b` was asked at all.
        for x in c.iter_mut() {
            x.token_only = false;
        }
        let old = plan_polls(&c, now, 180, 720);
        assert!(!old.iter().any(|k| k.starts_with('b')), "{old:?}");
    }

    #[test]
    fn plan_polls_asks_the_active_account_always_and_a_spare_only_when_due() {
        let now = 10_000_000;
        let c = vec![
            cand("active", true, now - 10_000, false, true),
            cand("recent", false, now - 60_000, false, true),
            cand("never", false, 0, false, false),
            cand("limited", false, now - 3_600_000, true, true),
            cand("due", false, now - 721_000, false, true),
        ];
        let p = plan_polls(&c, now, 180, 720);
        for k in ["active", "never", "limited", "due"] {
            assert!(p.contains(k), "{k} must be polled");
        }
        assert!(!p.contains("recent"), "a spare read 1 min ago is held");
    }

    #[test]
    fn plan_polls_spreads_due_spares_across_cycles_oldest_first() {
        let now = 100_000_000;
        // Eight spares, all due: ceil(8 x 180 / 720) = 2 are asked this cycle, the two oldest.
        let c: Vec<_> = (0..8)
            .map(|i| cand(&format!("s{i}"), false, now - 800_000 - i * 1000, false, true))
            .collect();
        let p = plan_polls(&c, now, 180, 720);
        assert_eq!(p.len(), 2, "{p:?}");
        assert!(p.contains("s7") && p.contains("s6"), "{p:?}");
    }

    #[tokio::test]
    async fn a_refusal_keeps_its_headers_and_body_for_the_log() {
        let fake = fake_usage_endpoint(FakeReply::RateLimited(Some("0"))).await;
        let client = reqwest::Client::new();
        match fetch_usage(&client, &fake.url, "fake-access-not-a-token").await {
            Err(UsageFetchError::RateLimited {
                retry_after,
                detail,
                ..
            }) => {
                assert_eq!(retry_after.as_deref(), Some("0"));
                assert!(detail.contains("retry-after=0"), "{detail}");
                assert!(detail.contains("rate_limited"), "{detail}");
            }
            other => panic!("expected a 429, got {:?}", other.map(|_| ())),
        }
    }

    #[test]
    fn a_null_window_reads_as_no_window_not_zero() {
        let u: UsageResponse = serde_json::from_str(
            r#"{"five_hour":null,"seven_day":{"utilization":54.0,"resets_at":null}}"#,
        )
        .unwrap();
        let five = u
            .five_hour
            .map(|w| w.to_window())
            .unwrap_or_else(UsageWindow::absent);
        assert!(!five.open);
        assert_eq!(fmt_window(&five), "none");
        let seven = u.seven_day.unwrap().to_window();
        assert!(seven.open);
        assert_eq!(fmt_window(&seven), "54%");
        // A feed written before the field existed still reads as an open window.
        let w: UsageWindow =
            serde_json::from_str(r#"{"utilization":3.0,"resets_at_ms":null}"#).unwrap();
        assert!(w.open);
    }

    // ---- the operator's no-poll list (operator, 10 Dec 2026) ----------------------------

    fn nopoll_dir() -> tempfile::TempDir {
        tempfile::tempdir().unwrap()
    }

    fn np_list(entries: &[(&str, Option<i64>)]) -> NoPollList {
        let mut l = NoPollList::default();
        for (name, until) in entries {
            l.accounts.insert(
                name.to_string(),
                NoPollEntry {
                    until_ms: *until,
                    reason: "429 storm".into(),
                    added_at_ms: 1,
                    added_by: "test".into(),
                },
            );
        }
        l
    }

    /// Two INACTIVE accounts with day-long fake tokens (no refresh, no credentials read).
    async fn state_with_two_inactive(a: &str, b: &str) -> crate::state::AppState {
        let state = state_with_inactive_account(a).await;
        let entry = state.usage_vault.lock().await.accounts[a].clone();
        state.usage_vault.lock().await.accounts.insert(
            b.to_string(),
            VaultEntry {
                account_key: b.to_string(),
                email: Some(format!("{b}@example.com")),
                ..entry
            },
        );
        state
    }

    #[test]
    fn nopoll_matches_by_email_or_key_and_ignores_expired_entries() {
        let now = 1_000_000;
        let l = np_list(&[
            ("Dev3@Example.com", None),
            ("uuid-key-7", Some(now + 60_000)),
            ("old@example.com", Some(now - 1)),
        ]);
        // email, case-insensitively
        assert!(l
            .matching("uuid-other", Some("dev3@example.com"), now)
            .is_some());
        // account_key, exactly
        assert!(l.matching("uuid-key-7", None, now).is_some());
        assert!(l
            .matching("uuid-key-7", Some("x@example.com"), now)
            .is_some());
        // an expired entry is absent
        assert!(l
            .matching("uuid-old", Some("old@example.com"), now)
            .is_none());
        // the key entry runs out at its instant
        assert!(l.matching("uuid-key-7", None, now + 60_000).is_none());
        // nobody else
        assert!(l.matching("uuid-z", Some("z@example.com"), now).is_none());
        assert!(l.matching("uuid-z", None, now).is_none());
    }

    #[test]
    fn nopoll_missing_or_corrupt_file_is_an_empty_list() {
        let d = nopoll_dir();
        let missing = d.path().join("usage-nopoll.json");
        assert_eq!(NoPollList::load_or_warn(&missing), NoPollList::default());
        let corrupt = d.path().join("corrupt.json");
        std::fs::write(&corrupt, b"{\"accounts\": {\"a@example.com\": ").unwrap();
        assert!(NoPollList::load_at(&corrupt).is_err());
        assert_eq!(NoPollList::load_or_warn(&corrupt), NoPollList::default());
        let wrong = d.path().join("wrong.json");
        std::fs::write(&wrong, b"[1,2,3]").unwrap();
        assert_eq!(NoPollList::load_or_warn(&wrong), NoPollList::default());
        let empty = d.path().join("empty.json");
        std::fs::write(&empty, b"  \n").unwrap();
        assert_eq!(NoPollList::load_at(&empty), Ok(NoPollList::default()));
    }

    #[test]
    fn nopoll_add_and_remove_write_atomically_at_0600_and_refuse_a_corrupt_file() {
        let d = nopoll_dir();
        let path = d.path().join("usage-nopoll.json");
        let now = 5_000_000;
        let e = NoPollEntry {
            until_ms: Some(now + 600_000),
            reason: "429".into(),
            added_at_ms: now,
            added_by: "xo".into(),
        };
        let l = NoPollList::add_at(&path, "a@example.com", e.clone(), now).unwrap();
        assert_eq!(l.accounts.len(), 1);
        assert_eq!(NoPollList::load_at(&path).unwrap(), l);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = std::fs::metadata(&path).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o600);
        }
        // Re-adding under another case replaces, never duplicates; expired entries are pruned.
        std::fs::write(
            &path,
            serde_json::to_string(&np_list(&[
                ("a@example.com", None),
                ("gone@example.com", Some(now - 1)),
            ]))
            .unwrap(),
        )
        .unwrap();
        let l = NoPollList::add_at(&path, "A@Example.com", e.clone(), now).unwrap();
        assert_eq!(
            l.accounts.keys().cloned().collect::<Vec<_>>(),
            vec!["A@Example.com".to_string()]
        );
        let (removed, l) = NoPollList::remove_at(&path, &["a@example.com".into()], now).unwrap();
        assert_eq!(removed, vec!["A@Example.com".to_string()]);
        assert!(l.accounts.is_empty());
        assert!(NoPollList::load_at(&path).unwrap().accounts.is_empty());
        // No temp file is left behind.
        let left: Vec<_> = std::fs::read_dir(d.path()).unwrap().collect();
        assert_eq!(left.len(), 1, "only usage-nopoll.json remains");
        // A hand-broken file is never overwritten.
        std::fs::write(&path, b"{ not json").unwrap();
        assert!(NoPollList::add_at(&path, "b@example.com", e, now).is_err());
        assert_eq!(std::fs::read(&path).unwrap(), b"{ not json");
    }

    /// RED before this change: every vaulted account was asked. A listed account (by email)
    /// gets no request; the unlisted one still does; the listed row is marked.
    #[tokio::test]
    async fn a_nopoll_account_gets_no_request_and_the_others_still_do() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let state = state_with_two_inactive("paused", "polled").await;
        let list = np_list(&[("paused@example.com", None)]);
        let mut cache = std::collections::HashMap::new();
        let rows = cycle_rows(&state, None, &list, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1, "only the unlisted account is asked");
        let p = rows.iter().find(|u| u.account_key == "paused").unwrap();
        let q = rows.iter().find(|u| u.account_key == "polled").unwrap();
        assert!(p.nopoll && p.nopoll_until_ms.is_none());
        assert_eq!(p.nopoll_reason.as_deref(), Some("429 storm"));
        assert_eq!(p.state, UsageState::Stale);
        assert!(!q.nopoll);
        assert_eq!(q.state, UsageState::Fresh);
        // By account_key too.
        let list = np_list(&[("polled", Some(now_millis() + 600_000))]);
        let rows = cycle_rows(&state, None, &list, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 2, "now only 'paused' (off the list) is asked");
        let q = rows.iter().find(|u| u.account_key == "polled").unwrap();
        assert!(q.nopoll && q.nopoll_until_ms.is_some());
        let p = rows.iter().find(|u| u.account_key == "paused").unwrap();
        assert!(!p.nopoll && p.state == UsageState::Fresh);
    }

    /// The ACTIVE account can be paused: no request and no credentials read (a read of the
    /// real credentials file would follow on the active path). Its last numbers are kept.
    #[tokio::test]
    async fn the_active_account_is_skippable_and_keeps_its_last_numbers() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let state = state_with_inactive_account("act").await;
        let mut last = mk_acct("act", 42.0, 61.0, true, UsageState::Fresh, true);
        last.updated_at_ms = 1_787_000_000_000;
        state.usage.store(std::sync::Arc::new(vec![last]));
        let list = np_list(&[("act@example.com", None)]);
        let mut cache = std::collections::HashMap::new();
        let rows = cycle_rows(&state, Some("act"), &list, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 0, "the paused active account is not asked");
        let u = &rows[0];
        assert!(u.is_active && u.nopoll);
        assert_eq!(u.state, UsageState::Stale, "a kept reading is never Fresh");
        assert_eq!(
            (u.five_hour.utilization, u.seven_day.utilization),
            (42.0, 61.0)
        );
        assert_eq!(u.updated_at_ms, 1_787_000_000_000);
    }

    #[tokio::test]
    async fn an_expired_nopoll_entry_is_polled_again() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let state = state_with_inactive_account("acct").await;
        let list = np_list(&[("acct@example.com", Some(now_millis() - 1))]);
        let mut cache = std::collections::HashMap::new();
        let rows = cycle_rows(&state, None, &list, &mut cache, &fake.url).await;
        assert_eq!(fake.hits(), 1, "an expired entry is ignored");
        assert!(!rows[0].nopoll && rows[0].state == UsageState::Fresh);
    }

    #[tokio::test]
    async fn a_missing_or_corrupt_nopoll_file_skips_nobody() {
        let fake = fake_usage_endpoint(FakeReply::Ok).await;
        let d = nopoll_dir();
        let corrupt = d.path().join("usage-nopoll.json");
        std::fs::write(&corrupt, b"{\"accounts\": 7}").unwrap();
        for path in [d.path().join("absent.json"), corrupt] {
            let state = state_with_two_inactive("a", "b").await;
            let before = fake.hits();
            let list = NoPollList::load_or_warn(&path);
            let mut cache = std::collections::HashMap::new();
            let rows = cycle_rows(&state, None, &list, &mut cache, &fake.url).await;
            assert_eq!(fake.hits() - before, 2, "{}: both asked", path.display());
            assert!(rows.iter().all(|u| !u.nopoll));
        }
    }

    // ---- long-lived tokens (operator, 23 Dec 2026) -----------------------------------------

    const LL_TOKEN: &str = concat!("synthetic-", "review-fixture-", "LL_TOKEN");

    fn ll(expires_ms: i64) -> LongLivedToken {
        LongLivedToken {
            access_token: LL_TOKEN.into(),
            minted_ms: 1_765_584_000_000,
            expires_ms,
        }
    }

    /// Fake profile + token endpoints that COUNT requests. The profile answers 403 (what a
    /// long-lived token gets, fact 4 of the plan) unless `profile_ok` names a token, then 200 with
    /// that account's uuid. The token endpoint answers 400 invalid_grant.
    struct FakeAuth {
        profile_url: String,
        token_url: String,
        profile_hits: std::sync::Arc<std::sync::atomic::AtomicUsize>,
        token_hits: std::sync::Arc<std::sync::atomic::AtomicUsize>,
    }

    async fn fake_auth_endpoints(profile_ok: Option<(&'static str, &'static str)>) -> FakeAuth {
        use axum::response::IntoResponse;
        let ph = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let th = std::sync::Arc::new(std::sync::atomic::AtomicUsize::new(0));
        let (ph2, th2) = (ph.clone(), th.clone());
        let app = axum::Router::new()
            .route(
                "/api/oauth/profile",
                axum::routing::get(move |headers: axum::http::HeaderMap| {
                    let ph = ph2.clone();
                    async move {
                        ph.fetch_add(1, Ordering::SeqCst);
                        let auth = headers
                            .get("authorization")
                            .and_then(|v| v.to_str().ok())
                            .unwrap_or("")
                            .to_string();
                        match profile_ok {
                            Some((tok, uuid)) if auth == format!("Bearer {tok}") => (
                                [(axum::http::header::CONTENT_TYPE, "application/json")],
                                format!(r#"{{"account":{{"uuid":"{uuid}","email":"{uuid}@example.com"}}}}"#),
                            )
                                .into_response(),
                            _ => (
                                axum::http::StatusCode::FORBIDDEN,
                                "{\"error\":\"OAuth token does not meet scope requirement user:profile\"}",
                            )
                                .into_response(),
                        }
                    }
                }),
            )
            .route(
                "/v1/oauth/token",
                axum::routing::post(move || {
                    let th = th2.clone();
                    async move {
                        th.fetch_add(1, Ordering::SeqCst);
                        (axum::http::StatusCode::BAD_REQUEST, "{\"error\":\"invalid_grant\"}")
                    }
                }),
            );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let _ = axum::serve(listener, app).await;
        });
        FakeAuth {
            profile_url: format!("http://{addr}/api/oauth/profile"),
            token_url: format!("http://{addr}/v1/oauth/token"),
            profile_hits: ph,
            token_hits: th,
        }
    }

    /// A test state whose credentials file, Claude lock, profile and refresh endpoints are all
    /// throwaway: never the operator's `~/.claude`, never the real hosts.
    fn ll_state(dir: &std::path::Path, auth: &FakeAuth) -> crate::state::AppState {
        let mut state = crate::state::AppState::for_test();
        let cfg = &mut std::sync::Arc::get_mut(&mut state.inner)
            .expect("fresh test state")
            .usage_config;
        cfg.credential_path = Some(dir.join(".credentials.json").to_string_lossy().into());
        cfg.profile_url = Some(auth.profile_url.clone());
        cfg.token_urls = Some(vec![auth.token_url.clone()]);
        state
    }

    fn write_live(dir: &std::path::Path, oauth: serde_json::Value) {
        std::fs::write(
            dir.join(".credentials.json"),
            serde_json::to_string(&serde_json::json!({ "claudeAiOauth": oauth })).unwrap(),
        )
        .unwrap();
    }

    fn read_live(dir: &std::path::Path) -> serde_json::Value {
        let s = std::fs::read_to_string(dir.join(".credentials.json")).unwrap();
        serde_json::from_str::<serde_json::Value>(&s).unwrap()["claudeAiOauth"].clone()
    }

    #[test]
    fn an_empty_refresh_token_is_no_refresh_token() {
        let e = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": ""}),
            ..Default::default()
        };
        assert_eq!(
            e.refresh_token(),
            None,
            "no refresh POST may carry an empty token"
        );
        let n = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "", "refreshToken": "r"}),
            ..Default::default()
        };
        assert_eq!(n.access_token(), None);
        assert_eq!(n.refresh_token().as_deref(), Some("r"));
    }

    #[test]
    fn a_long_lived_token_never_prints_or_serializes_outward() {
        let t = ll(i64::MAX);
        assert!(
            !format!("{t:?}").contains(LL_TOKEN),
            "Debug redacts the token"
        );
        let mut u = mk_usage("a", true);
        u.usage_unmeasurable = true;
        u.token_expires_at_ms = Some(t.expires_ms);
        let s = serde_json::to_string(&u).unwrap();
        assert!(!s.contains(LL_TOKEN) && !s.contains("sk-ant"));
        let v: serde_json::Value = serde_json::to_value(&u).unwrap();
        assert_eq!(v["usage_unmeasurable"], serde_json::json!(true));
        assert_eq!(v["token_expires_at_ms"], serde_json::json!(i64::MAX));
        // An older row without the keys still decodes.
        let mut old = v.clone();
        for k in [
            "usage_unmeasurable",
            "token_expires_at_ms",
            "usage_source",
            "usage_status",
            "capped_until_ms",
        ] {
            old.as_object_mut().unwrap().remove(k);
        }
        let back: AccountUsage = serde_json::from_value(old).unwrap();
        assert!(!back.usage_unmeasurable && back.token_expires_at_ms.is_none());
    }

    /// The twin of `auto_failover_skips_accounts_without_a_refresh_token` (panel222b:K0, kept
    /// unchanged above): a long-lived account IS a target, admitted by its explicit kind plus an
    /// unexpired expiry; a blank refresh token alone still admits nothing; an expired one is not.
    #[test]
    fn auto_failover_admits_a_long_lived_account_by_kind_and_expiry_only() {
        let now = now_millis();
        let w = vec!["five_hour".to_string(), "seven_day".to_string()];
        let own = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": "r"}),
            ..Default::default()
        };
        let blank = VaultEntry {
            raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": ""}),
            ..Default::default()
        };
        let longlived = VaultEntry {
            long_lived: Some(ll(now + 86_400_000)),
            ..Default::default()
        };
        let expired = VaultEntry {
            long_lived: Some(ll(now - 1)),
            ..Default::default()
        };
        let mut vault = BTreeMap::new();
        vault.insert("active".to_string(), own);
        vault.insert("blank".to_string(), blank);
        vault.insert("longlived".to_string(), longlived);
        vault.insert("expired".to_string(), expired);
        let sw = swappable_keys(&vault, now);
        assert!(sw.contains("longlived") && sw.contains("active"));
        assert!(
            !sw.contains("blank"),
            "refreshToken == \"\" never admits an account"
        );
        assert!(
            !sw.contains("expired"),
            "an expired long-lived token is not a target"
        );

        let results = vec![
            mk_acct("active", 50.0, 96.0, true, UsageState::Fresh, true),
            mk_acct("blank", 1.0, 1.0, false, UsageState::Fresh, true),
            mk_acct("expired", 0.0, 2.0, false, UsageState::Fresh, true),
            mk_acct("longlived", 0.0, 30.0, false, UsageState::Fresh, true),
        ];
        let c = auto_swap_candidates(&results, "active", &sw);
        let t = select_swap_target(&c, "active", 95.0, 98.0, &w, &[]).unwrap();
        assert_eq!(t.account_key, "longlived");
    }

    /// The cap-driven fallback: a capped active account with no measured reserve moves onto a
    /// long-lived reserve with no reading, least recently active first; never one cap-marked,
    /// expired, disabled or dead; and a healthy active account is never moved by it.
    #[test]
    fn cap_driven_fallback_round_robins_unmarked_unexpired_long_lived_reserves() {
        let now = now_millis();
        let cfg = UsageConfig::default();
        let mk = |seen: i64, exp: i64, capped: i64| VaultEntry {
            long_lived: Some(ll(exp)),
            last_seen_active_ms: seen,
            capped_until_ms: capped,
            ..Default::default()
        };
        let mut vault = BTreeMap::new();
        vault.insert("active".to_string(), mk(now, now + 86_400_000, 0));
        vault.insert("b".to_string(), mk(100, now + 86_400_000, 0));
        vault.insert("c".to_string(), mk(50, now + 86_400_000, 0));
        vault.insert("old".to_string(), mk(1, now - 1, 0));
        vault.insert(
            "marked".to_string(),
            mk(2, now + 86_400_000, now + 3_600_000),
        );
        vault.insert("off".to_string(), mk(3, now + 86_400_000, 0));
        let unknown = |k: &str, active: bool| {
            let mut u = mk_acct(k, 0.0, 0.0, active, UsageState::Stale, true);
            u.usage_unmeasurable = true;
            u
        };
        let mut rows = vec![
            unknown("active", true),
            unknown("b", false),
            unknown("c", false),
            unknown("old", false),
            unknown("marked", false),
            unknown("off", false),
        ];
        rows[5].auto_enabled = false;
        rows[4].capped_until_ms = now + 3_600_000;
        // A healthy (unknown, unmarked) active account is not moved.
        assert!(choose_target(&rows, "active", &vault, &cfg, now).is_none());
        // Marked capped: the least recently active usable reserve, bypassing the cooldown.
        rows[0].capped_until_ms = now + 3_600_000;
        let (t, tier) = choose_target(&rows, "active", &vault, &cfg, now).unwrap();
        assert_eq!(t, "c");
        assert!(tier.why().contains("cap-driven") && tier.bypasses_cooldown());
        // Round robin: once c has been active it goes to the back.
        vault.get_mut("c").unwrap().last_seen_active_ms = now;
        assert_eq!(
            choose_target(&rows, "active", &vault, &cfg, now).unwrap().0,
            "b"
        );
        // With no usable reserve at all there is no target.
        vault.get_mut("b").unwrap().capped_until_ms = now + 1;
        vault.get_mut("c").unwrap().long_lived = Some(ll(now - 1));
        assert!(choose_target(&rows, "active", &vault, &cfg, now).is_none());
    }

    /// The operator's rule with stream readings: at 95% weekly (read from the active account's
    /// own turns) failover moves to a reserve with a reading under 95%; at 94% it stays put. A
    /// measured reserve wins over one with no reading.
    #[test]
    fn stream_readings_drive_the_same_threshold_rule() {
        let now = now_millis();
        let cfg = UsageConfig::default();
        let entry = |seen: i64| VaultEntry {
            long_lived: Some(ll(now + 86_400_000)),
            last_seen_active_ms: seen,
            ..Default::default()
        };
        let mut vault = BTreeMap::new();
        for (k, seen) in [("active", now), ("read", 10), ("unknown", 1)] {
            vault.insert(k.to_string(), entry(seen));
        }
        let stream = |k: &str, pct: f64, active: bool| {
            let mut u = mk_acct(k, 0.0, pct, active, UsageState::Fresh, true);
            u.five_hour = UsageWindow::absent();
            u.usage_unmeasurable = true;
            u.usage_source = Some("stream".into());
            u
        };
        let mut unk = mk_acct("unknown", 0.0, 0.0, false, UsageState::Stale, true);
        unk.usage_unmeasurable = true;
        let rows = vec![
            stream("active", 94.0, true),
            stream("read", 40.0, false),
            unk.clone(),
        ];
        assert!(
            choose_target(&rows, "active", &vault, &cfg, now).is_none(),
            "94% stays"
        );
        let rows = vec![
            stream("active", 95.0, true),
            stream("read", 40.0, false),
            unk.clone(),
        ];
        let (t, tier) = choose_target(&rows, "active", &vault, &cfg, now).unwrap();
        assert_eq!((t.as_str(), tier), ("read", SwapTier::Relieve));
        // Every reading reserve is over the threshold: the unknown reserve is the fallback.
        let rows = vec![
            stream("active", 96.0, true),
            stream("read", 97.0, false),
            unk,
        ];
        let (t, tier) = choose_target(&rows, "active", &vault, &cfg, now).unwrap();
        assert_eq!(t, "unknown");
        assert!(
            !tier.bypasses_cooldown(),
            "a live 96% account waits out the cooldown"
        );
    }

    #[test]
    fn a_rate_limit_event_is_read_by_name_as_a_weekly_percent() {
        let v = serde_json::json!({"type":"rate_limit_event","rate_limit_info":{
            "status":"allowed","unifiedWindows":{"seven_day":{"utilization":0.27,
            "resetsAt":1_767_000_000,"status":"allowed_warning"}}}});
        let (pct, resets, status) = parse_rate_limit_event(&v).unwrap();
        assert_eq!(pct, 27.0, "utilization is a fraction (observer, 23 Dec)");
        assert_eq!(resets, Some(1_767_000_000_000), "epoch seconds -> ms");
        assert_eq!(status, "allowed_warning");
        // ms and RFC 3339 reset times.
        let ms = serde_json::json!({"type":"rate_limit_event","rate_limit_info":{"unifiedWindows":
            {"seven_day":{"utilization":0.9,"resetsAt":1_767_000_000_123i64}}}});
        assert_eq!(
            parse_rate_limit_event(&ms).unwrap().1,
            Some(1_767_000_000_123)
        );
        let iso = serde_json::json!({"type":"rate_limit_event","rate_limit_info":{"unifiedWindows":
            {"seven_day":{"utilization":1.0,"resetsAt":"2026-12-29T10:00:00Z","status":"rejected"}}}});
        let (p, r, st) = parse_rate_limit_event(&iso).unwrap();
        assert_eq!((p, st.as_str()), (100.0, "rejected"));
        assert!(r.is_some());
        // The older flat shape.
        let flat = serde_json::json!({"type":"rate_limit_event","rate_limit_info":{
            "rateLimitType":"seven_day","utilization":0.5,"status":"allowed"}});
        assert_eq!(parse_rate_limit_event(&flat).unwrap().0, 50.0);
        // Not a weekly reading: nothing (no 5h window any more; operator, 23 Dec).
        for v in [
            serde_json::json!({"type":"rate_limit_event","rate_limit_info":{"rateLimitType":"five_hour","utilization":0.5}}),
            serde_json::json!({"type":"rate_limit_event","rate_limit_info":{}}),
            serde_json::json!({"type":"assistant","rate_limit_info":{"unifiedWindows":{"seven_day":{"utilization":0.5}}}}),
        ] {
            assert!(parse_rate_limit_event(&v).is_none(), "{v}");
        }
    }

    /// A turn's reading is credited to the ACTIVE account, drives its row (Fresh, weekly only,
    /// `usage_source: stream`), marks a `rejected` account capped until its reset, and is not
    /// credited inside the post-swap quiet time. Past its reset the row reads usage unknown.
    #[tokio::test]
    async fn a_turns_reading_is_credited_to_the_active_account_and_builds_its_row() {
        let state = crate::state::AppState::for_test();
        let now = now_millis();
        {
            let mut v = state.usage_vault.lock().await;
            for k in ["act", "res"] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        long_lived: Some(ll(now + 86_400_000)),
                        ..Default::default()
                    },
                );
            }
        }
        state.usage.store(std::sync::Arc::new(vec![
            mk_usage("act", true),
            mk_usage("res", false),
        ]));
        let reset_s = (now + 3 * 86_400_000) / 1000;
        let ev = |u: f64, st: &str| {
            serde_json::json!({"type":"rate_limit_event","rate_limit_info":{"unifiedWindows":
                {"seven_day":{"utilization":u,"resetsAt":reset_s,"status":st}}}})
        };
        assert!(ingest_rate_limit_event(&state, &ev(0.96, "allowed_warning")).await);
        let e = state.usage_vault.lock().await.accounts["act"].clone();
        let r = e.stream_reading.clone().unwrap();
        assert_eq!(
            (r.seven_day_pct, r.status.as_str()),
            (96.0, "allowed_warning")
        );
        assert!(state.usage_vault.lock().await.accounts["res"]
            .stream_reading
            .is_none());
        let row = long_lived_row("act", "act".into(), &e, true, now_millis());
        assert_eq!(row.state, UsageState::Fresh);
        assert_eq!(row.seven_day.utilization, 96.0);
        assert!(!row.five_hour.open, "no 5h window");
        assert_eq!(row.usage_source.as_deref(), Some("stream"));
        assert!(row.usage_unmeasurable);

        // rejected: capped until the reset.
        assert!(ingest_rate_limit_event(&state, &ev(1.0, "rejected")).await);
        let e = state.usage_vault.lock().await.accounts["act"].clone();
        assert_eq!(e.capped_until_ms, reset_s * 1000);
        // Inside the quiet time after a swap: not credited.
        state
            .usage_last_swap_ms
            .store(now_millis(), Ordering::Relaxed);
        assert!(!ingest_rate_limit_event(&state, &ev(0.1, "allowed")).await);
        // Past its reset the reading is no longer its value: usage unknown.
        let mut past = e.clone();
        past.stream_reading.as_mut().unwrap().resets_at_ms = Some(now - 1);
        let row = long_lived_row("act", "act".into(), &past, true, now_millis());
        assert_eq!(row.state, UsageState::Stale);
        assert!(row.usage_source.is_none() && row.usage_unmeasurable);
    }

    /// 28 Dec 2026: a reserve's reading taken on its own token becomes its row; the deny half:
    /// an unknown account, a number that is none, a window already reset.
    #[tokio::test]
    async fn a_reading_for_a_named_reserve_becomes_its_row() {
        let state = crate::state::AppState::for_test();
        let now = now_millis();
        {
            let mut v = state.usage_vault.lock().await;
            for (k, m) in [("act", "account01@example.com"), ("res", "ACCOUNT05@EXAMPLE.COM"), ("cap", "account02@example.com")] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        email: Some(m.into()),
                        long_lived: Some(ll(now + 86_400_000)),
                        ..Default::default()
                    },
                );
            }
        }
        // Before: usage unknown.
        let e = state.usage_vault.lock().await.accounts["res"].clone();
        let row = long_lived_row("res", "res".into(), &e, false, now);
        assert_eq!(row.state, UsageState::Stale);
        let reset = now + 3 * 86_400_000;
        let o = store_account_reading(&state, "ACCOUNT05@EXAMPLE.COM", 26.0, Some(reset), "allowed")
            .await
            .unwrap();
        assert_eq!((o.account_key.as_str(), o.capped_until_ms), ("res", 0));
        let e = state.usage_vault.lock().await.accounts["res"].clone();
        let row = long_lived_row("res", "res".into(), &e, false, now_millis());
        assert_eq!(row.state, UsageState::Fresh);
        assert_eq!(row.seven_day.utilization, 26.0);
        assert_eq!(row.seven_day.resets_at_ms, Some(reset));
        assert_eq!(row.usage_source.as_deref(), Some("stream"));
        // Nobody else's row moved.
        assert!(state.usage_vault.lock().await.accounts["act"]
            .stream_reading
            .is_none());
        // A refused turn's reading: capped until its reset, and the row reads 100%.
        let o = store_account_reading(&state, "cap", 100.0, Some(reset), "rejected")
            .await
            .unwrap();
        assert_eq!(o.capped_until_ms, reset);
        let e = state.usage_vault.lock().await.accounts["cap"].clone();
        assert_eq!(e.capped_until_ms, reset);
        // The deny half.
        assert_eq!(
            store_account_reading(&state, "account04@example.com", 5.0, Some(reset), "allowed")
                .await
                .unwrap_err(),
            ReadingRefused::UnknownAccount("account04@example.com".into())
        );
        // An entry with an empty e-mail is never reached by an empty name.
        state.usage_vault.lock().await.accounts.insert(
            "blank".into(),
            VaultEntry {
                account_key: "blank".into(),
                email: Some(String::new()),
                long_lived: Some(ll(now + 86_400_000)),
                ..Default::default()
            },
        );
        assert_eq!(
            store_account_reading(&state, "  ", 5.0, Some(reset), "allowed")
                .await
                .unwrap_err(),
            ReadingRefused::UnknownAccount(String::new())
        );
        for (pct, r) in [
            (f64::NAN, Some(reset)),
            (-1.0, Some(reset)),
            (5000.0, Some(reset)),
            (5.0, Some(now - 1)),
            (5.0, Some(now + 30 * 86_400_000)),
        ] {
            assert_eq!(
                store_account_reading(&state, "res", pct, r, "allowed")
                    .await
                    .unwrap_err(),
                ReadingRefused::BadNumbers,
                "{pct} {r:?}"
            );
        }
        // A refused reading left the stored one as it was.
        let e = state.usage_vault.lock().await.accounts["res"].clone();
        assert_eq!(e.stream_reading.unwrap().seven_day_pct, 26.0);
        // The status is the window's word only: nothing else is kept of it.
        let o = store_account_reading(&state, "res", 27.0, Some(reset), "allowed_warning <b>X1")
            .await
            .unwrap();
        assert_eq!(o.status, "allowed_warningb");
    }

    /// A long-lived-only entry, over N poll cycles: ZERO usage requests and ZERO refresh POSTs
    /// (also for a blank refresh token near expiry), never NeedsLogin before its expiry, and an
    /// expired one reads NeedsLogin (the deny half). Before this change (the plan's code read,
    /// not re-run) a token-only entry had no token to use and read NeedsLogin.
    #[tokio::test]
    async fn a_long_lived_row_sends_no_usage_poll_and_no_refresh_over_n_cycles() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(None).await;
        let usage = fake_usage_endpoint(FakeReply::Ok).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        {
            let mut v = state.usage_vault.lock().await;
            v.accounts.insert(
                "tokenonly".into(),
                VaultEntry {
                    account_key: "tokenonly".into(),
                    long_lived: Some(ll(now + 86_400_000)),
                    ..Default::default()
                },
            );
            v.accounts.insert(
                "blank".into(),
                VaultEntry {
                    account_key: "blank".into(),
                    raw_oauth: serde_json::json!({"accessToken": "lent-x", "refreshToken": ""}),
                    expires_at_ms: now + 60_000, // inside the 40-min refresh margin
                    long_lived: Some(ll(now + 86_400_000)),
                    ..Default::default()
                },
            );
            v.accounts.insert(
                "expired".into(),
                VaultEntry {
                    account_key: "expired".into(),
                    long_lived: Some(ll(now - 1)),
                    ..Default::default()
                },
            );
        }
        let mut cache = std::collections::HashMap::new();
        let mut rows = Vec::new();
        for _ in 0..5 {
            rows = cycle_rows(&state, None, &NoPollList::default(), &mut cache, &usage.url).await;
            state.usage.store(std::sync::Arc::new(rows.clone()));
        }
        assert_eq!(usage.hits(), 0, "no usage request for a long-lived row");
        assert_eq!(auth.token_hits.load(Ordering::SeqCst), 0, "no refresh POST");
        let get = |k: &str| rows.iter().find(|u| u.account_key == k).unwrap().clone();
        for k in ["tokenonly", "blank"] {
            let u = get(k);
            assert_ne!(u.state, UsageState::NeedsLogin, "{k}");
            assert!(u.usage_unmeasurable, "{k}");
            assert_eq!(u.token_expires_at_ms, Some(now + 86_400_000), "{k}");
        }
        let x = get("expired");
        assert_eq!(
            x.state,
            UsageState::NeedsLogin,
            "an expired token-only account is dead"
        );
        assert!(!x.usage_unmeasurable);
        assert_eq!(
            x.token_expires_at_ms,
            Some(now - 1),
            "and readers can say expired"
        );
    }

    /// Identity with NO profile call: a live file holding a long-lived token is named by local
    /// match (the fake profile answers 403 and counts), so `maybe_swap` gets an active key. The
    /// capture leaves `raw_oauth` and `long_lived` byte-identical.
    #[tokio::test]
    async fn capture_names_a_long_lived_live_file_without_the_profile_endpoint() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(None).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        let entry = VaultEntry {
            account_key: "acct".into(),
            raw_oauth: serde_json::json!({"accessToken": "browser-at", "refreshToken": "browser-rt",
                                          "subscriptionType": "max"}),
            long_lived: Some(ll(now + 86_400_000)),
            ..Default::default()
        };
        state
            .usage_vault
            .lock()
            .await
            .accounts
            .insert("acct".into(), entry.clone());
        write_live(dir.path(), ll(now + 86_400_000).creds_object(&entry));
        let mut cache = std::collections::HashMap::new();
        assert_eq!(
            capture_active(&state, &mut cache).await.as_deref(),
            Some("acct")
        );
        assert_eq!(
            auth.profile_hits.load(Ordering::SeqCst),
            0,
            "no profile call"
        );
        let after = state.usage_vault.lock().await.accounts["acct"].clone();
        assert_eq!(
            after.raw_oauth, entry.raw_oauth,
            "the browser login is untouched"
        );
        assert_eq!(
            serde_json::to_string(&after.long_lived).unwrap(),
            serde_json::to_string(&entry.long_lived).unwrap()
        );
        assert!(after.last_seen_active_ms > 0);
        // The active row reads unmeasurable and sends no usage request.
        let usage = fake_usage_endpoint(FakeReply::Ok).await;
        let u = poll_one(&state, "acct", true, &mut cache, &usage.url).await;
        assert!(u.usage_unmeasurable && u.is_active);
        assert_eq!(usage.hits(), 0);
        // Control: a token the vault does not know goes to the profile endpoint (403 -> None).
        write_live(
            dir.path(),
            serde_json::json!({"accessToken": "stranger", "refreshToken": "r"}),
        );
        assert!(capture_active(&state, &mut cache).await.is_none());
        assert_eq!(auth.profile_hits.load(Ordering::SeqCst), 1);
    }

    /// A poll with a BROWSER login live for the account captures it into `raw_oauth` and leaves
    /// `long_lived` byte-identical.
    #[tokio::test]
    async fn capturing_a_browser_login_leaves_long_lived_byte_identical() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(Some(("rotated-at", "acct"))).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        let entry = VaultEntry {
            account_key: "acct".into(),
            raw_oauth: serde_json::json!({"accessToken": "old-at", "refreshToken": "old-rt"}),
            long_lived: Some(ll(now + 86_400_000)),
            browser_refresh_failed_ms: 5,
            ..Default::default()
        };
        state
            .usage_vault
            .lock()
            .await
            .accounts
            .insert("acct".into(), entry.clone());
        let before = serde_json::to_vec(&entry.long_lived).unwrap();
        write_live(
            dir.path(),
            serde_json::json!({"accessToken": "rotated-at",
            "refreshToken": "new-rt", "expiresAt": now + 3_600_000}),
        );
        let mut cache = std::collections::HashMap::new();
        assert_eq!(
            capture_active(&state, &mut cache).await.as_deref(),
            Some("acct")
        );
        let after = state.usage_vault.lock().await.accounts["acct"].clone();
        assert_eq!(after.raw_oauth["accessToken"], "rotated-at");
        assert_eq!(serde_json::to_vec(&after.long_lived).unwrap(), before);
        assert_eq!(
            after.browser_refresh_failed_ms, 0,
            "a new login clears the failure mark"
        );
    }

    /// `perform_swap` writes the long-lived token in the credentials-file shape (subscription
    /// and tier copied from the entry), refreshes nothing, does not capture a long-lived
    /// outgoing file into `raw_oauth`, and still writes the browser login when that login has a
    /// fresh reading.
    #[tokio::test]
    async fn perform_swap_writes_the_long_lived_credential_and_back() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(None).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        let a = VaultEntry {
            account_key: "a".into(),
            raw_oauth: serde_json::json!({"accessToken": "a-at", "refreshToken": "a-rt",
                "expiresAt": now + 8 * 3_600_000}),
            expires_at_ms: now + 8 * 3_600_000,
            ..Default::default()
        };
        let b = VaultEntry {
            account_key: "b".into(),
            raw_oauth: serde_json::json!({"accessToken": "b-at", "refreshToken": "b-rt",
                "expiresAt": now - 1, "subscriptionType": "max",
                "rateLimitTier": "default_claude_max_20x"}),
            expires_at_ms: now - 1, // a browser swap would have to refresh it
            long_lived: Some(ll(now + 86_400_000)),
            ..Default::default()
        };
        {
            let mut v = state.usage_vault.lock().await;
            v.accounts.insert("a".into(), a.clone());
            v.accounts.insert("b".into(), b.clone());
        }
        write_live(dir.path(), a.raw_oauth.clone());
        perform_swap(&state, "b").await.unwrap();
        let live = read_live(dir.path());
        assert_eq!(
            live,
            serde_json::json!({"accessToken": LL_TOKEN, "refreshToken": "", "expiresAt": now + 86_400_000,
                "scopes": ["user:inference"], "subscriptionType": "max",
                "rateLimitTier": "default_claude_max_20x"})
        );
        assert_eq!(
            auth.token_hits.load(Ordering::SeqCst),
            0,
            "a long-lived swap refreshes nothing"
        );
        assert_eq!(
            auth.profile_hits.load(Ordering::SeqCst),
            0,
            "outgoing named by local match"
        );
        // Back to a: the outgoing long-lived file is NOT captured into b's raw_oauth.
        perform_swap(&state, "a").await.unwrap();
        assert_eq!(read_live(dir.path())["accessToken"], "a-at");
        let v = state.usage_vault.lock().await;
        assert_eq!(v.accounts["b"].raw_oauth, b.raw_oauth);
        assert_eq!(v.accounts["b"].long_lived, b.long_lived);
        drop(v);
        // A live browser login with a FRESH reading is still preferred over the long-lived token.
        {
            let mut v = state.usage_vault.lock().await;
            let e = v.accounts.get_mut("b").unwrap();
            e.expires_at_ms = now + 8 * 3_600_000;
        }
        state.usage.store(std::sync::Arc::new(vec![
            mk_usage("a", true),
            mk_usage("b", false),
        ]));
        perform_swap(&state, "b").await.unwrap();
        assert_eq!(read_live(dir.path())["accessToken"], "b-at");
        // The handover writes the long-lived token for the SAME account, without the cooldown.
        let stamp = state.usage_last_swap_ms.load(Ordering::Relaxed);
        perform_swap_with(&state, "b", SwapCred::LongLived, false)
            .await
            .unwrap();
        assert_eq!(read_live(dir.path())["accessToken"], LL_TOKEN);
        assert_eq!(state.usage_last_swap_ms.load(Ordering::Relaxed), stamp);
        // No long-lived token: the handover refuses.
        assert!(perform_swap_with(&state, "a", SwapCred::LongLived, false)
            .await
            .is_err());
    }

    #[test]
    fn the_handover_is_due_only_for_a_browser_login_near_its_end_with_a_long_lived_token() {
        let now = now_millis();
        let cfg = UsageConfig::default();
        let mut v = BTreeMap::new();
        v.insert(
            "a".to_string(),
            VaultEntry {
                long_lived: Some(ll(now + 86_400_000)),
                refresh_token_expires_at_ms: now + 3_600_000,
                ..Default::default()
            },
        );
        let browser = vec![mk_usage("a", true)];
        assert!(handover_due(&browser, "a", &v, &cfg, now));
        let mut on_ll = browser.clone();
        on_ll[0].usage_unmeasurable = true;
        assert!(!handover_due(&on_ll, "a", &v, &cfg, now), "already on it");
        v.get_mut("a").unwrap().refresh_token_expires_at_ms = now + 5 * 3_600_000;
        assert!(!handover_due(&browser, "a", &v, &cfg, now), "not yet");
        v.get_mut("a").unwrap().refresh_token_expires_at_ms = 0;
        assert!(
            !handover_due(&browser, "a", &v, &cfg, now),
            "unknown expiry"
        );
        v.get_mut("a").unwrap().refresh_token_expires_at_ms = now + 60_000;
        v.get_mut("a").unwrap().long_lived = Some(ll(now - 1));
        assert!(
            !handover_due(&browser, "a", &v, &cfg, now),
            "expired long-lived"
        );
    }

    /// `POST /usage/capped`'s core: marks the active account capped until reset and swaps to
    /// the next long-lived reserve, round robin.
    #[tokio::test]
    async fn mark_active_capped_marks_and_moves_round_robin() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(None).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        {
            let mut v = state.usage_vault.lock().await;
            for (k, seen) in [("act", now), ("b", 100), ("c", 50)] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        long_lived: Some(LongLivedToken {
                            access_token: format!("{LL_TOKEN}-{k}"),
                            minted_ms: 1,
                            expires_ms: now + 86_400_000,
                        }),
                        last_seen_active_ms: seen,
                        ..Default::default()
                    },
                );
            }
        }
        let unknown = |k: &str, active: bool| {
            let mut u = mk_acct(k, 0.0, 0.0, active, UsageState::Stale, true);
            u.usage_unmeasurable = true;
            u
        };
        state.usage.store(std::sync::Arc::new(vec![
            unknown("act", true),
            unknown("b", false),
            unknown("c", false),
        ]));
        let o = mark_active_capped(&state, Some(now + 7_200_000))
            .await
            .unwrap();
        assert_eq!(o.active, "act");
        assert_eq!(o.capped_until_ms, now + 7_200_000);
        assert_eq!((o.target.as_deref(), o.swapped), (Some("c"), true), "{o:?}");
        assert_eq!(
            read_live(dir.path())["accessToken"],
            format!("{LL_TOKEN}-c")
        );
        assert_eq!(
            state.usage_vault.lock().await.accounts["act"].capped_until_ms,
            now + 7_200_000
        );
        // No reset given and none known: the default mark.
        let o = mark_active_capped(&state, None).await.unwrap();
        assert_eq!(o.active, "c");
        assert!(o.capped_until_ms >= now + 5 * 3_600_000 - 1_000);
        assert!(o.capped_until_ms <= now + 5 * 3_600_000 + 60_000);
        assert_eq!(
            o.target.as_deref(),
            Some("b"),
            "act is marked, so b is next"
        );
    }

    /// PRIME is off by default (operator's checkpoint order, 23 Dec 2026): a 0%-weekly reserve
    /// does not pull the fleet off a healthy active account; the swap line still moves it, and
    /// the flag turns priming back on.
    #[test]
    fn priming_is_off_by_default_so_a_healthy_account_keeps_its_lanes() {
        let now = now_millis();
        let mut accounts = BTreeMap::new();
        for k in ["act", "zero"] {
            accounts.insert(
                k.to_string(),
                VaultEntry {
                    account_key: k.into(),
                    raw_oauth: serde_json::json!({"accessToken": "a", "refreshToken": "r"}),
                    ..Default::default()
                },
            );
        }
        let rows = |active_pct: f64| {
            vec![
                mk_acct("act", 0.0, active_pct, true, UsageState::Fresh, true),
                mk_acct("zero", 0.0, 0.0, false, UsageState::Fresh, true),
            ]
        };
        let mut cfg = UsageConfig::default();
        assert!(!cfg.prime_zero_weekly, "off by default");
        assert_eq!(
            choose_target(&rows(40.0), "act", &accounts, &cfg, now),
            None
        );
        assert_eq!(
            choose_target(&rows(95.0), "act", &accounts, &cfg, now),
            Some(("zero".to_string(), SwapTier::Relieve)),
            "the swap line still moves it"
        );
        cfg.prime_zero_weekly = true;
        assert_eq!(
            choose_target(&rows(40.0), "act", &accounts, &cfg, now),
            Some(("zero".to_string(), SwapTier::Prime))
        );
        let off: UsageConfig = serde_json::from_str("{}").unwrap();
        assert!(!off.prime_zero_weekly);
    }

    /// A stop may be a shorter window's: without a weekly reading that is itself spent, the cap
    /// mark is the short default, never the weekly reset days away. A spent weekly reading marks
    /// to its reset. An event-level `rejected` (another window's) is not the weekly status.
    #[tokio::test]
    async fn a_cap_mark_lasts_to_the_weekly_reset_only_when_the_week_is_spent() {
        let dir = tempfile::tempdir().unwrap();
        let auth = fake_auth_endpoints(None).await;
        let state = ll_state(dir.path(), &auth);
        let now = now_millis();
        let weekly_reset = now + 5 * 86_400_000;
        let reading = |pct: f64, status: &str| StreamReading {
            seven_day_pct: pct,
            resets_at_ms: Some(weekly_reset),
            status: status.into(),
            at_ms: now,
        };
        {
            let mut v = state.usage_vault.lock().await;
            for k in ["act", "b"] {
                v.accounts.insert(
                    k.into(),
                    VaultEntry {
                        account_key: k.into(),
                        long_lived: Some(LongLivedToken {
                            access_token: format!("{LL_TOKEN}-{k}"),
                            minted_ms: 1,
                            expires_ms: now + 86_400_000 * 30,
                        }),
                        stream_reading: Some(reading(40.0, "allowed")),
                        ..Default::default()
                    },
                );
            }
        }
        let row = |k: &str, active: bool| {
            let mut u = mk_acct(k, 0.0, 40.0, active, UsageState::Fresh, true);
            u.seven_day.resets_at_ms = Some(weekly_reset);
            u.usage_unmeasurable = true;
            u
        };
        state
            .usage
            .store(std::sync::Arc::new(vec![row("act", true), row("b", false)]));
        let o = mark_active_capped(&state, None).await.unwrap();
        assert!(
            o.capped_until_ms <= now + 5 * 3_600_000 + 60_000,
            "a 40% week is not a spent week: the short mark, not the weekly reset ({} h)",
            (o.capped_until_ms - now) / 3_600_000
        );

        // A spent week marks to its reset.
        state
            .usage_vault
            .lock()
            .await
            .accounts
            .get_mut("b")
            .unwrap()
            .stream_reading = Some(reading(100.0, "rejected"));
        let o = mark_active_capped(&state, None).await.unwrap();
        assert_eq!(o.active, "b");
        assert_eq!(o.capped_until_ms, weekly_reset);

        // The weekly status is the weekly window's own.
        let ev = serde_json::json!({"type": "rate_limit_event", "rate_limit_info": {
            "status": "rejected", "rateLimitType": "five_hour",
            "unifiedWindows": {"seven_day": {"utilization": 0.4, "resetsAt": 4102444800u64}}}});
        let (pct, _, status) = parse_rate_limit_event(&ev).unwrap();
        assert_eq!((pct, status.as_str()), (40.0, ""));
    }

    #[tokio::test]
    async fn import_files_a_long_lived_token_only_against_a_known_account() {
        let state = crate::state::AppState::for_test();
        state.usage_vault.lock().await.accounts.insert(
            "k1".into(),
            VaultEntry {
                account_key: "k1".into(),
                email: Some("Dev1@Example.com".into()),
                raw_oauth: serde_json::json!({"accessToken": "b", "refreshToken": "r"}),
                ..Default::default()
            },
        );
        let mint = 1_765_584_000_000; // 2025-12-13
        assert_eq!(
            import_long_lived(&state, "nobody@example.com", LL_TOKEN, mint, None).await,
            Err(ImportRefused::UnknownAccount("nobody@example.com".into()))
        );
        assert_eq!(
            import_long_lived(&state, "dev1@example.com", "short", mint, None).await,
            Err(ImportRefused::BadToken)
        );
        assert_eq!(
            import_long_lived(&state, "dev1@example.com", LL_TOKEN, 5, None).await,
            Err(ImportRefused::BadDates)
        );
        let o = import_long_lived(&state, "dev1@example.com", LL_TOKEN, mint, None)
            .await
            .unwrap();
        assert_eq!(o.account_key, "k1");
        assert!(o.changed);
        assert_eq!(o.expires_ms, mint + LONG_LIVED_LIFETIME_MS);
        assert_eq!(o.token_sha256_prefix, token_fingerprint(LL_TOKEN));
        assert!(!serde_json::to_string(&o).unwrap().contains(LL_TOKEN));
        let e = state.usage_vault.lock().await.accounts["k1"].clone();
        assert_eq!(e.long_lived.as_ref().unwrap().access_token, LL_TOKEN);
        assert_eq!(e.raw_oauth["accessToken"], "b", "raw_oauth untouched");
        let again = import_long_lived(&state, "k1", LL_TOKEN, mint, None)
            .await
            .unwrap();
        assert!(!again.changed, "idempotent");
    }
}
