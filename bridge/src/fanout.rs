//! Pane fan-out: one upstream connection per pane on the bridge, fanned out to
//! every connected browser over a single multiplexed WebSocket.
//!
//! Per pane the bridge runs ONE upstream task that prefers the broker's
//! read-only `GET /panes/:id/output` colour stream (full ANSI), and falls back
//! to polling `GET /panes/:id/screen` (plain text) when that endpoint isn't
//! present yet — so the bridge works before the one-time broker restart and
//! auto-upgrades to colour after it, with no bridge restart. A bounded per-pane
//! ring holds the recent bytes so a freshly-connected browser paints instantly.

use crate::{broker, AppState, ClientInfo, PANE_RING_CAP};

use axum::{
    extract::{
        ws::{Message as AxMessage, WebSocket, WebSocketUpgrade},
        ConnectInfo, State,
    },
    http::HeaderMap,
    response::Response,
};
use base64::Engine as _;
use futures_util::{SinkExt, StreamExt};
use serde::Serialize;
use serde_json::json;
use std::collections::HashSet;
use std::net::SocketAddr;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::net::TcpStream;
use tokio::sync::broadcast;
use tokio::task::JoinHandle;
use tokio_tungstenite::tungstenite::Message as WsMessage;
use tokio_tungstenite::{connect_async, MaybeTlsStream, WebSocketStream};

type UpstreamWs = WebSocketStream<MaybeTlsStream<TcpStream>>;

/// Browser-facing pane roster row (the subset the UI needs).
#[derive(Clone, Serialize)]
pub struct PaneSummary {
    pub id: String,
    pub label: String,
    pub role: String,
    pub ready: bool,
    pub paused: bool,
    pub user_active: bool,
    pub connected: bool,
    pub idle_for_secs: i64,
    pub ack: u64,
    pub cols: u16,
    pub rows: u16,
    /// Phase D: a headless (stream-json) worker — its `/output` carries NDJSON
    /// events, not terminal bytes, so the viewer renders a transcript instead of
    /// feeding xterm.js.
    pub headless: bool,
    /// Phase D: the event-derived state (`starting`/`working`/`idle`/`error`) for
    /// a headless worker; absent for pty panes.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub headless_state: Option<String>,

    // --- S2.5 / H6 roster fields (passed through from the broker's
    // `pane_summary_json` so the Flag Bridge console can render the fleet cards).
    // `cwd`, `visible`, `started_at_ms` already ship in the broker roster today;
    // `topic`, `model` arrive with the broker's H6; `console_active_by` with H7.
    // All optional + skip-if-none so an older broker (or a not-yet-H6 broker)
    // simply omits them rather than the bridge inventing values. ---
    /// The pane's working directory (which repo/clone it drives).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cwd: Option<String>,
    /// The orchestrator's one-line topic for the pane (H6).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub topic: Option<String>,
    /// The pane's selected model, e.g. `claude-opus-4-8` (H6).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// Whether the pane's term window is visible on the wall.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub visible: Option<bool>,
    /// Pane start time (epoch ms) — drives an uptime badge.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub started_at_ms: Option<i64>,
    /// The label of the console currently holding this pane's driver lease, if
    /// any (H7). `/tick` treats a `console_active` pane like `user_active`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub console_active_by: Option<String>,
}

/// Recent bytes + a monotonic version. `seq` is bumped on every reset/append
/// UNDER the same lock as the buffer, so a snapshot's `(buf, seq)` is always
/// consistent: every `out` delta carries the seq it produced, and a browser can
/// drop any `out` whose seq <= the last snapshot it applied — which kills the
/// "buffered pre-snapshot delta re-applied after a snapshot/resync" corruption.
struct Ring {
    buf: Vec<u8>,
    seq: u64,
}

/// Per-pane state held by the bridge.
pub struct PaneHub {
    ring: Mutex<Ring>,
    task: Mutex<Option<JoinHandle<()>>>,
}

impl PaneHub {
    fn new() -> Self {
        PaneHub {
            ring: Mutex::new(Ring {
                buf: Vec::new(),
                seq: 0,
            }),
            task: Mutex::new(None),
        }
    }
    /// Replace the ring (full repaint) and return the new version.
    fn reset(&self, bytes: &[u8]) -> u64 {
        let mut r = self.ring.lock().unwrap();
        r.buf.clear();
        r.buf.extend_from_slice(bytes);
        r.seq += 1;
        r.seq
    }
    /// Append a delta and return the new version.
    fn append(&self, bytes: &[u8]) -> u64 {
        let mut r = self.ring.lock().unwrap();
        r.buf.extend_from_slice(bytes);
        let len = r.buf.len();
        if len > PANE_RING_CAP {
            r.buf.drain(0..len - PANE_RING_CAP);
        }
        r.seq += 1;
        r.seq
    }
    /// Current bytes + the version they reflect (read atomically).
    pub fn snapshot(&self) -> (Vec<u8>, u64) {
        let r = self.ring.lock().unwrap();
        (r.buf.clone(), r.seq)
    }
}

fn b64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

fn snap_envelope(id: &str, bytes: &[u8], seq: u64) -> String {
    json!({ "t": "snap", "id": id, "seq": seq, "b64": b64(bytes) }).to_string()
}
fn out_envelope(id: &str, bytes: &[u8], seq: u64) -> String {
    json!({ "t": "out", "id": id, "seq": seq, "b64": b64(bytes) }).to_string()
}
/// How recent the last successful `GET /questions` must be for the roster's
/// `inbox` block to count as `fresh` (the bridge polls every second, so 15 s is a
/// dozen missed polls — comfortably a real outage, not a hiccup).
pub const INBOX_FRESH_MS: i64 = 15_000;

