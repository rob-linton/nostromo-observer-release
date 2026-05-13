//! WebSocket handler — bridges the broker registry to a `term` client.

use crate::error::AppError;
use crate::registry::{PaneId, PaneState, ServerToTerm};
use crate::state::AppState;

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
    /// User toggled paused via Cmd+P. Broker echoes a Paused message back so
    /// the title bar reflects state changes from any source.
    Paused {
        paused: bool,
    },
    Resize {
        cols: u16,
        rows: u16,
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

async fn run_socket(socket: WebSocket, pane: Arc<PaneState>, _state: AppState) {
    let (mut tx, mut rx) = socket.split();
    let mut server_to_term = pane.open_ws_channel();

    tracing::info!(pane_id=%pane.pane_id, "ws connected");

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

    while let Some(frame) = rx.next().await {
        let Ok(frame) = frame else {
            break;
        };
        match frame {
            Message::Text(s) => {
                if let Err(e) = handle_term_message(&pane, &s).await {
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

    send_task.abort();
    pane.mark_disconnected();
    tracing::info!(pane_id=%pane.pane_id, "ws disconnected");
}

async fn handle_term_message(pane: &Arc<PaneState>, raw: &str) -> anyhow::Result<()> {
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
            pane.ring_raw.lock().await.push(Bytes::from(decoded));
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
    }
    Ok(())
}
