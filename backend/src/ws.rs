//! WebSocket `/ws` handler.
//!
//! PLAN.md §4 protocol. Subscribe-first connection ordering (no snapshot/live
//! race), `RecvError::Lagged` emits `resync` instead of silently dropping,
//! 30 s ping / 180 s drop.

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        State,
    },
    response::IntoResponse,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::SqlitePool;
use std::time::{Duration, Instant};
use tokio::sync::broadcast;
use tokio::time::interval;

use crate::ingest::AppState;
use crate::models::{AlertKind, SessionState};

pub const BROADCAST_CAPACITY: usize = 1024;

/// Messages pushed from ingest/alerts into the broadcast channel.
#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum WsMsg {
    Event {
        session_id: String,
        event: Value,
    },
    State {
        session_id: String,
        state: String,
        since: f64,
    },
    Prompt {
        session_id: String,
        prompt: String,
        ts: f64,
    },
    Alert {
        alert_id: i64,
        session_id: String,
        kind: String,
        ts: f64,
    },
    SessionNew {
        session: Value,
    },
    SessionEnd {
        session_id: String,
    },
    /// A `/compact` ran in this session's transcript. The frontend should
    /// flush its prompt ring buffer + headline and refetch.
    CompactBoundary {
        session_id: String,
    },
    /// Tells the client to discard cached state and refetch via REST. Sent
    /// at end-of-replay so any client connected during the background drain
    /// picks up sessions whose events arrived after their snapshot.
    Resync,
}

impl WsMsg {
    pub fn state(session_id: impl Into<String>, state: SessionState, ts: f64) -> Self {
        Self::State {
            session_id: session_id.into(),
            state: state.as_str().to_string(),
            since: ts,
        }
    }
    pub fn alert(alert_id: i64, session_id: impl Into<String>, kind: AlertKind, ts: f64) -> Self {
        Self::Alert {
            alert_id,
            session_id: session_id.into(),
            kind: kind.as_str().to_string(),
            ts,
        }
    }
}

/// axum handler: upgrade the connection and run the per-client loop.
pub async fn ws_handler(State(state): State<AppState>, ws: WebSocketUpgrade) -> impl IntoResponse {
    ws.on_upgrade(|socket| ws_session(socket, state))
}

async fn ws_session(mut socket: WebSocket, app: AppState) {
    // 1. Subscribe FIRST, before reading the DB, so nothing fired during
    //    snapshot compute is lost.
    let mut rx = app.ws_tx.subscribe();

    // 2. Snapshot + high_water_id inside an IMMEDIATE transaction.
    let snapshot = match build_snapshot(&app.pool).await {
        Ok(s) => s,
        Err(err) => {
            tracing::error!(?err, "snapshot build failed");
            let _ = socket
                .send(Message::Text(
                    json!({"type":"error","error":"snapshot failed"}).to_string(),
                ))
                .await;
            return;
        }
    };

    if socket
        .send(Message::Text(snapshot.to_string()))
        .await
        .is_err()
    {
        return;
    }

    let mut last_seen = Instant::now();
    let mut ping_tick = interval(Duration::from_secs(30));
    ping_tick.tick().await; // skip the immediate first tick
    let grace = Duration::from_secs(180);

    loop {
        tokio::select! {
            // Incoming client messages: pong / close.
            msg = socket.recv() => {
                match msg {
                    Some(Ok(Message::Text(t))) => {
                        if t.contains("\"pong\"") {
                            last_seen = Instant::now();
                        }
                    }
                    Some(Ok(Message::Ping(b))) => {
                        let _ = socket.send(Message::Pong(b)).await;
                    }
                    Some(Ok(Message::Close(_))) | None => break,
                    _ => {}
                }
            }
            // Broadcast messages from ingest/alerts.
            msg = rx.recv() => {
                match msg {
                    // Resync is wire-identical to the lag-recovery resync below
                    // so the client uses the same handler path.
                    Ok(WsMsg::Resync) => {
                        if socket
                            .send(Message::Text(json!({"type":"resync"}).to_string()))
                            .await
                            .is_err()
                        {
                            break;
                        }
                    }
                    Ok(m) => {
                        if socket
                            .send(Message::Text(serde_json::to_string(&m).unwrap()))
                            .await
                            .is_err()
                        {
                            break;
                        }
                    }
                    Err(broadcast::error::RecvError::Lagged(_n)) => {
                        let _ = socket
                            .send(Message::Text(json!({"type":"resync"}).to_string()))
                            .await;
                    }
                    Err(broadcast::error::RecvError::Closed) => break,
                }
            }
            // Periodic heartbeat + grace timeout.
            _ = ping_tick.tick() => {
                if last_seen.elapsed() > grace {
                    tracing::info!("ws client timed out (no pong within 180s)");
                    break;
                }
                if socket
                    .send(Message::Text(json!({"type":"ping"}).to_string()))
                    .await
                    .is_err()
                {
                    break;
                }
            }
        }
    }
}