/// OP-15: the roster's `inbox` block. Built from the LAST SUCCESSFUL questions
/// poll, and always stamped with how old that answer is.
///
/// The rule this encodes: a count is only reported alongside `fresh`, and when the
/// bridge has never polled successfully there is no count at all (`open: null`).
/// So a console can never render "0 pending" from data that actually means "I have
/// not been able to see this ship" — the failure tonight. `fresh:false` with a
/// non-null `open` means "this many WERE pending as of `stale_for_ms` ago".
fn inbox_block(last: &serde_json::Value, now: i64) -> serde_json::Value {
    let Some(obj) = last.as_object() else {
        // Never polled successfully: unknown, explicitly. Not zero.
        return json!({
            "fresh": false,
            "open": serde_json::Value::Null,
            "open_ids": serde_json::Value::Null,
            "observed_at": serde_json::Value::Null,
            "stale_for_ms": serde_json::Value::Null,
        });
    };
    let observed = obj.get("observed_at").and_then(serde_json::Value::as_i64);
    let age = observed.map(|o| (now - o).max(0));
    json!({
        "fresh": age.is_some_and(|a| a <= INBOX_FRESH_MS),
        "open": obj.get("open").cloned().unwrap_or(serde_json::Value::Null),
        "open_ids": obj.get("open_ids").cloned().unwrap_or(serde_json::Value::Null),
        "oldest_open_asked_at": obj
            .get("oldest_open_asked_at")
            .cloned()
            .unwrap_or(serde_json::Value::Null),
        "broker_served_at": obj.get("served_at").cloned().unwrap_or(serde_json::Value::Null),
        "observed_at": observed,
        "stale_for_ms": age,
    })
}

fn roster_envelope(
    panes: &[PaneSummary],
    broker_online: bool,
    identity: &serde_json::Value,
    summary: &serde_json::Value,
    inbox: &serde_json::Value,
) -> String {
    // identity + summary embedded per S4.4 / H10 so the console gets the ship's
    // identity and Mission in the same frame as its panes. identity has its
    // volatile `now_ms` stripped upstream so this envelope only changes on a real
    // change (keeping the per-second dedup effective).
    json!({
        "t": "roster",
        "panes": panes,
        "broker": if broker_online { "online" } else { "offline" },
        "identity": identity,
        "summary": summary,
        // OP-15: pending-question state + its freshness, on the frame the console
        // already receives every second (additive; flag-wire v1 allows new fields).
        "inbox": inbox_block(inbox, crate::now_millis()),
    })
    .to_string()
}

fn fan(state: &AppState, msg: String) {
    let _ = state.fan_tx.send(msg);
}

// ===== flag-wire v1 (S4.5) — the frozen bridge <-> console envelope grammar =====
//
// All frames are JSON text with a `"t"` discriminator. FROZEN — the console (w4)
// codes against exactly these. Additive new fields are allowed; renaming or
// removing a `t` value is a v2 change.
//
// Outbound (bridge -> console):
//   {t:"whoami", id, ip}
//   {t:"clients", clients:[{id,ip,since_ms}]}
//   {t:"roster", panes:[PaneSummary], broker:"online|offline", identity, summary}
//   {t:"snap", id, seq, b64}                     one pane's full repaint
//   {t:"out",  id, seq, b64}                     one pane's byte delta
//   {t:"bus",  …}                                NOSTROMO-LINK traffic (bus.rs)
//   {t:"question", event:"opened|answered|acked|withdrawn|expired", question:<nostromo.question/1>}
//   {t:"pong", ts?}                              reply to a ping
//
// Inbound (console -> bridge):
//   {t:"ping", ts?}                              -> bridge replies {t:"pong", ts?}
//   {t:"sub",   panes:[id,…] | all:true}         narrow/replace this connection's
//                                                pane-output subscription (a fresh
//                                                snapshot is sent for each newly
//                                                subscribed pane); all:true = every pane
//   {t:"unsub", panes:[id,…] }                   drop those panes; empty/absent = all again
// Only pane streams (snap/out) are filtered by the subscription; the control
// plane (roster/question/clients/bus/whoami/pong) is always delivered.

/// Map a broker question `status` to the flag-wire `question` envelope `event`.
/// The only rename is `open` -> `opened`; the rest pass through unchanged.
fn question_event(status: &str) -> &str {
    match status {
        "open" => "opened",
        other => other,
    }
}

/// Build a `question` envelope from a serialized broker `Question` (its `status`
/// field drives the `event`).
fn question_envelope(q: &serde_json::Value) -> String {
    let event = q
        .get("status")
        .and_then(|s| s.as_str())
        .map(question_event)
        .unwrap_or("opened");
    json!({ "t": "question", "event": event, "question": q }).to_string()
}

/// If `msg` is a pane-stream envelope (`snap`/`out`), return its pane id without
/// fully parsing the (potentially large base64) body. Returns `None` for every
/// control-plane frame, which is always delivered regardless of subscription.
fn snap_out_pane_id(msg: &str) -> Option<String> {
    // Fast reject: only snap/out are subscription-filtered.
    if !(msg.starts_with("{\"t\":\"snap\"") || msg.starts_with("{\"t\":\"out\"")) {
        return None;
    }
    // Extract the `"id":"…"` value by a cheap scan (avoids decoding the b64).
    let key = "\"id\":\"";
    let start = msg.find(key)? + key.len();
    let end = msg[start..].find('"')? + start;
    Some(msg[start..end].to_string())
}

