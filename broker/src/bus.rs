//! Broker-native push bus.
//!
//! Replaces the old crude "shared file each term polls with a Claude shell
//! monitor" coordination channel (which silently missed events — see the
//! `feedback_orchestrator_handoff_relay` memory) with reliable server-side
//! delivery over the WebSocket the broker already holds to every term.
//!
//! Flow: the controller calls `publish_bus_event` (MCP) → the broker stamps a
//! monotonic `id` + `from`, records the event to a durable jsonl + an in-memory
//! ring (for `read_bus`), then pushes a `ServerToTerm::BusEvent` down each
//! target worker pane's existing channel. If a pane is disconnected or blocked
//! by a send-guard, the event is **queued** per-pane and flushed by the sweeper
//! once the pane clears its guards / reconnects — so events are never silently
//! missed. The term replies `TermToServer::BusAck { id }`; the broker advances
//! `last_bus_ack_id` and drops acked events from the queue.
//!
//! Injection safety: delivering a bus event into a pane's pty is functionally a
//! `send_input`, so it inherits the exact same `check_send_guards` precedence
//! (role / inactive-controller / paused / user_active / ready) and is audited.
//! Only the controller has MCP access, so only the controller can publish;
//! workers receive deliveries but cannot inject into each other. The term
//! prefixes every delivered line with a literal `[bus]` token so the receiving
//! Claude session knows it's a coordination message, not operator input.
//!
//! Delivery semantics (deliberate, per the design):
//! - A pane that is **connected + clears guards** at publish time gets a direct
//!   push (the event is NOT queued). This is at-most-once for that pane: if its
//!   WS drops in the sub-millisecond window after the channel accepts the frame
//!   but before the term writes+acks, the event is not redelivered. This matches
//!   the plan (push-direct-on-connected); the dominant failure mode — pane
//!   disconnected/blocked at publish time — IS covered by the queue below.
//! - A pane that is **disconnected or guard-blocked** gets the event queued and
//!   redelivered on the next sweep once it clears (at-least-once until acked,
//!   deduped by `last_bus_ack_id` so a reconnect never replays an acked event).
//! - No publish rate limit: publishing is controller-only (the trusted
//!   orchestrator), so throttling its own coordination broadcasts would only
//!   risk dropping legitimate events. The injection vector the plan worried
//!   about (worker→worker) is closed structurally by controller-only access,
//!   not by a limiter.

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::registry::{check_send_guards, PaneId, PaneState, Registry, Role, ServerToTerm};
use crate::state::AppState;
use crate::time_util::{local_date_yyyy_mm_dd, now_millis};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use tokio::sync::Mutex;

/// Per-pane undelivered-queue cap. Oldest dropped (with a logged warning) when
/// exceeded — a wedged pane can't grow broker memory without bound.
pub const BUS_QUEUE_MAX: usize = 200;
/// Queued events older than this are discarded on the next flush — a pane that
/// has been gone for a day doesn't get a stale flood when it returns.
pub const BUS_QUEUE_TTL_MS: i64 = 24 * 60 * 60 * 1000;
/// How many recent events `read_bus` can surface from the in-memory ring.
pub const BUS_RING_MAX: usize = 1000;
/// Sweeper cadence: how often the broker retries queued deliveries.
pub const BUS_SWEEP_INTERVAL_SECS: u64 = 3;
/// Delay before the follow-up `Control{enter}` that submits a just-delivered
/// bus line. Long enough for the term to have written the text into the pty
/// and for Claude Code's input box to register it as typed text; short enough
/// that the line never visibly "sits". Mirrors the 150 ms text→Enter beat the
/// term uses for its own separated-keystroke injects (the controller-only
/// `/tui default` inject and the `[bus]` line itself), with headroom for the WS
/// hop.
pub const BUS_ENTER_FLUSH_DELAY_MS: u64 = 300;

/// One coordination event. `id` is broker-assigned and strictly monotonic so a
/// reconnecting pane can dedup by comparing against its `last_bus_ack_id`.
#[derive(Debug, Clone, Serialize)]
pub struct BusEnvelope {
    pub id: u64,
    pub from: String,
    pub kind: String,
    pub payload: String,
    pub ts_ms: i64,
}

/// A published event projected for the fleet-wide `GlobalBusFeed`. Carries the
/// publish-time **target** labels (`delivered`/`queued`) because every bus event
/// is published by the controller — so `from` is ~always the controller and the
/// meaningful identity for the sidebar log is which pane(s) it was for.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BusEnvelopeSummary {
    pub id: u64,
    pub from: String,
    pub kind: String,
    pub payload: String,
    pub ts_ms: i64,
    pub delivered: Vec<String>,
    pub queued: Vec<String>,
}

