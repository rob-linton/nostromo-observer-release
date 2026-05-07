//! Alert rule engine (PLAN.md §4.1).
//!
//! Evaluates state transitions and fires alerts when they match. Persists the
//! alert row so the Flutter client can recover via snapshot.unack_alerts on
//! reconnect. Debounces identical alerts within a 30 s window.

use anyhow::Result;
use sqlx::SqlitePool;

use crate::models::{AlertKind, SessionState};

pub const DEBOUNCE_SECS: f64 = 30.0;

#[derive(Debug, Clone)]
pub struct AlertConfig {
    pub debounce_secs: f64,
}

impl Default for AlertConfig {
    fn default() -> Self {
        Self {
            debounce_secs: DEBOUNCE_SECS,
        }
    }
}

/// Given a state transition, return the alert kind to fire (if any).
pub fn alert_for_transition(prev: SessionState, new: &SessionState) -> Option<AlertKind> {
    if prev == *new {
        return None;
    }
    match new {
        SessionState::WaitingInput => Some(AlertKind::WaitingInput),
        SessionState::Error => Some(AlertKind::Error),
        SessionState::Idle => {
            // Fire on any busy → idle transition. 30 s debounce prevents
            // rapid-fire spam; quick-turn sessions still get a single ding.
            let was_busy = matches!(
                prev,
                SessionState::BusyTool | SessionState::BusyThinking | SessionState::Starting
            );
            if was_busy {
                Some(AlertKind::IdleAfterWait)
            } else {
                None
            }
        }
        _ => None,
    }
}

/// Insert an alert row AFTER checking the 30 s debounce. Returns the new
/// row's id on fire, or `None` if the alert was debounced.
pub async fn fire_alert(
    pool: &SqlitePool,
    session_id: &str,
    kind: AlertKind,
    trigger_event_id: i64,
    event_ts: f64,
    config: &AlertConfig,
) -> Result<Option<i64>> {
    // Debounce: check last alert of this (session, kind) within window.
    let last_ts: Option<f64> = sqlx::query_scalar(
        r#"SELECT ts FROM alerts
            WHERE session_id = ? AND kind = ?
            ORDER BY ts DESC, id DESC
            LIMIT 1"#,
    )
    .bind(session_id)
    .bind(kind.as_str())
    .fetch_optional(pool)
    .await?;

    if let Some(t) = last_ts {
        if (event_ts - t).abs() < config.debounce_secs {
            return Ok(None);
        }
    }

    let res = sqlx::query(
        r#"INSERT INTO alerts (ts, session_id, kind, trigger_event_id, acknowledged)
           VALUES (?, ?, ?, ?, 0)"#,
    )
    .bind(event_ts)
    .bind(session_id)
    .bind(kind.as_str())
    .bind(trigger_event_id)
    .execute(pool)
    .await?;

    Ok(Some(res.last_insert_rowid()))
}

/// Auto-acknowledge all unacked alerts for a session whose alerting condition
/// has been left. Called on every state transition in the ingest path.
pub async fn auto_ack_on_state_leave(
    pool: &SqlitePool,
    session_id: &str,
    prev: SessionState,
    new: &SessionState,
) -> Result<()> {
    if prev == *new {
        return Ok(());
    }
    // Map: if we were in a state that had an active alert kind, and we've
    // left it, auto-ack that kind.
    if let Some(leaving_kind) = leaving_alert_kind(prev, new) {
        sqlx::query(
            r#"UPDATE alerts SET acknowledged = 1
                WHERE session_id = ? AND kind = ? AND acknowledged = 0"#,
        )
        .bind(session_id)
        .bind(leaving_kind.as_str())
        .execute(pool)
        .await?;
    }
    Ok(())
}

fn leaving_alert_kind(prev: SessionState, new: &SessionState) -> Option<AlertKind> {
    if prev == SessionState::WaitingInput && *new != SessionState::WaitingInput {
        return Some(AlertKind::WaitingInput);
    }
    if prev == SessionState::Error && *new != SessionState::Error {
        return Some(AlertKind::Error);
    }
    // IdleAfterWait is a one-shot alert when *entering* Idle; it auto-acks as
    // soon as the user does anything else (leaves Idle).
    if prev == SessionState::Idle && *new != SessionState::Idle {
        return Some(AlertKind::IdleAfterWait);
    }
    None
}

/// One-time startup sweep: ack any unack alert whose session has had no
/// events in the last hour. Such alerts almost always come from a daemon
/// crash that prevented `auto_ack_on_state_leave` from running — without
/// this sweep, the Flutter app's first snapshot.unack_alerts on next launch
/// rings the bell for sessions that ended hours ago. Returns the number of
/// rows acked.
pub async fn ack_stale_unack_alerts(pool: &SqlitePool) -> Result<u64> {
    let res = sqlx::query(
        r#"UPDATE alerts SET acknowledged = 1
            WHERE acknowledged = 0
              AND session_id IN (
                SELECT session_id FROM sessions
                 WHERE last_event_at < (strftime('%s','now') - 3600)
              )"#,
    )
    .execute(pool)
    .await?;
    Ok(res.rows_affected())
}

/// Ack a single alert row by id. Returns true if the row existed and was
/// flipped from 0 → 1.
pub async fn ack_alert(pool: &SqlitePool, id: i64) -> Result<bool> {
    let res = sqlx::query(
        r#"UPDATE alerts SET acknowledged = 1
            WHERE id = ? AND acknowledged = 0"#,
    )
    .bind(id)
    .execute(pool)
    .await?;
    Ok(res.rows_affected() > 0)
}

