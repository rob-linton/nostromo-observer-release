//! Session state derivation (PLAN.md §2 state machine).
//!
//! Pure function over the events table + a configurable "abandoned" threshold.

use anyhow::Result;
use serde_json::Value;
use sqlx::SqlitePool;

use crate::models::SessionState;

pub const DEFAULT_ABANDONED_AFTER_SECS: f64 = 15.0 * 60.0;

/// Context passed to compute_state. `now_epoch_secs` is injected so tests
/// don't need to mock wall-clock time.
pub struct StateCtx {
    pub now_epoch_secs: f64,
    pub abandoned_after_secs: f64,
}

impl StateCtx {
    pub fn now() -> Self {
        Self {
            now_epoch_secs: crate::ingest::now_epoch_secs(),
            abandoned_after_secs: DEFAULT_ABANDONED_AFTER_SECS,
        }
    }
}

/// Compute the current state of `session_id` from recent events.
///
/// Rules evaluated top-to-bottom:
/// 1. No events OR SessionStart latest with nothing after → `Starting`.
/// 2. SessionEnd is the latest event → `Ended` (terminal).
/// 3. Notification with an attention-grabbing sub-kind → `WaitingInput`.
/// 4. Latest Stop has a failure sub-field → `Error`.
/// 5. Unmatched PreToolUse exists (no PostToolUse for same tool_use_id) → `BusyTool`.
/// 6. Latest is PostToolUse (with no Stop since) → `BusyThinking`.
/// 7. Latest is Stop → `Idle`.
/// 8. Else, if wall-clock delta > abandoned threshold → `Abandoned`.
/// 9. Else → `Starting` (shouldn't happen in practice).
pub async fn compute_state(
    pool: &SqlitePool,
    session_id: &str,
    ctx: &StateCtx,
) -> Result<SessionState> {
    let rows = fetch_recent(pool, session_id).await?;
    compute_state_rows(&rows, ctx)
}

/// Variant that takes an in-flight SqliteConnection (e.g. inside a
/// transaction) so the snapshot endpoint can compute state consistently with
/// its other reads.
pub async fn compute_state_tx(
    conn: &mut sqlx::SqliteConnection,
    session_id: &str,
    ctx: &StateCtx,
) -> Result<SessionState> {
    let rows = sqlx::query_as::<_, (i64, f64, String, Option<String>, Option<String>, String)>(
        r#"SELECT id, ts, hook_event, notification_kind, tool_use_id, payload
             FROM events
            WHERE session_id = ?
            ORDER BY ts DESC, id DESC
            LIMIT 50"#,
    )
    .bind(session_id)
    .fetch_all(conn)
    .await?;
    compute_state_rows(&rows, ctx)
}

/// Projection of the `events` table used by state-derivation queries:
/// `(id, ts, hook_event, notification_kind, tool_use_id, payload)`.
type EventRow = (i64, f64, String, Option<String>, Option<String>, String);

async fn fetch_recent(pool: &SqlitePool, session_id: &str) -> Result<Vec<EventRow>> {
    Ok(sqlx::query_as::<_, EventRow>(
        r#"SELECT id, ts, hook_event, notification_kind, tool_use_id, payload
             FROM events
            WHERE session_id = ?
            ORDER BY ts DESC, id DESC
            LIMIT 50"#,
    )
    .bind(session_id)
    .fetch_all(pool)
    .await?)
}