/// Per-pane snapshot for the `GlobalBusFeed` roster. All fields are read
/// lock-free (atomics / arc-swap / the `bus_queue_len` mirror) so building a
/// roster never locks `bus_queue` — see the deadlock note on `build_roster`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PaneRosterSnapshot {
    pub pane_id: String,
    pub label: String,
    pub role: String,
    pub ready: bool,
    pub paused: bool,
    pub user_active: bool,
    pub connected: bool,
    pub last_bus_ack_id: u64,
    pub bus_queue_len: usize,
    pub idle_for_secs: i64,
    pub topic: String,
    /// B5: whether this pane's OS window is currently shown (for the sidebar's
    /// WORKERS n/m count + per-row eye).
    #[serde(default = "default_visible")]
    pub visible: bool,
    /// The pane's turn-state for the ROSTER's idle-vs-working indicator:
    /// `"starting" | "working" | "idle" | "error"` for a headless worker (read
    /// lock-free from the sync `headless_state_cache`), or `"ready"` for a pty /
    /// controller pane whose working/idle truth the broker can't cleanly derive.
    /// The term renders WORK / IDLE / ERR / RDY from this.
    #[serde(default = "default_state")]
    pub state: String,
}

fn default_visible() -> bool {
    true
}

fn default_state() -> String {
    "ready".to_string()
}

/// Where a publish should be delivered.
pub enum BusTarget {
    /// Every connected/queued worker pane.
    Broadcast,
    /// A single pane by id.
    Pane(PaneId),
    /// Every worker pane whose `label` matches (handles sibling clones sharing
    /// a label, though labels are normally unique).
    Label(String),
}

impl BusTarget {
    /// Parse the MCP `to` argument: `"broadcast"` | a pane UUID | a label.
    pub fn parse(s: &str) -> Self {
        if s.eq_ignore_ascii_case("broadcast") {
            BusTarget::Broadcast
        } else if let Ok(id) = s.parse::<PaneId>() {
            BusTarget::Pane(id)
        } else {
            BusTarget::Label(s.to_string())
        }
    }

    fn describe(&self) -> String {
        match self {
            BusTarget::Broadcast => "broadcast".to_string(),
            BusTarget::Pane(id) => id.to_string(),
            BusTarget::Label(l) => format!("label:{l}"),
        }
    }
}

pub struct Bus {
    next_id: AtomicU64,
    ring: Mutex<VecDeque<BusEnvelope>>,
    log: BusLog,
}

impl Bus {
    pub fn new(base_dir: PathBuf) -> Self {
        Self {
            // Start at 1 so 0 is a sentinel meaning "no event acked yet".
            next_id: AtomicU64::new(1),
            ring: Mutex::new(VecDeque::new()),
            log: BusLog::new(base_dir),
        }
    }

    /// Allocate an id, append to the durable log + in-memory ring, return the
    /// stamped envelope. Does not deliver — that's `publish`.
    async fn record(&self, from: String, kind: String, payload: String) -> BusEnvelope {
        let id = self.next_id.fetch_add(1, Ordering::Relaxed);
        let env = BusEnvelope {
            id,
            from,
            kind,
            payload,
            ts_ms: now_millis(),
        };
        {
            let mut ring = self.ring.lock().await;
            ring.push_back(env.clone());
            while ring.len() > BUS_RING_MAX {
                ring.pop_front();
            }
        }
        self.log.append(&env).await;
        env
    }

    /// Events in the ring with `id > since_id`, oldest first.
    pub async fn read_since(&self, since_id: u64) -> Vec<BusEnvelope> {
        self.ring
            .lock()
            .await
            .iter()
            .filter(|e| e.id > since_id)
            .cloned()
            .collect()
    }
}

/// Publish + best-effort immediate delivery. Returns a JSON summary the MCP
/// tool hands back to the controller.
pub async fn publish(
    state: &AppState,
    from: String,
    to: BusTarget,
    kind: String,
    payload: String,
) -> Value {
    let env = state.bus.record(from.clone(), kind.clone(), payload.clone()).await;

    let target_desc = to.describe();
    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::BusPublish,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&target_desc),
            role: None,
            payload_len: Some(env.payload.len()),
            payload_blake3: Some(blake3_hex(env.payload.as_bytes())),
            guard_rejection: None, submitted: None,
        })
        .await;

    // Resolve targets. Bus events are worker coordination only — never inject
    // into a controller (check_send_guards would reject role=controller anyway,
    // but skipping here avoids queueing-forever on a controller target).
    let targets: Vec<Arc<PaneState>> = match &to {
        BusTarget::Broadcast => state
            .registry
            .iter()
            .filter(|p| p.role == Role::Worker)
            .collect(),
        BusTarget::Pane(id) => state.registry.get(id).into_iter().collect(),
        BusTarget::Label(l) => state
            .registry
            .iter()
            .filter(|p| p.role == Role::Worker && &p.label == l)
            .collect(),
    };

    let mut delivered = Vec::new();
    let mut queued = Vec::new();
    let mut skipped = Vec::new();
    for pane in targets {
        if pane.role == Role::Controller {
            skipped.push(pane.label.clone());
            continue;
        }
        if try_deliver(state, &pane, &env).await {
            delivered.push(pane.label.clone());
        } else {
            enqueue(&pane, &env).await;
            queued.push(pane.label.clone());
        }
    }

    // Fleet telemetry: the event entered the log exactly once, here at publish.
    let summary = BusEnvelopeSummary {
        id: env.id,
        from: env.from.clone(),
        kind: env.kind.clone(),
        payload: env.payload.clone(),
        ts_ms: env.ts_ms,
        delivered: delivered.clone(),
        queued: queued.clone(),
    };
    broadcast_global_feed(state, Some(summary), build_roster(&state.registry));

    json!({
        "id": env.id,
        "from": env.from,
        "kind": env.kind,
        "delivered": delivered,
        "queued": queued,
        "skipped": skipped,
    })
}