/// Map one `GET /pairing/clients/active` entry to a `(cred_sha256, PeerRecord)`
/// for the console peer cache (S4.2). The broker already excludes revoked/expired
/// and pre-computes `control_open`, so `control_window_until_ms` is `None` (open)
/// or `Some(0)` (closed → degrade to view). Skips an entry with no `cred_sha256`
/// (its code was never minted) or an unknown scope.
fn peer_from_active_client(c: &serde_json::Value) -> Option<(String, console_auth::PeerRecord)> {
    let cred_sha256 = c.get("cred_sha256")?.as_str()?.to_string();
    if cred_sha256.is_empty() {
        return None;
    }
    let scope = console_auth::Scope::from_wire(c.get("scope")?.as_str()?)?;
    let control_open = c
        .get("control_open")
        .and_then(|b| b.as_bool())
        .unwrap_or(false);
    let peer = console_auth::PeerRecord {
        client_id: c
            .get("client_id")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string(),
        label: c
            .get("label")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string(),
        scope,
        revoked: false, // active_clients already excludes revoked
        expires_at_ms: c
            .get("expires_at")
            .and_then(|x| x.as_i64())
            .map(|e| e as u64),
        control_window_until_ms: if control_open { None } else { Some(0) },
    };
    Some((cred_sha256, peer))
}

/// Whether a fanned message should be delivered to a connection with the given
/// pane-output subscription. `None` = subscribed to all panes (the default).
fn passes_sub_filter(msg: &str, filter: &Option<std::collections::HashSet<String>>) -> bool {
    match filter {
        None => true,
        Some(set) => match snap_out_pane_id(msg) {
            Some(id) => set.contains(&id), // a pane stream: only if subscribed
            None => true,                  // control plane: always delivered
        },
    }
}

fn parse_summary(v: &serde_json::Value) -> Option<PaneSummary> {
    let id = v.get("pane_id")?.as_str()?.to_string();
    Some(PaneSummary {
        id,
        label: v
            .get("label")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .to_string(),
        role: v
            .get("role")
            .and_then(|x| x.as_str())
            .unwrap_or("worker")
            .to_string(),
        ready: v.get("ready").and_then(|x| x.as_bool()).unwrap_or(false),
        paused: v.get("paused").and_then(|x| x.as_bool()).unwrap_or(false),
        user_active: v
            .get("user_active")
            .and_then(|x| x.as_bool())
            .unwrap_or(false),
        connected: v
            .get("connected")
            .and_then(|x| x.as_bool())
            .unwrap_or(false),
        idle_for_secs: v.get("idle_for_secs").and_then(|x| x.as_i64()).unwrap_or(0),
        ack: v
            .get("last_bus_ack_id")
            .and_then(|x| x.as_u64())
            .unwrap_or(0),
        cols: v.get("cols").and_then(|x| x.as_u64()).unwrap_or(80) as u16,
        rows: v.get("rows").and_then(|x| x.as_u64()).unwrap_or(24) as u16,
        headless: v.get("headless").and_then(|x| x.as_bool()).unwrap_or(false),
        headless_state: v
            .get("headless_state")
            .and_then(|x| x.as_str())
            .map(str::to_string),
        // S2.5 / H6 passthrough — tolerant of absence (older / pre-H6 broker).
        cwd: v.get("cwd").and_then(|x| x.as_str()).map(str::to_string),
        topic: v.get("topic").and_then(|x| x.as_str()).map(str::to_string),
        model: v.get("model").and_then(|x| x.as_str()).map(str::to_string),
        visible: v.get("visible").and_then(|x| x.as_bool()),
        started_at_ms: v.get("started_at_ms").and_then(|x| x.as_i64()),
        // The broker roster key is `console_active_by` (S2.5); accept the H7
        // pane-field name `console_active_client` as a fallback so the bridge is
        // robust to whichever name the broker's H6/H7 lands with.
        console_active_by: v
            .get("console_active_by")
            .or_else(|| v.get("console_active_client"))
            .and_then(|x| x.as_str())
            .map(str::to_string),
    })
}

