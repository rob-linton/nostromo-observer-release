//! HTTP router + app state wiring.
//!
//! Phase 1: `/healthz`, `/event`, `/sessions`, `/sessions/{id}`,
//! `/sessions/{id}/events`, `/sessions/{id}/prompts`.
//! Phase 2 will add `/ws`, `/alerts/...`, `/state`, `/summary/...`.

use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::net::SocketAddr;
use tower_http::limit::RequestBodyLimitLayer;
use tracing::info;

use crate::alerts;
use crate::db;
use crate::ingest::{post_event, AppState};
use crate::state::{compute_state, StateCtx};
use crate::ws::ws_handler;

pub async fn serve(bind: &str) -> anyhow::Result<()> {
    db::harden_umask();
    let pool = db::open_pool().await?;
    let state = AppState::new(pool);

    // Replay any leftover per-PID JSONL fallback files through the full
    // ingest-broadcast pipeline so they participate in state derivation.
    replay_jsonl_fallback(&state).await;

    let addr: SocketAddr = bind.parse()?;
    let app = router(state);
    let listener = tokio::net::TcpListener::bind(addr).await?;
    info!("observerd listening on {addr}");

    write_pid_file();

    // Fire a no-op AppleScript against Terminal / iTerm so macOS TCC prompts
    // (if any) appear now instead of blocking the user's first double-click.
    tokio::spawn(async { crate::surface::prime_automation_permissions().await });

    axum::serve(listener, app).await?;
    Ok(())
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/event", post(post_event))
        .route("/sessions", get(list_sessions))
        .route("/sessions/:id", get(get_session))
        .route("/sessions/:id/events", get(list_session_events))
        .route("/sessions/:id/prompts", get(list_session_prompts))
        .route("/state", get(get_state_snapshot))
        .route("/alerts", get(list_alerts))
        .route("/alerts/:id/ack", post(ack_alert_route))
        .route("/sessions/:id/surface", post(surface_session_route))
        .route("/ws", get(ws_handler))
        .layer(RequestBodyLimitLayer::new(256 * 1024))
        .with_state(state)
}

// ---------- handlers ----------

async fn healthz(State(state): State<AppState>) -> Json<Value> {
    let last = state.last_event_ingested_at.read().ok().and_then(|r| *r);
    Json(json!({
        "ok": true,
        "last_event_ingested_at": last,
    }))
}

#[derive(Deserialize)]
struct EventsQuery {
    since_id: Option<i64>,
    limit: Option<i64>,
}

#[derive(Deserialize)]
struct PromptsQuery {
    limit: Option<i64>,
}

async fn list_sessions(State(state): State<AppState>) -> Result<Json<Value>, (StatusCode, String)> {
    let rows = sqlx::query_as::<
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
    .fetch_all(&state.pool)
    .await
    .map_err(server_err)?;
    let sessions: Vec<Value> = rows
        .into_iter()
        .map(|(sid, cwd, proj, started, last, last_id, ended, label)| {
            json!({
                "session_id": sid,
                "cwd": cwd,
                "project_name": proj,
                "started_at": started,
                "last_event_at": last,
                "last_event_id": last_id,
                "ended_at": ended,
                "label": label,
            })
        })
        .collect();
    Ok(Json(Value::Array(sessions)))
}

async fn get_session(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let row = sqlx::query_as::<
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
             FROM sessions WHERE session_id = ?"#,
    )
    .bind(&id)
    .fetch_optional(&state.pool)
    .await
    .map_err(server_err)?;
    let Some((sid, cwd, proj, started, last, last_id, ended, label)) = row else {
        return Err((StatusCode::NOT_FOUND, "session not found".into()));
    };
    Ok(Json(json!({
        "session_id": sid,
        "cwd": cwd,
        "project_name": proj,
        "started_at": started,
        "last_event_at": last,
        "last_event_id": last_id,
        "ended_at": ended,
        "label": label,
    })))
}

