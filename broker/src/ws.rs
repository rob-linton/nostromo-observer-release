//! WebSocket handler — bridges the broker registry to a `term` client.

use crate::error::AppError;
use crate::registry::{
    PaneId, PaneState, Role, ServerToTerm, WATCHDOG_INTERVAL_SECS, WEDGE_FORCE_CLOSE_MS,
};
use crate::state::AppState;
use crate::time_util::now_millis;

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Path, Query, State,
    },
    response::IntoResponse,
};
use std::collections::HashMap;
use bytes::Bytes;
use futures_util::{sink::SinkExt, stream::StreamExt};
use serde::{Deserialize, Serialize};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::broadcast;

/// Message types the term sends to the broker.
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum TermToServer {
    /// Raw pty bytes (base64). Appended to the raw ring.
    Output {
        seq: Option<u64>,
        bytes_b64: String,
    },
    /// Plain-text snapshot of the current viewport. Replaces screen_text and
    /// appends to the text ring.
    Screen {
        seq: Option<u64>,
        cols: u16,
        rows: u16,
        text: String,
    },
    /// One-shot: terminal observed a stable prompt.
    Ready,
    /// User typed a local keystroke (debounced on the term side).
    UserInputMarker,
    /// Liveness probe sent by the term every ~8s. Has no payload action;
    /// the act of *receiving* it proves the term's WS-receive isolate
    /// is alive (i.e. not wedged). Term builds <= 2026-05-13 don't emit
    /// this; the broker's watchdog falls back to silence-based detection
    /// in that case, which works equally well for any kind of wedge.
    Heartbeat,
    /// User toggled paused via Cmd+P. Broker echoes a Paused message back so
    /// the title bar reflects state changes from any source.
    Paused {
        paused: bool,
    },
    Resize {
        cols: u16,
        rows: u16,
    },
    /// B5: the term reports its window visibility changed (launch-hide, or a
    /// `SetVisible`). The term is the source of truth for `PaneState.visible`.
    Visibility {
        visible: bool,
    },
    /// Term confirms it received + injected a bus event. Advances the pane's
    /// `last_bus_ack_id` so the broker stops considering that event undelivered.
    BusAck {
        id: u64,
    },
    /// Reply to `ServerToTerm::QueryGeometry`: this pane's current window
    /// geometry. All coordinates are top-left global (native normalizes them).
    /// Forwarded to the in-flight `save`-layout collector keyed by `req_id`.
    Geometry {
        req_id: u64,
        display: crate::layout::DisplayFingerprint,
        x_rel: i32,
        y_rel: i32,
        w: i32,
        h: i32,
        abs_x: i32,
        abs_y: i32,
    },
    /// Controller-only: toggle usage-failover auto-swap (the AUTO/MANUAL switch
    /// in the ACCOUNTS panel). Ignored from a worker pane.
    SetAutoSwap {
        enabled: bool,
    },
    /// Controller-only: swap the active login to `target_key`'s account now
    /// (the manual "SWAP TO …" affordance). Ignored from a worker pane.
    SwapAccount {
        target_key: String,
    },
    /// Controller-only: include/exclude an account from auto-swap target
    /// selection (the per-account ENABLED/DISABLED toggle). Ignored from a
    /// worker pane.
    SetAccountAutoEnabled {
        account_key: String,
        enabled: bool,
    },
    /// Controller-only: forget an inactive account (the per-account REMOVE in
    /// the ACCOUNTS panel). The broker refuses the active account. Ignored from
    /// a worker pane.
    RemoveAccount {
        account_key: String,
    },
}

pub async fn ws_handler(
    State(state): State<AppState>,
    Path(id): Path<String>,
    ws: WebSocketUpgrade,
) -> Result<impl IntoResponse, AppError> {
    let parsed: PaneId = id.parse().map_err(|_| AppError::PaneNotFound)?;
    let pane = state.registry.get(&parsed).ok_or(AppError::PaneNotFound)?;
    Ok(ws.on_upgrade(move |socket| run_socket(socket, pane, state)))
}

