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
use dashmap::DashMap;
use serde::Deserialize;
use serde_json::Value;
use sqlx::SqlitePool;
use std::sync::Arc;
use tokio::sync::{broadcast, Mutex};

use std::path::PathBuf;

use crate::alerts::{self, AlertConfig};
use crate::models::{Event, SessionState};
use crate::prompt_log;
use crate::state::{self, StateCtx};
use crate::transcript;
use crate::ws::{self, WsMsg};

/// Where an ingested event came from. `Replay` suppresses user-visible side
/// effects (alerts, WS broadcasts, prompt-log writes) so a startup drain of
/// stale fallback events doesn't ring the bell or flood connected clients —
/// see app::serve_on_listener / replay_jsonl_fallback_in.
#[derive(Copy, Clone, Debug, PartialEq, Eq)]
pub enum IngestSource {
    Live,
    Replay,
}

/// Per-session mutable metadata held across compute+broadcast to avoid races.
#[derive(Debug, Clone)]
pub struct SessionMeta {
    pub state: SessionState,
    pub entered_at: f64,
    /// Number of `compact_boundary` records we've observed in this session's
    /// transcript so far. When a fresh scan sees a higher count, a `/compact`
    /// has happened and we broadcast `CompactBoundary` so the frontend can
    /// flush its ring buffer.
    pub compact_count: usize,
    /// How many prompts from this session's transcript we've already
    /// appended to the daily prompt log. Scans after this index append new
    /// ones. In-memory only, so a daemon restart may re-log prompts that
    /// are still visible in the transcript — accepted for simplicity.
    pub logged_prompt_count: usize,
    /// Wall-clock unix seconds of the last event processed for this session.
    /// Drives the idle-sweep that evicts this entry (see `sweep_stale_session_meta`)
    /// so the `session_meta` map can't grow unbounded for sessions that never
    /// fire `SessionEnd` (e.g. VS Code sessions).
    pub last_touch_unix: f64,
}

impl SessionMeta {
    pub fn new() -> Self {
        Self {
            state: SessionState::Starting,
            entered_at: 0.0,
            compact_count: 0,
            logged_prompt_count: 0,
            last_touch_unix: now_unix(),
        }
    }
}

/// Wall-clock unix seconds (for the session_meta idle sweep — independent of
/// the event's own `ts`, which can come from the hook payload).
pub fn now_unix() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// How long a session_meta entry may sit untouched before the sweep evicts it.
pub const SESSION_META_TTL_SECS: f64 = 3600.0;

/// Evict `session_meta` entries untouched for longer than `SESSION_META_TTL_SECS`.
/// This is the backstop for sessions that never reach `Ended` (e.g. VS Code
/// sessions that don't fire `SessionEnd`) so the map stays bounded. Non-blocking:
/// an entry currently locked (mid-ingest) is skipped and caught next sweep.
/// Returns the count evicted.
pub fn sweep_stale_session_meta(app: &AppState) -> usize {
    let now = now_unix();
    // Snapshot (key, Arc) so we don't hold DashMap shard guards while probing.
    let entries: Vec<(String, Arc<Mutex<SessionMeta>>)> = app
        .session_meta
        .iter()
        .map(|kv| (kv.key().clone(), kv.value().clone()))
        .collect();
    let mut stale = Vec::new();
    for (k, cell) in entries {
        if let Ok(m) = cell.try_lock() {
            if now - m.last_touch_unix > SESSION_META_TTL_SECS {
                stale.push(k);
            }
        }
    }
    let n = stale.len();
    for k in stale {
        app.session_meta.remove(&k);
    }
    n
}

impl Default for SessionMeta {
    fn default() -> Self {
        Self::new()
    }
}

/// App state shared by axum routes.
#[derive(Clone)]
pub struct AppState {
    pub pool: SqlitePool,
    pub last_event_ingested_at: Arc<std::sync::RwLock<Option<f64>>>,
    pub ws_tx: broadcast::Sender<WsMsg>,
    pub session_meta: Arc<DashMap<String, Arc<Mutex<SessionMeta>>>>,
    pub alert_config: Arc<AlertConfig>,
    /// Directory for the daily-rolled prompt log. `None` disables logging.
    /// Sourced from `NOSTROMO_REVIEW_PROMPT_LOG_DIR`; see `prompt_log`.
    pub prompt_log_dir: Option<Arc<PathBuf>>,
}

