//! Audit log: one JSONL line per privileged broker action.
//!
//! File: `~/.nostromo-review-term/audit-YYYY-MM-DD.jsonl` (local time, daily rollover).
//! Payload bytes are not logged — only length + content hash.

use crate::time_util::{local_date_yyyy_mm_dd, rfc3339_now};
use parking_lot_helper::SimpleAsyncMutex;
use serde::Serialize;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum AuditKind {
    Register,
    Reconnect,
    SendInput,
    SendControl,
    SetPaused,
    GuardRejection,
    /// A bus event was published by the controller (one row per publish).
    BusPublish,
    /// A bus event was delivered into a pane's channel (one row per pane).
    BusDeliver,
    /// B3: the controller asked the broker to spawn a worker into a slot (a
    /// `Spawn` sent to the resident launcher term). target = the slot cwd.
    SpawnWorker,
    /// B3: the controller asked the broker to stop a worker (a `Kill` sent down
    /// the target pane's channel). target = the pane_id.
    StopWorker,
    /// H16 Fleet Inbox: a question was asked / answered / acked. `payload_blake3`
    /// carries the question id so the row can be joined to the decision log.
    QuestionAsked,
    QuestionAnswered,
    QuestionAcked,
    /// H3 pairing: a Docking Code was minted / consumed / revoked, or a control
    /// window was set. `payload_blake3` carries the kid or client_id — NEVER the
    /// code or credential (G-3: `grep -c nk1 audit-*.jsonl` = 0).
    PairingMint,
    PairingConsume,
    PairingRevoke,
    ControlWindow,
}

#[derive(Debug, Serialize)]
pub struct AuditRow<'a> {
    pub ts: String,
    pub kind: AuditKind,
    pub caller_addr: &'a str,
    pub caller_pane_id: Option<&'a str>,
    pub target_pane_id: Option<&'a str>,
    pub role: Option<&'a str>,
    pub payload_len: Option<usize>,
    pub payload_blake3: Option<String>,
    pub guard_rejection: Option<&'a str>,
    /// H7 (S4.3): on a `SendInput` row with `submit:true`, whether the broker
    /// committed to sending the separated Enter itself (so a text-then-Enter
    /// pair can't be split by a dropped hop). `None` on rows where it doesn't
    /// apply (skipped in the serialized JSON).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub submitted: Option<bool>,
}

pub struct AuditLog {
    base_dir: PathBuf,
    handle: SimpleAsyncMutex<Option<(String, tokio::fs::File)>>,
}

impl AuditLog {
    pub fn new(base_dir: PathBuf) -> Self {
        Self {
            base_dir,
            handle: SimpleAsyncMutex::new(None),
        }
    }

    fn path_for(&self, date: &str) -> PathBuf {
        self.base_dir.join(format!("audit-{date}.jsonl"))
    }

    pub async fn write(&self, mut row: AuditRow<'_>) {
        row.ts = rfc3339_now();
        let line = match serde_json::to_string(&row) {
            Ok(s) => s,
            Err(e) => {
                tracing::warn!("audit: serialize failed: {e}");
                return;
            }
        };
        if let Err(e) = self.append(line).await {
            tracing::warn!("audit: write failed: {e}");
        }
    }

    async fn append(&self, line: String) -> std::io::Result<()> {
        use tokio::io::AsyncWriteExt;
        let date = local_date_yyyy_mm_dd();
        let mut guard = self.handle.lock().await;
        let need_open = !matches!(guard.as_ref(), Some((d, _)) if d == &date);
        if need_open {
            let path = self.path_for(&date);
            if let Some(parent) = path.parent() {
                tokio::fs::create_dir_all(parent).await?;
            }
            let f = tokio::fs::OpenOptions::new()
                .create(true)
                .append(true)
                .open(&path)
                .await?;
            *guard = Some((date.clone(), f));
        }
        let (_, file) = guard.as_mut().unwrap();
        file.write_all(line.as_bytes()).await?;
        file.write_all(b"\n").await?;
        file.flush().await
    }
}

pub fn blake3_hex(bytes: &[u8]) -> String {
    let h = blake3::hash(bytes);
    hex::encode(h.as_bytes())
}

/// Minimal async mutex wrapper to avoid pulling in tokio::sync::Mutex's
/// Send-bound issues with non-Send file handles in older versions.
mod parking_lot_helper {
    pub struct SimpleAsyncMutex<T> {
        inner: tokio::sync::Mutex<T>,
    }
    impl<T> SimpleAsyncMutex<T> {
        pub fn new(t: T) -> Self {
            Self {
                inner: tokio::sync::Mutex::new(t),
            }
        }
        pub async fn lock(&self) -> tokio::sync::MutexGuard<'_, T> {
            self.inner.lock().await
        }
    }
}
