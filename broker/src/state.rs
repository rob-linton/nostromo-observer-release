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

/// THE RULE FOR A NEW FIELD — read this before adding one.
///
/// Two fields here were bugs of exactly the same shape, found six weeks apart, and both were
/// invisible until a restart: `usage_autoswap` (#443) and `usage_last_swap_ms`. Both looked
/// like ordinary runtime state. The test below forces every field to be classified, but the
/// classification needs a rule, and it is one question:
///
///   **If the broker restarts right now, is this value still true of the world — and if so,
///   who tells the broker again?**
///
/// If it is still true and the answer is "nobody", it must be on disk. Three things can be
/// the answer, and only the third is a defect:
///
///   1. **The referent died with the process.** `geometry_pending` correlates in-flight
///      geometry requests; those requests cannot outlive the process that issued them, so
///      there is nothing left to be true about. `geometry_req_seq` and `started_at_ms` are
///      the same: they describe THIS process. Correctly ephemeral.
///
///   2. **A peer re-asserts it.** Pane `paused` is not persisted, and that is fine because
///      the term keeps its own copy and pushes it again on every reconnect
///      (`term/lib/main.dart`: `if (connected && _paused) setPausedLocal(true)`). Same for
///      the rest of the pane flags, for `harness_summary` and `console_announce` — their
///      source re-sends them — and for `usage`, which the next poll re-derives. Correctly
///      ephemeral, but note this is a claim about OTHER code: if the term ever stops
///      re-asserting, `paused` silently becomes case 3.
///
///   3. **Nothing does, and the value is still true.** `usage_last_swap_ms` recorded that
///      credentials had actually been rewritten — a fact about a file that is still sitting
///      on disk after the restart, unchanged. Nobody re-supplies it, so a restart made the
///      broker believe a swap it had just performed never happened. That is a bug, and it
///      must be persisted.
///
/// One thing worth checking after you classify: **which way does losing it fail?** Both bugs
/// here failed toward ACTION — a forgotten cooldown permits a swap that would have been
/// refused, a forgotten toggle re-arms failover the operator had turned off. State whose loss
/// permits an action deserves more suspicion than state whose loss merely blocks one.
///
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
    /// §9.8 console-death watchdog (PART 2, broker/consumer half). Epoch ms the ship's
    /// bridge — the console's path to this ship — last checked in via `POST /bridge/announce`
    /// (the bridge re-announces every ~30 s = one fleet-tick; bridge_token-gated, so local
    /// term/controller traffic never freshens it). 0 = never announced. When this goes stale
    /// (≥3 fleet-ticks), the Fleet-Inbox loop appends "(Flag Bridge not seen for N min)" to its
    /// next operator ask post so a dark console surfaces to the operator instead of going silent.
    pub console_last_seen_ms: AtomicI64,
    /// Shared HTTP client for the OAuth endpoints.
    pub usage_http: reqwest::Client,
    /// Account switches as a sequence with the lanes (checkpoint before, resume after;
    /// operator, 23 Dec 2026): see `account_switch.rs`.
    pub account_switch: crate::account_switch::SwitchState,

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
        // The anti-thrash cooldown is RESTORED, not reset. Seeding this to 0 meant a broker
        // that had just swapped came back believing it never had, so the ~15 min window was
        // not enforced across a restart — and a restart is exactly when a fresh swap is most
        // likely to be wrong. A stamp older than the window reads as expired on its own
        // (see usage::cooldown_blocks), so restoring it cannot block a legitimate swap.
        // Report an impossible stamp HERE, at the moment it is first observed, rather than
        // only where it is used. `cooldown_blocks` also warns, but that runs solely on the
        // poller's swap path — which never executes with the poller disabled or auto-swap
        // off, so a clock-skew condition could otherwise sit undetected indefinitely. It is
        // not clamped: if the clock is corrected forward later the stamp becomes meaningful
        // again, and clamping would throw that away to tidy a value that already reads as
        // expired.
        let boot_now = now_millis();
        if usage_vault.last_swap_ms > boot_now {
            tracing::warn!(
                last_swap_ms = usage_vault.last_swap_ms,
                now_ms = boot_now,
                "restored swap cooldown is stamped in the FUTURE — the clock moved back, or \
                 usage-accounts.json came from another host. Treating it as expired; failover \
                 is NOT blocked."
            );
        }
        let usage_last_swap_ms = AtomicI64::new(usage_vault.last_swap_ms);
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
                usage_last_swap_ms,
                console_last_seen_ms: AtomicI64::new(0),
                usage_http,
                account_switch: Default::default(),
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
                // for_test(): saves go to a throwaway file, never the operator's live vault.
                usage_vault: Mutex::new(Vault::for_test()),
                usage_autoswap: AtomicBool::new(false),
                // Seeded from the same source as the real constructor (an empty vault, so
                // 0) rather than a hardcoded 0, so the two cannot drift apart.
                usage_last_swap_ms: AtomicI64::new(Vault::default().last_swap_ms),
                console_last_seen_ms: AtomicI64::new(0),
                usage_http: crate::usage::build_client(),
                account_switch: Default::default(),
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