impl AppState {
    pub fn new(pool: SqlitePool) -> Self {
        let (tx, _rx) = broadcast::channel(ws::BROADCAST_CAPACITY);
        Self {
            pool,
            last_event_ingested_at: Arc::new(std::sync::RwLock::new(None)),
            ws_tx: tx,
            session_meta: Arc::new(DashMap::new()),
            alert_config: Arc::new(AlertConfig::default()),
            prompt_log_dir: prompt_log::dir_from_env().map(Arc::new),
        }
    }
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
    State(app): State<AppState>,
    Query(q): Query<HookQuery>,
    Json(body): Json<Value>,
) -> Result<StatusCode, (StatusCode, String)> {
    if !body.is_object() {
        return Err((StatusCode::BAD_REQUEST, "body must be a JSON object".into()));
    }
    let hook_override = q.hook;

    // Ingest pipeline in background; return 202 immediately.
    tokio::spawn(async move {
        if let Err(err) = ingest_and_broadcast(&app, body, hook_override, IngestSource::Live).await
        {
            tracing::error!(?err, "ingest pipeline failed");
        }
    });

    Ok(StatusCode::ACCEPTED)
}

/// Full pipeline: persist → compute state → emit alert → broadcast. The
/// per-session mutex serializes this entire sequence so two concurrent events
/// for the same session can't double-alert or produce contradictory state
/// broadcasts.
///
/// `source = IngestSource::Replay` skips alert-fire and all WS broadcasts so a
/// startup drain of stale fallback events doesn't ring the bell or flood
/// clients. DB writes, state-compute, `meta.state` mutation, and
/// `auto_ack_on_state_leave` still run — the meta update keeps the per-session
/// state baseline correct for the first subsequent live event, and auto-ack
/// has no targets because no replay-fired alerts exist.
pub async fn ingest_and_broadcast(
    app: &AppState,
    body: Value,
    hook_override: Option<String>,
    source: IngestSource,
) -> Result<()> {
    let is_replay = source == IngestSource::Replay;
    let Ingested {
        event,
        session_created,
    } = match ingest_event(&app.pool, body, hook_override).await? {
        Some(i) => i,
        None => return Ok(()), // dedupe no-op
    };

    if let Ok(mut w) = app.last_event_ingested_at.write() {
        *w = Some(event.received_at);
    }

    // Emit session_new on the first ever event for this session_id so the
    // Flutter app can add a card without waiting for a reconnect snapshot.
    // Suppressed under replay — the end-of-replay Resync broadcast is enough.
    if session_created && !is_replay {
        if let Some(row) = fetch_session_row(&app.pool, &event.session_id).await? {
            let _ = app.ws_tx.send(WsMsg::SessionNew { session: row });
        }
    }

    let session_id = event.session_id.clone();
    let cell = app
        .session_meta
        .entry(session_id.clone())
        .or_insert_with(|| Arc::new(Mutex::new(SessionMeta::new())))
        .clone();
    let mut meta = cell.lock().await;
    meta.last_touch_unix = now_unix();

    let ctx = StateCtx::now();
    let new_state = state::compute_state(&app.pool, &session_id, &ctx).await?;

    // 1. Alert evaluation on state transition.
    if meta.state != new_state {
        if !is_replay {
            if let Some(kind) = alerts::alert_for_transition(meta.state.clone(), &new_state) {
                if let Some(alert_id) = alerts::fire_alert(
                    &app.pool,
                    &session_id,
                    kind,
                    event.id,
                    event.ts,
                    &app.alert_config,
                )
                .await?
                {
                    let _ =
                        app.ws_tx
                            .send(WsMsg::alert(alert_id, session_id.clone(), kind, event.ts));
                }
            }
        }

        // 2. Auto-ack alerts whose condition we've left. Runs under replay too
        //    so a stale unack alert that the daemon missed at crash time gets
        //    cleaned up as soon as a later replay event leaves that state.
        alerts::auto_ack_on_state_leave(&app.pool, &session_id, meta.state.clone(), &new_state)
            .await?;

        meta.state = new_state.clone();
        meta.entered_at = event.ts;

        // 3. State-change broadcast (suppressed under replay).
        if !is_replay {
            let _ = app.ws_tx.send(WsMsg::state(
                session_id.clone(),
                new_state.clone(),
                event.ts,
            ));
        }
    }

    // 4a. Compact-boundary detection: /compact appends a
    //     `compact_boundary` system record to the transcript. Count the
    //     records on every event; if the count rose since the last event,
    //     broadcast so the frontend flushes its ring buffer. This MUST
    //     precede the Prompt broadcast (step 4b) — otherwise a new prompt
    //     arriving just after a compact would land in the pre-flush buffer
    //     and appear briefly duplicated.
    //
    //     O(file-size) on every event — fine for normal traffic; a future
    //     optimization could track file-length/offset in SessionMeta and
    //     scan only the delta.
    //
    //     Skipped entirely under replay: the transcript file probably no
    //     longer exists for old sessions, and the broadcast would be noise.
    if !is_replay {
        if let Some(tp) = event.transcript_path.as_deref() {
            let observed = count_compact_boundaries(tp).await;
            if observed > meta.compact_count {
                meta.compact_count = observed;
                let _ = app.ws_tx.send(WsMsg::CompactBoundary {
                    session_id: session_id.clone(),
                });
            }
        }
    }

    // 4b. Prompt broadcast for UserPromptSubmit so the Flutter ring buffer
    //    can update without an API round-trip. Suppressed under replay.
    if !is_replay && event.hook_event == "UserPromptSubmit" {
        if let Ok(v) = serde_json::from_str::<Value>(&event.payload) {
            if let Some(text) = extract_prompt_text_str(&v) {
                let _ = app.ws_tx.send(WsMsg::Prompt {
                    session_id: session_id.clone(),
                    prompt: text,
                    ts: event.ts,
                });
            }
        }
    }

    // 4c. Daily prompt log: every prompt (regular + slash) that's appeared
    //    in the transcript since the last event gets a line appended to
    //    today's log file. Transcript-based so both UserPromptSubmit-fired
    //    prompts AND slash commands (which don't always trigger the hook)
    //    are captured. Same scan pattern as compact detection above.
    //
    //    Skipped under replay — the prompt log was already populated by the
    //    live ingest (or by an earlier replay attempt) and the source
    //    transcript files probably don't exist anymore.
    if !is_replay {
        if let (Some(dir), Some(tp)) = (
            app.prompt_log_dir.as_deref(),
            event.transcript_path.as_deref(),
        ) {
            if let Ok(prompts) = transcript::all_prompts_chronological(tp).await {
                if prompts.len() > meta.logged_prompt_count {
                    for prompt in &prompts[meta.logged_prompt_count..] {
                        prompt_log::log_prompt(dir, &event.cwd, &session_id, prompt, event.ts)
                            .await;
                    }
                    meta.logged_prompt_count = prompts.len();
                }
            }
        }
    }

    // Evict this session's meta once it reaches the terminal `Ended` state —
    // without this the `session_meta` DashMap grows monotonically (one entry per
    // unique session_id, never removed). Drop the lock guard first; the `cell`
    // Arc keeps our copy alive for the rest of this fn. (Idle sessions that
    // never fire SessionEnd are caught by the periodic sweep instead.)
    let ended = new_state == SessionState::Ended;
    drop(meta);
    if ended {
        app.session_meta.remove(&session_id);
    }

    // 5. Always emit the raw event broadcast (suppressed under replay).
    if !is_replay {
        let event_json = event_as_json(&event);
        let _ = app.ws_tx.send(WsMsg::Event {
            session_id,
            event: event_json,
        });
    }

    tracing::debug!(id = event.id, hook = %event.hook_event, state = %new_state.as_str(), source = ?source, "processed");
    Ok(())
}