async fn run_socket(socket: WebSocket, pane: Arc<PaneState>, state: AppState) {
    let (mut tx, mut rx) = socket.split();
    let (mut server_to_term, force_close) = pane.open_ws_channel();

    tracing::info!(pane_id=%pane.pane_id, "ws connected");

    // Seed the freshly-connected sidebar with the current fleet roster so its
    // STATUS BOARD populates immediately (events stream in from here forward).
    let _ = pane.try_send(crate::registry::ServerToTerm::GlobalBusFeed {
        event: None,
        roster: crate::bus::build_roster(&state.registry),
    });

    // Seed the current account-usage snapshot too, so the controller's ACCOUNTS
    // panel populates on connect instead of waiting for the next poll cycle.
    let _ = pane.try_send(crate::registry::ServerToTerm::UsageFeed {
        accounts: (*state.usage.load_full()).clone(),
        autoswap: state.usage_autoswap.load(Ordering::Relaxed),
    });

    let pane_for_send = pane.clone();
    let send_task = tokio::spawn(async move {
        while let Some(msg) = server_to_term.recv().await {
            let json = match serde_json::to_string(&msg) {
                Ok(s) => s,
                Err(e) => {
                    tracing::warn!(pane_id=%pane_for_send.pane_id, "serialize fail: {e}");
                    continue;
                }
            };
            if tx.send(Message::Text(json)).await.is_err() {
                break;
            }
        }
    });

    // Wedge watchdog: scans last_term_to_server_at_ms every WATCHDOG_INTERVAL_SECS.
    // When silence exceeds WEDGE_FORCE_CLOSE_MS on a still-connected WS, the
    // term's Dart isolate is wedged at the application layer (TCP is fine,
    // upper layers have stopped). Force-close so the broker can recover; if
    // the term is alive enough to notice the WS drop, it'll reconnect via
    // broker_client.dart's `_onWsDone → _scheduleReconnect`. If the isolate
    // is fully wedged, the broker at least stops wasting effort on a dead
    // pane and reports it as disconnected.
    let pane_for_watchdog = pane.clone();
    let force_close_for_watchdog = force_close.clone();
    let watchdog = tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(WATCHDOG_INTERVAL_SECS));
        // First tick fires immediately; skip it so we honour the grace
        // period freshly-reconnected panes get from `open_ws_channel`.
        tick.tick().await;
        loop {
            tick.tick().await;
            let silence = now_millis().saturating_sub(
                pane_for_watchdog
                    .last_term_to_server_at_ms
                    .load(Ordering::Relaxed),
            );
            if silence > WEDGE_FORCE_CLOSE_MS {
                tracing::error!(
                    pane_id = %pane_for_watchdog.pane_id,
                    silent_ms = silence,
                    threshold_ms = WEDGE_FORCE_CLOSE_MS,
                    "wedge detected — force-closing WS so term can reconnect"
                );
                force_close_for_watchdog.notify_one();
                return;
            }
        }
    });

    loop {
        tokio::select! {
            frame = rx.next() => {
                let Some(Ok(frame)) = frame else { break; };
                match frame {
                    Message::Text(s) => {
                        if let Err(e) = handle_term_message(&state, &pane, &s).await {
                            tracing::warn!(pane_id=%pane.pane_id, "ws msg err: {e}");
                        }
                    }
                    Message::Binary(_) => { /* unused for now */ }
                    Message::Ping(p) => {
                        // axum handles auto-pongs by default; nothing to do.
                        drop(p);
                    }
                    Message::Pong(_) => {}
                    Message::Close(_) => break,
                }
            }
            _ = force_close.notified() => {
                tracing::info!(pane_id=%pane.pane_id, "ws force-close requested (wedge or channel-full)");
                break;
            }
        }
    }

    watchdog.abort();
    send_task.abort();
    pane.mark_disconnected();
    tracing::info!(pane_id=%pane.pane_id, "ws disconnected");
    if state.registry.retire_if_stopped(&pane) {
        tracing::info!(pane_id=%pane.pane_id, "stopped pane removed on disconnect");
    }
}

/// Hand every `rate_limit_event` line in a headless pane's output chunk to the usage
/// subsystem. A cheap byte check first, so ordinary lines cost one scan.
async fn ingest_usage_lines(state: &AppState, chunk: &[u8]) {
    if !chunk
        .windows(b"rate_limit_event".len())
        .any(|w| w == b"rate_limit_event")
    {
        return;
    }
    for line in String::from_utf8_lossy(chunk).lines() {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(line.trim()) {
            crate::usage::ingest_rate_limit_event(state, &v).await;
        }
    }
}