/// All unacknowledged alerts, newest first.
pub async fn list_unacknowledged(pool: &SqlitePool) -> Result<Vec<serde_json::Value>> {
    let rows = sqlx::query_as::<_, (i64, f64, String, String, i64)>(
        r#"SELECT id, ts, session_id, kind, trigger_event_id
             FROM alerts
            WHERE acknowledged = 0
            ORDER BY ts DESC, id DESC"#,
    )
    .fetch_all(pool)
    .await?;
    Ok(rows.into_iter().map(alert_json).collect())
}

/// Same as [`list_unacknowledged`] but on an existing connection (for use
/// inside a transaction with the snapshot reads).
pub async fn list_unacknowledged_with_conn(
    conn: &mut sqlx::SqliteConnection,
) -> Result<Vec<serde_json::Value>> {
    let rows = sqlx::query_as::<_, (i64, f64, String, String, i64)>(
        r#"SELECT id, ts, session_id, kind, trigger_event_id
             FROM alerts
            WHERE acknowledged = 0
            ORDER BY ts DESC, id DESC"#,
    )
    .fetch_all(conn)
    .await?;
    Ok(rows.into_iter().map(alert_json).collect())
}

fn alert_json((id, ts, sid, kind, tev): (i64, f64, String, String, i64)) -> serde_json::Value {
    serde_json::json!({
        "id": id,
        "ts": ts,
        "session_id": sid,
        "kind": kind,
        "trigger_event_id": tev,
    })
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

    #[tokio::test]
    async fn fires_then_debounces_within_window() {
        let (_tmp, pool) = fresh_pool().await;
        let cfg = AlertConfig::default();
        let t0 = 1_000.0;
        let a1 = fire_alert(&pool, "s", AlertKind::WaitingInput, 1, t0, &cfg)
            .await
            .unwrap();
        assert!(a1.is_some());
        let a2 = fire_alert(&pool, "s", AlertKind::WaitingInput, 2, t0 + 5.0, &cfg)
            .await
            .unwrap();
        assert!(a2.is_none(), "debounced within 30s");
        let a3 = fire_alert(&pool, "s", AlertKind::WaitingInput, 3, t0 + 60.0, &cfg)
            .await
            .unwrap();
        assert!(a3.is_some(), "outside debounce window fires");
    }

    #[tokio::test]
    async fn busy_to_idle_fires_regardless_of_duration() {
        // Any busy → idle fires; debounce handles spam.
        assert_eq!(
            alert_for_transition(SessionState::BusyTool, &SessionState::Idle),
            Some(AlertKind::IdleAfterWait),
        );
        assert_eq!(
            alert_for_transition(SessionState::BusyThinking, &SessionState::Idle),
            Some(AlertKind::IdleAfterWait),
        );
        // WaitingInput → Idle (user dismissed a prompt) does NOT fire.
        assert_eq!(
            alert_for_transition(SessionState::WaitingInput, &SessionState::Idle),
            None,
        );
    }

    #[tokio::test]
    async fn ack_and_unack_list() {
        let (_tmp, pool) = fresh_pool().await;
        let cfg = AlertConfig::default();
        let id = fire_alert(&pool, "s", AlertKind::Error, 1, 0.0, &cfg)
            .await
            .unwrap()
            .unwrap();
        assert_eq!(list_unacknowledged(&pool).await.unwrap().len(), 1);
        assert!(ack_alert(&pool, id).await.unwrap());
        assert_eq!(list_unacknowledged(&pool).await.unwrap().len(), 0);
        assert!(!ack_alert(&pool, id).await.unwrap(), "second ack is no-op");
    }

    async fn insert_session(pool: &SqlitePool, id: &str, last_event_at: f64) {
        sqlx::query(
            r#"INSERT INTO sessions
               (session_id, cwd, project_name, started_at, last_event_at, last_event_id)
               VALUES (?, '/tmp', 'p', 0, ?, 0)"#,
        )
        .bind(id)
        .bind(last_event_at)
        .execute(pool)
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn stale_alert_sweep_acks_only_quiet_sessions() {
        let (_tmp, pool) = fresh_pool().await;
        let cfg = AlertConfig::default();
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_secs_f64();

        // recent session: last event 10 minutes ago — should NOT be swept.
        insert_session(&pool, "fresh", now - 600.0).await;
        let _ = fire_alert(&pool, "fresh", AlertKind::WaitingInput, 1, 0.0, &cfg)
            .await
            .unwrap();
        // stale session: last event 2 hours ago — SHOULD be swept.
        insert_session(&pool, "stale", now - 7200.0).await;
        let _ = fire_alert(&pool, "stale", AlertKind::WaitingInput, 1, 0.0, &cfg)
            .await
            .unwrap();

        assert_eq!(list_unacknowledged(&pool).await.unwrap().len(), 2);
        let acked = ack_stale_unack_alerts(&pool).await.unwrap();
        assert_eq!(acked, 1, "exactly one stale alert acked");
        let remaining = list_unacknowledged(&pool).await.unwrap();
        assert_eq!(remaining.len(), 1);
        assert_eq!(remaining[0]["session_id"], "fresh");
    }

    #[tokio::test]
    async fn auto_ack_on_leave_waiting_input() {
        let (_tmp, pool) = fresh_pool().await;
        let cfg = AlertConfig::default();
        let _ = fire_alert(&pool, "s", AlertKind::WaitingInput, 1, 0.0, &cfg)
            .await
            .unwrap();
        assert_eq!(list_unacknowledged(&pool).await.unwrap().len(), 1);
        auto_ack_on_state_leave(
            &pool,
            "s",
            SessionState::WaitingInput,
            &SessionState::BusyTool,
        )
        .await
        .unwrap();
        assert_eq!(list_unacknowledged(&pool).await.unwrap().len(), 0);
    }
}
