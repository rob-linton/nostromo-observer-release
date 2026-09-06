//! `AppState` — shared state injected into every axum handler.

use crate::audit::AuditLog;
use crate::bus::Bus;
use crate::layout::{GeometryReply, LayoutStore};
use crate::registry::Registry;
use crate::time_util::now_millis;

use crate::usage::{UsageConfig, UsageStore, Vault};

use anyhow::Context;
use arc_swap::ArcSwap;
use dashmap::DashMap;
use rand::RngCore;
use std::os::unix::fs::OpenOptionsExt;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64};
use std::sync::Arc;
use tokio::sync::{mpsc, Mutex};

#[derive(Clone)]
pub struct AppState {
    pub inner: Arc<AppStateInner>,
}

pub struct AppStateInner {
    pub registry: Registry,
    pub audit: AuditLog,
    pub bus: Bus,
    pub token: String,
    pub token_path: PathBuf,
    /// Term-only mint token (H11): authorises the widen-direction pairing routes
    /// (mint / renew / control-window). Injected into the term process, never the
    /// pane env, so the controller model (which holds `token`) cannot mint.
    pub mint_token: String,
    /// Bridge-only token (H3): authorises `consume` + `clients/active`. Read only
    /// by the bridge process.
    pub bridge_token: String,
    pub started_at_ms: i64,
    /// Window-layout presets, persisted to `~/.nostromo-review-term/layouts.json`.
    /// Behind a Mutex so save/apply serialize cleanly (writes are infrequent).
    pub layouts: Mutex<LayoutStore>,
    /// In-flight `save`-layout requests, keyed by req_id. Each pane's
    /// `TermToServer::Geometry` reply is forwarded to the matching collector.
    pub geometry_pending: DashMap<u64, mpsc::UnboundedSender<GeometryReply>>,
    /// Monotonic source of `QueryGeometry` request ids.
    pub geometry_req_seq: AtomicU64,

    // ---- account usage / failover (see `usage.rs`) ----
    /// Latest per-account usage snapshot, broadcast to the controller sidebar.
    /// Lock-free swap so the poller, the `/usage` route, and the broadcaster
    /// share it without contention.
    pub usage: UsageStore,
    /// Immutable (post-load) usage/failover config.
    pub usage_config: UsageConfig,
    /// Per-account OAuth vault (holds refresh tokens — 0600 on disk, never
    /// serialized outward). Behind a Mutex so the poller and swap handlers
    /// serialize cleanly.
    pub usage_vault: Mutex<Vault>,
    /// Failover toggle. Default = `usage_config.autoswap_default` (false).
    pub usage_autoswap: AtomicBool,
    /// Epoch ms of the last credential swap (anti-thrash cooldown).
    pub usage_last_swap_ms: AtomicI64,
    /// Shared HTTP client for the OAuth endpoints.
    pub usage_http: reqwest::Client,

    /// Broker-owned Slack client (independent token; see `slack.rs`). Lets the
    /// controller talk to Slack via the `slack_send`/`slack_poll` MCP tools
    /// without the Claude-Code Slack MCP OAuth, so account-usage failover can
    /// never clobber it and there's no per-start re-auth.
    pub slack: crate::slack::Slack,

    /// The slot registry — allocated worker dirs = the fleet's capacity,
    /// persisted to `~/.nostromo-review-term/slots.json`. Behind a Mutex so
    /// set/add/remove serialize (writes are infrequent). Fill-state is derived
    /// from `registry` at query time, not stored here. See `slots.rs`.
    pub slots: Mutex<crate::slots::SlotStore>,

    /// The ship's Mission summary (`nostromo.harness-summary/1`), set by the
    /// `set_harness_summary` MCP tool (from `/tick` Step 8) and served at
    /// `GET /summary` (H5). `ArcSwap` so reads are lock-free (same pattern as
    /// `PaneState.topic`, `registry.rs:207`). `Null` until the first tick reports.
    pub harness_summary: ArcSwap<serde_json::Value>,

    /// The Fleet-Inbox question store (H16). Persisted to
    /// `~/.nostromo-review-term/questions.json`; guarded by a Mutex so the MCP tools,
    /// the HTTP routes and (later) the Slack timer serialize load/mutate/save.
    pub questions: Mutex<crate::questions::QuestionStore>,

    /// The Docking Code pairing store (H3). Persisted to
    /// `~/.nostromo-review-term/pairing.json`; guarded by a Mutex so the caller-class
    /// routes serialize load/mutate/save.
    pub pairing: Mutex<crate::pairing::PairingStore>,

    /// The bridge's last announce (H4): {advertised_addr, version, tls}, reflected
    /// at `/identity.console.*` and used by the mint to point the Docking Code at
    /// the console endpoint. `ArcSwap` (lock-free). `Null` until the bridge announces.
    pub console_announce: ArcSwap<serde_json::Value>,
}