/// Poll the broker roster every second; reconcile per-pane upstream tasks;
/// broadcast roster changes to browsers.
pub async fn roster_loop(state: AppState) {
    let mut ticker = tokio::time::interval(Duration::from_secs(1));
    ticker.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
    let mut last_json = String::new();
    let mut fails = 0u32;
    // Fleet Inbox cursor (S4.5 / H17): the broker question-store seq we've fanned
    // out through. Starts at 0 so a fresh bridge surfaces the current questions.
    let mut last_q_seq: u64 = 0;
    // Re-announce the console endpoint (H4 / S3.3) on the first successful poll
    // and every ~30 s after, so a broker restart (which drops the in-memory
    // announce) recovers within 30 s.
    let mut announce_tick: u32 = 0;
    loop {
        ticker.tick().await;
        let values = match broker::get_panes(&state).await {
            Ok(v) => {
                fails = 0;
                state.broker_online.store(true, Ordering::Relaxed);
                v
            }
            Err(e) => {
                fails += 1;
                tracing::debug!("roster poll failed ({fails}): {e}");
                // After a short grace window, declare the broker offline ONCE:
                // mark the known panes disconnected so the UI shows a real
                // outage instead of a frozen-but-live-looking fleet.
                if fails == 3 {
                    state.broker_online.store(false, Ordering::Relaxed);
                    let stale: Vec<PaneSummary> = state
                        .roster
                        .load()
                        .iter()
                        .map(|p| {
                            let mut p = p.clone();
                            p.connected = false;
                            p
                        })
                        .collect();
                    state.roster.store(Arc::new(stale.clone()));
                    let identity = state.identity.load();
                    let summary = state.summary.load();
                    let inbox = state.inbox.load();
                    fan(
                        &state,
                        roster_envelope(&stale, false, &identity, &summary, &inbox),
                    );
                    last_json = String::from("__offline__");
                }
                continue;
            }
        };
        let summaries: Vec<PaneSummary> = values.iter().filter_map(parse_summary).collect();
        let live: HashSet<String> = summaries.iter().map(|s| s.id.clone()).collect();

        // Start upstream tasks for new panes.
        for s in &summaries {
            if !state.hubs.contains_key(&s.id) {
                let hub = Arc::new(PaneHub::new());
                let handle = tokio::spawn(pane_upstream(state.clone(), s.id.clone(), hub.clone()));
                *hub.task.lock().unwrap() = Some(handle);
                state.hubs.insert(s.id.clone(), hub);
                tracing::info!(pane = %s.id, label = %s.label, "tracking pane");
            }
        }
        // Stop tasks for panes that vanished.
        let gone: Vec<String> = state
            .hubs
            .iter()
            .map(|e| e.key().clone())
            .filter(|k| !live.contains(k))
            .collect();
        for id in gone {
            if let Some((_, hub)) = state.hubs.remove(&id) {
                if let Some(t) = hub.task.lock().unwrap().take() {
                    t.abort();
                }
                tracing::info!(pane = %id, "pane gone");
            }
        }

        state.roster.store(Arc::new(summaries.clone()));

        // Refresh the embedded ship identity + Mission (H10) into AppState, so
        // the browser-connect initial send reads the same values. Both are cheap
        // loopback GETs; on a transient failure keep the last-known value rather
        // than blanking it. Strip identity's volatile `now_ms` so the envelope
        // only changes on a real change (the console uses its own clock).
        if let Ok(mut id) = broker::get_json(&state, "/identity").await {
            if let Some(obj) = id.as_object_mut() {
                obj.remove("now_ms");
            }
            state.identity.store(Arc::new(id));
        }
        if let Ok(sm) = broker::get_json(&state, "/summary").await {
            state.summary.store(Arc::new(sm));
        }

        // Fleet Inbox delta poll (S4.5 / H17): fan a `question{event}` envelope
        // to every console for each question whose store-seq advanced past our
        // cursor. The broker re-stamps a question's seq on every state change, so
        // opens, answers, acks, withdrawals and expiries all arrive as deltas.
        if let Ok(resp) = broker::get_json(&state, &format!("/questions?since={last_q_seq}")).await
        {
            if let Some(items) = resp.get("questions").and_then(|q| q.as_array()) {
                for q in items {
                    fan(&state, question_envelope(q));
                }
            }
            if let Some(seq) = resp.get("seq").and_then(serde_json::Value::as_u64) {
                last_q_seq = seq;
            }
            // OP-15: record the ABSOLUTE pending state with our own observation
            // stamp. Only on a poll that actually returned — a failed poll must
            // leave the previous snapshot to age, never overwrite it with a zero.
            let mut snap = resp.clone();
            if let Some(o) = snap.as_object_mut() {
                o.remove("questions"); // the deltas are fanned separately
                o.insert("observed_at".into(), json!(crate::now_millis()));
            }
            state.inbox.store(Arc::new(snap));
        }

        // Refresh the console peer cache (S4.2) from GET /pairing/clients/active
        // (bridge token). On a failed poll we DON'T replace it — the existing
        // snapshot ages past its 30 s TTL and the auth path fails closed (503),
        // never silently keeping a revoked credential.
        if let Ok(resp) = broker::get_json_bridge_token(&state, "/pairing/clients/active").await {
            if let Some(clients) = resp.get("clients").and_then(|c| c.as_array()) {
                let now = crate::now_millis() as u64;
                let records: Vec<(String, console_auth::PeerRecord)> =
                    clients.iter().filter_map(peer_from_active_client).collect();
                let mut cache = console_auth::PeerCache::new();
                cache.refresh(records, now);
                state.peers.store(Arc::new(cache));
            }
        }

        // Re-announce the console endpoint to the broker (H4 / S3.3).
        if announce_tick == 0 {
            broker::announce(&state).await;
        }
        announce_tick = (announce_tick + 1) % 30;

        // Dedup on the FULL envelope so an identity or summary change also
        // re-broadcasts, not only a pane change.
        let identity = state.identity.load();
        let summary = state.summary.load();
        let inbox = state.inbox.load();
        let envelope = roster_envelope(&summaries, true, &identity, &summary, &inbox);
        if envelope != last_json {
            last_json = envelope.clone();
            fan(&state, envelope);
        }
    }
}

/// One pane's upstream loop. Prefers colour; falls back to mono; retries
/// colour forever (so it upgrades automatically after the broker restart).
/// Aborted by `roster_loop` when the pane disappears.
async fn pane_upstream(state: AppState, id: String, hub: Arc<PaneHub>) {
    loop {
        match connect_output(&state, &id).await {
            Ok(stream) => stream_colour(&state, &id, &hub, stream).await,
            Err(e) => {
                tracing::debug!(pane = %id, "no colour stream ({e}); mono fallback");
                mono_fallback(&state, &id, &hub).await;
            }
        }
        tokio::time::sleep(Duration::from_millis(500)).await;
    }
}

async fn connect_output(state: &AppState, id: &str) -> anyhow::Result<UpstreamWs> {
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    use tokio_tungstenite::tungstenite::http::header::AUTHORIZATION;
    let url = format!("{}/panes/{}/output", state.broker_ws, id);
    let mut req = url.into_client_request()?;
    req.headers_mut().insert(
        AUTHORIZATION,
        format!("Bearer {}", state.broker_token).parse()?,
    );
    let (stream, _resp) = connect_async(req).await?;
    Ok(stream)
}

