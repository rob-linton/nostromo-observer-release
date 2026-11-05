//! Pane registry. Owns the in-memory state for every active term pane.

use crate::bus::{BusEnvelope, BusEnvelopeSummary, PaneRosterSnapshot};
use crate::error::GuardRejection;
use crate::storage::ByteRing;
use crate::time_util::now_millis;

use arc_swap::{ArcSwap, ArcSwapOption};
use bytes::Bytes;
use dashmap::DashMap;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::sync::atomic::{AtomicBool, AtomicI64, AtomicU64, AtomicU8, AtomicUsize, Ordering};
use std::sync::Arc;
use tokio::sync::{broadcast, mpsc, Mutex, Notify};
use uuid::Uuid;

const RING_RAW_MAX_BYTES: usize = 1024 * 1024; // 1 MB raw bytes
const RING_RAW_MAX_ITEMS: usize = 8192;
const RING_TEXT_MAX_BYTES: usize = 1024 * 1024;
const RING_TEXT_MAX_LINES: usize = 5000;
const USER_ACTIVE_WINDOW_MS: i64 = 60_000;
/// H7 (S4.3): a human-origin console send takes a 60 s driver lease on a pane,
/// renewed by each keystroke while that console is armed. While it holds, other
/// consoles and the MCP controller are refused `console-active` (so `/tick` never
/// types over a live remote operator). It also auto-expires, so a dropped console
/// never holds a pane hostage even without an explicit release.
const CONSOLE_ACTIVE_WINDOW_MS: i64 = 60_000;
/// H7 (S4.3): for this long after the LAST human keystroke on a pane (local term
/// user OR a console human write), bus deliveries are made WITHOUT the 300 ms
/// auto-Enter — the dormant-buffer hazard window (a human may have a half-typed,
/// unsubmitted line that a stray Enter would submit). Distinct from, and longer
/// than, the 60 s driver lease.
const HUMAN_KEYSTROKE_NO_AUTOENTER_MS: i64 = 5 * 60 * 1000;
/// H7 (S4.3): a second `C-c` to any pty pane within this window is refused unless
/// `confirm_exit:true` — a double Ctrl-C at an idle prompt exits Claude Code.
const DOUBLE_CTRL_C_WINDOW_MS: i64 = 5_000;
const PANE_PURGE_AFTER_DISCONNECT_MS: i64 = 5 * 60 * 1000;
const WS_CHANNEL_BUFFER: usize = 1024;
/// Capacity of the per-pane raw-output broadcast channel. Each item is one
/// decoded pty Output chunk. Read-only observers (e.g. `nostromo-bridge`'s
/// remote viewer) subscribe via `GET /panes/:id/output`. A slow observer that
/// falls this far behind gets `RecvError::Lagged` and resyncs from a fresh
/// `ring_raw` snapshot — the publisher (the term ingest path) is NEVER blocked
/// or slowed, so this cannot affect the live fleet.
const OUTPUT_BROADCAST_CAP: usize = 1024;

#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq, Hash)]
#[serde(rename_all = "lowercase")]
pub enum Role {
    Worker,
    Controller,
}

