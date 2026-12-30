//! Contracts for the standalone observer. Each test has an isolated database.
use axum::{
    body::Body,
    http::{Request, StatusCode},
};
use observerd::{
    app, db,
    ingest::{ingest_and_broadcast, ingest_event, AppState, IngestSource},
    state::{compute_state, StateCtx},
};
use serde_json::json;
use tempfile::TempDir;
use tower::ServiceExt;

async fn isolated() -> (TempDir, AppState) {
    let dir = TempDir::new().unwrap();
    let pool = db::open_pool_in(dir.path()).await.unwrap();
    (dir, AppState::new(pool))
}

#[tokio::test]
async fn only_metadata_reaches_storage_and_live_subscribers() {
    let (_dir, app) = isolated().await;
    let mut rx = app.ws_tx.subscribe();
    let input = json!({
        "session_id":"demo-web", "hook_event_name":"Stop", "_ts":123.0,
        "cwd":"/omitted/example", "transcript_path":"/omitted/session.txt",
        "error":{"message":"omitted"}, "tool_input":{"argument":"omitted"},
        "tool_response":"omitted", "prompt":"omitted", "other":"omitted"
    });
    ingest_and_broadcast(&app, input, None, IngestSource::Live)
        .await
        .unwrap();
    let (project, transcript, payload): (String, Option<String>, String) =
        sqlx::query_as("SELECT cwd, transcript_path, payload FROM events")
            .fetch_one(&app.pool)
            .await
            .unwrap();
    assert_eq!(project, "example");
    assert_eq!(transcript, None);
    assert!(!payload.contains("omitted"));
    assert_eq!(
        compute_state(&app.pool, "demo-web", &StateCtx::now())
            .await
            .unwrap()
            .as_str(),
        "error"
    );
    let mut saw_event = false;
    while let Ok(msg) = rx.try_recv() {
        saw_event |= matches!(msg, observerd::ws::WsMsg::Event { .. });
        assert!(!serde_json::to_string(&msg).unwrap().contains("omitted"));
    }
    assert!(saw_event);
}

#[tokio::test]
async fn failed_session_write_leaves_event_retryable() {
    let (_dir, app) = isolated().await;
    let event = json!({"session_id":"demo","hook_event_name":"SessionStart","_ts":123.0});
    sqlx::query("CREATE TRIGGER abort_insert BEFORE INSERT ON sessions BEGIN SELECT RAISE(ABORT, 'test'); END")
        .execute(&app.pool).await.unwrap();
    assert!(ingest_event(&app.pool, event.clone(), None).await.is_err());
    let n: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM events")
        .fetch_one(&app.pool)
        .await
        .unwrap();
    assert_eq!(n, 0);
    sqlx::query("DROP TRIGGER abort_insert")
        .execute(&app.pool)
        .await
        .unwrap();
    assert!(ingest_event(&app.pool, event, None)
        .await
        .unwrap()
        .is_some());
}

#[tokio::test]
async fn viewer_uses_loopback_origin_only() {
    let (_dir, state) = isolated().await;
    let viewer = app::router(state);
    for (origin, status) in [
        ("http://127.0.0.1:7777", StatusCode::OK),
        ("http://127.0.0.1:7778", StatusCode::FORBIDDEN),
        ("https://example.org", StatusCode::FORBIDDEN),
    ] {
        let req = Request::builder()
            .uri("/")
            .header("host", "127.0.0.1:7777")
            .header("origin", origin)
            .body(Body::empty())
            .unwrap();
        assert_eq!(viewer.clone().oneshot(req).await.unwrap().status(), status);
    }
}

#[tokio::test]
async fn malformed_event_has_no_side_effects() {
    let (_dir, state) = isolated().await;
    let viewer = app::router(state.clone());
    for body in [
        json!({"session_id":"demo"}),
        json!({"hook_event_name":"SessionStart"}),
        json!({"session_id":"demo","hook_event_name":"SessionStart","_ts":"bad"}),
    ] {
        let req = Request::builder()
            .method("POST")
            .uri("/event")
            .header("content-type", "application/json")
            .body(Body::from(body.to_string()))
            .unwrap();
        assert_eq!(
            viewer.clone().oneshot(req).await.unwrap().status(),
            StatusCode::BAD_REQUEST
        );
    }
    let n: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM events")
        .fetch_one(&state.pool)
        .await
        .unwrap();
    assert_eq!(n, 0);
}

#[tokio::test]
async fn late_backlog_cannot_rewind_an_ended_session() {
    let (_dir, state) = isolated().await;
    let end = json!({"session_id":"sample","hook_event_name":"SessionEnd","_ts":45.0});
    let start = json!({"session_id":"sample","hook_event_name":"SessionStart","_ts":10.0});
    let first = ingest_event(&state.pool, end, None).await.unwrap().unwrap();
    ingest_and_broadcast(&state, start, None, IngestSource::Replay)
        .await
        .unwrap();
    let stored:(f64,f64,i64,Option<f64>) = sqlx::query_as(
        "SELECT started_at, last_event_at, last_event_id, ended_at FROM sessions WHERE session_id='sample'"
    ).fetch_one(&state.pool).await.unwrap();
    assert_eq!(stored, (10.0, 45.0, first.event.id, Some(45.0)));
}

#[tokio::test]
async fn foreign_and_mixed_paths_never_reach_the_viewer_or_database() {
    let (_dir, app) = isolated().await;
    let mut rx = app.ws_tx.subscribe();
    for (i, (path, expected)) in [
        (r"C:\withheld\studio\client\", "client"),
        (r"\\withheld\private\service", "service"),
        (r"/withheld\project/worker", "worker"),
        (r"C:\", "untitled"),
        (r"/withheld/..", "untitled"),
    ]
    .into_iter()
    .enumerate()
    {
        let sid = format!("demo-{i}");
        let body = json!({"session_id": sid,"hook_event_name":"SessionStart","cwd":path,"_ts":i});
        ingest_and_broadcast(&app, body, None, IngestSource::Live)
            .await
            .unwrap();
        let (label, payload): (String, String) =
            sqlx::query_as("SELECT cwd,payload FROM events WHERE session_id=?")
                .bind(&sid)
                .fetch_one(&app.pool)
                .await
                .unwrap();
        assert_eq!(label, expected);
        assert!(!payload.contains("withheld"));
        while let Ok(msg) = rx.try_recv() {
            assert!(!serde_json::to_string(&msg).unwrap().contains("withheld"));
        }
    }
}
