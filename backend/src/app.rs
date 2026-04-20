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
use std::{net::SocketAddr, sync::Arc};
use tower_http::limit::RequestBodyLimitLayer;
use tracing::info;

use crate::db;
use crate::ingest::{post_event, AppState};

pub async fn serve(bind: &str) -> anyhow::Result<()> {
    db::harden_umask();
    let pool = db::open_pool().await?;

    // Replay any leftover per-PID JSONL fallback files.
    replay_jsonl_fallback(&pool).await;

    let state = AppState {
        pool,
        last_event_ingested_at: Arc::new(std::sync::RwLock::new(None)),
    };

    let addr: SocketAddr = bind.parse()?;
    let app = router(state);
    let listener = tokio::net::TcpListener::bind(addr).await?;
    info!("observerd listening on {addr}");

    // Write our pid file so emit.sh's fast-fail check works.
    write_pid_file();

    axum::serve(listener, app).await?;
    Ok(())
}

fn router(state: AppState) -> Router {
    Router::new()
        .route("/healthz", get(healthz))
        .route("/event", post(post_event))
        .route("/sessions", get(list_sessions))
        .route("/sessions/:id", get(get_session))
        .route("/sessions/:id/events", get(list_session_events))
        .route("/sessions/:id/prompts", get(list_session_prompts))
        .layer(RequestBodyLimitLayer::new(256 * 1024))
        .with_state(state)
}

// ---------- handlers ----------

async fn healthz(State(state): State<AppState>) -> Json<Value> {
    let last = state
        .last_event_ingested_at
        .read()
        .ok()
        .and_then(|r| *r);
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

async fn list_sessions(
    State(state): State<AppState>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let rows = sqlx::query_as::<_, (String, String, String, f64, f64, i64, Option<f64>, Option<String>)>(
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
    let row = sqlx::query_as::<_, (String, String, String, f64, f64, i64, Option<f64>, Option<String>)>(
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
    let rows = sqlx::query_as::<_, (i64, f64, String, String, Option<String>, Option<String>, String, Option<String>, String, Option<String>)>(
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
        .map(|(id, ts, sid, hook, kind, tool, cwd, tp, payload, summary)| {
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
        })
        .collect();
    Ok(Json(Value::Array(events)))
}

async fn list_session_prompts(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<PromptsQuery>,
) -> Result<Json<Value>, (StatusCode, String)> {
    let limit = q.limit.unwrap_or(5).clamp(1, 50);
    // UserPromptSubmit payload field name needs Phase 0.5 validation; try
    // multiple known keys and gracefully fall back to null.
    let rows = sqlx::query_as::<_, (f64, String)>(
        r#"SELECT ts, payload
             FROM events
            WHERE session_id = ?
              AND hook_event = 'UserPromptSubmit'
            ORDER BY ts DESC, id DESC
            LIMIT ?"#,
    )
    .bind(&id)
    .bind(limit)
    .fetch_all(&state.pool)
    .await
    .map_err(server_err)?;

    let prompts: Vec<Value> = rows
        .into_iter()
        .map(|(ts, payload)| {
            let value: Value = serde_json::from_str(&payload).unwrap_or(Value::Null);
            let text = extract_prompt_text(&value);
            json!({ "prompt": text, "ts": ts })
        })
        .collect();

    Ok(Json(Value::Array(prompts)))
}

/// Try a small list of plausible field names for the user's prompt text.
/// Real-field discovery is a Phase 0.5 follow-up.
fn extract_prompt_text(v: &Value) -> Value {
    for key in ["prompt", "user_prompt", "text", "message"] {
        if let Some(s) = v.get(key).and_then(|x| x.as_str()) {
            return Value::String(s.to_string());
        }
    }
    Value::Null
}

fn server_err<E: std::fmt::Display>(err: E) -> (StatusCode, String) {
    tracing::error!(error=%err, "db error");
    (StatusCode::INTERNAL_SERVER_ERROR, "server error".into())
}

// ---------- JSONL replay ----------

async fn replay_jsonl_fallback(pool: &sqlx::SqlitePool) {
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
        // Parse all lines; sort by _ts; replay via ingest path.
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
            if crate::ingest::ingest_event(pool, body, None).await.is_ok() {
                replayed_lines += 1;
            }
        }
        // Delete only after successful replay of the whole file.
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
        let state = AppState {
            pool,
            last_event_ingested_at: Arc::new(std::sync::RwLock::new(None)),
        };
        (tmp, router(state))
    }

    #[tokio::test]
    async fn healthz_returns_ok() {
        let (_tmp, app) = fresh_app().await;
        let response = app
            .oneshot(Request::builder().uri("/healthz").body(Body::empty()).unwrap())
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
        })).unwrap();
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