impl Role {
    /// The FROZEN wire value (Flag Bridge wire freeze — MASTER_PLAN §3 decision 3,
    /// §7 "Wire freeze", DoD-1). This is the SINGLE place a `Role` becomes a string
    /// anywhere in the broker: `?role=`, `role_filter`, `layouts.json`, the audit
    /// JSONL `role` field, the bus roster snapshot and the guard/env values all key
    /// on these two byte strings. The Flag Bridge rename (XO / Crew / Flag Bridge)
    /// is DISPLAY-ONLY and must never reach here. Pinned by `role_wire_pin`, and
    /// `no_hand_rolled_role_strings` fails if a second mapper is ever hand-rolled.
    pub const fn wire(self) -> &'static str {
        match self {
            Role::Worker => "worker",
            Role::Controller => "controller",
        }
    }

    /// Parse the frozen wire value (the inverse of [`Role::wire`]). `None` for
    /// anything else — including the display words `XO` / `CREW`, which are never
    /// accepted on the wire.
    pub fn from_wire(s: &str) -> Option<Role> {
        match s {
            "worker" => Some(Role::Worker),
            "controller" => Some(Role::Controller),
            _ => None,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum ServerToTerm {
    Input {
        text: String,
        press_enter: bool,
    },
    Control {
        key: String,
    },
    /// Interrupt the CURRENT turn of a HEADLESS (stream-json) worker. The term
    /// writes `line` (an Agent SDK `control_request` with subtype `interrupt`)
    /// verbatim, newline-terminated, to claude's stdin and never signals the
    /// process: SIGINT makes `claude -p` exit (2026-11-05, six workers killed).
    /// Built by [`crate::headless::control_message`]; a term that predates this
    /// variant ignores the unknown type, so the interrupt is then a no-op, not a
    /// kill. `request_id` echoes in claude's `control_response`.
    HeadlessInterrupt {
        request_id: String,
        line: String,
    },
    Paused {
        paused: bool,
    },
    Notify {
        text: String,
    },
    Resize {
        cols: u16,
        rows: u16,
    },
    /// A coordination event from the broker-native bus. The term injects it
    /// into the pty as a `[bus]`-prefixed line and replies with `BusAck { id }`.
    BusEvent {
        id: u64,
        from: String,
        kind: String,
        payload: String,
    },
    /// Fleet-wide bus telemetry for the NOSTROMO-LINK sidebar — broadcast to
    /// every connected pane. `event` is `Some` for a newly-published event,
    /// `None` for a roster-only refresh (ack / sweeper / connect). The term
    /// renders it in the sidebar and **must not** inject it into the pty or ack
    /// it (it is display-only telemetry, not a coordination injection).
    GlobalBusFeed {
        event: Option<BusEnvelopeSummary>,
        roster: Vec<PaneRosterSnapshot>,
    },
    /// Per-account Max-plan usage snapshot for the controller's ACCOUNTS / USAGE
    /// panel. Broadcast fleet-wide but rendered only in the controller window.
    /// Display-only telemetry (like `GlobalBusFeed`) — the term must NOT inject
    /// it into the pty or ack it. `autoswap` mirrors the failover toggle so the
    /// sidebar can render AUTO/MANUAL correctly.
    UsageFeed {
        accounts: Vec<crate::usage::AccountUsage>,
        autoswap: bool,
    },
    /// Window-layout: ask this pane to report its current window geometry. The
    /// term replies `TermToServer::Geometry { req_id, .. }`. Display-only — the
    /// term must NOT inject this into the pty.
    QueryGeometry {
        req_id: u64,
    },
    /// Window-layout: move/resize this pane's window to the saved frame. The
    /// term resolves `display` against currently-connected displays (falling
    /// back to `abs_x/abs_y` clamped on-screen if it's gone) and sets its frame.
    ApplyGeometry {
        display: crate::layout::DisplayFingerprint,
        x_rel: i32,
        y_rel: i32,
        w: i32,
        h: i32,
        abs_x: i32,
        abs_y: i32,
    },
    /// B3: ask this pane's TERM to fork a NEW detached term seeded to boot
    /// straight into a `role` `TerminalScreen` in `cwd` with `label` — the
    /// broker's on-demand worker spawn. Sent to the resident controller term
    /// (the always-present launcher). NOT a pty injection: the term acts on it
    /// natively by forking a sibling process; the new term registers itself.
    Spawn {
        role: Role,
        cwd: String,
        label: String,
        /// B5: start the new worker with its window ordered out (hidden). The
        /// pty + WS come up normally; only the OS window is hidden. Default true
        /// for on-demand fleet spawns.
        #[serde(default)]
        hidden: bool,
        /// Phase C (2026-09-04): the controller's current model DISPLAY (e.g.
        /// "Opus 4.8"), extracted from the controller's status line at spawn so
        /// the new worker inherits it (`--model`, after the term resolves the
        /// display → arg). Empty = unknown → the worker uses the account default.
        #[serde(default)]
        model: String,
        /// The controller's current EFFORT level (e.g. "xhigh"), read from its
        /// screen at spawn so the new worker launches at it (`--effort`). Empty =
        /// unknown or not relayable (ultracode) → the worker term uses its own
        /// default (`OBSERVER_TERM_EFFORT`, default xhigh).
        #[serde(default)]
        effort: String,
    },
    /// B3: ask THIS pane's term to shut itself down (graceful close of its pty +
    /// window). Sent down the TARGET pane's OWN channel. NOT a pty injection —
    /// the term closes itself. (B4 checkpoints the work before issuing this.)
    Kill {},
    /// B5: hide or show THIS pane's OS window without touching its pty/WS. Sent
    /// down the target pane's own channel. Display-only, like ApplyGeometry —
    /// the term must NOT inject it into the pty.
    SetVisible {
        visible: bool,
    },
    /// Phase C (2026-09-04): change THIS worker's model LIVE to follow the
    /// controller's model when the operator changes it. Sent down the target
    /// worker's own channel. `model` is the controller's model DISPLAY (e.g.
    /// "Opus 4.8"); the worker term resolves it to a `/model` arg and applies it
    /// via a (free) `/model` turn. NOT a pty injection semantically — for a
    /// headless worker it's a stdin turn; for a pty worker the term injects the
    /// `/model` slash command. (Effort follows via [`ServerToTerm::SetEffort`].)
    SetModel {
        model: String,
    },
    /// Change THIS worker's reasoning effort LIVE to follow the controller's
    /// (operator directive 2026-09-24). Sent down the target worker's own
    /// channel by `effort_relay`. `effort` is a standard `--effort` level
    /// (low|medium|high|xhigh|max — never ultracode); the term applies it with a
    /// free `/effort <level>` turn (headless) or inject (pty).
    SetEffort {
        effort: String,
    },
}

pub type PaneId = Uuid;

/// `AtomicU8` encoding of a headless pane's turn-state (see
/// `PaneState::headless_state_cache`). Kept in one place so the roster's encode
/// and decode never drift.
pub const HEADLESS_STATE_STARTING: u8 = 0;
pub const HEADLESS_STATE_WORKING: u8 = 1;
pub const HEADLESS_STATE_IDLE: u8 = 2;
pub const HEADLESS_STATE_ERROR: u8 = 3;

/// Map the `nostromo_headless::headless_state` string to its `AtomicU8` code.
/// Anything unrecognised (including `"starting"`) maps to `starting` — a
/// pane whose state we can't yet read reads as warming up, never as idle/error.
pub fn encode_headless_state(s: &str) -> u8 {
    match s {
        "working" => HEADLESS_STATE_WORKING,
        "idle" => HEADLESS_STATE_IDLE,
        "error" => HEADLESS_STATE_ERROR,
        _ => HEADLESS_STATE_STARTING,
    }
}

/// Inverse of [`encode_headless_state`] — decode the cached `AtomicU8` back to
/// the canonical state string the roster JSON carries.
pub fn decode_headless_state(v: u8) -> &'static str {
    match v {
        HEADLESS_STATE_WORKING => "working",
        HEADLESS_STATE_IDLE => "idle",
        HEADLESS_STATE_ERROR => "error",
        _ => "starting",
    }
}

/// Per-pane state. Wrapped in `Arc<PaneState>` and stored in the registry.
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
    /// B5: whether this pane's OS window is currently shown. The TERM is the
    /// source of truth — it reports `TermToServer::Visibility` on launch-hide
    /// and whenever it hides/shows. Defaults visible.
    pub visible: AtomicBool,
    /// C2b (Model A): this worker runs headless (stream-json) — its shipped
    /// output is NDJSON events, not pty screen bytes, so `read_screen` renders a
    /// transcript from `ring_raw` instead of `screen_text`. Set at register.
    pub headless: AtomicBool,
    /// Sync-readable cache of this pane's latest headless turn-state
    /// (`nostromo_headless::headless_state`: starting/working/idle/error),
    /// encoded via [`encode_headless_state`]. The truth is derived ASYNC from the
    /// NDJSON `ring_raw`, so it can't be read from `bus::build_roster` (which MUST
    /// stay synchronous + lock-free — the reentrant-`Mutex` deadlock note). The
    /// 3 s bus-sweep tick in `main.rs` refreshes this atomic for every headless
    /// pane; `build_roster` reads it lock-free. `0` (= "starting") until the first
    /// refresh. Meaningless for non-headless (pty/controller) panes.
    pub headless_state_cache: AtomicU8,
    pub user_active_until_ms: AtomicI64,
    /// H7 (S4.3): the driver lease. A human-origin console send sets
    /// `console_active_until_ms = now + 60 s` and records the holder's
    /// `client_id` in `console_active_client`; the holder renews per keystroke,
    /// every other caller is refused `console-active`. Released on lease lapse,
    /// or explicitly on disarm/target-switch/socket-close via the console-lease
    /// route. `0` / `None` = no live lease.
    pub console_active_until_ms: AtomicI64,
    pub console_active_client: ArcSwapOption<String>,
    /// H7 (S4.3): epoch ms of the last HUMAN keystroke on this pane (local term
    /// user OR console human write) — drives the 5 min no-auto-Enter window.
    pub last_human_keystroke_at_ms: AtomicI64,
    /// H7 (S4.3): epoch ms of the last `C-c` sent to this pane — drives the
    /// double-Ctrl-C guard. `0` = none yet.
    pub last_ctrl_c_at_ms: AtomicI64,

    pub last_activity_at_ms: AtomicI64,
    /// Last time the broker received ANY message from the term over the
    /// WS. Distinct from `last_activity_at_ms` because that field is bumped
    /// by outbound sends too (see routes.rs after try_send), so it can't tell
    /// us whether the term is actually still alive on the other end.
    /// Used by `try_send` to flag the "WS connected but term not consuming"
    /// failure mode where the Flutter app's inbound handler has wedged.
    pub last_term_to_server_at_ms: AtomicI64,
    /// 0 = connected, otherwise epoch ms when WS dropped.
    pub disconnected_at_ms: AtomicI64,
    /// Set by `stop_worker` once its `Kill` is queued. A stopped pane's term is
    /// gone for good, so when its WS drops the pane is removed at once
    /// ([`Registry::retire_if_stopped`]) instead of lingering as a
    /// `connected:false` ghost beside its respawn for the 5 min reconnect window.
    pub stop_requested: AtomicBool,
    pub dropped_output_frames: AtomicU64,
    /// Reserved for ordering output frames; not used yet by any consumer.
    #[allow(dead_code)]
    pub seq: AtomicU64,

    /// Highest bus-event `id` this pane has acked. 0 = none yet. Used to dedup
    /// queue flushes so a reconnect never redelivers an already-handled event.
    pub last_bus_ack_id: AtomicU64,
    /// Per-pane undelivered bus events: pushed when delivery is blocked
    /// (disconnected or guard-rejected), drained by the sweeper once the pane
    /// clears. Bounded by `bus::BUS_QUEUE_MAX` + TTL.
    pub bus_queue: Mutex<VecDeque<BusEnvelope>>,
    /// Lock-free mirror of `bus_queue.len()`, kept in sync at every queue
    /// mutation (under the queue lock). Lets `bus::build_roster` report queue
    /// depth WITHOUT locking `bus_queue` — which is what keeps roster-building
    /// synchronous and free of the reentrant-lock deadlock (see `bus.rs`).
    pub bus_queue_len: AtomicUsize,
    /// The orchestrator's clean-English description of what this pane is working
    /// on, set via the `set_pane_topic` MCP tool and surfaced in the roster for
    /// the activity banner. `ArcSwap` so reads are lock-free.
    pub topic: ArcSwap<String>,

    pub ring_raw: Mutex<ByteRing<Bytes>>,
    pub ring_text: Mutex<ByteRing<String>>,
    pub screen_text: Mutex<String>,

    /// Channel for messages broker -> term. The WS handler owns the receiver.
    /// Wrapped in ArcSwapOption so reconnection can swap in a fresh sender.
    pub ws_in_tx: ArcSwapOption<mpsc::Sender<ServerToTerm>>,

    /// Fired by either the wedge-watchdog or `try_send`-on-channel-full to
    /// signal the `run_socket` main loop that it should drop the WS and let
    /// the term reconnect. Installed by `open_ws_channel` and cleared by
    /// `mark_disconnected`. Wrapped in ArcSwapOption so a reconnect can
    /// install a fresh Notify without racing the old one.
    pub force_close: ArcSwapOption<Notify>,

    /// Read-only fan-out of raw pty Output chunks. The term-ingest path
    /// (`ws.rs::handle_term_message`) publishes every decoded Output chunk here
    /// IN ADDITION to pushing it onto `ring_raw`. Any number of observers can
    /// `subscribe()` and stream the live coloured bytes via `GET
    /// /panes/:id/output` WITHOUT touching `ws_in_tx` — so the remote viewer
    /// can mirror the exact screen (full ANSI/colour) while the one true term
    /// connection, keystroke injection, and the bus are completely unaffected.
    /// `send` never blocks; with no subscribers it's a cheap no-op.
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
        // Receiver dropped immediately; observers create their own via
        // `subscribe()`. The sender is retained so it's always live.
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
            visible: AtomicBool::new(true),
            headless: AtomicBool::new(false),
            headless_state_cache: AtomicU8::new(HEADLESS_STATE_STARTING),
            user_active_until_ms: AtomicI64::new(0),
            console_active_until_ms: AtomicI64::new(0),
            console_active_client: ArcSwapOption::from(None),
            last_human_keystroke_at_ms: AtomicI64::new(0),
            last_ctrl_c_at_ms: AtomicI64::new(0),
            last_activity_at_ms: AtomicI64::new(now),
            last_term_to_server_at_ms: AtomicI64::new(now),
            disconnected_at_ms: AtomicI64::new(0),
            stop_requested: AtomicBool::new(false),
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

    /// Cache the latest headless turn-state string (async-derived by the sweep
    /// tick) into the sync-readable atomic. See `headless_state_cache`.
    pub fn store_headless_state(&self, s: &str) {
        self.headless_state_cache
            .store(encode_headless_state(s), Ordering::Relaxed);
    }

    /// Read the cached headless turn-state, lock-free — safe to call from the
    /// synchronous `bus::build_roster`. Returns `"starting"` until the first
    /// refresh (and for a pane that has emitted no events yet).
    pub fn headless_state_cached(&self) -> &'static str {
        decode_headless_state(self.headless_state_cache.load(Ordering::Relaxed))
    }

    pub fn mark_user_active(&self) {
        self.user_active_until_ms
            .store(now_millis() + USER_ACTIVE_WINDOW_MS, Ordering::Relaxed);
        // A local-terminal user keystroke is a human keystroke — it opens the
        // 5 min no-auto-Enter window too (H7).
        self.mark_human_keystroke();
        self.bump_activity();
    }

    // ---- H7 (S4.3): console driver lease + human-keystroke window + double-C-c

    /// True while a console holds a live driver lease on this pane.
    pub fn is_console_active(&self) -> bool {
        self.console_active_until_ms.load(Ordering::Relaxed) > now_millis()
    }

    /// The live lease as `(until_ms, client_id)`, or `None` if none / lapsed.
    pub fn console_lease(&self) -> Option<(i64, String)> {
        let until = self.console_active_until_ms.load(Ordering::Relaxed);
        if until <= now_millis() {
            return None;
        }
        self.console_active_client
            .load_full()
            .map(|c| (until, (*c).clone()))
    }

    /// Take/renew the 60 s driver lease for `client_id` (a human console write).
    pub fn mark_console_active(&self, client_id: &str) {
        self.console_active_client
            .store(Some(Arc::new(client_id.to_string())));
        self.console_active_until_ms
            .store(now_millis() + CONSOLE_ACTIVE_WINDOW_MS, Ordering::Relaxed);
    }

    /// Explicitly release the lease (disarm / target switch / socket close).
    /// Only the current holder may release it; returns whether it was released.
    pub fn release_console_lease(&self, client_id: &str) -> bool {
        match self.console_lease() {
            Some((_, holder)) if holder == client_id => {
                self.console_active_until_ms.store(0, Ordering::Relaxed);
                self.console_active_client.store(None);
                true
            }
            _ => false,
        }
    }

    /// Record a human keystroke on this pane (local term user OR console write).
    pub fn mark_human_keystroke(&self) {
        self.last_human_keystroke_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    /// True inside the 5 min no-auto-Enter window after the last human keystroke.
    pub fn in_human_keystroke_window(&self) -> bool {
        let last = self.last_human_keystroke_at_ms.load(Ordering::Relaxed);
        last > 0 && now_millis().saturating_sub(last) < HUMAN_KEYSTROKE_NO_AUTOENTER_MS
    }

    /// True if a `C-c` was sent to this pane within the last 5 s (a *second*
    /// C-c that would exit Claude Code). Does not mutate state.
    pub fn is_recent_ctrl_c(&self) -> bool {
        let last = self.last_ctrl_c_at_ms.load(Ordering::Relaxed);
        last > 0 && now_millis().saturating_sub(last) < DOUBLE_CTRL_C_WINDOW_MS
    }

    /// Record that a `C-c` was just sent to this pane.
    pub fn mark_ctrl_c(&self) {
        self.last_ctrl_c_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    pub fn bump_activity(&self) {
        self.last_activity_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    /// Called from the WS receive path (`ws.rs::handle_term_message`) on
    /// every message the term sends us. Separate from `bump_activity` so
    /// `try_send` can detect a one-way-flow wedge (broker sending, term not
    /// responding with anything — neither output nor user-input markers).
    pub fn bump_term_to_server(&self) {
        self.last_term_to_server_at_ms
            .store(now_millis(), Ordering::Relaxed);
    }

    /// New WS channel; returns the receiver for the handler. Also installs
    /// a fresh `force_close` Notify on the pane so the watchdog and
    /// channel-full path can signal this WS connection specifically.
    pub fn open_ws_channel(&self) -> (mpsc::Receiver<ServerToTerm>, Arc<Notify>) {
        let (tx, rx) = mpsc::channel(WS_CHANNEL_BUFFER);
        self.ws_in_tx.store(Some(Arc::new(tx)));
        let notify = Arc::new(Notify::new());
        self.force_close.store(Some(notify.clone()));
        self.disconnected_at_ms.store(0, Ordering::Relaxed);
        // Reset the term-to-server timer so a freshly reconnected pane gets
        // the full grace period before the watchdog even considers it stale.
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

    /// Signal the WS handler to drop the connection at the next select tick.
    /// Idempotent and safe to call from any task. If no WS is open, no-op.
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
        // Diagnostic: if we're about to push an Input or Control to a pane
        // that's been silent on its inbound WS for a long time, that's the
        // signature of a wedged Flutter receive/pty-write path — WS is open
        // (TCP) but the term isn't actually consuming. Audit log shows the
        // send "succeeded" while in practice no bytes reach the pty. Naturally
        // rate-limited by the orchestrator's tick cadence (~2 min), so no
        // explicit debounce.
        let pre_send_silence_ms =
            now_millis().saturating_sub(self.last_term_to_server_at_ms.load(Ordering::Relaxed));
        if matches!(
            msg,
            ServerToTerm::Input { .. }
                | ServerToTerm::Control { .. }
                | ServerToTerm::HeadlessInterrupt { .. }
        ) && pre_send_silence_ms > SILENT_PANE_WARN_MS
        {
            tracing::warn!(
                pane_id = %self.pane_id,
                silent_ms = pre_send_silence_ms,
                kind = match &msg {
                    ServerToTerm::Input { .. } => "input",
                    ServerToTerm::Control { .. } => "control",
                    ServerToTerm::HeadlessInterrupt { .. } => "headless_interrupt",
                    _ => unreachable!(),
                },
                "broker→term send to a pane that hasn't sent any WS message in {}s; term-side may be wedged (restart this pane if input never appears)",
                pre_send_silence_ms / 1000
            );
        }
        match tx.try_send(msg) {
            Ok(()) => Ok(()),
            Err(_) => {
                // Channel-full means the term has been wedged long enough
                // that 1024 outbound messages have piled up unread. That's
                // definitive — request a force-close so the WS layer drops
                // the connection and the term (if its Dart isolate is still
                // alive enough to notice) can reconnect.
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

/// Threshold for the wedged-term diagnostic in `try_send`. Picked at 30s
/// because Claude redraws its status line ~constantly, so an idle pty still
/// produces continuous Output frames — any silence longer than this on a
/// connected pane is suspicious.
pub(crate) const SILENT_PANE_WARN_MS: i64 = 30_000;

/// Threshold at which the watchdog stops warning and force-closes the WS,
/// letting the term reconnect from scratch. Greater than `SILENT_PANE_WARN_MS`
/// so the warn fires first as an early-detection signal; if silence persists
/// past this, the broker assumes the Dart isolate is wedged and recovers.
pub(crate) const WEDGE_FORCE_CLOSE_MS: i64 = 90_000;

/// How often the watchdog wakes to evaluate per-pane silence. Cheap (one
/// atomic load + one branch per pane per interval); 15s gives at most a
/// ~15s detection latency past `WEDGE_FORCE_CLOSE_MS`.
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

    /// Remove one pane. Used by [`Self::retire_if_stopped`]; idle disconnects
    /// still age out through `purge_stale`.
    pub fn remove(&self, id: &PaneId) -> Option<Arc<PaneState>> {
        self.panes.remove(id).map(|(_, v)| v)
    }

    /// Called when a pane's WS drops. A pane `stop_worker` killed will never
    /// reconnect, so drop it now rather than keep it as a `connected:false`
    /// ghost (2026-11-05: six stopped workers sat beside their respawns for the
    /// whole 5 min reconnect window). Any other disconnect keeps the window, so
    /// a term that reconnects with its token resumes. Returns whether removed.
    pub fn retire_if_stopped(&self, pane: &PaneState) -> bool {
        if pane.stop_requested.load(Ordering::Relaxed) && !pane.is_connected() {
            return self.remove(&pane.pane_id).is_some();
        }
        false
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

    /// The active controller is the CONNECTED role=controller pane that
    /// registered first. Primary sort: connected before disconnected, then
    /// `started_at_ms`. Tiebreak: pane_id (UUIDv7, which is itself monotonic
    /// at micros), so two controllers registered in the same millisecond still
    /// produce a deterministic winner.
    ///
    /// Connected-first matters after a controller term restarts while the
    /// broker stays up: the dead controller stays registered (disconnected)
    /// until the 5-min purge, and while it sorted first every caller routed
    /// to it — `spawn_worker` failed with "spawn: disconnected" and the live
    /// controller's own sends were refused as `inactive-controller`. When no
    /// controller is connected the oldest still wins, so behaviour with a
    /// single controller, or during a full outage, is unchanged.
    pub fn active_controller(&self) -> Option<Arc<PaneState>> {
        let mut controllers: Vec<_> = self.iter().filter(|p| p.role == Role::Controller).collect();
        controllers.sort_by(|a, b| {
            b.is_connected()
                .cmp(&a.is_connected())
                .then_with(|| a.started_at_ms.cmp(&b.started_at_ms))
                .then_with(|| a.pane_id.cmp(&b.pane_id))
        });
        controllers.into_iter().next()
    }

    /// Purge panes that have been disconnected longer than the reconnect window.
    /// Returns the count of purged panes.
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

/// Server-side guard checks. Returns `Ok(())` if all clear, else the most
/// specific rejection per plan precedence.
///
/// `caller_pane_id` identifies the calling pane if known (used for the
/// inactive-controller check). For raw HTTP without a known caller, pass `None`
/// — this skips the inactive-controller check.
pub fn check_send_guards(
    registry: &Registry,
    target: &PaneState,
    caller_pane_id: Option<PaneId>,
    allow_controller: bool,
    caller_console_client: Option<&str>,
) -> Result<(), GuardRejection> {
    // 1. role — the orchestration loop (MCP send_input/send_control) and bus
    // delivery must NEVER inject into a controller, so refusing role=Controller is
    // the default. `allow_controller` is an explicit opt-in wired ONLY to the
    // raw-HTTP /panes/:id/input + /control endpoints, for an operator/watchdog
    // answering a controller's AskUserQuestion picker.
    if target.role == Role::Controller && !allow_controller {
        return Err(GuardRejection::Role {
            reason: "target-is-controller",
        });
    }
    // 2. inactive-controller (only if caller is identifiably a controller)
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
    // 3. paused — also bypassed by `allow_controller`. A controller pane is
    // routinely left paused (the operator's "orchestrator, don't manage this
    // pane" signal aimed at the /tick loop), so refusing on paused would make the
    // picker-answer path dead-on-arrival. The operator/watchdog opt-in overrides
    // it. `user_active` below is NOT bypassed — that is the real "a human has the
    // keyboard right now" guard, so the watchdog still steps aside if the operator
    // is actively answering the picker themselves.
    if target.paused.load(Ordering::Relaxed) && !allow_controller {
        return Err(GuardRejection::Paused);
    }
    // 4. user-active (always enforced — never type over a live human)
    if target.is_user_active() {
        return Err(GuardRejection::UserActive {
            until_ms: target.user_active_until_ms.load(Ordering::Relaxed),
        });
    }
    // 5. console-active (H7/S4.3) — a remote console holds a 60 s driver lease.
    // The lease HOLDER renews (its own keystrokes pass); every other caller —
    // another console, and the MCP controller (which carries no console client
    // id, so `caller_console_client == None`) — is refused, so `/tick` never
    // types over a live console operator. `allow_controller` does NOT bypass
    // this (same as `user_active`: it's a real human at a keyboard).
    if let Some((until_ms, holder)) = target.console_lease() {
        let is_holder = caller_console_client == Some(holder.as_str());
        if !is_holder {
            return Err(GuardRejection::ConsoleActive {
                until_ms,
                client: Some(holder),
            });
        }
    }
    // 6. ready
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

    // 2026-11-05: six panes stop_worker killed stayed listed as connected:false
    // ghosts beside their respawns. A stopped pane goes on disconnect; any other
    // disconnect keeps the reconnect window.
    #[test]
    fn a_stopped_pane_is_removed_on_disconnect_and_others_wait_for_reconnect() {
        let r = Registry::new();
        let stopped = mk_pane(Role::Worker, "stopped");
        let dropped = mk_pane(Role::Worker, "dropped");
        r.insert(stopped.clone());
        r.insert(dropped.clone());
        let (_rx1, _n1) = stopped.open_ws_channel();
        let (_rx2, _n2) = dropped.open_ws_channel();

        stopped.stop_requested.store(true, Ordering::Relaxed);
        // Still connected (the term has not closed yet): not removed.
        assert!(!r.retire_if_stopped(&stopped));
        assert!(r.get(&stopped.pane_id).is_some());

        stopped.mark_disconnected();
        dropped.mark_disconnected();
        assert!(r.retire_if_stopped(&stopped));
        assert!(!r.retire_if_stopped(&dropped));
        assert!(r.get(&stopped.pane_id).is_none(), "stopped pane gone");
        assert!(
            r.get(&dropped.pane_id).is_some(),
            "plain disconnect keeps its window"
        );
        assert!(!r.retire_if_stopped(&stopped), "idempotent");
    }

    #[test]
    fn active_controller_is_oldest() {
        let r = Registry::new();
        let c1 = mk_pane(Role::Controller, "c1");
        std::thread::sleep(std::time::Duration::from_millis(20));
        let c2 = mk_pane(Role::Controller, "c2");
        // c2 is newer by ms; c1 should win.
        r.insert(c1.clone());
        r.insert(c2.clone());
        let active = r.active_controller().unwrap();
        assert_eq!(active.label, "c1", "active should be the oldest controller");
        assert!(c1.started_at_ms < c2.started_at_ms);
    }

    #[test]
    fn active_controller_prefers_a_connected_controller_over_an_older_dead_one() {
        let r = Registry::new();
        let dead = mk_pane(Role::Controller, "dead");
        std::thread::sleep(std::time::Duration::from_millis(20));
        let live = mk_pane(Role::Controller, "live");
        r.insert(dead.clone());
        r.insert(live.clone());
        assert!(dead.started_at_ms < live.started_at_ms);

        // Neither connected: the oldest wins (unchanged fallback).
        assert_eq!(r.active_controller().unwrap().label, "dead");

        // Only the newer one connected: it wins, so spawns and sends route
        // to a term that can actually receive them.
        let (_live_rx, _) = live.open_ws_channel();
        assert!(live.is_connected() && !dead.is_connected());
        assert_eq!(r.active_controller().unwrap().label, "live");
        assert!(r
            .active_controller()
            .unwrap()
            .try_send(ServerToTerm::Paused { paused: false })
            .is_ok());

        // The live controller is not refused as inactive-controller.
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        let res = check_send_guards(&r, &w, Some(live.pane_id), false, None);
        assert!(
            !matches!(res, Err(GuardRejection::InactiveController { .. })),
            "the connected controller must not be refused as inactive: {res:?}"
        );

        // Both connected: the oldest wins again.
        let (_dead_rx, _) = dead.open_ws_channel();
        assert_eq!(r.active_controller().unwrap().label, "dead");
    }

    #[test]
    fn guards_role_first() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        let c = mk_pane(Role::Controller, "c1");
        r.insert(w.clone());
        r.insert(c.clone());
        // send_input target=controller -> role rejection
        let res = check_send_guards(&r, &c, None, false, None);
        assert!(matches!(res, Err(GuardRejection::Role { .. })));
    }

    #[test]
    fn guards_allow_controller_bypasses_role_and_paused_not_useractive() {
        let r = Registry::new();
        let c = mk_pane(Role::Controller, "c1");
        r.insert(c.clone());
        // allow_controller bypasses role — but readiness still applies
        // (ready=false by default), so it must NOT pass yet.
        assert!(
            matches!(
                check_send_guards(&r, &c, None, true, None),
                Err(GuardRejection::NotReady)
            ),
            "allow_controller must NOT bypass the readiness guard"
        );
        c.ready.store(true, Ordering::Relaxed);
        // ready + not paused + not user-active -> passes through to the controller.
        assert!(check_send_guards(&r, &c, None, true, None).is_ok());
        // paused IS bypassed by allow_controller (a controller is routinely paused).
        c.paused.store(true, Ordering::Relaxed);
        assert!(
            check_send_guards(&r, &c, None, true, None).is_ok(),
            "allow_controller must bypass the paused guard"
        );
        // ...but without the flag, the controller is still refused (role fires first).
        assert!(check_send_guards(&r, &c, None, false, None).is_err());
        c.paused.store(false, Ordering::Relaxed);
        // user_active is NEVER bypassed — never type over a live human.
        c.mark_user_active();
        assert!(
            matches!(
                check_send_guards(&r, &c, None, true, None),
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
        let res = check_send_guards(&r, &w, None, false, None);
        assert!(matches!(res, Err(GuardRejection::Paused)));
    }

    #[test]
    fn guards_user_active_blocks_send() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        w.mark_user_active();
        let res = check_send_guards(&r, &w, None, false, None);
        assert!(matches!(res, Err(GuardRejection::UserActive { .. })));
    }

    #[test]
    fn guards_not_ready_blocks_send() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        // ready=false by default
        let res = check_send_guards(&r, &w, None, false, None);
        assert!(matches!(res, Err(GuardRejection::NotReady)));
    }

    #[test]
    fn guards_pass_when_clear() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        let res = check_send_guards(&r, &w, None, false, None);
        assert!(res.is_ok());
    }

    // ---- H7 (S4.3): console driver lease + guard both-halves ----

    #[test]
    fn console_lease_blocks_other_callers_but_holder_renews() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        // A human console write took the lease.
        w.mark_console_active("console-A");
        assert!(w.is_console_active());
        assert_eq!(w.console_lease().map(|(_, c)| c), Some("console-A".to_string()));
        // (deny) another console is refused console-active…
        assert!(matches!(
            check_send_guards(&r, &w, None, false, Some("console-B")),
            Err(GuardRejection::ConsoleActive { .. })
        ));
        // …and the MCP controller (no console client) is refused too — this is
        // the guard that stops /tick typing over a live console operator.
        assert!(matches!(
            check_send_guards(&r, &w, None, false, None),
            Err(GuardRejection::ConsoleActive { .. })
        ));
        // allow_controller does NOT bypass it (a real human at a keyboard).
        assert!(matches!(
            check_send_guards(&r, &w, None, true, None),
            Err(GuardRejection::ConsoleActive { .. })
        ));
        // (preserve) the lease HOLDER passes and renews.
        assert!(check_send_guards(&r, &w, None, false, Some("console-A")).is_ok());
    }

    #[test]
    fn normal_worker_write_does_not_mark_console_active() {
        // A worker pane with no console write must NOT be console-active — a
        // send with no console origin (the orchestrator / an agent) passes and
        // never falsely trips the console guard.
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        assert!(!w.is_console_active());
        assert!(w.console_lease().is_none());
        assert!(check_send_guards(&r, &w, None, false, None).is_ok());
        // An agent-origin path never calls mark_console_active, so it stays clear
        // even after a send.
        w.bump_activity();
        assert!(!w.is_console_active());
    }

    #[test]
    fn console_lease_expires_and_frees_the_pane() {
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        w.mark_console_active("console-A");
        // Force the lease into the past (simulate 60 s elapsed with no renewal).
        w.console_active_until_ms
            .store(now_millis() - 1, Ordering::Relaxed);
        assert!(!w.is_console_active(), "a lapsed lease must not hold the pane");
        assert!(w.console_lease().is_none());
        // A dropped console never holds a pane hostage — the guard is clear.
        assert!(check_send_guards(&r, &w, None, false, None).is_ok());
    }

    #[test]
    fn console_release_only_by_holder() {
        let w = mk_pane(Role::Worker, "w1");
        w.mark_console_active("console-A");
        assert!(!w.release_console_lease("console-B"), "non-holder cannot release");
        assert!(w.is_console_active());
        assert!(w.release_console_lease("console-A"), "holder releases");
        assert!(!w.is_console_active());
    }

    #[test]
    fn guard_precedence_user_active_beats_console_active() {
        // user_active is checked before console_active; a lease held by someone
        // else must not mask the more-specific "a local human is at THIS keyboard".
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        w.ready.store(true, Ordering::Relaxed);
        w.mark_console_active("console-A");
        w.mark_user_active();
        assert!(matches!(
            check_send_guards(&r, &w, None, false, None),
            Err(GuardRejection::UserActive { .. })
        ));
    }

    #[test]
    fn guard_console_active_beats_not_ready() {
        // console_active is checked before ready, so a live console lease on a
        // not-yet-ready pane still reports console-active (the actionable reason).
        let r = Registry::new();
        let w = mk_pane(Role::Worker, "w1");
        r.insert(w.clone());
        // ready=false by default.
        w.mark_console_active("console-A");
        assert!(matches!(
            check_send_guards(&r, &w, None, false, None),
            Err(GuardRejection::ConsoleActive { .. })
        ));
    }

    #[test]
    fn double_ctrl_c_window_and_human_keystroke_window() {
        let w = mk_pane(Role::Worker, "w1");
        // Double-C-c: none yet, then a fresh one is "recent".
        assert!(!w.is_recent_ctrl_c());
        w.mark_ctrl_c();
        assert!(w.is_recent_ctrl_c(), "a C-c just sent is recent (2nd would exit)");
        // Age it past the 5 s window → no longer recent (a later single C-c is fine).
        w.last_ctrl_c_at_ms
            .store(now_millis() - (DOUBLE_CTRL_C_WINDOW_MS + 1), Ordering::Relaxed);
        assert!(!w.is_recent_ctrl_c());

        // Human-keystroke (no-auto-Enter) window.
        assert!(!w.in_human_keystroke_window(), "no keystroke yet");
        w.mark_human_keystroke();
        assert!(w.in_human_keystroke_window());
        w.last_human_keystroke_at_ms
            .store(now_millis() - (HUMAN_KEYSTROKE_NO_AUTOENTER_MS + 1), Ordering::Relaxed);
        assert!(!w.in_human_keystroke_window(), "window closes after 5 min");
        // A local-terminal user keystroke also opens the window (H7).
        w.mark_user_active();
        assert!(w.in_human_keystroke_window());
    }

    /// Wire freeze (Flag Bridge — MASTER_PLAN §3 decision 3 and §7 "Wire freeze"):
    /// the serialized `Role` values MUST stay `"controller"` / `"worker"`. The
    /// Flag Bridge rename (XO / Crew / Flag Bridge / …) is DISPLAY-only; if this
    /// test breaks, a display rename has leaked into the wire value. This pin
    /// guards serde, `?role=`, `role_filter`, `allow_controller`, guard reason
    /// strings, env values, `layouts.json`, and the audit/bus JSONL, all of which
    /// key on these two strings. The Dart half lives in `term/test/role_wire_test.dart`.
    #[test]
    fn role_wire_pin() {
        let cases = [
            (Role::Controller, "controller", "\"controller\""),
            (Role::Worker, "worker", "\"worker\""),
        ];
        let mut checked = 0;
        for (role, wire, json) in cases {
            // (a) serde — `layouts.json`, the WS frames, every typed body.
            assert_eq!(
                serde_json::to_string(&role).unwrap(),
                json,
                "Role serde value must stay frozen"
            );
            let back: Role = serde_json::from_str(json).unwrap();
            assert_eq!(back, role, "Role must round-trip from its frozen wire value");
            // (b) `Role::wire` — the ONE mapper behind `?role=`, `role_filter`, the
            // audit JSONL `role` field and the bus roster snapshot. Pinned to the
            // literal AND to serde, so renaming either one alone still trips.
            assert_eq!(role.wire(), wire, "Role::wire must stay frozen");
            assert_eq!(
                serde_json::to_string(&role).unwrap(),
                format!("\"{}\"", role.wire()),
                "serde and Role::wire must agree — one of them was renamed"
            );
            // (c) the parse side.
            assert_eq!(
                Role::from_wire(wire),
                Some(role),
                "Role::from_wire must accept its own frozen value"
            );
            checked += 1;
        }
        assert_eq!(checked, 2, "non-vacuity: both Role variants must be checked");

        // The DISPLAY names (Flag Bridge rename) must never parse as a wire value —
        // if one ever does, a display string has leaked into a wire position.
        let display_and_junk = [
            "XO",
            "xo",
            "CREW",
            "crew",
            "Crew",
            "Worker",
            "Controller",
            "WORKER",
            "CONTROLLER",
            "all",
            "",
        ];
        let mut rejected = 0;
        for s in display_and_junk {
            assert_eq!(
                Role::from_wire(s),
                None,
                "{s:?} must NOT parse as a role wire value"
            );
            rejected += 1;
        }
        assert_eq!(
            rejected, 11,
            "non-vacuity: every display/junk case was checked"
        );
    }

    /// Wire-freeze tripwire, second half: `Role::wire` must remain the ONLY place a
    /// `Role` is turned into a string. A future rename that hand-rolls a fresh
    /// `Role::Controller => "…"` mapper somewhere else would slip past `role_wire_pin`
    /// entirely (that is exactly how the audit-JSONL, bus-roster and `?role=` surfaces
    /// were left unpinned before DoD-1). This scans the crate's own source for such a
    /// mapper and fails if one reappears outside this file.
    #[test]
    fn no_hand_rolled_role_strings() {
        // Cargo runs tests with CWD = the crate root, so `src` resolves.
        let dir = std::path::Path::new("src");
        let mut scanned = 0usize;
        let mut offenders: Vec<String> = Vec::new();
        let mut here = 0usize;
        for entry in std::fs::read_dir(dir).expect("broker/src must be readable") {
            let path = entry.expect("dir entry").path();
            if path.extension().and_then(|e| e.to_str()) != Some("rs") {
                continue;
            }
            let text = std::fs::read_to_string(&path).expect("source file");
            scanned += 1;
            let name = path.file_name().unwrap().to_string_lossy().to_string();
            for (i, line) in text.lines().enumerate() {
                let t = line.trim_start();
                if t.starts_with("//") {
                    continue; // prose, not code
                }
                // `Role::Worker => "worker"` — an arm mapping a variant to a string.
                let is_map = (t.starts_with("Role::Worker") || t.starts_with("Role::Controller"))
                    && t.contains("=>")
                    && t.split_once("=>").is_some_and(|(_, rhs)| rhs.contains('"'));
                if !is_map {
                    continue;
                }
                if name == "registry.rs" {
                    here += 1;
                } else {
                    offenders.push(format!("{name}:{}: {t}", i + 1));
                }
            }
        }
        assert!(
            scanned >= 10,
            "non-vacuity: the scan must see the crate ({scanned} files)"
        );
        assert_eq!(
            here, 2,
            "non-vacuity: the canonical `Role::wire` mapper (2 arms) must be what the scan finds here"
        );
        assert!(
            offenders.is_empty(),
            "a Role→string mapper was hand-rolled outside `Role::wire`; route it through \
             `Role::wire()` so the DoD-1 wire freeze keeps covering it:\n{}",
            offenders.join("\n")
        );
    }
}