async fn handle_term_message(
    state: &AppState,
    pane: &Arc<PaneState>,
    raw: &str,
) -> anyhow::Result<()> {
    let msg: TermToServer = serde_json::from_str(raw)?;
    // Any message at all = the term is alive on the WS. Distinct from
    // `bump_activity` because that's also called after broker→term sends.
    pane.bump_term_to_server();
    match msg {
        TermToServer::Output { bytes_b64, .. } => {
            use base64::Engine as _;
            let decoded = base64::engine::general_purpose::STANDARD
                .decode(bytes_b64.as_bytes())
                .unwrap_or_default();
            let chunk = Bytes::from(decoded);
            // A headless pane ships one stream-json line per frame. A `rate_limit_event` line
            // carries the active account's weekly usage, the only usage a long-lived token can
            // give (operator, 23 Dec 2026): credit it to the account (usage.rs).
            // Only a lane on this box's live credentials file: a remote-hands lane runs on its
            // VM's token, which lags the box's active account, so its readings are not the
            // active account's.
            if pane.headless.load(Ordering::Relaxed)
                && !crate::usage::pane_runs_remote(&state.usage_config, &pane.cwd)
            {
                ingest_usage_lines(state, &chunk).await;
            }
            pane.ring_raw.lock().await.push(chunk.clone());
            // Fan the raw coloured bytes out to any read-only observers
            // (the remote-viewer bridge). Never blocks; no subscribers = no-op.
            let _ = pane.output_tx.send(chunk);
            pane.bump_activity();
        }
        TermToServer::Screen {
            cols, rows, text, ..
        } => {
            pane.cols.store(cols as i64, Ordering::Relaxed);
            pane.rows.store(rows as i64, Ordering::Relaxed);
            for line in text.lines() {
                pane.ring_text.lock().await.push(line.to_string());
            }
            *pane.screen_text.lock().await = text;
            pane.bump_activity();
        }
        TermToServer::Ready => {
            pane.ready.store(true, Ordering::Relaxed);
            pane.bump_activity();
            tracing::info!(pane_id=%pane.pane_id, "pane ready");
        }
        TermToServer::UserInputMarker => {
            pane.mark_user_active();
        }
        TermToServer::Heartbeat => {
            // No-op beyond the bump_term_to_server() call at the top of
            // this function. The point of the heartbeat is purely to reset
            // the watchdog's silence timer when a pane has nothing else to
            // ship (e.g. claude is fully idle and not redrawing).
        }
        TermToServer::Paused { paused } => {
            pane.paused.store(paused, Ordering::Relaxed);
            // Echo back so any other observers of this pane (e.g. another
            // controller MCP client) see the update if we add a fan-out later.
            let _ = pane.try_send(ServerToTerm::Paused { paused });
        }
        TermToServer::Resize { cols, rows } => {
            pane.cols.store(cols as i64, Ordering::Relaxed);
            pane.rows.store(rows as i64, Ordering::Relaxed);
        }
        TermToServer::Visibility { visible } => {
            // B5: record the term's actual window visibility and push a
            // roster-only feed so every sidebar reflects the change promptly
            // (the WORKERS n/m count + per-row eye).
            pane.visible.store(visible, Ordering::Relaxed);
            crate::bus::broadcast_global_feed(
                &state,
                None,
                crate::bus::build_roster(&state.registry),
            );
        }
        TermToServer::BusAck { id } => {
            // Advance the high-water mark (monotonic; ignore out-of-order/dup
            // acks) and drop everything acked from the undelivered queue.
            let prev = pane.last_bus_ack_id.load(Ordering::Relaxed);
            if id > prev {
                pane.last_bus_ack_id.store(id, Ordering::Relaxed);
            }
            {
                let mut q = pane.bus_queue.lock().await;
                q.retain(|e| e.id > id);
                pane.bus_queue_len.store(q.len(), Ordering::Relaxed);
            } // drop the bus_queue guard BEFORE building the roster (build_roster
              // is lock-free, but this keeps the no-reentrant-lock rule explicit).
              // Roster-only refresh so every sidebar flips this pane's row QUEUED→ACK.
            crate::bus::broadcast_global_feed(
                state,
                None,
                crate::bus::build_roster(&state.registry),
            );
        }
        TermToServer::Geometry {
            req_id,
            display,
            x_rel,
            y_rel,
            w,
            h,
            abs_x,
            abs_y,
        } => {
            // Forward to the in-flight save collector, if one is still waiting.
            // A reply that arrives after the collector's timeout finds nothing
            // registered and is dropped — harmless.
            if let Some(tx) = state.geometry_pending.get(&req_id) {
                let _ = tx.send(crate::layout::GeometryReply {
                    pane: pane.clone(),
                    display,
                    x_rel,
                    y_rel,
                    w,
                    h,
                    abs_x,
                    abs_y,
                });
            }
        }
        TermToServer::SetAutoSwap { enabled } => {
            // Controller-only: a worker pane must never flip the failover mode.
            if pane.role == Role::Controller {
                // Persist, exactly as `POST /usage/autoswap` does. This is the path with a
                // button on it — the ACCOUNTS panel's AUTO/MANUAL tap — so leaving it
                // unpersisted meant the toggle the operator actually uses was the one that
                // silently reverted on restart.
                let (persisted, _err) = crate::usage::apply_autoswap(state, enabled);
                tracing::info!(
                    pane_id=%pane.pane_id,
                    persisted,
                    "usage autoswap set to {enabled}"
                );
                crate::usage::broadcast_usage_feed(state);
            } else {
                tracing::warn!(pane_id=%pane.pane_id, "SetAutoSwap ignored: pane is not a controller");
            }
        }
        TermToServer::SwapAccount { target_key } => {
            // Controller-only manual failover: the ACCOUNTS panel's SWAP is a PLANNED switch
            // by hand (operator, 23 Dec 2026): the lanes checkpoint, then the sign-in file is
            // written, then they are told to resume (account_switch.rs). In the background,
            // off the WS receive loop.
            if pane.role == Role::Controller {
                tracing::info!("manual account switch → {target_key}: starting the sequence");
                crate::account_switch::spawn_switch(
                    state,
                    target_key,
                    true,
                    "a switch by hand (ACCOUNTS panel)".into(),
                );
            } else {
                tracing::warn!(pane_id=%pane.pane_id, "SwapAccount ignored: pane is not a controller");
            }
        }
        TermToServer::SetAccountAutoEnabled {
            account_key,
            enabled,
        } => {
            if pane.role == Role::Controller {
                let st = state.clone();
                tokio::spawn(async move {
                    crate::usage::set_account_auto(&st, &account_key, enabled).await;
                });
            } else {
                tracing::warn!(pane_id=%pane.pane_id, "SetAccountAutoEnabled ignored: pane is not a controller");
            }
        }
        TermToServer::RemoveAccount { account_key } => {
            if pane.role == Role::Controller {
                let st = state.clone();
                tokio::spawn(async move {
                    match crate::usage::remove_account(&st, &account_key).await {
                        Ok(()) => tracing::info!(account_key, "ACCOUNTS panel: account removed"),
                        Err(why) => tracing::warn!(
                            account_key,
                            ?why,
                            "ACCOUNTS panel: REMOVE refused; nothing was changed"
                        ),
                    }
                });
            } else {
                tracing::warn!(pane_id=%pane.pane_id, "RemoveAccount ignored: pane is not a controller");
            }
        }
    }
    Ok(())
}

