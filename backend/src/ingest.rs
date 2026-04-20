//! Hook-event ingestion.
//!
//! Ground truth from Phase 0.5 capture (see STATUS.md / tests/fixtures/):
//!   - `hook_event_name` (NOT `hook_event`)
//!   - `session_id` UUID string
//!   - `cwd` absolute path
//!   - `transcript_path` absolute .jsonl path
//!   - `tool_name`, `tool_input`, `tool_use_id`
//!   - `tool_response` (PostToolUse only)
//!   - `permission_mode`
//!
//! Unknown fields are preserved in the raw `payload` column; any time derivation
//! can't find a key it expects, we log `tracing::warn!` so divergence is visible
//! rather than silent.

use anyhow::{Context, Result};
use axum::{
    extract::{Query, State},
    http::StatusCode,
    Json,
};
use serde::Deserialize;
use serde_json::Value;
use sqlx::SqlitePool;
use std::sync::Arc;

use crate::models::Event;

/// App state shared by axum routes.
#[derive(Clone)]
pub struct AppState {
    pub pool: SqlitePool,
    pub last_event_ingested_at: Arc<std::sync::RwLock<Option<f64>>>,
}

#[derive(Debug, Deserialize)]
pub struct HookQuery {
    /// Fallback hook name when the body lacks `_hook_event` / `hook_event_name`
    /// (e.g. when jq was absent at hook-emit time).
    pub hook: Option<String>,
}

/// Typed view over the known hook-payload fields. Everything else stays in the
/// raw `Value` and is persisted verbatim to the `payload` column.
#[derive(Debug, Deserialize, Default)]
#[serde(default)]
struct KnownFields {
    /// Injected by Phase 0.5 capture hook or Phase 1 emit.sh (jq-present path).
    _hook_event: Option<String>,
    /// Claude Code native field.
    hook_event_name: Option<String>,
    _ts: Option<f64>,
    session_id: Option<String>,
    cwd: Option<String>,
    transcript_path: Option<String>,
    tool_name: Option<String>,
    tool_use_id: Option<String>,
    /// Used by `Notification` events.
    kind: Option<String>,
    notification_kind: Option<String>,
}

/// POST /event?hook=<EventName>
///
/// 202 on success. 400 on non-object body. 413 on oversized body (handled by
/// tower_http limit layer before we see it).
pub async fn post_event(
    State(state): State<AppState>,
    Query(q): Query<HookQuery>,
    Json(body): Json<Value>,
) -> Result<StatusCode, (StatusCode, String)> {
    if !body.is_object() {
        return Err((StatusCode::BAD_REQUEST, "body must be a JSON object".into()));
    }

    let hook_override = q.hook;
    let pool = state.pool.clone();
    let last_ts = state.last_event_ingested_at.clone();

    // Ingest in background; return 202 immediately.
    tokio::spawn(async move {
        match ingest_event(&pool, body, hook_override).await {
            Ok(Some(event)) => {
                if let Ok(mut w) = last_ts.write() {
                    *w = Some(event.received_at);
                }
                tracing::debug!(id = event.id, hook = %event.hook_event, "ingested");
            }
            Ok(None) => {
                tracing::trace!("ingest dedup no-op");
            }
            Err(err) => {
                tracing::error!(?err, "ingest failed");
            }
        }
    });

    Ok(StatusCode::ACCEPTED)
}

