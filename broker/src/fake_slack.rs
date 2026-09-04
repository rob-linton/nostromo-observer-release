//! In-process fake Slack Web API server for tests (MASTER_PLAN S0.7).
//!
//! A real axum server bound to an ephemeral loopback port that answers the
//! Slack methods the broker uses — `chat.postMessage`, `chat.update`,
//! `conversations.list`, `conversations.history`, `conversations.replies`,
//! `pins.add`/`pins.remove`/`pins.list`, `users.lookupByEmail` — plus scripted
//! `429`s (with `Retry-After`). Point a `Slack` at it with
//! [`crate::slack::Slack::for_test`]`(fake.base(), …)` so every Slack path is a
//! `cargo test`, never a call to slack.com. Reused by the S2 question-inbox /
//! digest / timer tests.
//!
//! `broker` is a binary crate (no `lib` target), so this lives in-crate under
//! `#[cfg(test)]` rather than in `broker/tests/` — an external integration test
//! could not reach `Slack`'s internals without a lib target (reported to the
//! controller as a follow-up if `broker/tests/` integration coverage is wanted).

// Reusable harness: S0.7 exercises only part of the surface (history, throttle);
// the rest (replies, pins, users.lookupByEmail, chat.update, posted capture) is
// for the S2 question-inbox / digest / timer tests.
#![allow(dead_code)]

use axum::{
    extract::{Query, State},
    http::{header, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use tokio::net::TcpListener;

/// Mutable, test-controlled server state.
#[derive(Default)]
pub struct FakeSlackInner {
    /// channel id -> messages, stored OLDEST-FIRST (canonical order).
    pub history: HashMap<String, Vec<Value>>,
    /// "<channel>/<thread_ts>" -> thread replies, OLDEST-FIRST.
    pub replies: HashMap<String, Vec<Value>>,
    /// channel name -> id (for `conversations.list` resolution).
    pub channels: HashMap<String, String>,
    /// email -> user id (for `users.lookupByEmail`).
    pub emails: HashMap<String, String>,
    /// Remaining scripted `429` responses; each throttled call decrements it.
    pub throttle_remaining: u32,
    /// Captured `chat.postMessage` / `chat.update` bodies, for assertions.
    pub posted: Vec<Value>,
    /// Captured pinned `ts`s.
    pub pinned: Vec<String>,
    next_ts: u64,
}

impl FakeSlackInner {
    fn mint_ts(&mut self) -> String {
        self.next_ts += 1;
        format!("{}.{:06}", 1_700_000_000u64 + self.next_ts, self.next_ts)
    }
}

type Shared = Arc<Mutex<FakeSlackInner>>;

/// A running fake Slack server. Dropping it aborts the server task.
pub struct FakeSlack {
    base: String,
    state: Shared,
    handle: tokio::task::JoinHandle<()>,
}

impl Drop for FakeSlack {
    fn drop(&mut self) {
        self.handle.abort();
    }
}

impl FakeSlack {
    /// The base URL to hand to `Slack::for_test` (`{base}/{method}`).
    pub fn base(&self) -> String {
        self.base.clone()
    }

    /// Access the mutable server state (seed history, set throttle, read posts).
    pub fn state(&self) -> Shared {
        self.state.clone()
    }

    /// Convenience: seed a channel's history (messages given OLDEST-FIRST).
    pub fn seed_history(&self, channel: &str, msgs: Vec<Value>) {
        self.state
            .lock()
            .unwrap()
            .history
            .insert(channel.to_string(), msgs);
    }

    /// Convenience: script the next `n` API calls to return `429`.
    pub fn set_throttle(&self, n: u32) {
        self.state.lock().unwrap().throttle_remaining = n;
    }
}

/// Bind an ephemeral loopback port and start the fake server.
pub async fn spawn() -> FakeSlack {
    let state: Shared = Arc::new(Mutex::new(FakeSlackInner::default()));
    let app = Router::new()
        .route("/chat.postMessage", post(chat_post_message))
        .route("/chat.update", post(chat_update))
        .route("/conversations.list", get(conversations_list))
        .route("/conversations.history", get(conversations_history))
        .route("/conversations.replies", get(conversations_replies))
        .route("/pins.add", post(pins_add))
        .route("/pins.remove", post(pins_remove))
        .route("/pins.list", get(pins_list))
        .route("/users.lookupByEmail", get(users_lookup_by_email))
        .with_state(state.clone());

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let handle = tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });
    FakeSlack {
        base: format!("http://{addr}"),
        state,
        handle,
    }
}

