//! Loopback JSON API and a self-contained, same-origin observer UI.

use axum::{
    extract::{Path, Query, State},
    http::StatusCode,
    routing::{get, post},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use tower_http::limit::RequestBodyLimitLayer;
use tracing::info;

use crate::alerts;
use crate::ingest::{post_event, AppState};
use crate::state::{compute_state, StateCtx};
use crate::ws::ws_handler;

/// Inner serve loop: post-bind startup, background replay, axum::serve.
/// Extracted so integration tests can pass a pre-bound listener and an
/// explicit replay directory without mutating process-global env vars.
pub async fn serve_on_listener(
    state: AppState,
    listener: tokio::net::TcpListener,
    replay_dir: std::path::PathBuf,
) -> anyhow::Result<()> {
    let app = router(state.clone());

    // One-time startup sweep: any unack alert whose session has been quiet
    // for over an hour was almost certainly never going to be hand-acked.
    // Clear them so the viewer snapshot doesn't ring the bell on
    // first connect for sessions that ended while the daemon was down.
    match alerts::ack_stale_unack_alerts(&state.pool).await {
        Ok(n) if n > 0 => info!(acked = n, "cleared stale unack alerts at startup"),
        Ok(_) => {}
        Err(err) => tracing::warn!(?err, "stale-alert sweep failed"),
    }

    // Periodic sweep: evict idle `session_meta` entries (every 10 min) so the
    // in-memory map can't grow unbounded for sessions that never fire
    // SessionEnd (e.g. VS Code sessions). See ingest::sweep_stale_session_meta.
    let sweep_state = state.clone();
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(std::time::Duration::from_secs(600));
        tick.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Delay);
        tick.tick().await; // skip the immediate first tick
        loop {
            tick.tick().await;
            let n = crate::ingest::sweep_stale_session_meta(&sweep_state);
            if n > 0 {
                tracing::info!("session_meta sweep evicted {n} idle entries");
            }
        }
    });

    // Background replay with a supervisor wrapper that surfaces panics —
    // bare tokio::spawn would swallow them silently.
    let replay_state = state;
    tokio::spawn(async move {
        let handle = tokio::spawn(async move {
            replay_jsonl_fallback_in(&replay_state, &replay_dir).await;
        });
        if let Err(join_err) = handle.await {
            if join_err.is_panic() {
                tracing::error!(?join_err, "replay task panicked");
            }
        }
    });

    axum::serve(listener, app).await?;
    Ok(())
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route(
            "/",
            get(|| async { axum::response::Html(include_str!("../viewer/index.html")) }),
        )
        .route("/healthz", get(healthz))
        .route("/event", post(post_event))
        .route("/sessions", get(list_sessions))
        .route("/sessions/:id", get(get_session))
        .route("/sessions/:id/events", get(list_session_events))
        .route("/state", get(get_state_snapshot))
        .route("/alerts", get(list_alerts))
        .route("/alerts/:id/ack", post(ack_alert_route))
        .route("/ws", get(ws_handler))
        .layer(RequestBodyLimitLayer::new(256 * 1024))
        .layer(axum::middleware::from_fn(local_origin))
        .with_state(state)
}