/// Ingest one event.
///
/// Returns `Ok(Some(event))` on fresh insert, `Ok(None)` on dedup no-op.
pub async fn ingest_event(
    pool: &SqlitePool,
    body: Value,
    hook_override: Option<String>,
) -> Result<Option<Event>> {
    // serde_json::Value → typed view of known fields (infallible; uses defaults).
    let known: KnownFields = serde_json::from_value(body.clone())
        .unwrap_or_default();

    // Resolve hook name: query param > body._hook_event > body.hook_event_name.
    let hook_event = hook_override
        .or(known._hook_event)
        .or(known.hook_event_name)
        .ok_or_else(|| {
            let keys: Vec<_> = body
                .as_object()
                .map(|o| o.keys().cloned().collect())
                .unwrap_or_default();
            tracing::warn!(?keys, "event missing hook name");
            anyhow::anyhow!("hook event name not found in body or query")
        })?;

    let session_id = known.session_id.unwrap_or_else(|| "unknown".to_string());
    let cwd = known.cwd.unwrap_or_default();
    let ts = known._ts.unwrap_or_else(now_epoch_secs);
    let received_at = now_epoch_secs();

    // Notification sub-kind — present on the `Notification` event.
    // Field name is a best-guess; body is preserved raw so we can re-derive later.
    let notification_kind = known
        .notification_kind
        .or(known.kind)
        .filter(|_| hook_event == "Notification");

    let dedupe_key = compute_dedupe_key(&session_id, ts, &hook_event, &body);
    let payload_json = serde_json::to_string(&body).context("serialize payload")?;
    let summary = short_summary(&hook_event, known.tool_name.as_deref());

    // INSERT OR IGNORE — retries become no-ops.
    let res = sqlx::query(
        r#"
        INSERT OR IGNORE INTO events
          (ts, received_at, session_id, hook_event, notification_kind,
           tool_name, tool_use_id, cwd, transcript_path, payload,
           summary, dedupe_key)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        "#,
    )
    .bind(ts)
    .bind(received_at)
    .bind(&session_id)
    .bind(&hook_event)
    .bind(notification_kind.as_deref())
    .bind(known.tool_name.as_deref())
    .bind(known.tool_use_id.as_deref())
    .bind(&cwd)
    .bind(known.transcript_path.as_deref())
    .bind(&payload_json)
    .bind(summary.as_deref())
    .bind(&dedupe_key)
    .execute(pool)
    .await?;

    if res.rows_affected() == 0 {
        return Ok(None);
    }

    let id = res.last_insert_rowid();

    // Upsert session row.
    let project_name = project_name_from_cwd(&cwd);
    sqlx::query(
        r#"
        INSERT INTO sessions
          (session_id, cwd, project_name, started_at, last_event_at, last_event_id)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(session_id) DO UPDATE SET
          last_event_at = excluded.last_event_at,
          last_event_id = excluded.last_event_id,
          ended_at = CASE
            WHEN excluded.last_event_at > 0 AND sessions.ended_at IS NULL
              AND excluded.last_event_id = (
                SELECT id FROM events WHERE hook_event='SessionEnd'
                  AND session_id = excluded.session_id
                ORDER BY ts DESC, id DESC LIMIT 1
              )
            THEN excluded.last_event_at
            ELSE sessions.ended_at
          END
        "#,
    )
    .bind(&session_id)
    .bind(&cwd)
    .bind(&project_name)
    .bind(ts)
    .bind(ts)
    .bind(id)
    .execute(pool)
    .await?;

    Ok(Some(Event {
        id,
        ts,
        received_at,
        session_id,
        hook_event,
        notification_kind,
        tool_name: known.tool_name,
        tool_use_id: known.tool_use_id,
        cwd,
        transcript_path: known.transcript_path,
        payload: payload_json,
        summary,
        dedupe_key,
    }))
}

/// BLAKE3 of a canonical JSON array `[session_id, ts, hook_event, payload]`.
/// Canonical = sorted keys throughout the payload (avoids concatenation ambiguity).
fn compute_dedupe_key(session_id: &str, ts: f64, hook_event: &str, payload: &Value) -> String {
    let canonical = canonicalize(payload);
    let arr = Value::Array(vec![
        Value::String(session_id.to_string()),
        // ts as string to avoid float equality surprises across serializers.
        Value::String(format!("{ts:.6}")),
        Value::String(hook_event.to_string()),
        canonical,
    ]);
    let s = serde_json::to_string(&arr).expect("serialize canonical");
    blake3::hash(s.as_bytes()).to_hex().to_string()
}