/// If a `429` is scripted, consume one and return it; else `None`.
fn maybe_throttle(state: &Shared) -> Option<Response> {
    let mut s = state.lock().unwrap();
    if s.throttle_remaining > 0 {
        s.throttle_remaining -= 1;
        return Some(
            (
                StatusCode::TOO_MANY_REQUESTS,
                [(header::RETRY_AFTER, "1")],
                Json(json!({"ok": false, "error": "ratelimited"})),
            )
                .into_response(),
        );
    }
    None
}

async fn chat_post_message(State(state): State<Shared>, Json(body): Json<Value>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let mut s = state.lock().unwrap();
    let ts = s.mint_ts();
    let channel = body
        .get("channel")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    s.posted.push(body);
    Json(json!({"ok": true, "channel": channel, "ts": ts})).into_response()
}

async fn chat_update(State(state): State<Shared>, Json(body): Json<Value>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let mut s = state.lock().unwrap();
    let ts = body
        .get("ts")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    s.posted.push(body);
    Json(json!({"ok": true, "ts": ts})).into_response()
}

async fn conversations_list(State(state): State<Shared>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let s = state.lock().unwrap();
    let channels: Vec<Value> = s
        .channels
        .iter()
        .map(|(name, id)| json!({"id": id, "name": name}))
        .collect();
    Json(json!({"ok": true, "channels": channels, "response_metadata": {"next_cursor": ""}}))
        .into_response()
}

/// Real Slack returns newest-first; the client reverses to oldest-first. `oldest`
/// (exclusive) filters to strictly-newer messages.
async fn conversations_history(
    State(state): State<Shared>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let s = state.lock().unwrap();
    let channel = q.get("channel").cloned().unwrap_or_default();
    let oldest = q.get("oldest").and_then(|o| o.parse::<f64>().ok());
    let mut msgs: Vec<Value> = s
        .history
        .get(&channel)
        .cloned()
        .unwrap_or_default()
        .into_iter()
        .filter(|m| match (oldest, m.get("ts").and_then(Value::as_str)) {
            (Some(o), Some(ts)) => ts.parse::<f64>().map(|t| t > o).unwrap_or(true),
            _ => true,
        })
        .collect();
    msgs.reverse(); // newest-first, as Slack does
    Json(json!({"ok": true, "messages": msgs})).into_response()
}

async fn conversations_replies(
    State(state): State<Shared>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let s = state.lock().unwrap();
    let key = format!(
        "{}/{}",
        q.get("channel").cloned().unwrap_or_default(),
        q.get("ts").cloned().unwrap_or_default()
    );
    let msgs = s.replies.get(&key).cloned().unwrap_or_default();
    Json(json!({"ok": true, "messages": msgs})).into_response()
}

async fn pins_add(State(state): State<Shared>, Json(body): Json<Value>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    if let Some(ts) = body.get("timestamp").and_then(Value::as_str) {
        state.lock().unwrap().pinned.push(ts.to_string());
    }
    Json(json!({"ok": true})).into_response()
}

async fn pins_remove(State(state): State<Shared>, Json(body): Json<Value>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    if let Some(ts) = body.get("timestamp").and_then(Value::as_str) {
        state.lock().unwrap().pinned.retain(|p| p != ts);
    }
    Json(json!({"ok": true})).into_response()
}

async fn pins_list(State(state): State<Shared>) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let s = state.lock().unwrap();
    let items: Vec<Value> = s
        .pinned
        .iter()
        .map(|ts| json!({"type": "message", "message": {"ts": ts}}))
        .collect();
    Json(json!({"ok": true, "items": items})).into_response()
}

async fn users_lookup_by_email(
    State(state): State<Shared>,
    Query(q): Query<HashMap<String, String>>,
) -> Response {
    if let Some(r) = maybe_throttle(&state) {
        return r;
    }
    let s = state.lock().unwrap();
    match q.get("email").and_then(|e| s.emails.get(e)) {
        Some(id) => Json(json!({"ok": true, "user": {"id": id}})).into_response(),
        None => Json(json!({"ok": false, "error": "users_not_found"})).into_response(),
    }
}
