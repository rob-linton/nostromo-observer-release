//! `AppState` — shared state injected into every axum handler.

use crate::audit::AuditLog;
use crate::bus::Bus;
use crate::layout::{GeometryReply, LayoutStore};
use crate::registry::Registry;
use crate::time_util::now_millis;

use anyhow::Context;
use dashmap::DashMap;
use rand::RngCore;
use std::os::unix::fs::OpenOptionsExt;
use std::path::PathBuf;
use std::sync::atomic::AtomicU64;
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
    pub started_at_ms: i64,
    /// Window-layout presets, persisted to `~/.nostromo-review-term/layouts.json`.
    /// Behind a Mutex so save/apply serialize cleanly (writes are infrequent).
    pub layouts: Mutex<LayoutStore>,
    /// In-flight `save`-layout requests, keyed by req_id. Each pane's
    /// `TermToServer::Geometry` reply is forwarded to the matching collector.
    pub geometry_pending: DashMap<u64, mpsc::UnboundedSender<GeometryReply>>,
    /// Monotonic source of `QueryGeometry` request ids.
    pub geometry_req_seq: AtomicU64,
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

        let audit = AuditLog::new(dir.clone());
        let bus = Bus::new(dir.clone());
        let layouts = LayoutStore::load();

        Ok(AppState {
            inner: Arc::new(AppStateInner {
                registry: Registry::new(),
                audit,
                bus,
                token,
                token_path,
                started_at_ms: now_millis(),
                layouts: Mutex::new(layouts),
                geometry_pending: DashMap::new(),
                geometry_req_seq: AtomicU64::new(1),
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
                started_at_ms: now_millis(),
                layouts: Mutex::new(LayoutStore::default()),
                geometry_pending: DashMap::new(),
                geometry_req_seq: AtomicU64::new(1),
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