/// Build the `{"type":"snapshot", ...}` payload.
/// Uses BEGIN IMMEDIATE so high_water_id is consistent with sessions/alerts.
async fn build_snapshot(pool: &SqlitePool) -> anyhow::Result<Value> {
    let mut tx = pool.begin().await?;

    let high_water: i64 = sqlx::query_scalar("SELECT COALESCE(MAX(id), 0) FROM events")
        .fetch_one(&mut *tx)
        .await?;

    let session_rows = sqlx::query_as::<
        _,
        (
            String,
            String,
            String,
            f64,
            f64,
            i64,
            Option<f64>,
            Option<String>,
        ),
    >(
        r#"SELECT session_id, cwd, project_name, started_at, last_event_at,
                  last_event_id, ended_at, label
             FROM sessions
            ORDER BY last_event_at DESC"#,
    )
    .fetch_all(&mut *tx)
    .await?;

    let state_ctx = crate::state::StateCtx::now();
    let mut sessions = Vec::with_capacity(session_rows.len());
    for (sid, cwd, proj, started, last, last_id, ended, label) in session_rows {
        let (prompts, headline) = last_prompts_for_session(&mut tx, &sid, 5).await?;
        let current_tool = latest_active_tool(&mut tx, &sid).await?;
        // Compute state from this same transaction's view.
        let computed_state = crate::state::compute_state_tx(&mut tx, &sid, &state_ctx).await?;
        sessions.push(json!({
            "session_id": sid,
            "cwd": cwd,
            "project_name": proj,
            "started_at": started,
            "last_event_at": last,
            "last_event_id": last_id,
            "ended_at": ended,
            "label": label,
            "last_prompts": prompts,
            "headline": headline,
            "state": computed_state.as_str(),
            "current_tool": current_tool,
        }));
    }

    let unack = crate::alerts::list_unacknowledged_with_conn(&mut tx).await?;

    tx.commit().await?;

    Ok(json!({
        "type": "snapshot",
        "sessions": sessions,
        "unack_alerts": unack,
        "high_water_id": high_water,
    }))
}

/// Inspect recent Pre/PostToolUse rows to surface the tool name for any
/// PreToolUse not yet matched by a PostToolUse — that's what the UI calls
/// "current tool". Returns `None` if no unmatched Pre is in the window.
async fn latest_active_tool(
    conn: &mut sqlx::SqliteConnection,
    session_id: &str,
) -> anyhow::Result<Option<String>> {
    let rows = sqlx::query_as::<_, (String, Option<String>, Option<String>)>(
        r#"SELECT hook_event, tool_name, tool_use_id
             FROM events
            WHERE session_id = ?
              AND (hook_event = 'PreToolUse' OR hook_event = 'PostToolUse')
            ORDER BY ts DESC, id DESC
            LIMIT 50"#,
    )
    .bind(session_id)
    .fetch_all(conn)
    .await?;
    // Walk chronologically tracking open (pre, no post) tool_use_ids.
    let mut open: Vec<(String, String)> = Vec::new(); // (tool_use_id, tool_name)
    for (hook, name, id) in rows.iter().rev() {
        let Some(id) = id.as_deref() else { continue };
        match hook.as_str() {
            "PreToolUse" => {
                open.push((id.to_string(), name.clone().unwrap_or_default()));
            }
            "PostToolUse" => {
                open.retain(|(i, _)| i != id);
            }
            _ => {}
        }
    }
    Ok(open
        .last()
        .map(|(_, n)| n.clone())
        .filter(|s| !s.is_empty()))
}

async fn last_prompts_for_session(
    conn: &mut sqlx::SqliteConnection,
    session_id: &str,
    limit: i64,
) -> anyhow::Result<(Vec<Value>, Option<String>)> {
    // Resolve transcript path from the latest event for this session, then
    // read prompts from the transcript JSONL.
    let transcript_path: Option<String> = sqlx::query_scalar(
        r#"SELECT transcript_path
             FROM events
            WHERE session_id = ? AND transcript_path IS NOT NULL
            ORDER BY ts DESC, id DESC
            LIMIT 1"#,
    )
    .bind(session_id)
    .fetch_optional(conn)
    .await?;
    let Some(tp) = transcript_path else {
        return Ok((Vec::new(), None));
    };
    let p = crate::transcript::last_prompts(&tp, limit as usize)
        .await
        .unwrap_or_default();
    let arr: Vec<Value> = p
        .recent
        .into_iter()
        .map(|(ts, text)| json!({ "ts": ts, "prompt": text }))
        .collect();
    Ok((arr, p.headline))
}