impl std::ops::Deref for AppState {
    type Target = AppStateInner;
    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

impl AppState {
    pub async fn initialize() -> anyhow::Result<Self> {
        // Set umask before opening the token file so any race-window
        // between create() and chmod() can't expose the file to other users.
        unsafe {
            libc::umask(0o077);
        }

        let dir = observer_term_dir()?;
        tokio::fs::create_dir_all(&dir)
            .await
            .with_context(|| format!("create {}", dir.display()))?;

        let token_path = dir.join("token");
        let token = load_or_generate_token(&token_path)?;
        // Distinct caller-class tokens (H3/H11) — generated 0600 by the broker.
        let mint_token = load_or_generate_token(&dir.join("mint.token"))?;
        let bridge_token = load_or_generate_token(&dir.join("bridge.token"))?;

        let audit = AuditLog::new(dir.clone());
        let bus = Bus::new(dir.clone());
        let layouts = LayoutStore::load();

        let usage_config = UsageConfig::load();
        let usage_vault = Vault::load();
        // effective_autoswap(), NOT autoswap_default: the explicit setting written
        // by POST /usage/autoswap must win here, or the toggle reverts on restart.
        let usage_autoswap = AtomicBool::new(usage_config.effective_autoswap());
        let usage_http = crate::usage::build_client();
        let slack = crate::slack::Slack::load(&dir);
        let slots = crate::slots::SlotStore::load();

        Ok(AppState {
            inner: Arc::new(AppStateInner {
                registry: Registry::new(),
                audit,
                bus,
                token,
                token_path,
                mint_token,
                bridge_token,
                started_at_ms: now_millis(),
                layouts: Mutex::new(layouts),
                geometry_pending: DashMap::new(),
                geometry_req_seq: AtomicU64::new(1),
                usage: UsageStore::from_pointee(Vec::new()),
                usage_config,
                usage_vault: Mutex::new(usage_vault),
                usage_autoswap,
                usage_last_swap_ms: AtomicI64::new(0),
                usage_http,
                slack,
                slots: Mutex::new(slots),
                harness_summary: ArcSwap::from_pointee(serde_json::Value::Null),
                questions: Mutex::new(crate::questions::QuestionStore::load()),
                pairing: Mutex::new(crate::pairing::PairingStore::load()),
                console_announce: ArcSwap::from_pointee(serde_json::Value::Null),
            }),
        })
    }

    /// In-memory state for unit tests — writes audit/bus logs under a temp dir
    /// (never the real `~/.nostromo-review-term`). No token file is created.
    #[cfg(test)]
    pub fn for_test() -> Self {
        let dir = std::env::temp_dir().join("observer-term-test");
        AppState {
            inner: Arc::new(AppStateInner {
                registry: Registry::new(),
                audit: AuditLog::new(dir.clone()),
                bus: Bus::new(dir),
                token: "test-token".into(),
                token_path: PathBuf::from("/dev/null"),
                mint_token: "test-mint-token".into(),
                bridge_token: "test-bridge-token".into(),
                started_at_ms: now_millis(),
                layouts: Mutex::new(LayoutStore::default()),
                geometry_pending: DashMap::new(),
                geometry_req_seq: AtomicU64::new(1),
                usage: UsageStore::from_pointee(Vec::new()),
                usage_config: UsageConfig::default(),
                usage_vault: Mutex::new(Vault::default()),
                usage_autoswap: AtomicBool::new(false),
                usage_last_swap_ms: AtomicI64::new(0),
                usage_http: crate::usage::build_client(),
                slack: crate::slack::Slack::disabled(),
                slots: Mutex::new(crate::slots::SlotStore::default()),
                harness_summary: ArcSwap::from_pointee(serde_json::Value::Null),
                questions: Mutex::new(crate::questions::QuestionStore::default()),
                pairing: Mutex::new(crate::pairing::PairingStore::default()),
                console_announce: ArcSwap::from_pointee(serde_json::Value::Null),
            }),
        }
    }
}

pub fn observer_term_dir() -> anyhow::Result<PathBuf> {
    if let Ok(p) = std::env::var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") {
        return Ok(PathBuf::from(p));
    }
    let home = std::env::var_os("HOME").context("HOME unset")?;
    Ok(PathBuf::from(home).join(".nostromo-review-term"))
}

/// Read existing token; if absent, generate a 32-byte hex token, create the
/// file atomically with mode 0o600.
fn load_or_generate_token(path: &PathBuf) -> anyhow::Result<String> {
    if let Ok(content) = std::fs::read_to_string(path) {
        let t = content.trim().to_string();
        if !t.is_empty() {
            return Ok(t);
        }
    }

    let mut bytes = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut bytes);
    let token = hex::encode(bytes);

    let mut opts = std::fs::OpenOptions::new();
    opts.write(true).create_new(true).mode(0o600);
    let mut f = match opts.open(path) {
        Ok(f) => f,
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
            // Lost a race; re-read.
            return Ok(std::fs::read_to_string(path)?.trim().to_string());
        }
        Err(e) => return Err(e.into()),
    };
    use std::io::Write;
    f.write_all(token.as_bytes())?;
    f.write_all(b"\n")?;
    f.sync_all()?;
    Ok(token)
}