/// Recursively sort object keys; leave arrays and scalars as-is.
fn canonicalize(v: &Value) -> Value {
    match v {
        Value::Object(map) => {
            let mut entries: Vec<_> = map.iter().map(|(k, v)| (k.clone(), canonicalize(v))).collect();
            entries.sort_by(|a, b| a.0.cmp(&b.0));
            Value::Object(entries.into_iter().collect())
        }
        Value::Array(a) => Value::Array(a.iter().map(canonicalize).collect()),
        _ => v.clone(),
    }
}

fn short_summary(hook: &str, tool: Option<&str>) -> Option<String> {
    Some(match (hook, tool) {
        ("PreToolUse", Some(t)) => format!("PreToolUse: {t}"),
        ("PostToolUse", Some(t)) => format!("PostToolUse: {t}"),
        _ => hook.to_string(),
    })
}

fn project_name_from_cwd(cwd: &str) -> String {
    std::path::Path::new(cwd)
        .file_name()
        .and_then(|s| s.to_str())
        .map(|s| s.to_string())
        .unwrap_or_else(|| cwd.to_string())
}

fn now_epoch_secs() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::db;
    use tempfile::TempDir;

    async fn fresh_pool() -> (TempDir, SqlitePool) {
        let tmp = TempDir::new().unwrap();
        db::harden_umask();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        (tmp, pool)
    }

    fn pretooluse_fixture() -> Value {
        serde_json::from_str(
            r#"{
                "session_id": "uuid-1",
                "cwd": "/Users/reviewer/src/foo",
                "transcript_path": "/t.jsonl",
                "tool_name": "Bash",
                "tool_input": {"command":"ls"},
                "tool_use_id": "toolu_abc",
                "permission_mode": "default",
                "hook_event_name": "PreToolUse",
                "_ts": 1776659000.000000,
                "_hook_event": "PreToolUse"
            }"#,
        )
        .unwrap()
    }

    #[tokio::test]
    async fn ingests_basic_pretooluse() {
        let (_tmp, pool) = fresh_pool().await;
        let ev = ingest_event(&pool, pretooluse_fixture(), None)
            .await
            .unwrap()
            .expect("fresh insert");
        assert_eq!(ev.hook_event, "PreToolUse");
        assert_eq!(ev.session_id, "uuid-1");
        assert_eq!(ev.tool_name.as_deref(), Some("Bash"));
    }

    #[tokio::test]
    async fn dedup_rejects_identical_retry() {
        let (_tmp, pool) = fresh_pool().await;
        let first = ingest_event(&pool, pretooluse_fixture(), None)
            .await
            .unwrap();
        assert!(first.is_some());
        // Same body, same dedupe key → no new row.
        let dup = ingest_event(&pool, pretooluse_fixture(), None)
            .await
            .unwrap();
        assert!(dup.is_none());
    }

    #[tokio::test]
    async fn query_param_fills_missing_hook_name() {
        let (_tmp, pool) = fresh_pool().await;
        let mut body = pretooluse_fixture();
        body.as_object_mut().unwrap().remove("hook_event_name");
        let ev = ingest_event(&pool, body, Some("PreToolUse".into()))
            .await
            .unwrap()
            .unwrap();
        assert_eq!(ev.hook_event, "PreToolUse");
    }

    #[tokio::test]
    async fn project_name_derived_from_cwd() {
        let (_tmp, pool) = fresh_pool().await;
        let ev = ingest_event(&pool, pretooluse_fixture(), None)
            .await
            .unwrap()
            .unwrap();
        let project: String =
            sqlx::query_scalar("SELECT project_name FROM sessions WHERE session_id = ?")
                .bind(&ev.session_id)
                .fetch_one(&pool)
                .await
                .unwrap();
        assert_eq!(project, "foo");
    }
}