async fn stream_colour(state: &AppState, id: &str, hub: &Arc<PaneHub>, mut stream: UpstreamWs) {
    let mut first = true;
    while let Some(msg) = stream.next().await {
        match msg {
            Ok(WsMessage::Binary(bytes)) => {
                if first {
                    // First frame is the broker's ring snapshot — reset.
                    let seq = hub.reset(&bytes);
                    fan(state, snap_envelope(id, &bytes, seq));
                    first = false;
                } else {
                    let seq = hub.append(&bytes);
                    fan(state, out_envelope(id, &bytes, seq));
                }
            }
            Ok(WsMessage::Close(_)) | Err(_) => break,
            _ => {}
        }
    }
}

/// Plain-text fallback: poll the viewport, repaint on change. Returns after a
/// bounded window so the caller re-probes the colour endpoint.
async fn mono_fallback(state: &AppState, id: &str, hub: &Arc<PaneHub>) {
    let mut ticker = tokio::time::interval(Duration::from_millis(200));
    let mut last = String::new();
    let deadline = crate::now_millis() + 30_000;
    loop {
        ticker.tick().await;
        if crate::now_millis() > deadline {
            return;
        }
        match broker::get_screen(state, id).await {
            Ok(text) => {
                if text != last {
                    last = text.clone();
                    let painted = paint_plain(&text);
                    let seq = hub.reset(painted.as_bytes());
                    fan(state, snap_envelope(id, painted.as_bytes(), seq));
                }
            }
            Err(_) => return,
        }
    }
}

/// Wrap a plain-text viewport into a full-screen repaint for xterm: clear
/// screen + scrollback, home the cursor, then the text with CRLF line ends.
fn paint_plain(text: &str) -> String {
    format!("\x1b[2J\x1b[3J\x1b[H{}", text.replace('\n', "\r\n"))
}

/// `GET /ws` — one multiplexed WS per browser. Cookie-gated by the
/// `require_session` middleware before the upgrade completes.
pub async fn browser_ws(
    State(state): State<AppState>,
    ConnectInfo(addr): ConnectInfo<SocketAddr>,
    headers: HeaderMap,
    ws: WebSocketUpgrade,
) -> Response {
    let ip = client_ip(&headers, &addr);
    ws.on_upgrade(move |socket| browser_conn(state, socket, ip))
}

/// Source IP of a browser viewer — the WireGuard peer address, or the first
/// `X-Forwarded-For` hop if the bridge is fronted by a proxy.
fn client_ip(headers: &HeaderMap, addr: &SocketAddr) -> String {
    if let Some(xff) = headers.get("x-forwarded-for").and_then(|v| v.to_str().ok()) {
        let first = xff.split(',').next().unwrap_or("").trim();
        if !first.is_empty() {
            return first.to_string();
        }
    }
    addr.ip().to_string()
}

fn clients_list(state: &AppState) -> Vec<ClientInfo> {
    let mut v: Vec<ClientInfo> = state.clients.iter().map(|e| e.value().clone()).collect();
    v.sort_by_key(|c| c.id);
    v
}
fn clients_envelope(state: &AppState) -> String {
    json!({ "t": "clients", "clients": clients_list(state) }).to_string()
}
fn whoami_envelope(id: u64, ip: &str) -> String {
    json!({ "t": "whoami", "id": id, "ip": ip }).to_string()
}
fn broadcast_clients(state: &AppState) {
    let _ = state.fan_tx.send(clients_envelope(state));
}