/// Build a lock-free snapshot of every pane for the fleet feed.
///
/// **Synchronous + lock-free** (atomics + arc-swap `is_connected` + the
/// `bus_queue_len` mirror) — it deliberately does NOT lock `bus_queue`. That is
/// what lets it be called from inside a `bus_queue`-locked section (e.g. the
/// `BusAck` handler) without a reentrant-`Mutex` self-deadlock.
pub fn build_roster(registry: &Registry) -> Vec<PaneRosterSnapshot> {
    let now = now_millis();
    registry
        .iter()
        // Only LIVE panes belong on the bus roster. A disconnected pane (a dead
        // term, or one lingering in the 5-min reconnect window before purge)
        // must not clutter the NOSTROMO-LINK roster as a ghost/OFF node — it
        // reappears the instant it reconnects. (The /panes HTTP + list_panes MCP
        // still include disconnected panes, so /tick keeps its disconnect view.)
        .filter(|p| p.is_connected())
        .map(|p| {
            let ua = p.user_active_until_ms.load(Ordering::Relaxed);
            // A headless worker's idle-vs-working truth comes from the
            // sync-readable `headless_state_cache` (an atomic load — never the
            // async NDJSON read, which would break this fn's lock-free/sync
            // invariant). A pty / controller pane has no clean working/idle
            // signal here, so it reports "ready" (RDY) / "starting" (…).
            let state = if p.headless.load(Ordering::Relaxed) {
                p.headless_state_cached().to_string()
            } else if p.ready.load(Ordering::Relaxed) {
                "ready".to_string()
            } else {
                "starting".to_string()
            };
            PaneRosterSnapshot {
                pane_id: p.pane_id.to_string(),
                label: p.label.clone(),
                role: p.role.wire().to_string(),
                ready: p.ready.load(Ordering::Relaxed),
                paused: p.paused.load(Ordering::Relaxed),
                user_active: ua > now,
                connected: p.is_connected(),
                last_bus_ack_id: p.last_bus_ack_id.load(Ordering::Relaxed),
                bus_queue_len: p.bus_queue_len.load(Ordering::Relaxed),
                idle_for_secs: ((now - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000).max(0),
                topic: p.topic.load_full().to_string(),
                visible: p.visible.load(Ordering::Relaxed),
                state,
            }
        })
        .collect()
}

/// Broadcast a `GlobalBusFeed` to EVERY connected pane (fleet-wide). Uses the
/// synchronous, non-blocking `try_send`; per-pane send errors are ignored (a
/// wedged pane just misses a telemetry frame). NOT audited — high volume.
pub fn broadcast_global_feed(
    state: &AppState,
    event: Option<BusEnvelopeSummary>,
    roster: Vec<PaneRosterSnapshot>,
) {
    let feed = ServerToTerm::GlobalBusFeed { event, roster };
    for pane in state.registry.iter() {
        let _ = pane.try_send(feed.clone());
    }
}

/// Surface a controller→pane INJECTION (a `send_input` nudge) on the bus feed so
/// it shows in the NOSTROMO-LINK traffic log. The vast majority of orchestrator
/// activity is `send_input`, NOT `publish_bus_event`, so without this the log
/// looks empty even while nudges fly every few minutes. Assigns an id + records
/// to the ring/durable log (history persists), then broadcasts — but does NOT
/// re-inject (the caller already wrote it to the pty).
pub async fn record_injection(
    state: &AppState,
    from: String,
    kind: String,
    payload: String,
    target_label: String,
) {
    let env = state.bus.record(from, kind, payload).await;
    let summary = BusEnvelopeSummary {
        id: env.id,
        from: env.from.clone(),
        kind: env.kind.clone(),
        payload: env.payload.clone(),
        ts_ms: env.ts_ms,
        delivered: vec![target_label],
        queued: vec![],
    };
    broadcast_global_feed(state, Some(summary), build_roster(&state.registry));
}

/// Attempt a single immediate delivery. Returns true if the event reached the
/// pane's channel (or was already acked); false if it should be queued.
async fn try_deliver(state: &AppState, pane: &Arc<PaneState>, env: &BusEnvelope) -> bool {
    if check_send_guards(&state.registry, pane, None, false, None).is_err() {
        return false;
    }
    // Already handled by this pane (e.g. a duplicate publish path) — nothing to do.
    if env.id <= pane.last_bus_ack_id.load(Ordering::Relaxed) {
        return true;
    }
    match pane.try_send(ServerToTerm::BusEvent {
        id: env.id,
        from: env.from.clone(),
        kind: env.kind.clone(),
        payload: env.payload.clone(),
    }) {
        Ok(()) => {
            pane.bump_activity();
            audit_deliver(state, pane, env).await;
            schedule_enter_flush(state, pane);
            true
        }
        Err(_) => false,
    }
}

/// Submit a just-delivered `[bus]` line with a SEPARATE Enter keystroke, a beat
/// after the text frame. Claude Code's input box unreliably treats a CR glued
/// into the same pty write as a submit (autocomplete / multiline-paste
/// swallowing — the same failure mode behind the orchestrator's
/// `send_input` + `send_control(enter)` pairing and the term's 150 ms-separated
/// controller-only `/tui default` inject), so a delivered-and-acked bus event
/// could still sit parked in the input box ("BusAck ≠ consumed"). Guards are
/// re-checked at fire time so we never type over an operator who grabbed the
/// keyboard mid-beat; if blocked we skip silently (the parked line is harmless
/// and a human Enter clears it).
/// Idempotent with the term-side fix (a separated CR of its own): a second bare
/// Enter lands on an empty prompt and is a no-op. Not audited — the delivery
/// already produced a `bus_deliver` row and this frame carries no payload.
fn schedule_enter_flush(state: &AppState, pane: &Arc<PaneState>) {
    let state = state.clone();
    let pane = pane.clone();
    tokio::spawn(async move {
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS)).await;
        // H7 (S4.3): for 5 min after the last human keystroke on this pane, the
        // bus NEVER auto-submits — a human may have a half-typed, unsubmitted
        // line and a stray Enter would submit it (the dormant-buffer hazard).
        // The delivery already happened; only the auto-Enter is withheld.
        if pane.in_human_keystroke_window() {
            tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                "bus enter-flush withheld: within human-keystroke window");
            return;
        }
        if check_send_guards(&state.registry, &pane, None, false, None).is_err() {
            tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                "bus enter-flush skipped: guard blocked at fire time");
            return;
        }
        match pane.try_send(ServerToTerm::Control { key: "enter".into() }) {
            Ok(()) => {
                pane.bump_activity();
                tracing::debug!(pane_id = %pane.pane_id, label = %pane.label, "bus enter-flush sent");
            }
            Err(_) => {
                tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                    "bus enter-flush skipped: channel closed");
            }
        }
    });
}