// Browsers send Origin on WebSocket upgrades and cross-origin writes.
// The local HTTP client and relative URLs in the viewer also work offline.
async fn local_origin(
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> axum::response::Response {
    use axum::{http::header, response::IntoResponse};
    let headers = request.headers();
    let host = headers.get(header::HOST).and_then(|h| h.to_str().ok());
    if let Some(h) = host {
        if !h
            .parse::<std::net::SocketAddr>()
            .is_ok_and(|addr| addr.ip().is_loopback())
        {
            return StatusCode::FORBIDDEN.into_response();
        }
    }
    if let Some(origin) = headers.get(header::ORIGIN) {
        if host.is_none_or(|h| origin.as_bytes() != format!("http://{h}").as_bytes()) {
            return StatusCode::FORBIDDEN.into_response();
        }
    }
    let mut response = next.run(request).await;
    response.headers_mut().insert(
        header::CACHE_CONTROL,
        header::HeaderValue::from_static("no-store"),
    );
    response.headers_mut().insert(
        header::X_FRAME_OPTIONS,
        header::HeaderValue::from_static("DENY"),
    );
    response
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

pub(crate) async fn replay_jsonl_fallback_in(state: &AppState, dir: &std::path::Path) {
    use std::io::{BufRead, BufReader};

    let Ok(entries) = std::fs::read_dir(dir) else {
        return;
    };

    let mut files: Vec<std::path::PathBuf> = entries
        .filter_map(|e| e.ok())
        .filter(|e| e.file_type().is_ok_and(|t| t.is_file()))
        .map(|e| e.path())
        .filter(|p| {
            p.file_name()
                .and_then(|f| f.to_str())
                .map(|f| f.starts_with("events.jsonl."))
                .unwrap_or(false)
        })
        .collect();
    files.sort();

    if files.is_empty() {
        return;
    }

    let started = std::time::Instant::now();
    // Quiet on small backlogs (the residue from a clean restart). Loud once
    // we're into "this might take a while" territory.
    if files.len() >= 10 {
        info!(file_count = files.len(), "replay starting");
    } else {
        tracing::debug!(file_count = files.len(), "replay starting");
    }

    let mut replayed_lines = 0usize;
    for file in &files {
        // BufReader::lines() avoids slurping a pathologically large file into
        // memory in one shot.
        let Ok(fh) = std::fs::File::open(file) else {
            continue;
        };
        let mut rows: Vec<(f64, Value)> = Vec::new();
        let mut complete = true;
        for line in BufReader::new(fh).lines() {
            let Ok(line) = line else {
                complete = false;
                break;
            };
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                complete = false;
                continue;
            };
            let ts = v.get("_ts").and_then(|x| x.as_f64()).unwrap_or(0.0);
            rows.push((ts, v));
        }
        rows.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        for (_ts, body) in rows {
            if crate::ingest::ingest_and_broadcast(
                state,
                body,
                None,
                crate::ingest::IngestSource::Replay,
            )
            .await
            .is_ok()
            {
                replayed_lines += 1;
            } else {
                complete = false;
            }
        }
        if complete {
            if std::fs::remove_file(file).is_err() {
                tracing::warn!("could not remove a completed replay file");
            }
        } else {
            tracing::warn!("incomplete replay file retained");
        }
    }

    if replayed_lines > 0 {
        let elapsed_ms = started.elapsed().as_millis();
        info!(
            replayed_lines,
            files = files.len(),
            elapsed_ms,
            "replay complete; broadcasting resync"
        );
        // SendError if no subscribers yet — fine, snapshot already fresh.
        let _ = state.ws_tx.send(crate::ws::WsMsg::Resync);
    }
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

    #[tokio::test]
    async fn replay_drains_files_silently_then_emits_resync() {
        use crate::ws::WsMsg;

        let tmp = TempDir::new().unwrap();
        db::harden_umask();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        let state = AppState::new(pool.clone());
        let mut rx = state.ws_tx.subscribe();

        // Five distinct fallback events spread across 2 files. Distinct _ts +
        // distinct tool_use_id so dedup keeps each as a fresh row.
        let make = |session: &str, ts: f64, tu: &str| -> String {
            json!({
                "session_id": session,
                "cwd": "/tmp",
                "transcript_path": "/no/such/path.jsonl",
                "tool_name": "Bash",
                "tool_input": {"command":"ls"},
                "tool_use_id": tu,
                "permission_mode": "default",
                "hook_event_name": "PreToolUse",
                "_ts": ts,
                "_hook_event": "PreToolUse",
            })
            .to_string()
        };
        let f1 = tmp.path().join("events.jsonl.10001");
        std::fs::write(
            &f1,
            format!(
                "{}\n{}\n{}\n",
                make("sess-A", 1_000_000.001, "tu-1"),
                make("sess-A", 1_000_000.002, "tu-2"),
                make("sess-B", 1_000_000.003, "tu-3"),
            ),
        )
        .unwrap();
        let f2 = tmp.path().join("events.jsonl.10002");
        std::fs::write(
            &f2,
            format!(
                "{}\n{}\n",
                make("sess-A", 1_000_000.004, "tu-4"),
                make("sess-B", 1_000_000.005, "tu-5"),
            ),
        )
        .unwrap();

        replay_jsonl_fallback_in(&state, tmp.path()).await;

        // Five rows, no broadcasts other than the single Resync.
        let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM events")
            .fetch_one(&pool)
            .await
            .unwrap();
        assert_eq!(count, 5);
        let unack: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM alerts WHERE acknowledged = 0")
            .fetch_one(&pool)
            .await
            .unwrap();
        assert_eq!(unack, 0, "replay must not fire alerts");

        let mut received = Vec::new();
        while let Ok(m) = rx.try_recv() {
            received.push(m);
        }
        // Exactly one message: the end-of-replay Resync. No State, no Alert,
        // no SessionNew and no Event.
        assert_eq!(received.len(), 1, "got: {received:?}");
        assert!(matches!(received[0], WsMsg::Resync), "got: {received:?}");

        // Both files were consumed.
        assert!(!f1.exists());
        assert!(!f2.exists());
    }

    #[tokio::test]
    async fn replay_skips_symlinks_and_retains_unreadable_or_uncommitted_rows() {
        let tmp = TempDir::new().unwrap();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        let state = AppState::new(pool.clone());
        let invalid = tmp.path().join("events.jsonl.bad");
        let missing = tmp.path().join("events.jsonl.no-session");
        let original = tmp.path().join("unrelated");
        let link = tmp.path().join("events.jsonl.link");
        std::fs::write(&invalid, b"{broken}\n").unwrap();
        std::fs::write(&missing, b"{}\n").unwrap();
        std::fs::write(
            &original,
            br#"{"session_id":"outside","hook_event_name":"Stop"}"#,
        )
        .unwrap();
        std::os::unix::fs::symlink(&original, &link).unwrap();
        replay_jsonl_fallback_in(&state, tmp.path()).await;
        assert!(invalid.exists() && missing.exists() && link.is_symlink());
        let n: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM events")
            .fetch_one(&pool)
            .await
            .unwrap();
        assert_eq!(n, 0);
    }

    #[tokio::test]
    async fn replay_with_empty_dir_is_noop() {
        let tmp = TempDir::new().unwrap();
        db::harden_umask();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        let state = AppState::new(pool);
        let mut rx = state.ws_tx.subscribe();
        replay_jsonl_fallback_in(&state, tmp.path()).await;
        // No backlog → no Resync.
        assert!(rx.try_recv().is_err());
    }
}