async fn browser_conn(state: AppState, socket: WebSocket, ip: String) {
    let (mut tx, mut rx) = socket.split();
    let id = state.next_client_id.fetch_add(1, Ordering::Relaxed);
    state.clients.insert(
        id,
        ClientInfo {
            id,
            ip: ip.clone(),
            since_ms: crate::now_millis(),
        },
    );
    let mut sub = state.fan_tx.subscribe();
    broadcast_clients(&state); // tell the other viewers a new one joined
    tracing::info!(client = id, %ip, "viewer connected");

    // Initial paint: who-am-I + the current viewer list + recent bus traffic,
    // then roster + snapshots.
    let _ = tx.send(AxMessage::Text(whoami_envelope(id, &ip))).await;
    let _ = tx.send(AxMessage::Text(clients_envelope(&state))).await;
    let _ = tx
        .send(AxMessage::Text(crate::bus::bus_snapshot(&state)))
        .await;
    let _ = send_initial(&state, &mut tx).await;

    // This connection's pane-output subscription (flag-wire v1 sub/unsub).
    // `None` = every pane (the default); `Some(set)` = only those panes' snap/out.
    // The control plane (roster/question/clients/bus) is never filtered.
    let mut sub_filter: Option<std::collections::HashSet<String>> = None;
    loop {
        tokio::select! {
            recv = sub.recv() => match recv {
                Ok(msg) => {
                    if passes_sub_filter(&msg, &sub_filter)
                        && tx.send(AxMessage::Text(msg)).await.is_err()
                    {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Lagged(_)) => {
                    if send_initial(&state, &mut tx).await.is_err() {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Closed) => break,
            },
            inbound = rx.next() => match inbound {
                Some(Ok(AxMessage::Close(_))) | None => break,
                Some(Err(_)) => break,
                Some(Ok(AxMessage::Text(txt))) => {
                    if handle_inbound(&state, &txt, &mut sub_filter, &mut tx).await.is_err() {
                        break;
                    }
                }
                Some(Ok(_)) => {} // WS-level ping/pong/binary — axum handles control frames
            }
        }
    }

    state.clients.remove(&id);
    broadcast_clients(&state); // tell the other viewers this one left
    tracing::info!(client = id, "viewer disconnected");
}

/// Pull the `panes:[…]` string array out of a `sub`/`unsub` frame.
fn pane_ids(v: &serde_json::Value) -> Vec<String> {
    v.get("panes")
        .and_then(|p| p.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|x| x.as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default()
}

/// Handle one inbound flag-wire frame from a console (`ping`/`sub`/`unsub`).
/// Non-JSON or unknown `t` values are ignored. On `sub`, a fresh snapshot is sent
/// for each newly-subscribed pane so the console paints it immediately.
async fn handle_inbound(
    state: &AppState,
    txt: &str,
    sub_filter: &mut Option<std::collections::HashSet<String>>,
    tx: &mut futures_util::stream::SplitSink<WebSocket, AxMessage>,
) -> Result<(), ()> {
    let v: serde_json::Value = match serde_json::from_str(txt) {
        Ok(v) => v,
        Err(_) => return Ok(()), // ignore non-JSON chatter
    };
    match v.get("t").and_then(|t| t.as_str()) {
        Some("ping") => {
            let pong = match v.get("ts") {
                Some(ts) => json!({ "t": "pong", "ts": ts }),
                None => json!({ "t": "pong" }),
            };
            tx.send(AxMessage::Text(pong.to_string()))
                .await
                .map_err(|_| ())?;
        }
        Some("sub") => {
            if v.get("all").and_then(|a| a.as_bool()).unwrap_or(false) {
                *sub_filter = None; // subscribe to every pane
            } else {
                let set = sub_filter.get_or_insert_with(std::collections::HashSet::new);
                let mut newly = Vec::new();
                for id in pane_ids(&v) {
                    if set.insert(id.clone()) {
                        newly.push(id);
                    }
                }
                // Paint each newly-subscribed pane from its current ring.
                for id in newly {
                    if let Some(hub) = state.hubs.get(&id) {
                        let (buf, seq) = hub.snapshot();
                        if !buf.is_empty() {
                            tx.send(AxMessage::Text(snap_envelope(&id, &buf, seq)))
                                .await
                                .map_err(|_| ())?;
                        }
                    }
                }
            }
        }
        Some("unsub") => {
            let panes = pane_ids(&v);
            if panes.is_empty() {
                *sub_filter = None; // empty unsub = back to every pane
            } else if let Some(set) = sub_filter.as_mut() {
                for p in panes {
                    set.remove(&p);
                }
            }
        }
        _ => {} // unknown frame — ignore (forward-compatible)
    }
    Ok(())
}

/// Send the current roster + each pane's snapshot (initial paint / resync).
/// Collects from the DashMap first so no map guard is held across an await.
async fn send_initial(
    state: &AppState,
    tx: &mut futures_util::stream::SplitSink<WebSocket, AxMessage>,
) -> Result<(), ()> {
    let panes = state.roster.load().as_ref().clone();
    let online = state
        .broker_online
        .load(std::sync::atomic::Ordering::Relaxed);
    let identity = state.identity.load();
    let summary = state.summary.load();
    let inbox = state.inbox.load();
    tx.send(AxMessage::Text(roster_envelope(
        &panes, online, &identity, &summary, &inbox,
    )))
    .await
    .map_err(|_| ())?;
    // Current Fleet Inbox state (S4.5 / H17): a freshly-connected console sees
    // every question the store still holds, then receives deltas via the roster
    // loop's fan-out. `since=0` returns the full current set.
    if let Ok(resp) = broker::get_json(state, "/questions?since=0").await {
        if let Some(items) = resp.get("questions").and_then(|q| q.as_array()) {
            for q in items {
                tx.send(AxMessage::Text(question_envelope(q)))
                    .await
                    .map_err(|_| ())?;
            }
        }
    }
    let snaps: Vec<(String, Vec<u8>, u64)> = state
        .hubs
        .iter()
        .map(|e| {
            let (buf, seq) = e.value().snapshot();
            (e.key().clone(), buf, seq)
        })
        .collect();
    for (id, snap, seq) in snaps {
        if !snap.is_empty() {
            tx.send(AxMessage::Text(snap_envelope(&id, &snap, seq)))
                .await
                .map_err(|_| ())?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_summary_passes_through_h6_roster_fields() {
        // A broker roster row carrying the S2.5 / H6 fields.
        let v = json!({
            "pane_id": "p-1",
            "label": "w2",
            "role": "worker",
            "ready": true,
            "cwd": "/home/reviewer/src/cso-w2",
            "topic": "bridge + shared crates",
            "model": "claude-opus-4-8",
            "visible": true,
            "started_at_ms": 1_725_000_000_000i64,
            "console_active_by": "captain-laptop"
        });
        let s = parse_summary(&v).expect("parse");
        assert_eq!(s.cwd.as_deref(), Some("/home/reviewer/src/cso-w2"));
        assert_eq!(s.topic.as_deref(), Some("bridge + shared crates"));
        assert_eq!(s.model.as_deref(), Some("claude-opus-4-8"));
        assert_eq!(s.visible, Some(true));
        assert_eq!(s.started_at_ms, Some(1_725_000_000_000));
        assert_eq!(s.console_active_by.as_deref(), Some("captain-laptop"));

        // The fields round-trip through the browser-facing JSON.
        let out = serde_json::to_value(&s).unwrap();
        assert_eq!(out["topic"], "bridge + shared crates");
        assert_eq!(out["model"], "claude-opus-4-8");
        assert_eq!(out["console_active_by"], "captain-laptop");
    }

    #[test]
    fn parse_summary_tolerates_pre_h6_broker() {
        // An older broker roster row with none of the new fields.
        let v = json!({ "pane_id": "p-2", "label": "old", "role": "controller", "ready": false });
        let s = parse_summary(&v).expect("parse");
        assert!(s.cwd.is_none() && s.topic.is_none() && s.model.is_none());
        assert!(s.visible.is_none() && s.started_at_ms.is_none() && s.console_active_by.is_none());
        // Absent optionals are OMITTED from the wire, not sent as null.
        let out = serde_json::to_value(&s).unwrap();
        assert!(out.get("topic").is_none(), "absent field must be omitted");
        assert!(out.get("model").is_none());
        assert!(out.get("console_active_by").is_none());
    }

    #[test]
    fn parse_summary_console_active_client_fallback() {
        // The H7 pane-field name is accepted as a fallback for console_active_by.
        let v = json!({
            "pane_id": "p-3", "label": "w1", "role": "worker",
            "console_active_client": "phone"
        });
        let s = parse_summary(&v).expect("parse");
        assert_eq!(s.console_active_by.as_deref(), Some("phone"));
    }

    #[test]
    fn question_event_maps_open_to_opened() {
        assert_eq!(question_event("open"), "opened");
        // Every other status passes through unchanged.
        let mut n = 0;
        for s in ["answered", "acked", "withdrawn", "expired"] {
            assert_eq!(question_event(s), s);
            n += 1;
        }
        assert_eq!(n, 4, "non-vacuity: scanned every non-open status");
    }

    #[test]
    fn question_envelope_wraps_object_with_event() {
        let q = json!({
            "schema": "nostromo.question/1", "id": "DALLAS-q17", "status": "open",
            "severity": "high", "question": "merge #6931 before or after?"
        });
        let v: serde_json::Value = serde_json::from_str(&question_envelope(&q)).unwrap();
        assert_eq!(v["t"], "question");
        assert_eq!(v["event"], "opened");
        assert_eq!(v["question"]["id"], "DALLAS-q17");
        // The rich-QUESTIONS UX fields (context + recommended options) must flow through the
        // fanout to the console VERBATIM — the envelope embeds the broker Question unchanged.
        let rich = json!({
            "id": "RIPLEY-q3", "status": "open", "severity": "high",
            "question": "Merge #6931 before or after the cert run?",
            "context": "The cert run rotates the console TLS identity; #6931 changes the asset path.",
            "options": [{"key": 1, "label": "After", "effect": "safest", "recommended": true}]
        });
        let rv: serde_json::Value = serde_json::from_str(&question_envelope(&rich)).unwrap();
        assert!(
            rv["question"]["context"].as_str().unwrap().len() > 20,
            "context flows through the fanout to the console"
        );
        assert_eq!(
            rv["question"]["options"][0]["recommended"], true,
            "recommended flows through"
        );
        // An answered delta reports event "answered".
        let a = json!({"id": "DALLAS-q17", "status": "answered"});
        let va: serde_json::Value = serde_json::from_str(&question_envelope(&a)).unwrap();
        assert_eq!(va["event"], "answered");
        // A malformed question with no status defaults to opened, never panics.
        let m: serde_json::Value = serde_json::from_str(&question_envelope(&json!({}))).unwrap();
        assert_eq!(m["event"], "opened");
    }

    #[test]
    fn snap_out_pane_id_extracts_only_pane_streams() {
        // Real snap/out envelopes → their pane id.
        let snap = snap_envelope("pane-abc", b"hello", 3);
        assert_eq!(snap_out_pane_id(&snap).as_deref(), Some("pane-abc"));
        let out = out_envelope("pane-xyz", b"delta", 4);
        assert_eq!(snap_out_pane_id(&out).as_deref(), Some("pane-xyz"));
        // Control-plane frames are NOT pane streams → None (always delivered).
        assert_eq!(snap_out_pane_id(&json!({"t":"roster"}).to_string()), None);
        assert_eq!(
            snap_out_pane_id(&question_envelope(&json!({"id":"q","status":"open"}))),
            None
        );
        assert_eq!(snap_out_pane_id("not json at all"), None);
    }

    #[test]
    fn passes_sub_filter_gates_pane_streams_only() {
        let snap_a = snap_envelope("a", b"x", 1);
        let out_b = out_envelope("b", b"y", 2);
        let roster = json!({"t":"roster"}).to_string();
        // None = subscribed to all: everything passes.
        assert!(passes_sub_filter(&snap_a, &None));
        assert!(passes_sub_filter(&out_b, &None));
        // Some({a}): pane a passes, pane b filtered, control plane still passes.
        let mut set = std::collections::HashSet::new();
        set.insert("a".to_string());
        let f = Some(set);
        assert!(passes_sub_filter(&snap_a, &f), "subscribed pane delivered");
        assert!(!passes_sub_filter(&out_b, &f), "unsubscribed pane filtered");
        assert!(
            passes_sub_filter(&roster, &f),
            "control plane always delivered"
        );
    }

    #[test]
    fn peer_from_active_client_maps_broker_shape() {
        let c = json!({
            "client_id": "cid-9", "cred_sha256": "abcdef", "scope": "control",
            "control_open": true, "expires_at": 1_800_000_000_000i64, "label": "laptop"
        });
        let (key, peer) = peer_from_active_client(&c).expect("maps");
        assert_eq!(key, "abcdef");
        assert_eq!(peer.client_id, "cid-9");
        assert_eq!(peer.label, "laptop");
        assert_eq!(peer.scope, console_auth::Scope::Control);
        assert!(!peer.revoked);
        assert_eq!(peer.expires_at_ms, Some(1_800_000_000_000));
        assert_eq!(
            peer.control_window_until_ms, None,
            "control_open=true → open window"
        );
        // control_open=false → a closed window (Some(0) degrades to view).
        let closed = json!({"client_id":"c","cred_sha256":"h","scope":"xo","control_open":false,"expires_at":1});
        assert_eq!(
            peer_from_active_client(&closed)
                .unwrap()
                .1
                .control_window_until_ms,
            Some(0)
        );
        // No cred_sha256 (never minted) or unknown scope → skipped.
        assert!(peer_from_active_client(&json!({"client_id":"c","scope":"control"})).is_none());
        assert!(peer_from_active_client(&json!({"cred_sha256":"h","scope":"admin"})).is_none());
    }

    #[test]
    fn pane_ids_parses_the_panes_array() {
        assert_eq!(
            pane_ids(&json!({"t":"sub","panes":["a","b","c"]})),
            vec!["a".to_string(), "b".to_string(), "c".to_string()]
        );
        assert!(pane_ids(&json!({"t":"unsub"})).is_empty());
        assert!(pane_ids(&json!({"t":"sub","panes":[]})).is_empty());
    }

    /// OP-15: the roster's `inbox` block must never let "I cannot see this ship"
    /// be read as "nothing is pending". A pending question that the console cannot
    /// see is the whole incident, so the three states must be distinguishable on
    /// the wire: never-polled, fresh, and stale-with-a-last-known-count.
    #[test]
    fn roster_inbox_block_separates_unknown_from_zero() {
        let now = 1_000_000i64;

        // (a) the bridge has never had a successful questions poll → UNKNOWN.
        // `open` must be null, NOT 0 — a console rendering this shows "?" not "0".
        let never = inbox_block(&serde_json::Value::Null, now);
        assert_eq!(never["fresh"], false);
        assert!(
            never["open"].is_null(),
            "never-polled must not report a count: {never}"
        );
        assert!(never["stale_for_ms"].is_null());

        // (b) a poll that just returned → FRESH, with the absolute pending state.
        let polled = json!({
            "open": 2,
            "open_ids": ["DALLAS-q17", "DALLAS-q18"],
            "oldest_open_asked_at": 900_000,
            "served_at": now - 200,
            "observed_at": now - 200,
        });
        let fresh = inbox_block(&polled, now);
        assert_eq!(fresh["fresh"], true);
        assert_eq!(fresh["open"], 2);
        assert_eq!(fresh["open_ids"][0], "DALLAS-q17");
        assert_eq!(fresh["oldest_open_asked_at"], 900_000);
        assert_eq!(fresh["stale_for_ms"], 200);

        // (c) the same snapshot after the broker went away → STALE, and the count
        // is explicitly last-known, not current. This is the 36-minute case.
        let gone = inbox_block(&polled, now + 36 * 60 * 1000);
        assert_eq!(gone["fresh"], false, "an aged snapshot is not fresh");
        assert_eq!(gone["open"], 2, "last-known count is still reported…");
        assert_eq!(
            gone["stale_for_ms"],
            36 * 60 * 1000 + 200,
            "…alongside exactly how stale it is"
        );

        // (d) a genuinely empty inbox, freshly polled, is a REAL zero — and is
        // distinguishable from (a) by `fresh`, which is the property that matters.
        let empty = inbox_block(
            &json!({"open": 0, "open_ids": [], "served_at": now, "observed_at": now}),
            now,
        );
        assert_eq!(empty["fresh"], true);
        assert_eq!(empty["open"], 0);
        assert_ne!(
            empty["fresh"], never["fresh"],
            "a real 0 and a cannot-see must never look the same"
        );

        // The boundary is the documented one.
        let edge = inbox_block(&polled, now - 200 + INBOX_FRESH_MS);
        assert_eq!(
            edge["fresh"], true,
            "exactly at the threshold is still fresh"
        );
        let over = inbox_block(&polled, now - 200 + INBOX_FRESH_MS + 1);
        assert_eq!(over["fresh"], false, "one ms past it is not");
    }

    /// The block reaches the console on the frame it already consumes.
    #[test]
    fn roster_envelope_carries_the_inbox_block() {
        let panes: Vec<PaneSummary> = vec![];
        let nul = serde_json::Value::Null;
        let polled = json!({
            "open": 3, "open_ids": ["R-q1","R-q2","R-q3"],
            "served_at": 10, "observed_at": crate::now_millis(),
        });
        let v: serde_json::Value =
            serde_json::from_str(&roster_envelope(&panes, true, &nul, &nul, &polled)).unwrap();
        assert_eq!(v["t"], "roster");
        assert_eq!(
            v["inbox"]["open"], 3,
            "the roster carries the pending count"
        );
        assert_eq!(v["inbox"]["fresh"], true);
        assert_eq!(v["inbox"]["open_ids"].as_array().map(Vec::len), Some(3));
        // Even when the BROKER is offline the frame still carries an inbox block,
        // so the console always has something to reason about rather than nothing.
        let off: serde_json::Value =
            serde_json::from_str(&roster_envelope(&panes, false, &nul, &nul, &nul)).unwrap();
        assert_eq!(off["broker"], "offline");
        assert_eq!(off["inbox"]["fresh"], false);
        assert!(off["inbox"]["open"].is_null());
    }

    #[test]
    fn roster_envelope_embeds_identity_and_summary() {
        // H10: the console gets identity + Mission in the same frame as its panes.
        let panes: Vec<PaneSummary> = vec![];
        let identity =
            json!({"schema": "nostromo.identity/1", "login": "operator2", "hostname": "box"});
        let summary =
            json!({"schema": "nostromo.harness-summary/1", "plan": {"name": "Flag Bridge"}});
        let s = roster_envelope(&panes, true, &identity, &summary, &serde_json::Value::Null);
        let v: serde_json::Value = serde_json::from_str(&s).unwrap();
        assert_eq!(v["t"], "roster");
        assert_eq!(v["broker"], "online");
        assert_eq!(v["identity"]["login"], "operator2");
        assert_eq!(v["summary"]["plan"]["name"], "Flag Bridge");
        // Offline path still carries the last-known identity/summary.
        let s2 = roster_envelope(&panes, false, &identity, &summary, &serde_json::Value::Null);
        let v2: serde_json::Value = serde_json::from_str(&s2).unwrap();
        assert_eq!(v2["broker"], "offline");
        assert_eq!(v2["identity"]["login"], "operator2");
    }
}
