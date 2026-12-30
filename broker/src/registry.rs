
use crate::bus::{BusEnvelope, BusEnvelopeSummary, PaneRosterSnapshot};
use crate::error::GuardRejection;
use crate::storage::ByteRing;
use crate::time_util::now_millis;

use arc_swap::{ArcSwap, ArcSwapOption};
use bytes::Bytes;
use dashmap::DashMap;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, AtomicUsize, Ordering};
use std::sync::Arc;
use tokio::sync::{broadcast, mpsc, Mutex, Notify};
use uuid::Uuid;

const RING_RAW_MAX_BYTES: usize = 1024 * 1024; // 1 MB raw bytes
const RING_RAW_MAX_ITEMS: usize = 8192;
const RING_TEXT_MAX_BYTES: usize = 1024 * 1024;
const RING_TEXT_MAX_LINES: usize = 5000;
const USER_ACTIVE_WINDOW_MS: i64 = 60_000;
const PANE_PURGE_AFTER_DISCONNECT_MS: i64 = 5 * 60 * 1000;
const WS_CHANNEL_BUFFER: usize = 1024;
const OUTPUT_BROADCAST_CAP: usize = 1024;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Worker,
    Controller,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ServerToTerm {
    Input { text: String, press_enter: bool },
    Control { key: String },
    Paused { paused: bool },
    Notify { text: String },
    Resize { cols: u16, rows: u16 },
    BusEvent {
        id: u64,
        from: String,
        kind: String,
        payload: String,
    },
    GlobalBusFeed {
        event: Option<BusEnvelopeSummary>,
        roster: Vec<PaneRosterSnapshot>,
    },
}

pub type PaneId = Uuid;

pub struct PaneState {
    pub pane_id: PaneId,
    pub role: Role,
    pub reconnect_token: String,

    pub label: String,
    pub cwd: String,
    pub started_at_ms: i64,

    pub cols: AtomicI64,
    pub rows: AtomicI64,

    pub ready: AtomicBool,
    pub paused: AtomicBool,
    pub user_active_until_ms: AtomicI64,

    pub last_activity_at_ms: AtomicI64,
    pub last_term_to_server_at_ms: AtomicI64,
    pub disconnected_at_ms: AtomicI64,
    pub dropped_output_frames: AtomicU64,
    #[allow(dead_code)]
    pub seq: AtomicU64,

    pub last_bus_ack_id: AtomicU64,
    pub bus_queue: Mutex<VecDeque<BusEnvelope>>,
    pub bus_queue_len: AtomicUsize,
    pub topic: ArcSwap<String>,

    pub ring_raw: Mutex<ByteRing<Bytes>>,
    pub ring_text: Mutex<ByteRing<String>>,
    pub screen_text: Mutex<String>,

    pub ws_in_tx: ArcSwapOption<mpsc::Sender<ServerToTerm>>,

    pub force_close: ArcSwapOption<Notify>,

    pub output_tx: broadcast::Sender<Bytes>,
}

impl PaneState {
    pub fn new(
        role: Role,
        label: String,
        cwd: String,
        cols: u16,
        rows: u16,
        reconnect_token: String,
    ) -> Arc<Self> {
        let now = now_millis();
        let (output_tx, _) = broadcast::channel(OUTPUT_BROADCAST_CAP);
        Arc::new(Self {
            pane_id: Uuid::now_v7(),
            role,
            reconnect_token,
            label,
            cwd,
            started_at_ms: now,
            cols: AtomicI64::new(cols as i64),
            rows: AtomicI64::new(rows as i64),
            ready: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            user_active_until_ms: AtomicI64::new(0),
            last_activity_at_ms: AtomicI64::new(now),
            last_term_to_server_at_ms: AtomicI64::new(now),
            disconnected_at_ms: AtomicI64::new(0),
            dropped_output_frames: AtomicU64::new(0),
            seq: AtomicU64::new(0),
            last_bus_ack_id: AtomicU64::new(0),
            bus_queue: Mutex::new(VecDeque::new()),
            bus_queue_len: AtomicUsize::new(0),
            topic: ArcSwap::from_pointee(String::new()),
            ring_raw: Mutex::new(ByteRing::new(RING_RAW_MAX_BYTES, RING_RAW_MAX_ITEMS)),
            ring_text: Mutex::new(ByteRing::new(RING_TEXT_MAX_BYTES, RING_TEXT_MAX_LINES)),
            screen_text: Mutex::new(String::new()),
            ws_in_tx: ArcSwapOption::from(None),
            force_close: ArcSwapOption::from(None),
            output_tx,
        })
    }