#[cfg(test)]
mod state_field_census {
    /// Every field of `AppStateInner` must be deliberately classified as persisted or
    /// ephemeral. Adding one fails this test until you pick a side.
    ///
    /// This exists because the alternative — a doc comment nobody re-reads — already failed
    /// twice. `usage_autoswap` (#443) and `usage_last_swap_ms` were both added as plain
    /// runtime state, both looked ordinary, and both silently reverted on every restart until
    /// somebody went looking. Neither would have survived being made to answer the question
    /// in the doc comment above this struct, so the test's whole job is to make that question
    /// unavoidable at the moment the field is written.
    ///
    /// It deliberately does NOT try to verify the classification — a source scan cannot tell
    /// whether a peer re-asserts a value. It forces a human to decide, and records what they
    /// decided so the next reader can disagree with something specific.
    #[test]
    fn every_appstate_field_is_classified() {
        const SRC: &str = include_str!("state.rs");

        // Restored from disk at startup, or a fact about the world that outlives the process.
        const PERSISTED: &[&str] = &[
            "token",              // ~/.nostromo-review-term/token
            "token_path",         // derived from the configured dir
            "mint_token",         // mint.token
            "bridge_token",       // bridge.token
            "layouts",            // layouts.json
            "slack",              // slack.token + operator allowlist
            "slots",              // slots.json
            "questions",          // the fleet inbox store
            "pairing",            // pairing.json
            "usage_config",       // usage-config.json
            "usage_vault",        // usage-accounts.json
            "usage_autoswap",     // usage-config.json (#443)
            "usage_last_swap_ms", // usage-accounts.json — the anti-thrash cooldown
        ];

        // Correctly ephemeral: the referent died with the process, a peer re-asserts it, or
        // the next cycle re-derives it. See the rule on AppStateInner for which is which.
        const EPHEMERAL: &[&str] = &[
            "registry",         // panes; each term re-registers and re-asserts its own flags
            "audit",            // a writer, not state (its rows are already durable)
            "bus",              // a writer plus an in-memory ring; rows are written as they happen
            "started_at_ms",    // describes THIS process, by definition
            "geometry_pending", // in-flight requests cannot outlive the process that issued them
            "geometry_req_seq", // in-process correlation counter
            "usage",            // the snapshot; the next poll re-derives it
            "usage_http",       // an HTTP client
            // A switch sequence in flight dies with the process: before the file is written a
            // restart leaves the old account active (the next poll re-decides); the periodic
            // checkpoint timer restarts one interval after start.
            "account_switch",
            "harness_summary",  // its source re-pushes it
            "console_announce", // its source re-pushes it
            // §9.8 PART 2: the bridge re-announces every ~30 s (one fleet-tick), so a restart's
            // 0 is re-stamped within one tick — and a 0 correctly yields no "not seen" note
            // (see inbox::console_unseen_note: never-seen is not "died").
            "console_last_seen_ms",
        ];

        let body = SRC
            .split_once("pub struct AppStateInner {")
            .and_then(|(_, rest)| rest.split_once("\n}"))
            .map(|(body, _)| body)
            .expect("AppStateInner is no longer declared the way this census parses it");

        let mut fields: Vec<&str> = Vec::new();
        for line in body.lines() {
            let t = line.trim();
            if let Some(rest) = t.strip_prefix("pub ") {
                if let Some((name, _)) = rest.split_once(':') {
                    if !name.contains(' ') && !name.contains('(') {
                        fields.push(name);
                    }
                }
            }
        }

        // NON-VACUITY: a parse that found nothing would satisfy every assertion below.
        assert!(
            fields.len() >= 20,
            "the field census parsed only {} fields out of AppStateInner. Either the struct \
             shrank dramatically or the parse broke — fix the parse before trusting a pass.",
            fields.len()
        );

        for f in &fields {
            let p = PERSISTED.contains(f);
            let e = EPHEMERAL.contains(f);
            assert!(
                p || e,
                "AppStateInner.{f} is not classified. Read the rule on AppStateInner and ask: \
                 if the broker restarts right now, is this value still true of the world, and \
                 if so who tells the broker again? If nobody does, it needs persisting; add it \
                 to PERSISTED and make it so. If the referent dies with the process, or a peer \
                 re-asserts it, or the next cycle re-derives it, add it to EPHEMERAL with the \
                 reason. Two fields that skipped this question shipped as restart-losing bugs."
            );
            assert!(
                !(p && e),
                "AppStateInner.{f} is listed as BOTH persisted and ephemeral"
            );
        }

        for f in PERSISTED.iter().chain(EPHEMERAL.iter()) {
            assert!(
                fields.contains(f),
                "'{f}' is classified here but no longer exists on AppStateInner — remove the \
                 stale entry rather than leaving the census describing a struct that changed."
            );
        }
    }
}
