
use crate::error::AppError;
use crate::registry::{
    PaneId, PaneState, ServerToTerm, WATCHDOG_INTERVAL_SECS, WEDGE_FORCE_CLOSE_MS,
};
use crate::state::AppState;
use crate::time_util::now_millis;

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Path, State,
    },
    response::IntoResponse,
};
use bytes::Bytes;
use futures_util::{sink::SinkExt, stream::StreamExt};
use serde::{Deserialize, Serialize};
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::broadcast;

#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum TermToServer {
    Output {
        seq: Option<u64>,
        bytes_b64: String,
    },
    Screen {
        seq: Option<u64>,
        cols: u16,
        rows: u16,
        text: String,
    },
    Ready,
    UserInputMarker,
    Heartbeat,
    Paused {
        paused: bool,
    },
    Resize {
        cols: u16,
        rows: u16,
    },
    BusAck {
        id: u64,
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

    let _ = pane.try_send(crate::registry::ServerToTerm::GlobalBusFeed {
        event: None,
        roster: crate::bus::build_roster(&state.registry),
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

    let pane_for_watchdog = pane.clone();
    let force_close_for_watchdog = force_close.clone();
    let watchdog = tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_secs(WATCHDOG_INTERVAL_SECS));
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
}

async fn handle_term_message(
    state: &AppState,
    pane: &Arc<PaneState>,
    raw: &str,
) -> anyhow::Result<()> {
    let msg: TermToServer = serde_json::from_str(raw)?;
    pane.bump_term_to_server();
    match msg {
        TermToServer::Output { bytes_b64, .. } => {
            use base64::Engine as _;
            let decoded = base64::engine::general_purpose::STANDARD
                .decode(bytes_b64.as_bytes())
                .unwrap_or_default();
            let chunk = Bytes::from(decoded);
            pane.ring_raw.lock().await.push(chunk.clone());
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
        }
        TermToServer::Paused { paused } => {
            pane.paused.store(paused, Ordering::Relaxed);
            let _ = pane.try_send(ServerToTerm::Paused { paused });
        }
        TermToServer::Resize { cols, rows } => {
            pane.cols.store(cols as i64, Ordering::Relaxed);
            pane.rows.store(rows as i64, Ordering::Relaxed);
        }
        TermToServer::BusAck { id } => {
            let prev = pane.last_bus_ack_id.load(Ordering::Relaxed);
            if id > prev {
                pane.last_bus_ack_id.store(id, Ordering::Relaxed);
            }
            {
                let mut q = pane.bus_queue.lock().await;
                q.retain(|e| e.id > id);
                pane.bus_queue_len.store(q.len(), Ordering::Relaxed);
            } // drop the bus_queue guard BEFORE building the roster (build_roster
            crate::bus::broadcast_global_feed(state, None, crate::bus::build_roster(&state.registry));
        }
    }
    Ok(())
}

const OBSERVE_SNAPSHOT_CAP: usize = 256 * 1024;

pub async fn observe_handler(
    State(state): State<AppState>,
    Path(id): Path<String>,
    ws: WebSocketUpgrade,
) -> Result<impl IntoResponse, AppError> {
    let parsed: PaneId = id.parse().map_err(|_| AppError::PaneNotFound)?;
    let pane = state.registry.get(&parsed).ok_or(AppError::PaneNotFound)?;
    Ok(ws.on_upgrade(move |socket| run_observe(socket, pane)))
}

async fn run_observe(socket: WebSocket, pane: Arc<PaneState>) {
    let (mut tx, mut rx) = socket.split();
    let mut sub = pane.output_tx.subscribe();

    tracing::info!(pane_id=%pane.pane_id, "observe ws connected (read-only)");

    let snapshot = raw_snapshot(&pane).await;
    if !snapshot.is_empty() && tx.send(Message::Binary(snapshot)).await.is_err() {
        return;
    }

    loop {
        tokio::select! {
            recv = sub.recv() => match recv {
                Ok(chunk) => {
                    if tx.send(Message::Binary(chunk.to_vec())).await.is_err() {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Lagged(_)) => {
                    let snap = raw_snapshot(&pane).await;
                    if tx.send(Message::Binary(snap)).await.is_err() {
                        break;
                    }
                }
                Err(broadcast::error::RecvError::Closed) => break,
            },
            inbound = rx.next() => match inbound {
                Some(Ok(Message::Close(_))) | None => break,
                Some(Err(_)) => break,
                Some(Ok(_)) => {}
            }
        }
    }

    tracing::info!(pane_id=%pane.pane_id, "observe ws disconnected");
}

async fn raw_snapshot(pane: &Arc<PaneState>) -> Vec<u8> {
    let ring = pane.ring_raw.lock().await;
    let full: Vec<u8> = ring.iter().flat_map(|b| b.iter().copied()).collect();
    if full.len() > OBSERVE_SNAPSHOT_CAP {
        full[full.len() - OBSERVE_SNAPSHOT_CAP..].to_vec()
    } else {
        full
    }
}
