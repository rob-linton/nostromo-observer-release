//! Replays synthetic hook payloads through the
//! ingest pipeline, asserting they all land in the DB with correct fields.

use observerd::{db, ingest::ingest_event};
use serde_json::Value;
use tempfile::TempDir;

fn fixture_lines(name: &str) -> Vec<Value> {
    let path = format!("tests/fixtures/hook_payloads/{name}");
    let body = std::fs::read_to_string(&path).expect(&path);
    body.lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str::<Value>(l).expect("parse fixture"))
        .collect()
}

#[tokio::test]
async fn replays_synthetic_pretooluse_fixtures() {
    let tmp = TempDir::new().unwrap();
    db::harden_umask();
    let pool = db::open_pool_in(tmp.path()).await.unwrap();

    let rows = fixture_lines("pretooluse_samples.jsonl");
    assert!(!rows.is_empty(), "fixture file is empty");

    for row in &rows {
        let ev = ingest_event(&pool, row.clone(), None).await.unwrap();
        assert!(ev.is_some(), "expected fresh insert for synthetic fixture");
        let ev = ev.unwrap();
        assert_eq!(ev.event.hook_event, "PreToolUse");
        assert!(!ev.event.session_id.is_empty());
        assert!(!ev.event.cwd.is_empty());
    }

    let count: i64 = sqlx::query_scalar("SELECT COUNT(*) FROM events")
        .fetch_one(&pool)
        .await
        .unwrap();
    assert_eq!(count, rows.len() as i64);
}

#[tokio::test]
async fn replays_synthetic_posttooluse_fixtures() {
    let tmp = TempDir::new().unwrap();
    db::harden_umask();
    let pool = db::open_pool_in(tmp.path()).await.unwrap();

    for row in fixture_lines("posttooluse_samples.jsonl") {
        let ev = ingest_event(&pool, row, None).await.unwrap();
        assert!(ev.is_some());
        let ev = ev.unwrap();
        assert_eq!(ev.event.hook_event, "PostToolUse");
        assert!(
            ev.event.tool_use_id.is_some(),
            "PostToolUse should pair via tool_use_id"
        );
    }
}