async fn list_session_events(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<EventsQuery>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let since = q.since_id.unwrap_or(0);
    let limit = q.limit.unwrap_or(200).clamp(1, 1000);
    let rows = sqlx::query_as::<
        _,
        (
            i64,
            f64,
            String,
            String,
            Option<String>,
            Option<String>,
            String,
            Option<String>,
            String,
            Option<String>,
        ),
    >(
        r#"SELECT id, ts, session_id, hook_event, notification_kind,
                  tool_name, cwd, transcript_path, payload, summary
             FROM events
            WHERE session_id = ? AND id > ?
            ORDER BY ts DESC, id DESC
            LIMIT ?"#,
    )
    .bind(&id)
    .bind(since)
    .bind(limit)
    .fetch_all(&state.pool)
    .await
    .map_err(server_err)?;
    let events: Vec<Value> = rows
        .into_iter()
        .map(
            |(id, ts, sid, hook, kind, tool, cwd, tp, payload, summary)| {
                json!({
                    "id": id,
                    "ts": ts,
                    "session_id": sid,
                    "hook_event": hook,
                    "notification_kind": kind,
                    "tool_name": tool,
                    "cwd": cwd,
                    "transcript_path": tp,
                    "payload": serde_json::from_str::<Value>(&payload).unwrap_or(Value::Null),
                    "summary": summary,
                })
            },
        )
        .collect();
    Ok(Json(Value::Array(events)))
}

async fn list_session_prompts(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<PromptsQuery>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let limit = q.limit.unwrap_or(5).clamp(1, 50) as usize;

    // Prompts come from the session's transcript file — works for both CLI
    // and the VS Code extension (which doesn't fire UserPromptSubmit). The
    // transcript_path is pulled from the most recent event for this session.
    let transcript_path: Option<String> = sqlx::query_scalar(
        r#"SELECT transcript_path
             FROM events
            WHERE session_id = ? AND transcript_path IS NOT NULL
            ORDER BY ts DESC, id DESC
            LIMIT 1"#,
    )
    .bind(&id)
    .fetch_optional(&state.pool)
    .await
    .map_err(server_err)?;

    let (headline, prompts): (Option<String>, Vec<Value>) = if let Some(tp) = transcript_path {
        let p = crate::transcript::last_prompts(&tp, limit)
            .await
            .unwrap_or_default();
        let arr = p
            .recent
            .into_iter()
            .map(|(ts, text)| json!({ "ts": ts, "prompt": text }))
            .collect();
        (p.headline, arr)
    } else {
        (None, Vec::new())
    };

    Ok(Json(json!({
        "headline": headline,
        "prompts": prompts,
    })))
}

#[derive(Deserialize)]
struct AlertsQuery {
    #[serde(default)]
    unacknowledged: Option<u8>,
}

async fn list_alerts(
    State(state): State<AppState>,
    Query(q): Query<AlertsQuery>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let only_unack = q.unacknowledged.unwrap_or(0) != 0;
    let rows = if only_unack {
        alerts::list_unacknowledged(&state.pool)
            .await
            .map_err(server_err)?
    } else {
        let all = sqlx::query_as::<_, (i64, f64, String, String, i64, i64)>(
            r#"SELECT id, ts, session_id, kind, trigger_event_id, acknowledged
                 FROM alerts
                ORDER BY ts DESC, id DESC
                LIMIT 200"#,
        )
        .fetch_all(&state.pool)
        .await
        .map_err(server_err)?;
        all.into_iter()
            .map(|(id, ts, sid, kind, tev, ack)| {
                json!({
                    "id": id,
                    "ts": ts,
                    "session_id": sid,
                    "kind": kind,
                    "trigger_event_id": tev,
                    "acknowledged": ack != 0,
                })
            })
            .collect()
    };
    Ok(Json(Value::Array(rows)))
}

async fn ack_alert_route(
    State(state): State<AppState>,
    Path(id): Path<i64>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let ok = alerts::ack_alert(&state.pool, id)
        .await
        .map_err(server_err)?;
    Ok(Json(json!({ "ok": ok })))
}

async fn surface_session_route(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let outcome = crate::surface::surface_session(&state.pool, &id)
        .await
        .map_err(server_err)?;
    Ok(Json(json!({
        "ok": outcome.ok,
        "via": outcome.via,
        "details": outcome.details,
    })))
}