/// H7 (S4.3): the `submit:true` Enter for a console `pane_input`. Unlike the bus
/// auto-Enter, this is the console human's OWN explicit submit (its whole point
/// is an atomic text-then-Enter that a dropped hop can't split), so it does NOT
/// withhold on the human-keystroke window. It still re-checks the guards at fire
/// time — passing the lease `holder` so the console's own submit is recognised as
/// the lease holder rather than refused `console-active` by its own lease.
/// `allow_controller` is the SAME opt-in the request that wrote the text passed
/// (raw-HTTP `/panes/:id/input` only). The fire-time guard re-check must honour
/// it: without it a controller target always fails the role guard here, so the
/// text lands but its Enter is silently dropped while the audit row still says
/// `submitted:true` (adversary panel wf_a9db463b-67b C0, 2026-09-24: the outside
/// guard's `/tick` resume of a usage-limit-stopped controller started no turn).
pub fn schedule_submit_enter(
    state: &AppState,
    pane: &Arc<PaneState>,
    holder: Option<String>,
    allow_controller: bool,
) {
    let state = state.clone();
    let pane = pane.clone();
    tokio::spawn(async move {
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS)).await;
        // A HUMAN console submit (holder present) is the operator's own explicit
        // atomic line-send — it submits the text this request just wrote, so it
        // proceeds through the human window. A NON-human `submit:true` (holder
        // absent — an agent / origin-less HTTP caller) must still honour the
        // dormant-buffer window: a human may have a half-typed line and this
        // blind Enter would submit it (adversarial review, S4.3).
        if holder.is_none() && pane.in_human_keystroke_window() {
            tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                "submit-enter withheld: non-human submit within human-keystroke window");
            return;
        }
        if check_send_guards(
            &state.registry,
            &pane,
            None,
            allow_controller,
            holder.as_deref(),
        )
        .is_err()
        {
            tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                "submit-enter skipped: guard blocked at fire time");
            return;
        }
        match pane.try_send(ServerToTerm::Control { key: "enter".into() }) {
            Ok(()) => {
                pane.bump_activity();
                // Only a genuine HUMAN submit renews the human window — a
                // non-human submit must NOT stamp the pane human-touched (that
                // would falsely withhold later bus auto-Enters + misattribute).
                if holder.is_some() {
                    pane.mark_human_keystroke();
                }
                tracing::debug!(pane_id = %pane.pane_id, label = %pane.label, "submit-enter sent");
            }
            Err(_) => tracing::debug!(pane_id = %pane.pane_id, label = %pane.label,
                "submit-enter skipped: channel closed"),
        }
    });
}