fn extract_prompt_text_str(v: &Value) -> Option<String> {
    for key in ["prompt", "user_prompt", "text", "message"] {
        if let Some(s) = v.get(key).and_then(|x| x.as_str()) {
            return Some(s.to_string());
        }
    }
    None
}

/// Fetch a single session row as the JSON shape the WS `session_new` message
/// expects. Seeds `last_prompts` + `headline` by reading the transcript (best
/// effort) so resumed sessions arrive with content already populated.
async fn fetch_session_row(pool: &SqlitePool, session_id: &str) -> Result<Option<Value>> {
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
    .bind(session_id)
    .fetch_optional(pool)
    .await?;
    let Some((sid, cwd, proj, started, last, last_id, ended, label)) = row else {
        return Ok(None);
    };
    // Best-effort transcript-path lookup for seeding prompts.
    let transcript_path: Option<String> = sqlx::query_scalar(
        r#"SELECT transcript_path
             FROM events
            WHERE session_id = ? AND transcript_path IS NOT NULL
            ORDER BY ts DESC, id DESC
            LIMIT 1"#,
    )
    .bind(&sid)
    .fetch_optional(pool)
    .await?;
    let (last_prompts_json, headline) = if let Some(tp) = transcript_path {
        let p = crate::transcript::last_prompts(&tp, 5)
            .await
            .unwrap_or_default();
        let arr: Vec<Value> = p
            .recent
            .into_iter()
            .map(|(ts, text)| serde_json::json!({ "ts": ts, "prompt": text }))
            .collect();
        (arr, p.headline)
    } else {
        (Vec::new(), None)
    };
    Ok(Some(serde_json::json!({
        "session_id": sid,
        "cwd": cwd,
        "project_name": proj,
        "started_at": started,
        "last_event_at": last,
        "last_event_id": last_id,
        "ended_at": ended,
        "label": label,
        "last_prompts": last_prompts_json,
        "headline": headline,
    })))
}