fn compute_state_rows(rows: &[EventRow], ctx: &StateCtx) -> Result<SessionState> {
    if rows.is_empty() {
        return Ok(SessionState::Starting);
    }

    let latest_ts = rows[0].1;
    let latest_hook = rows[0].2.as_str();
    let latest_notif_kind = rows[0].3.as_deref();
    let latest_payload = &rows[0].5;

    // Rule 2: SessionEnd terminal.
    if latest_hook == "SessionEnd" {
        return Ok(SessionState::Ended);
    }

    // Rule 3: Notification with attention-grabbing sub-kind.
    if latest_hook == "Notification" {
        if let Some(kind) = latest_notif_kind {
            if is_waiting_notification(kind) {
                return Ok(SessionState::WaitingInput);
            }
        }
        // Some payloads put the sub-kind at different keys; look into the raw
        // payload as a fallback (Phase 0.5 confirms shape).
        if let Ok(v) = serde_json::from_str::<Value>(latest_payload) {
            if let Some(k) = v.get("kind").and_then(|x| x.as_str()) {
                if is_waiting_notification(k) {
                    return Ok(SessionState::WaitingInput);
                }
            }
        }
    }

    // Rule 4: Stop with failure.
    if latest_hook == "Stop" {
        if let Ok(v) = serde_json::from_str::<Value>(latest_payload) {
            if stop_payload_is_failure(&v) {
                return Ok(SessionState::Error);
            }
        }
        return Ok(SessionState::Idle);
    }

    // Rule 5: Unmatched PreToolUse (scan for any PreToolUse with no PostToolUse
    // for the same tool_use_id within the fetched window).
    //
    // Certain tools BLOCK Claude waiting for user input — ExitPlanMode (plan
    // approval dialog), AskUserQuestion (question dialog) — so an unmatched
    // Pre for those tools means the session is paused, not busy.
    match unmatched_pretooluse_tool(rows, latest_payload) {
        Some(tool) if tool_blocks_for_user(&tool) => {
            return Ok(SessionState::WaitingInput);
        }
        Some(_) => {
            return Ok(SessionState::BusyTool);
        }
        None => {}
    }

    // Rule 6: Latest is PostToolUse with no Stop after.
    if latest_hook == "PostToolUse" {
        return Ok(SessionState::BusyThinking);
    }

    // Rule 7: these hooks mean claude is actively thinking / working even
    // though no unmatched Pre exists yet — a submitted prompt before the
    // first tool call, a subagent handoff, or a compaction prep. Previously
    // fell through to `Starting` (gray dot), which was misleading.
    if matches!(
        latest_hook,
        "UserPromptSubmit" | "SubagentStop" | "PreCompact"
    ) {
        return Ok(SessionState::BusyThinking);
    }

    // Rule 8: too much time elapsed since the last event.
    if ctx.now_epoch_secs - latest_ts > ctx.abandoned_after_secs {
        return Ok(SessionState::Abandoned);
    }

    // Rule 1: Only SessionStart seen (and recent).
    if latest_hook == "SessionStart" {
        return Ok(SessionState::Starting);
    }

    // Residual default: we have a recent event that matched none of the
    // specific rules — claude is doing *something*. Flipped from
    // `Starting` (gray) to `BusyThinking` (green) so unknown-hook futures
    // don't mis-classify active sessions as "not started".
    Ok(SessionState::BusyThinking)
}

fn is_waiting_notification(kind: &str) -> bool {
    matches!(
        kind,
        "idle_prompt" | "permission_prompt" | "elicitation_dialog"
    )
}

/// Look for failure hints in a Stop payload. Conservative: we'd rather miss
/// a failure alert than fire false positives during a healthy Stop.
fn stop_payload_is_failure(v: &Value) -> bool {
    // Known keys to probe. Extend once real failure fixtures land.
    if let Some(reason) = v.get("stop_reason").and_then(|x| x.as_str()) {
        if matches!(
            reason,
            "error" | "failure" | "rate_limit" | "tool_error" | "turn_error"
        ) {
            return true;
        }
    }
    if v.get("error").is_some() {
        return true;
    }
    if let Some(b) = v.get("is_error").and_then(|x| x.as_bool()) {
        return b;
    }
    false
}

/// Within the recent window, find a PreToolUse whose tool_use_id has NO
/// matching PostToolUse, and return its tool_name so the caller can decide
/// whether this Pre is a "working" Pre or a "blocking" (user-input) Pre.
///
/// Falls back to parsing `latest_payload` for `tool_name` when the matching
/// row in the query projection doesn't surface it (the projection we use
/// doesn't select tool_name — we rely on the latest event's payload when
/// the latest event IS the unmatched Pre).
fn unmatched_pretooluse_tool(rows: &[EventRow], latest_payload: &str) -> Option<String> {
    // Track open tool_use_ids in chronological order; map to the row index
    // so we can recover the tool name by re-parsing that row's payload.
    let mut open: std::collections::HashMap<String, usize> = std::collections::HashMap::new();
    // rows[0] is newest; walk in reverse for chronological order.
    for (i, (_, _, hook, _, tool_use_id, _)) in rows.iter().enumerate().rev() {
        let Some(id) = tool_use_id.as_deref() else {
            continue;
        };
        match hook.as_str() {
            "PreToolUse" => {
                open.insert(id.to_string(), i);
            }
            "PostToolUse" => {
                open.remove(id);
            }
            _ => {}
        }
    }
    if open.is_empty() {
        return None;
    }
    // Pick the most-recent open Pre (lowest index in our newest-first array).
    let (_id, row_idx) = open.iter().min_by_key(|(_, &i)| i)?;
    // Try the latest-payload fast path first (common case: the blocking
    // Pre IS the latest event).
    if *row_idx == 0 {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(latest_payload) {
            if let Some(n) = v.get("tool_name").and_then(|x| x.as_str()) {
                return Some(n.to_string());
            }
        }
    }
    // Fallback: we don't have the payload for non-latest rows in the
    // projection. Return an empty placeholder — caller treats as "busy, not
    // blocking" which is the safe default.
    Some(String::new())
}