/// Append to the pane's undelivered queue, deduped by id and bounded.
async fn enqueue(pane: &Arc<PaneState>, env: &BusEnvelope) {
    let mut q = pane.bus_queue.lock().await;
    if q.iter().any(|e| e.id == env.id) {
        return;
    }
    q.push_back(env.clone());
    while q.len() > BUS_QUEUE_MAX {
        if let Some(dropped) = q.pop_front() {
            tracing::warn!(
                pane_id = %pane.pane_id,
                dropped_id = dropped.id,
                "bus queue full ({BUS_QUEUE_MAX}); dropping oldest undelivered event"
            );
        }
    }
    pane.bus_queue_len.store(q.len(), Ordering::Relaxed);
}

/// Flush one pane's queue: drop acked/expired events, then deliver in order
/// until the channel rejects or the queue empties. Called by the sweeper.
pub async fn flush_pane(state: &AppState, pane: &Arc<PaneState>) {
    let acked = pane.last_bus_ack_id.load(Ordering::Relaxed);
    let now = now_millis();
    {
        let mut q = pane.bus_queue.lock().await;
        q.retain(|e| e.id > acked && (now - e.ts_ms) < BUS_QUEUE_TTL_MS);
        pane.bus_queue_len.store(q.len(), Ordering::Relaxed);
        if q.is_empty() {
            return;
        }
    }
    // Re-check guards once before draining; if blocked, leave the queue intact.
    if check_send_guards(&state.registry, pane, None, false, None).is_err() {
        return;
    }
    let mut delivered_any = false;
    loop {
        let next = {
            let q = pane.bus_queue.lock().await;
            q.front().cloned()
        };
        let Some(env) = next else { break };
        match pane.try_send(ServerToTerm::BusEvent {
            id: env.id,
            from: env.from.clone(),
            kind: env.kind.clone(),
            payload: env.payload.clone(),
        }) {
            Ok(()) => {
                pane.bump_activity();
                audit_deliver(state, pane, &env).await;
                delivered_any = true;
                let mut q = pane.bus_queue.lock().await;
                // Pop only if it's still the front (it will be — single sweeper).
                if q.front().map(|e| e.id) == Some(env.id) {
                    q.pop_front();
                }
                pane.bus_queue_len.store(q.len(), Ordering::Relaxed);
            }
            Err(_) => break,
        }
    }
    // ONE Enter after the whole drain — it submits every line injected above.
    if delivered_any {
        schedule_enter_flush(state, pane);
    }
}

async fn audit_deliver(state: &AppState, pane: &Arc<PaneState>, env: &BusEnvelope) {
    let target = pane.pane_id.to_string();
    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::BusDeliver,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&target),
            role: Some(pane.role.wire()),
            payload_len: Some(env.payload.len()),
            payload_blake3: Some(blake3_hex(env.payload.as_bytes())),
            guard_rejection: None, submitted: None,
        })
        .await;
}

// ----- durable jsonl ------------------------------------------------------

/// `~/.nostromo-review-term/bus-YYYY-MM-DD.jsonl`, one event per line, daily rollover.
/// Created under the global `umask(0o077)` so the file is mode 0600 like the
/// other broker state files.
struct BusLog {
    base_dir: PathBuf,
    handle: Mutex<Option<(String, tokio::fs::File)>>,
}

impl BusLog {
    fn new(base_dir: PathBuf) -> Self {
        Self {
            base_dir,
            handle: Mutex::new(None),
        }
    }

    async fn append(&self, env: &BusEnvelope) {
        let line = match serde_json::to_string(env) {
            Ok(s) => s,
            Err(e) => {
                tracing::warn!("bus log: serialize failed: {e}");
                return;
            }
        };
        if let Err(e) = self.append_line(line).await {
            tracing::warn!("bus log: write failed: {e}");
        }
    }

    async fn append_line(&self, line: String) -> std::io::Result<()> {
        use tokio::io::AsyncWriteExt;
        let date = local_date_yyyy_mm_dd();
        let mut guard = self.handle.lock().await;
        let need_open = !matches!(guard.as_ref(), Some((d, _)) if d == &date);
        if need_open {
            let path = self.base_dir.join(format!("bus-{date}.jsonl"));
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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::registry::Role;

    fn test_state() -> AppState {
        AppState::for_test()
    }

    fn mk_worker(state: &AppState, label: &str) -> Arc<PaneState> {
        let pane = PaneState::new(Role::Worker, label.into(), "/tmp".into(), 80, 24, "tok".into());
        state.registry.insert(pane.clone());
        pane
    }

    #[tokio::test]
    async fn publish_queues_when_pane_disconnected_and_flushes_on_connect() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed); // ready, but no WS channel open

        // No WS open → try_send fails → event queues.
        let res = publish(
            &state,
            "controller".into(),
            BusTarget::Pane(w.pane_id),
            "git_pull".into(),
            "pull please".into(),
        )
        .await;
        assert_eq!(res["queued"].as_array().unwrap().len(), 1);
        assert_eq!(res["delivered"].as_array().unwrap().len(), 0);
        assert_eq!(w.bus_queue.lock().await.len(), 1);

        // Open a channel (simulating WS connect) and flush.
        let (mut rx, _notify) = w.open_ws_channel();
        flush_pane(&state, &w).await;
        assert_eq!(w.bus_queue.lock().await.len(), 0, "queue drained on connect");
        let got = rx.try_recv().expect("event delivered to channel");
        assert!(matches!(got, ServerToTerm::BusEvent { .. }));
    }