/// Count `compact_boundary` records in a transcript file. Returns 0 on any
/// error. Used to detect that a new `/compact` has been written since the
/// last event this session handled.
async fn count_compact_boundaries(path: &str) -> usize {
    let Ok(bytes) = tokio::fs::read(path).await else {
        return 0;
    };
    let needle = b"\"compact_boundary\"";
    let mut count = 0;
    let mut i = 0;
    while i + needle.len() <= bytes.len() {
        if &bytes[i..i + needle.len()] == needle {
            count += 1;
            i += needle.len();
        } else {
            i += 1;
        }
    }
    count
}

fn event_as_json(ev: &Event) -> Value {
    let payload: Value = serde_json::from_str(&ev.payload).unwrap_or(Value::Null);
    serde_json::json!({
        "id": ev.id,
        "ts": ev.ts,
        "session_id": ev.session_id,
        "hook_event": ev.hook_event,
        "notification_kind": ev.notification_kind,
        "tool_name": ev.tool_name,
        "tool_use_id": ev.tool_use_id,
        "cwd": ev.cwd,
        "transcript_path": ev.transcript_path,
        "payload": payload,
        "summary": ev.summary,
    })
}

/// Result of a successful (non-dedup) ingest.
pub struct Ingested {
    pub event: Event,
    /// true when this event created the `sessions` row (i.e. first event we've
    /// ever seen for this `session_id`).
    pub session_created: bool,
}

/// Ingest one event.
///
/// Returns `Ok(Some(ingested))` on fresh insert, `Ok(None)` on dedup no-op.
pub async fn ingest_event(
    pool: &SqlitePool,
    body: Value,
    hook_override: Option<String>,
) -> Result<Option<Ingested>> {
    // serde_json::Value → typed view of known fields (infallible; uses defaults).
    let known: KnownFields = serde_json::from_value(body.clone()).unwrap_or_default();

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

    // Track whether this is the first event for this session — drives the
    // session_new WS broadcast so clients see new sessions live, not on
    // reconnect.
    let session_existed: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM sessions WHERE session_id = ?)")
            .bind(&session_id)
            .fetch_one(pool)
            .await?;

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

    Ok(Some(Ingested {
        session_created: !session_existed,
        event: Event {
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
        },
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
            let mut entries: Vec<_> = map
                .iter()
                .map(|(k, v)| (k.clone(), canonicalize(v)))
                .collect();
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

/// Derive the human-facing project name for a session's cwd.
///
/// Walks up the directory tree looking for a `.git` entry (directory or file —
/// submodules use a `.git` file). The first ancestor containing one is the
/// "project root" and its basename is returned. Falls back to the last path
/// component of `cwd` if no git root is found within 16 levels.
fn project_name_from_cwd(cwd: &str) -> String {
    let path = std::path::Path::new(cwd);
    let mut current: Option<&std::path::Path> = Some(path);
    for _ in 0..16 {
        let Some(p) = current else { break };
        if p.join(".git").exists() {
            return p
                .file_name()
                .and_then(|s| s.to_str())
                .map(|s| s.to_string())
                .unwrap_or_else(|| cwd.to_string());
        }
        current = p.parent();
    }
    path.file_name()
        .and_then(|s| s.to_str())
        .map(|s| s.to_string())
        .unwrap_or_else(|| cwd.to_string())
}

pub fn now_epoch_secs() -> f64 {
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

    #[tokio::test]
    async fn sweep_evicts_only_idle_session_meta() {
        let (_tmp, pool) = fresh_pool().await;
        let app = AppState::new(pool);
        // Recently-touched entry survives.
        app.session_meta
            .insert("live".into(), Arc::new(Mutex::new(SessionMeta::new())));
        // Entry untouched past the TTL is evicted.
        let stale = SessionMeta {
            last_touch_unix: now_unix() - (SESSION_META_TTL_SECS + 60.0),
            ..SessionMeta::new()
        };
        app.session_meta
            .insert("stale".into(), Arc::new(Mutex::new(stale)));
        assert_eq!(app.session_meta.len(), 2);

        let evicted = sweep_stale_session_meta(&app);
        assert_eq!(evicted, 1);
        assert!(app.session_meta.contains_key("live"));
        assert!(!app.session_meta.contains_key("stale"));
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
        assert_eq!(ev.event.hook_event, "PreToolUse");
        assert_eq!(ev.event.session_id, "uuid-1");
        assert_eq!(ev.event.tool_name.as_deref(), Some("Bash"));
        assert!(ev.session_created, "first event should create a session");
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
        assert_eq!(ev.event.hook_event, "PreToolUse");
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
                .bind(&ev.event.session_id)
                .fetch_one(&pool)
                .await
                .unwrap();
        assert_eq!(project, "foo");
    }
}