/// Cap on the initial raw-output snapshot sent to a freshly-connected observer.
/// `ring_raw` holds up to 1 MB; replaying the last 256 KB is enough for an
/// xterm to converge to the current screen (Claude's TUI uses absolute cursor
/// positioning + clears) while keeping first paint snappy over the tunnel.
const OBSERVE_SNAPSHOT_CAP: usize = 256 * 1024;

/// `GET /panes/:id/output` — read-only WebSocket that mirrors a pane's raw pty
/// output (full ANSI/colour) to any number of observers. It snapshots the
/// recent `ring_raw`, then streams live bytes from the pane's broadcast
/// channel. It NEVER calls `open_ws_channel` / touches `ws_in_tx`, so it cannot
/// hijack the pane's single term channel or disturb keystroke injection, the
/// bus, or the orchestrator. Used by the remote-viewer bridge.
pub async fn observe_handler(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<HashMap<String, String>>,
    ws: WebSocketUpgrade,
) -> Result<impl IntoResponse, AppError> {
    let parsed: PaneId = id.parse().map_err(|_| AppError::PaneNotFound)?;
    let pane = state.registry.get(&parsed).ok_or(AppError::PaneNotFound)?;
    // H8 (opt-in): `?framing=1` prefixes every frame with a marker byte
    // (0x00 snapshot, 0x01 delta) so a marker-aware consumer (the console) can
    // resync headless NDJSON without double-rendering. Default OFF — a legacy
    // bridge that omits the param gets byte-identical, unmarked output (a marker
    // byte inside a frame would blank its newline-split NDJSON transcripts).
    let framing = wants_framing(&q);
    Ok(ws.on_upgrade(move |socket| run_observe(socket, pane, framing)))
}