/// Tools that pause Claude Code waiting for user input. Unmatched Pre for any
/// of these means the session is `WaitingInput`, not `BusyTool`.
fn tool_blocks_for_user(tool: &str) -> bool {
    matches!(tool, "ExitPlanMode" | "AskUserQuestion")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{db, ingest::ingest_event};
    use serde_json::json;
    use tempfile::TempDir;

    async fn fresh_pool() -> (TempDir, SqlitePool) {
        let tmp = TempDir::new().unwrap();
        db::harden_umask();
        let pool = db::open_pool_in(tmp.path()).await.unwrap();
        (tmp, pool)
    }

    fn event_body(hook: &str, session: &str, ts: f64, extra: Value) -> Value {
        let mut v = json!({
            "session_id": session,
            "cwd": "/tmp/p",
            "hook_event_name": hook,
            "_hook_event": hook,
            "_ts": ts,
        });
        if let Some(obj) = v.as_object_mut() {
            if let Some(e) = extra.as_object() {
                for (k, val) in e {
                    obj.insert(k.clone(), val.clone());
                }
            }
        }
        v
    }

    #[tokio::test]
    async fn empty_session_is_starting() {
        let (_tmp, pool) = fresh_pool().await;
        let s = compute_state(&pool, "nonexistent", &StateCtx::now())
            .await
            .unwrap();
        assert_eq!(s, SessionState::Starting);
    }

    #[tokio::test]
    async fn session_end_terminates() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(&pool, event_body("SessionStart", "s", 1.0, json!({})), None)
            .await
            .unwrap();
        ingest_event(&pool, event_body("SessionEnd", "s", 2.0, json!({})), None)
            .await
            .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::Ended);
    }

    #[tokio::test]
    async fn notification_permission_prompt_waits() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body(
                "Notification",
                "s",
                1.0,
                json!({"notification_kind":"permission_prompt"}),
            ),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::WaitingInput);
    }

    #[tokio::test]
    async fn unmatched_pre_is_busy_tool() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body(
                "PreToolUse",
                "s",
                1.0,
                json!({"tool_name":"Bash","tool_use_id":"t1"}),
            ),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::BusyTool);
    }

    #[tokio::test]
    async fn matched_pre_post_with_stop_is_idle() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body(
                "PreToolUse",
                "s",
                1.0,
                json!({"tool_name":"Bash","tool_use_id":"t1"}),
            ),
            None,
        )
        .await
        .unwrap();
        ingest_event(
            &pool,
            event_body(
                "PostToolUse",
                "s",
                2.0,
                json!({"tool_name":"Bash","tool_use_id":"t1"}),
            ),
            None,
        )
        .await
        .unwrap();
        ingest_event(&pool, event_body("Stop", "s", 3.0, json!({})), None)
            .await
            .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::Idle);
    }

    #[tokio::test]
    async fn post_without_stop_is_busy_thinking() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body(
                "PreToolUse",
                "s",
                1.0,
                json!({"tool_name":"Bash","tool_use_id":"t1"}),
            ),
            None,
        )
        .await
        .unwrap();
        ingest_event(
            &pool,
            event_body(
                "PostToolUse",
                "s",
                2.0,
                json!({"tool_name":"Bash","tool_use_id":"t1"}),
            ),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::BusyThinking);
    }

    // Use a fresh-ish timestamp so the abandoned threshold doesn't trip.
    fn recent_ts(offset: f64) -> f64 {
        crate::ingest::now_epoch_secs() - 60.0 + offset
    }

    #[tokio::test]
    async fn user_prompt_submit_is_busy_thinking() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body("SessionStart", "s", recent_ts(0.0), json!({})),
            None,
        )
        .await
        .unwrap();
        ingest_event(
            &pool,
            event_body(
                "UserPromptSubmit",
                "s",
                recent_ts(1.0),
                json!({"prompt": "hi"}),
            ),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::BusyThinking);
    }

    #[tokio::test]
    async fn subagent_stop_is_busy_thinking() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body("SessionStart", "s", recent_ts(0.0), json!({})),
            None,
        )
        .await
        .unwrap();
        ingest_event(
            &pool,
            event_body("SubagentStop", "s", recent_ts(1.0), json!({})),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::BusyThinking);
    }

    #[tokio::test]
    async fn pre_compact_is_busy_thinking() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body("SessionStart", "s", recent_ts(0.0), json!({})),
            None,
        )
        .await
        .unwrap();
        ingest_event(
            &pool,
            event_body("PreCompact", "s", recent_ts(1.0), json!({})),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::BusyThinking);
    }

    #[tokio::test]
    async fn session_start_alone_still_starting() {
        // Regression: flipping the residual default to BusyThinking must
        // NOT affect the lone-SessionStart case.
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body("SessionStart", "s", recent_ts(0.0), json!({})),
            None,
        )
        .await
        .unwrap();
        let s = compute_state(&pool, "s", &StateCtx::now()).await.unwrap();
        assert_eq!(s, SessionState::Starting);
    }

    #[tokio::test]
    async fn old_stop_is_abandoned() {
        let (_tmp, pool) = fresh_pool().await;
        ingest_event(
            &pool,
            event_body("SessionStart", "s", 100.0, json!({})),
            None,
        )
        .await
        .unwrap();
        let ctx = StateCtx {
            now_epoch_secs: 100.0 + 60.0 * 60.0, // 1 h later
            abandoned_after_secs: 10.0 * 60.0,
        };
        let s = compute_state(&pool, "s", &ctx).await.unwrap();
        assert_eq!(s, SessionState::Abandoned);
    }
}
