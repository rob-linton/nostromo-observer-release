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
            ring: Mutex::new(Ring { buf: Vec::new(), seq: 0 }),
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
fn roster_envelope(
    panes: &[PaneSummary],
    broker_online: bool,
    identity: &serde_json::Value,
    summary: &serde_json::Value,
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
    })
    .to_string()
}

fn fan(state: &AppState, msg: String) {
    let _ = state.fan_tx.send(msg);
}

fn parse_summary(v: &serde_json::Value) -> Option<PaneSummary> {
    let id = v.get("pane_id")?.as_str()?.to_string();
    Some(PaneSummary {
        id,
        label: v.get("label").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        role: v.get("role").and_then(|x| x.as_str()).unwrap_or("worker").to_string(),
        ready: v.get("ready").and_then(|x| x.as_bool()).unwrap_or(false),
        paused: v.get("paused").and_then(|x| x.as_bool()).unwrap_or(false),
        user_active: v.get("user_active").and_then(|x| x.as_bool()).unwrap_or(false),
        connected: v.get("connected").and_then(|x| x.as_bool()).unwrap_or(false),
        idle_for_secs: v.get("idle_for_secs").and_then(|x| x.as_i64()).unwrap_or(0),
        ack: v.get("last_bus_ack_id").and_then(|x| x.as_u64()).unwrap_or(0),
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
                    fan(&state, roster_envelope(&stale, false, &identity, &summary));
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

        // Dedup on the FULL envelope so an identity or summary change also
        // re-broadcasts, not only a pane change.
        let identity = state.identity.load();
        let summary = state.summary.load();
        let envelope = roster_envelope(&summaries, true, &identity, &summary);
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
        ClientInfo { id, ip: ip.clone(), since_ms: crate::now_millis() },
    );
    let mut sub = state.fan_tx.subscribe();
    broadcast_clients(&state); // tell the other viewers a new one joined
    tracing::info!(client = id, %ip, "viewer connected");

    // Initial paint: who-am-I + the current viewer list + recent bus traffic,
    // then roster + snapshots.
    let _ = tx.send(AxMessage::Text(whoami_envelope(id, &ip))).await;
    let _ = tx.send(AxMessage::Text(clients_envelope(&state))).await;
    let _ = tx.send(AxMessage::Text(crate::bus::bus_snapshot(&state))).await;
    let _ = send_initial(&state, &mut tx).await;

    loop {
        tokio::select! {
            recv = sub.recv() => match recv {
                Ok(msg) => {
                    if tx.send(AxMessage::Text(msg)).await.is_err() {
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
                Some(Ok(_)) => {}
            }
        }
    }

    state.clients.remove(&id);
    broadcast_clients(&state); // tell the other viewers this one left
    tracing::info!(client = id, "viewer disconnected");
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
    tx.send(AxMessage::Text(roster_envelope(
        &panes, online, &identity, &summary,
    )))
    .await
    .map_err(|_| ())?;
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
    fn roster_envelope_embeds_identity_and_summary() {
        // H10: the console gets identity + Mission in the same frame as its panes.
        let panes: Vec<PaneSummary> = vec![];
        let identity =
            json!({"schema": "nostromo.identity/1", "login": "operator2", "hostname": "box"});
        let summary =
            json!({"schema": "nostromo.harness-summary/1", "plan": {"name": "Flag Bridge"}});
        let s = roster_envelope(&panes, true, &identity, &summary);
        let v: serde_json::Value = serde_json::from_str(&s).unwrap();
        assert_eq!(v["t"], "roster");
        assert_eq!(v["broker"], "online");
        assert_eq!(v["identity"]["login"], "operator2");
        assert_eq!(v["summary"]["plan"]["name"], "Flag Bridge");
        // Offline path still carries the last-known identity/summary.
        let s2 = roster_envelope(&panes, false, &identity, &summary);
        let v2: serde_json::Value = serde_json::from_str(&s2).unwrap();
        assert_eq!(v2["broker"], "offline");
        assert_eq!(v2["identity"]["login"], "operator2");
    }
}