    #[tokio::test]
    async fn acked_event_not_redelivered() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (_rx, _n) = w.open_ws_channel();

        let res = publish(
            &state,
            "controller".into(),
            BusTarget::Pane(w.pane_id),
            "k".into(),
            "p".into(),
        )
        .await;
        let id = res["id"].as_u64().unwrap();
        // Term acks.
        w.last_bus_ack_id.store(id, Ordering::Relaxed);

        // A stale re-queue of the same id must not redeliver.
        enqueue(&w, &BusEnvelope { id, from: "c".into(), kind: "k".into(), payload: "p".into(), ts_ms: now_millis() }).await;
        flush_pane(&state, &w).await;
        assert_eq!(w.bus_queue.lock().await.len(), 0, "acked event dropped on flush");
    }

    #[tokio::test]
    async fn guarded_pane_queues_not_delivers() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        // ready=false → NotReady guard → must queue, never deliver.
        let (_rx, _n) = w.open_ws_channel();
        let res = publish(
            &state,
            "controller".into(),
            BusTarget::Broadcast,
            "k".into(),
            "p".into(),
        )
        .await;
        assert_eq!(res["delivered"].as_array().unwrap().len(), 0);
        assert_eq!(res["queued"].as_array().unwrap().len(), 1);
    }

    #[tokio::test]
    async fn queue_is_bounded() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        for i in 0..(BUS_QUEUE_MAX + 50) {
            enqueue(
                &w,
                &BusEnvelope {
                    id: i as u64 + 1,
                    from: "c".into(),
                    kind: "k".into(),
                    payload: "p".into(),
                    ts_ms: now_millis(),
                },
            )
            .await;
        }
        assert_eq!(w.bus_queue.lock().await.len(), BUS_QUEUE_MAX);
    }

    fn mk_role(state: &AppState, role: Role, label: &str) -> Arc<PaneState> {
        let pane = PaneState::new(role, label.into(), "/tmp".into(), 80, 24, "tok".into());
        state.registry.insert(pane.clone());
        pane
    }

    #[tokio::test]
    async fn publish_broadcasts_global_feed_to_other_panes() {
        let state = test_state();
        let target = mk_worker(&state, "w-target");
        target.ready.store(true, Ordering::Relaxed);
        let (_rxt, _nt) = target.open_ws_channel();
        // A second, NON-target pane (a controller) should still see the feed.
        let observer = mk_role(&state, Role::Controller, "ctrl");
        let (mut rxo, _no) = observer.open_ws_channel();

        publish(
            &state,
            "ctrl".into(),
            BusTarget::Pane(target.pane_id),
            "git_push".into(),
            "pull please".into(),
        )
        .await;

        let mut saw_feed = false;
        while let Ok(msg) = rxo.try_recv() {
            if let ServerToTerm::GlobalBusFeed { event, roster } = msg {
                saw_feed = true;
                let ev = event.expect("publish carries Some(event)");
                assert!(
                    ev.delivered.contains(&"w-target".to_string()),
                    "summary carries the publish-time target label"
                );
                assert_eq!(roster.len(), 2, "roster covers both panes");
            }
        }
        assert!(saw_feed, "a non-target pane still receives the fleet GlobalBusFeed");
    }

    #[tokio::test]
    async fn roster_reflects_queue_len_and_ack() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        let (_rx, _n) = w.open_ws_channel(); // the roster is for LIVE (connected) panes
        w.ready.store(true, Ordering::Relaxed);
        for id in 1..=2u64 {
            enqueue(
                &w,
                &BusEnvelope { id, from: "c".into(), kind: "k".into(), payload: "p".into(), ts_ms: now_millis() },
            )
            .await;
        }
        let r1 = build_roster(&state.registry);
        let e1 = r1.iter().find(|r| r.label == "w1").unwrap();
        assert_eq!(e1.bus_queue_len, 2, "atomic mirror tracks queue depth");
        assert_eq!(e1.last_bus_ack_id, 0);

        // Mimic the ws BusAck path: retain id>2 + update the mirror + ack id.
        {
            let mut q = w.bus_queue.lock().await;
            q.retain(|e| e.id > 2);
            w.bus_queue_len.store(q.len(), Ordering::Relaxed);
        }
        w.last_bus_ack_id.store(2, Ordering::Relaxed);

        let r2 = build_roster(&state.registry);
        let e2 = r2.iter().find(|r| r.label == "w1").unwrap();
        assert_eq!(e2.bus_queue_len, 0, "mirror updated after retain");
        assert_eq!(e2.last_bus_ack_id, 2);
    }

    #[tokio::test]
    async fn roster_carries_topic() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        let (_rx, _n) = w.open_ws_channel(); // the roster is for LIVE (connected) panes
        w.topic.store(std::sync::Arc::new("refactoring the bus".to_string()));
        let r = build_roster(&state.registry);
        let e = r.iter().find(|r| r.label == "w1").unwrap();
        assert_eq!(e.topic, "refactoring the bus");
    }

    #[tokio::test]
    async fn roster_excludes_disconnected_panes() {
        // A dead session (disconnected pane, e.g. a killed term still in the
        // 5-min reconnect window) must NOT appear on the bus roster.
        let state = test_state();
        let live = mk_worker(&state, "live");
        let (_rx, _n) = live.open_ws_channel();
        let _dead = mk_worker(&state, "dead"); // never opened a WS → disconnected
        let labels: Vec<String> =
            build_roster(&state.registry).into_iter().map(|e| e.label).collect();
        assert!(labels.iter().any(|l| l == "live"), "connected pane is on the roster");
        assert!(
            !labels.iter().any(|l| l == "dead"),
            "disconnected pane must be filtered off the roster"
        );
    }

    fn drain(rx: &mut tokio::sync::mpsc::Receiver<ServerToTerm>) -> Vec<ServerToTerm> {
        let mut frames = Vec::new();
        while let Ok(m) = rx.try_recv() {
            frames.push(m);
        }
        frames
    }

    fn is_enter(m: &ServerToTerm) -> bool {
        matches!(m, ServerToTerm::Control { key } if key == "enter")
    }

    #[tokio::test(start_paused = true)]
    async fn delivered_event_followed_by_separate_enter_flush() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();

        publish(
            &state,
            "controller".into(),
            BusTarget::Pane(w.pane_id),
            "k".into(),
            "p".into(),
        )
        .await;

        // Cross the flush delay (virtual time) and let the spawned task run.
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;

        let frames = drain(&mut rx);
        let bus_idx = frames
            .iter()
            .position(|m| matches!(m, ServerToTerm::BusEvent { .. }))
            .expect("bus event delivered");
        let enter_idx = frames
            .iter()
            .position(is_enter)
            .expect("separated enter follows the delivery");
        assert!(enter_idx > bus_idx, "enter arrives AFTER the bus text frame");
        assert_eq!(
            frames.iter().filter(|m| is_enter(m)).count(),
            1,
            "exactly one enter per delivery"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn enter_flush_skipped_when_user_grabs_keyboard_mid_beat() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();

        publish(
            &state,
            "controller".into(),
            BusTarget::Pane(w.pane_id),
            "k".into(),
            "p".into(),
        )
        .await;
        // Operator starts typing inside the beat (wall-clock user_active —
        // independent of the paused tokio clock).
        w.user_active_until_ms
            .store(now_millis() + 60_000, Ordering::Relaxed);

        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;

        let frames = drain(&mut rx);
        assert!(
            frames.iter().any(|m| matches!(m, ServerToTerm::BusEvent { .. })),
            "text frame was delivered before the user grabbed the keyboard"
        );
        assert!(
            !frames.iter().any(is_enter),
            "no enter injected while the user is typing"
        );
    }

    // S4.3 adversarial-review fixes: submit:true's broker-sent Enter must (a)
    // withhold within the human window for a NON-human submit (dormant-buffer
    // hazard), (b) proceed for a HUMAN console submit and stamp the window, and
    // (c) NOT falsely stamp the pane human-touched for a non-human submit.
    #[tokio::test(start_paused = true)]
    async fn submit_enter_non_human_withheld_in_human_window() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();
        w.mark_human_keystroke(); // a human has a possibly-dormant buffer
        schedule_submit_enter(&state, &w, None, false); // agent / origin-less submit
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;
        assert!(
            !drain(&mut rx).iter().any(is_enter),
            "a non-human submit must NOT auto-Enter over a dormant human buffer"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn submit_enter_human_proceeds_and_marks_window() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();
        schedule_submit_enter(&state, &w, Some("console-A".into()), false);
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;
        assert!(
            drain(&mut rx).iter().any(is_enter),
            "a human console submit sends its own atomic Enter"
        );
        assert!(w.in_human_keystroke_window(), "a human submit stamps the window");
    }

    #[tokio::test(start_paused = true)]
    async fn submit_enter_non_human_no_buffer_proceeds_without_marking() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();
        // No human keystroke → no dormant buffer → the submit proceeds…
        schedule_submit_enter(&state, &w, None, false);
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;
        assert!(drain(&mut rx).iter().any(is_enter), "sends Enter when no human buffer exists");
        // …but a non-human submit must never mark the pane human-touched.
        assert!(
            !w.in_human_keystroke_window(),
            "a non-human submit must not falsely stamp a human keystroke"
        );
    }

    // Adversary panel wf_a9db463b-67b C0 (2026-09-24): the outside guard resumes a
    // usage-limit-stopped CONTROLLER over raw HTTP with allow_controller:true +
    // submit:true. The fire-time re-check used to hard-code allow_controller=false,
    // so the controller's Enter was always dropped and no turn started.
    #[tokio::test(start_paused = true)]
    async fn submit_enter_controller_with_allow_controller_sends_enter() {
        let state = test_state();
        let c = PaneState::new(
            Role::Controller,
            "ctl".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        state.registry.insert(c.clone());
        c.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = c.open_ws_channel();
        schedule_submit_enter(&state, &c, None, true);
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;
        assert!(
            drain(&mut rx).iter().any(is_enter),
            "an allow_controller submit must send its Enter to the controller"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn submit_enter_controller_without_allow_controller_withheld() {
        let state = test_state();
        let c = PaneState::new(
            Role::Controller,
            "ctl".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        state.registry.insert(c.clone());
        c.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = c.open_ws_channel();
        schedule_submit_enter(&state, &c, None, false);
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;
        assert!(
            !drain(&mut rx).iter().any(is_enter),
            "without the opt-in the role guard still refuses a controller Enter"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn enter_flush_withheld_within_human_keystroke_window() {
        // H7 (S4.3): for 5 min after ANY human keystroke on a pane, the bus
        // delivers but WITHHOLDS the auto-Enter (dormant-buffer hazard). Unlike
        // the 60 s user_active guard, this is a broader window and blocks only
        // the auto-submit, not the delivery.
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed);
        let (mut rx, _n) = w.open_ws_channel();

        // A human typed recently (e.g. a console write), but NOT within the 60 s
        // user_active window — only the 5 min human-keystroke window is live.
        w.mark_human_keystroke();

        publish(
            &state,
            "controller".into(),
            BusTarget::Pane(w.pane_id),
            "k".into(),
            "p".into(),
        )
        .await;
        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;

        let frames = drain(&mut rx);
        assert!(
            frames.iter().any(|m| matches!(m, ServerToTerm::BusEvent { .. })),
            "the bus text frame IS delivered inside the human window"
        );
        assert!(
            !frames.iter().any(is_enter),
            "but the auto-Enter is withheld within the human-keystroke window"
        );
    }

    #[tokio::test(start_paused = true)]
    async fn sweeper_drain_sends_exactly_one_enter() {
        let state = test_state();
        let w = mk_worker(&state, "w1");
        w.ready.store(true, Ordering::Relaxed); // ready but no WS yet → events queue

        for (k, p) in [("k1", "p1"), ("k2", "p2")] {
            publish(
                &state,
                "controller".into(),
                BusTarget::Pane(w.pane_id),
                k.into(),
                p.into(),
            )
            .await;
        }
        assert_eq!(w.bus_queue.lock().await.len(), 2);

        // Pane connects; sweeper drains the backlog.
        let (mut rx, _n) = w.open_ws_channel();
        flush_pane(&state, &w).await;

        tokio::time::sleep(std::time::Duration::from_millis(BUS_ENTER_FLUSH_DELAY_MS + 50)).await;
        tokio::task::yield_now().await;

        let frames = drain(&mut rx);
        assert_eq!(
            frames
                .iter()
                .filter(|m| matches!(m, ServerToTerm::BusEvent { .. }))
                .count(),
            2,
            "both queued events delivered"
        );
        assert_eq!(
            frames.iter().filter(|m| is_enter(m)).count(),
            1,
            "ONE enter submits the whole drained batch"
        );
        let last_bus = frames
            .iter()
            .rposition(|m| matches!(m, ServerToTerm::BusEvent { .. }))
            .unwrap();
        let enter = frames.iter().position(is_enter).unwrap();
        assert!(enter > last_bus, "enter arrives after the last drained line");
    }

    #[tokio::test]
    async fn roster_reports_headless_turn_state() {
        let state = test_state();

        // A headless worker: its roster `state` mirrors the sync-cached turn-state.
        let w = mk_worker(&state, "w-headless");
        w.headless.store(true, Ordering::Relaxed);
        let (_rx, _n) = w.open_ws_channel(); // connected → appears on the roster

        // A pty controller: no headless truth → "starting" until ready, then "ready".
        let ctrl = mk_role(&state, Role::Controller, "xo");
        let (_rxc, _nc) = ctrl.open_ws_channel();

        let find = |roster: &[PaneRosterSnapshot], label: &str| -> String {
            roster
                .iter()
                .find(|s| s.label == label)
                .unwrap()
                .state
                .clone()
        };

        // Default (no refresh yet) → "starting" for both.
        let r = build_roster(&state.registry);
        assert_eq!(find(&r, "w-headless"), "starting");
        assert_eq!(find(&r, "xo"), "starting");

        // working / idle / error propagate through the cache into the roster.
        w.store_headless_state("working");
        assert_eq!(
            find(&build_roster(&state.registry), "w-headless"),
            "working"
        );
        w.store_headless_state("idle");
        assert_eq!(find(&build_roster(&state.registry), "w-headless"), "idle");
        w.store_headless_state("error");
        assert_eq!(find(&build_roster(&state.registry), "w-headless"), "error");

        // A ready pty pane reports "ready" (RDY), never a headless state — even if
        // a stale value happens to sit in its (meaningless-for-pty) cache.
        ctrl.ready.store(true, Ordering::Relaxed);
        ctrl.store_headless_state("working");
        assert_eq!(find(&build_roster(&state.registry), "xo"), "ready");
    }
}