    pub fn is_user_active(&self) -> bool {
        let until = self.user_active_until_ms.load(Ordering::Relaxed);
        until > now_millis()
    }

    pub fn mark_user_active(&self) {
        self.user_active_until_ms
            .store(now_millis() + USER_ACTIVE_WINDOW_MS, Ordering::Relaxed);
        self.bump_activity();
    }

    pub fn bump_activity(&self) {
        self.last_activity_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    pub fn bump_term_to_server(&self) {
        self.last_term_to_server_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    pub fn open_ws_channel(&self) -> (mpsc::Receiver<ServerToTerm>, Arc<Notify>) {
        let (tx, rx) = mpsc::channel(WS_CHANNEL_BUFFER);
        self.ws_in_tx.store(Some(Arc::new(tx)));
        let notify = Arc::new(Notify::new());
        self.force_close.store(Some(notify.clone()));
        self.disconnected_at_ms.store(0, Ordering::Relaxed);
        self.last_term_to_server_at_ms
            .store(now_millis(), Ordering::Relaxed);
        (rx, notify)
    }

    pub fn mark_disconnected(&self) {
        self.ws_in_tx.store(None);
        self.force_close.store(None);
        self.disconnected_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    pub fn request_force_close(&self) {
        if let Some(n) = self.force_close.load_full() {
            n.notify_one();
        }
    }

    pub fn is_connected(&self) -> bool {
        self.ws_in_tx.load_full().is_some()
    }

    pub fn try_send(&self, msg: ServerToTerm) -> Result<(), &'static str> {
        let Some(tx) = self.ws_in_tx.load_full() else {
            return Err("disconnected");
        };
        let pre_send_silence_ms =
            now_millis().saturating_sub(self.last_term_to_server_at_ms.load(Ordering::Relaxed));
        if matches!(
            msg,
            ServerToTerm::Input { .. } | ServerToTerm::Control { .. }
        ) && pre_send_silence_ms > SILENT_PANE_WARN_MS
        {
            tracing::warn!(
                pane_id = %self.pane_id,
                silent_ms = pre_send_silence_ms,
                kind = match &msg {
                    ServerToTerm::Input { .. } => "input",
                    ServerToTerm::Control { .. } => "control",
                    _ => unreachable!(),
                },
                "broker→term send to a pane that hasn't sent any WS message in {}s; term-side may be wedged (restart this pane if input never appears)",
                pre_send_silence_ms / 1000
            );
        }
        match tx.try_send(msg) {
            Ok(()) => Ok(()),
            Err(_) => {
                tracing::error!(
                    pane_id = %self.pane_id,
                    "outbound channel full ({} buffered); force-closing WS so term can reconnect",
                    WS_CHANNEL_BUFFER
                );
                self.request_force_close();
                Err("channel-full")
            }
        }
    }
}

pub(crate) const SILENT_PANE_WARN_MS: i64 = 30_000;

pub(crate) const WEDGE_FORCE_CLOSE_MS: i64 = 90_000;

pub(crate) const WATCHDOG_INTERVAL_SECS: u64 = 15;

pub struct Registry {
    panes: DashMap<PaneId, Arc<PaneState>>,
}

impl Registry {
    pub fn new() -> Self {
        Self {
            panes: DashMap::new(),
        }
    }

    pub fn insert(&self, pane: Arc<PaneState>) {
        self.panes.insert(pane.pane_id, pane);
    }

    pub fn get(&self, id: &PaneId) -> Option<Arc<PaneState>> {
        self.panes.get(id).map(|r| r.clone())
    }

    pub fn find_by_reconnect_token(&self, token: &str) -> Option<Arc<PaneState>> {
        self.panes
            .iter()
            .find(|kv| kv.value().reconnect_token == token)
            .map(|kv| kv.value().clone())
    }

    #[allow(dead_code)]
    pub fn remove(&self, id: &PaneId) -> Option<Arc<PaneState>> {
        self.panes.remove(id).map(|(_, v)| v)
    }

    pub fn iter(&self) -> impl Iterator<Item = Arc<PaneState>> + '_ {
        self.panes.iter().map(|kv| kv.value().clone())
    }

    pub fn list_with_role(&self, role_filter: Option<Role>) -> Vec<Arc<PaneState>> {
        self.iter()
            .filter(|p| match role_filter {
                Some(r) => p.role == r,
                None => true,
            })
            .collect()
    }

    pub fn active_controller(&self) -> Option<Arc<PaneState>> {
        let mut controllers: Vec<_> = self.iter().filter(|p| p.role == Role::Controller).collect();
        controllers.sort_by(|a, b| {
            a.started_at_ms
                .cmp(&b.started_at_ms)
                .then_with(|| a.pane_id.cmp(&b.pane_id))
        });
        controllers.into_iter().next()
    }

    pub fn purge_stale(&self) -> usize {
        let now = now_millis();
        let mut purged = 0;
        let stale: Vec<PaneId> = self
            .iter()
            .filter(|p| {
                let dc = p.disconnected_at_ms.load(Ordering::Relaxed);
                dc > 0 && (now - dc) > PANE_PURGE_AFTER_DISCONNECT_MS
            })
            .map(|p| p.pane_id)
            .collect();
        for id in stale {
            self.panes.remove(&id);
            purged += 1;
        }
        purged
    }
}

pub fn check_send_guards(
    registry: &Registry,
    target: &PaneState,
    caller_pane_id: Option<PaneId>,
    allow_controller: bool,
) -> Result<(), GuardRejection> {
    if target.role == Role::Controller && !allow_controller {
        return Err(GuardRejection::Role {
            reason: "target-is-controller",
        });
    }
    if let Some(caller_id) = caller_pane_id {
        if let Some(caller) = registry.get(&caller_id) {
            if caller.role == Role::Controller {
                if let Some(active) = registry.active_controller() {
                    if active.pane_id != caller.pane_id {
                        return Err(GuardRejection::InactiveController {
                            active_pane_id: Some(active.pane_id.to_string()),
                        });
                    }
                }
            }
        }
    }
    if target.paused.load(Ordering::Relaxed) && !allow_controller {
        return Err(GuardRejection::Paused);
    }
    if target.is_user_active() {
        return Err(GuardRejection::UserActive {
            until_ms: target.user_active_until_ms.load(Ordering::Relaxed),
        });
    }
    if !target.ready.load(Ordering::Relaxed) {
        return Err(GuardRejection::NotReady);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_pane(role: Role, label: &str) -> Arc<PaneState> {
        PaneState::new(role, label.into(), "/tmp".into(), 80, 24, "token".into())
    }

    #[test]
    fn active_controller_is_oldest() {
        let r = Registry::new();
        let c1 = mk_pane(Role::Controller, "c1");
        std::thread::sleep(std::time::Duration::from_millis(20));
        let c2 = mk_pane(Role::Controller, "c2");
        r.insert(c1.clone());
        r.insert(c2.clone());
        let active = r.active_controller().unwrap();
        assert_eq!(active.label, "c1", "active should be the oldest controller");
        assert!(c1.started_at_ms < c2.started_at_ms);
    }

    #[test]
    fn guards_role_first() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        let c = mk_pane(Role::Controller, "c1");
        r.insert(w.clone());
        r.insert(c.clone());
        let res = check_send_guards(&r, &c, None, false);
        assert!(matches!(res, Err(GuardRejection::Role { .. })));
    }

    #[test]
    fn guards_allow_controller_bypasses_role_and_paused_not_useractive() {
        let r = Registry::new();
        let c = mk_pane(Role::Controller, "c1");
        r.insert(c.clone());
        assert!(
            matches!(
                check_send_guards(&r, &c, None, true),
                Err(GuardRejection::NotReady)
            ),
            "allow_controller must NOT bypass the readiness guard"
        );
        c.ready.store(true, Ordering::Relaxed);
        assert!(check_send_guards(&r, &c, None, true).is_ok());
        c.paused.store(true, Ordering::Relaxed);
        assert!(
            check_send_guards(&r, &c, None, true).is_ok(),
            "allow_controller must bypass the paused guard"
        );
        assert!(check_send_guards(&r, &c, None, false).is_err());
        c.paused.store(false, Ordering::Relaxed);
        c.mark_user_active();
        assert!(
            matches!(
                check_send_guards(&r, &c, None, true),
                Err(GuardRejection::UserActive { .. })
            ),
            "allow_controller must NOT bypass user_active"
        );
    }

    #[test]
    fn guards_paused_blocks_send() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        w.paused.store(true, Ordering::Relaxed);
        let res = check_send_guards(&r, &w, None, false);
        assert!(matches!(res, Err(GuardRejection::Paused)));
    }

    #[test]
    fn guards_user_active_blocks_send() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        w.mark_user_active();
        let res = check_send_guards(&r, &w, None, false);
        assert!(matches!(res, Err(GuardRejection::UserActive { .. })));
    }

    #[test]
    fn guards_not_ready_blocks_send() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        let res = check_send_guards(&r, &w, None, false);
        assert!(matches!(res, Err(GuardRejection::NotReady)));
    }

    #[test]
    fn guards_pass_when_clear() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        let res = check_send_guards(&r, &w, None, false);
        assert!(res.is_ok());
    }
}