async fn get_state_snapshot(
    State(state): State<AppState>,
) -> Result<Json<Value>, (StatusCode, String)> {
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
    .fetch_all(&state.pool)
    .await
    .map_err(server_err)?;

    let ctx = StateCtx::now();
    let mut sessions = Vec::with_capacity(session_rows.len());
    for (sid, cwd, proj, started, last, last_id, ended, label) in session_rows {
        let st = compute_state(&state.pool, &sid, &ctx)
            .await
            .map_err(server_err)?;
        sessions.push(json!({
            "session_id": sid,
            "cwd": cwd,
            "project_name": proj,
            "started_at": started,
            "last_event_at": last,
            "last_event_id": last_id,
            "ended_at": ended,
            "label": label,
            "state": st.as_str(),
        }));
    }
    Ok(Json(json!({
        "sessions": sessions,
        "ts": crate::ingest::now_epoch_secs(),
    })))
}

fn server_err<E: std::fmt::Display>(err: E) -> (StatusCode, String) {
    tracing::error!(error=%err, "db error");
    (StatusCode::INTERNAL_SERVER_ERROR, "server error".into())
}

// ---------- JSONL replay ----------

async fn replay_jsonl_fallback(state: &AppState) {
    let dir = db::observer_dir();
    let Ok(entries) = std::fs::read_dir(&dir) else {
        return;
    };

    let mut files: Vec<std::path::PathBuf> = entries
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|f| f.to_str())
                .map(|f| f.starts_with("events.jsonl."))
                .unwrap_or(false)
        })
        .collect();
    files.sort();

    let mut replayed_lines = 0usize;
    for file in &files {
        let Ok(content) = std::fs::read_to_string(file) else {
            continue;
        };
        let mut rows: Vec<(f64, Value)> = Vec::new();
        for line in content.lines() {
            let Ok(v) = serde_json::from_str::<Value>(line) else {
                continue;
            };
            let ts = v.get("_ts").and_then(|x| x.as_f64()).unwrap_or(0.0);
            rows.push((ts, v));
        }
        rows.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        for (_ts, body) in rows {
            if crate::ingest::ingest_and_broadcast(state, body, None)
                .await
                .is_ok()
            {
                replayed_lines += 1;
            }
        }
        let _ = std::fs::remove_file(file);
    }

    if replayed_lines > 0 {
        info!(
            "replayed {replayed_lines} events from {} JSONL fallback file(s)",
            files.len()
        );
    }
}

fn write_pid_file() {
    let pid = std::process::id();
    let path = db::observer_dir().join("daemon.pid");
    let _ = std::fs::write(&path, pid.to_string());
    use std::os::unix::fs::PermissionsExt;
    let _ = std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o600));
}

// ---------- tests ----------

#[cfg(test)]
mod tests {
    use super::*;
    use crate::db;
    use axum::body::Body;
    use axum::http::Request;
    use tempfile::TempDir;
    use tower::ServiceExt;

    async fn fresh_app() -> (TempDir, Router) {
        let tmp = TempDir::new().unwrap();
        db::harden_umask();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        (tmp, router(AppState::new(pool)))
    }

    #[tokio::test]
    async fn healthz_returns_ok() {
        let (_tmp, app) = fresh_app().await;
        let response = app
            .oneshot(
                Request::builder()
                    .uri("/healthz")
                    .body(Body::empty())
                    .unwrap(),
            )
            .await
            .unwrap();
        assert_eq!(response.status(), StatusCode::OK);
    }

    #[tokio::test]
    async fn post_event_accepts_valid_body() {
        let (_tmp, app) = fresh_app().await;
        let body = serde_json::to_string(&json!({
            "session_id":"s1","cwd":"/tmp","hook_event_name":"PreToolUse",
            "tool_name":"Bash","tool_input":{"command":"ls"},"tool_use_id":"toolu_1"
        }))
        .unwrap();
        let req = Request::builder()
            .method("POST")
            .uri("/event?hook=PreToolUse")
            .header("Content-Type", "application/json")
            .body(Body::from(body))
            .unwrap();
        let response = app.oneshot(req).await.unwrap();
        assert_eq!(response.status(), StatusCode::ACCEPTED);
    }

    #[tokio::test]
    async fn post_event_rejects_non_object() {
        let (_tmp, app) = fresh_app().await;
        let req = Request::builder()
            .method("POST")
            .uri("/event?hook=PreToolUse")
            .header("Content-Type", "application/json")
            .body(Body::from("[1,2,3]"))
            .unwrap();
        let response = app.oneshot(req).await.unwrap();
        assert_eq!(response.status(), StatusCode::BAD_REQUEST);
    }
}
