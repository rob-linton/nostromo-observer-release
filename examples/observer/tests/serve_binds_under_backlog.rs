//! Regression test for the 2026-05-07 startup-livelock incident: with a large
//! JSONL fallback backlog, `/healthz` must respond quickly because replay
//! drains in the background after bind, not synchronously before it.

use observerd::{app, db, ingest::AppState};
use serde_json::json;
use std::time::Duration;
use tempfile::TempDir;
use tokio::net::TcpListener;

#[tokio::test]
async fn healthz_responds_under_500ms_with_50_file_backlog() {
    let tmp = TempDir::new().unwrap();
    db::harden_umask();
    let pool = db::open_pool_in(tmp.path()).await.unwrap();
    let state = AppState::new(pool);

    // 50 fallback files, each one valid PreToolUse with a distinct ts +
    // tool_use_id so dedup keeps them all. If replay ran synchronously
    // before bind it would block for at least seconds — we want healthz
    // back in well under one.
    for i in 0..50 {
        let body = json!({
            "session_id": format!("backlog-sess-{i}"),
            "cwd": "/tmp",
            "transcript_path": "/no/such.jsonl",
            "tool_name": "Bash",
            "tool_input": {"command":"true"},
            "tool_use_id": format!("tu-{i}"),
            "permission_mode": "default",
            "hook_event_name": "PreToolUse",
            "_ts": 1_000_000.0 + (i as f64) / 1000.0,
            "_hook_event": "PreToolUse",
        });
        let path = tmp.path().join(format!("events.jsonl.{}", 10_000 + i));
        std::fs::write(&path, format!("{body}\n")).unwrap();
    }

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let replay_dir = tmp.path().to_path_buf();
    let server = tokio::spawn(async move {
        app::serve_on_listener(state, listener, replay_dir)
            .await
            .ok();
    });

    // Bound the request itself, including response-body delivery. Checking
    // elapsed time only after a failed attempt misses slow successful calls.
    let body = tokio::time::timeout(Duration::from_millis(500), async {
        reqwest::get(format!("http://{addr}/healthz"))
            .await
            .unwrap()
            .error_for_status()
            .unwrap()
            .text()
            .await
            .unwrap()
    })
    .await
    .expect("healthz exceeded 500 ms with replay pending");
    assert!(body.contains("\"ok\":true"));

    server.abort();
}