/// H8 opt-in: framing is ON only when the query explicitly asks for it. A legacy
/// consumer (the v3 `bridge/` remote bridge — `fanout.rs::connect_output` opens
/// `/panes/:id/output` with NO `?framing`) therefore gets `false` → the unmarked,
/// byte-identical legacy stream (G-1 mixed-fleet compat). Absent/empty/anything
/// other than 1|true|yes → OFF.
fn wants_framing(q: &HashMap<String, String>) -> bool {
    matches!(q.get("framing").map(String::as_str), Some("1" | "true" | "yes"))
}

/// Prefix `payload` with the snapshot/delta `marker` when framing is on; return
/// it unchanged (byte-identical to the legacy stream) when off.
fn frame_output(framing: bool, marker: u8, payload: &[u8]) -> Vec<u8> {
    if framing {
        let mut v = Vec::with_capacity(payload.len() + 1);
        v.push(marker);
        v.extend_from_slice(payload);
        v
    } else {
        payload.to_vec()
    }
}

/// The snapshot marker (initial paint + Lagged resync) and the delta marker.
const FRAME_SNAPSHOT: u8 = 0x00;
const FRAME_DELTA: u8 = 0x01;

async fn run_observe(socket: WebSocket, pane: Arc<PaneState>, framing: bool) {
    let (mut tx, mut rx) = socket.split();
    let mut sub = pane.output_tx.subscribe();

    tracing::info!(pane_id=%pane.pane_id, framing, "observe ws connected (read-only)");

    // Initial paint: replay the tail of the raw ring so the observer's terminal
    // converges to the current screen immediately. With framing on, always send
    // the snapshot frame (marker + payload) so the stream provably opens with a
    // 0x00; without framing, keep today's "skip an empty snapshot" behaviour.
    let snapshot = raw_snapshot(&pane).await;
    if framing {
        let f = frame_output(true, FRAME_SNAPSHOT, &snapshot);
        if tx.send(Message::Binary(f)).await.is_err() {
            return;
        }
    } else if !snapshot.is_empty() && tx.send(Message::Binary(snapshot)).await.is_err() {
        return;
    }

    loop {
        tokio::select! {
            recv = sub.recv() => match recv {
                Ok(chunk) => {
                    let f = frame_output(framing, FRAME_DELTA, &chunk);
                    if tx.send(Message::Binary(f)).await.is_err() {
                        break;
                    }
                }
                // Observer fell behind: skip the gap and resync with a fresh
                // snapshot so the screen stays correct.
                Err(broadcast::error::RecvError::Lagged(_)) => {
                    let snap = raw_snapshot(&pane).await;
                    let f = frame_output(framing, FRAME_SNAPSHOT, &snap);
                    if tx.send(Message::Binary(f)).await.is_err() {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Closed) => break,
            },
            // Drain/ignore anything the observer sends (it's read-only) and
            // notice a client-side close promptly.
            inbound = rx.next() => match inbound {
                Some(Ok(Message::Close(_))) | None => break,
                Some(Err(_)) => break,
                Some(Ok(_)) => {}
            }
        }
    }

    tracing::info!(pane_id=%pane.pane_id, "observe ws disconnected");
}

/// Concatenate the tail (up to `OBSERVE_SNAPSHOT_CAP` bytes) of the pane's raw
/// ring into a single buffer for an observer's initial paint / resync.
async fn raw_snapshot(pane: &Arc<PaneState>) -> Vec<u8> {
    let ring = pane.ring_raw.lock().await;
    let full: Vec<u8> = ring.iter().flat_map(|b| b.iter().copied()).collect();
    if full.len() > OBSERVE_SNAPSHOT_CAP {
        full[full.len() - OBSERVE_SNAPSHOT_CAP..].to_vec()
    } else {
        full
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn frame_output_marks_only_when_framing_on() {
        let payload = b"hello\x1b[0m";
        let mut checked = 0;

        // Framing OFF: byte-identical to the legacy stream (no marker).
        assert_eq!(frame_output(false, FRAME_DELTA, payload), payload.to_vec());
        assert_eq!(frame_output(false, FRAME_SNAPSHOT, payload), payload.to_vec());
        checked += 2;

        // Framing ON: exactly one marker byte is prepended, payload preserved.
        let snap = frame_output(true, FRAME_SNAPSHOT, payload);
        assert_eq!(snap[0], 0x00, "snapshot frame opens with 0x00");
        assert_eq!(&snap[1..], payload);
        let delta = frame_output(true, FRAME_DELTA, payload);
        assert_eq!(delta[0], 0x01, "delta frame opens with 0x01");
        assert_eq!(&delta[1..], payload);
        checked += 2;

        // An empty snapshot still yields a bare marker frame when framing.
        assert_eq!(frame_output(true, FRAME_SNAPSHOT, b""), vec![0x00]);
        checked += 1;

        assert_eq!(checked, 5, "non-vacuity: every framing case exercised");
    }

    #[test]
    fn wants_framing_defaults_off_for_legacy_bridge() {
        let q = |kv: &[(&str, &str)]| -> HashMap<String, String> {
            kv.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect()
        };
        let mut checked = 0;
        // The old bridge sends NO query params → framing OFF (the G-1 compat path).
        assert!(!wants_framing(&q(&[])), "absent param → legacy unmarked stream");
        assert!(!wants_framing(&q(&[("framing", "0")])), "explicit 0 → off");
        assert!(!wants_framing(&q(&[("framing", "")])), "empty value → off");
        assert!(!wants_framing(&q(&[("framing", "no")])), "unknown value → off");
        checked += 4;
        // A marker-aware console opts in with any of these.
        assert!(wants_framing(&q(&[("framing", "1")])));
        assert!(wants_framing(&q(&[("framing", "true")])));
        assert!(wants_framing(&q(&[("framing", "yes")])));
        checked += 3;
        assert_eq!(checked, 7, "non-vacuity: every framing-flag case exercised");
    }
}

#[cfg(test)]
mod remove_account_wire_tests {
    use super::TermToServer;

    /// Pins the frame `BrokerClient.removeAccount` (term/lib/src/broker_client.dart) sends.
    #[test]
    fn remove_account_frame_decodes() {
        let m: TermToServer =
            serde_json::from_str(r#"{"type":"remove_account","account_key":"k1"}"#).unwrap();
        match m {
            TermToServer::RemoveAccount { account_key } => assert_eq!(account_key, "k1"),
            _ => panic!("remove_account decoded to the wrong variant"),
        }
    }
}

#[cfg(test)]
mod usage_stream_tests {
    use super::*;

    /// The real path: a headless pane ships a `rate_limit_event` line as an `output` frame, and
    /// the broker credits its weekly reading to the active account. A pty pane's bytes are not
    /// read as stream-json.
    #[tokio::test]
    async fn a_headless_output_frame_carrying_a_rate_limit_event_reaches_the_usage_vault() {
        use base64::Engine as _;
        let state = AppState::for_test();
        state.usage_vault.lock().await.accounts.insert(
            "act".into(),
            crate::usage::VaultEntry {
                account_key: "act".into(),
                ..Default::default()
            },
        );
        let mut row: crate::usage::AccountUsage = serde_json::from_value(serde_json::json!({
            "account_key": "act", "label": "act", "email": null,
            "five_hour": {"utilization": 0.0, "resets_at_ms": null},
            "seven_day": {"utilization": 0.0, "resets_at_ms": null},
            "subscription_type": "max", "is_active": true, "auto_enabled": true,
            "updated_at_ms": 0, "state": "stale"
        }))
        .unwrap();
        row.is_active = true;
        state.usage.store(std::sync::Arc::new(vec![row]));
        let line = "{\"type\":\"rate_limit_event\",\"rate_limit_info\":{\"unifiedWindows\":{\"seven_day\":{\"utilization\":0.42,\"resetsAt\":4102444800,\"status\":\"allowed\"}}}}\n";
        let frame = serde_json::json!({
            "type": "output",
            "bytes_b64": base64::engine::general_purpose::STANDARD.encode(line),
        })
        .to_string();

        let pty = PaneState::new(
            Role::Worker,
            "w1".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        handle_term_message(&state, &pty, &frame).await.unwrap();
        assert!(
            state.usage_vault.lock().await.accounts["act"]
                .stream_reading
                .is_none(),
            "a pty pane's output is not stream-json"
        );

        let hw = PaneState::new(
            Role::Worker,
            "w2".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        hw.headless.store(true, Ordering::Relaxed);
        handle_term_message(&state, &hw, &frame).await.unwrap();
        let r = state.usage_vault.lock().await.accounts["act"]
            .stream_reading
            .clone()
            .expect("credited");
        assert_eq!(r.seven_day_pct, 42.0);
        assert_eq!(r.resets_at_ms, Some(4_102_444_800_000));
    }

    /// A remote-hands lane runs on its VM's token, which lags the box's active account: its
    /// readings must never be credited to the box's active account (a lane still on A would
    /// give B A's 95%, and a rejected A would cap-mark whatever is active). A local headless
    /// lane's are.
    #[tokio::test]
    async fn a_remote_lanes_rate_limit_event_is_never_credited_to_the_boxs_active_account() {
        use base64::Engine as _;
        let dir = tempfile::tempdir().unwrap();
        let remote_dir = dir.path().join("remote-l13");
        let local_dir = dir.path().join("sampleproject3");
        std::fs::create_dir_all(remote_dir.join("sub")).unwrap();
        std::fs::create_dir_all(&local_dir).unwrap();
        let map = dir.path().join("remote-map.conf");
        std::fs::write(
            &map,
            format!(
                "# comment\n{} developer@192.0.2.115\n",
                remote_dir.to_string_lossy()
            ),
        )
        .unwrap();
        let mut state = AppState::for_test();
        std::sync::Arc::get_mut(&mut state.inner)
            .unwrap()
            .usage_config
            .remote_map_path = Some(map.to_string_lossy().into());
        state.usage_vault.lock().await.accounts.insert(
            "act".into(),
            crate::usage::VaultEntry {
                account_key: "act".into(),
                ..Default::default()
            },
        );
        let row: crate::usage::AccountUsage = serde_json::from_value(serde_json::json!({
            "account_key": "act", "label": "act", "email": null,
            "five_hour": {"utilization": 0.0, "resets_at_ms": null},
            "seven_day": {"utilization": 0.0, "resets_at_ms": null},
            "subscription_type": "max", "is_active": true, "auto_enabled": true,
            "updated_at_ms": 0, "state": "stale"
        }))
        .unwrap();
        state.usage.store(std::sync::Arc::new(vec![row]));
        let line = "{\"type\":\"rate_limit_event\",\"rate_limit_info\":{\"unifiedWindows\":{\"seven_day\":{\"utilization\":1.0,\"resetsAt\":4102444800,\"status\":\"rejected\"}}}}\n";
        let frame = serde_json::json!({
            "type": "output",
            "bytes_b64": base64::engine::general_purpose::STANDARD.encode(line),
        })
        .to_string();
        let pane = |cwd: &std::path::Path| {
            let p = PaneState::new(
                Role::Worker,
                "w".into(),
                cwd.to_string_lossy().into(),
                80,
                24,
                "tok".into(),
            );
            p.headless.store(true, Ordering::Relaxed);
            p
        };
        handle_term_message(&state, &pane(&remote_dir.join("sub")), &frame)
            .await
            .unwrap();
        {
            let v = state.usage_vault.lock().await;
            assert!(
                v.accounts["act"].stream_reading.is_none(),
                "a remote lane's reading is not the box's"
            );
            assert_eq!(
                v.accounts["act"].capped_until_ms, 0,
                "and never cap-marks it"
            );
        }
        handle_term_message(&state, &pane(&local_dir), &frame)
            .await
            .unwrap();
        assert!(
            state.usage_vault.lock().await.accounts["act"]
                .stream_reading
                .is_some(),
            "a local headless lane's reading is credited"
        );
    }

    #[test]
    fn the_remote_map_reads_like_the_wrapper() {
        let r = crate::usage::cwd_runs_remote;
        let map = "# x\n/home/d/src/remote-l10 developer@h\n/home/d/src/sd8/ developer@h /r\nbad\n";
        assert!(r(map, "/home/reviewer/src/remote-l10"));
        assert!(r(map, "/home/reviewer/src/remote-l10/a"));
        assert!(r(map, "/home/reviewer/src/sd8"));
        assert!(!r(map, "/home/reviewer/src/remote-l100"));
        assert!(!r(map, "/home/reviewer/src/sampleproject3"));
        assert!(!r("# /home developer@h\n", "/home/reviewer"));
        assert!(r("/ developer@h\n", "/anything"));
    }
}
