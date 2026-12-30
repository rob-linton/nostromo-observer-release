//! S5.6 integration: `DigestPoster` against a FAKE Slack (a tiny axum server
//! speaking the `chat.postMessage` / `chat.update` / `pins.list` / `pins.add`
//! subset `nostromo-slack` calls). Proves the pinned digest is found-or-created,
//! edited in place, coalesced, lease-gated, shut down, and heartbeated.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};

use axum::{extract::State, routing::post, Json, Router};
use serde_json::{json, Value};

use flagbridge::digest::DigestPoster;
use nostromo_slack::Slack;

// Channel ids that look like real Slack ids (>=9 chars, C + uppercase/digits) so
// `resolve_channel` short-circuits without a conversations.list call.
const ASK: &str = "CEXAMPLE5";
const INFORM: &str = "CEXAMPLE6";

struct SlackState {
    posts: Mutex<Vec<Value>>,
    updates: Mutex<Vec<Value>>,
    pins_added: AtomicUsize,
    pins_items: Value,
    /// canned `conversations.replies` payload (the pinned digest thread)
    replies: Value,
}

async fn post_message(State(st): State<Arc<SlackState>>, Json(body): Json<Value>) -> Json<Value> {
    st.posts.lock().unwrap().push(body);
    Json(json!({ "ok": true, "ts": "1700.100", "channel": ASK }))
}
async fn chat_update(State(st): State<Arc<SlackState>>, Json(body): Json<Value>) -> Json<Value> {
    let ts = body.get("ts").cloned().unwrap_or(json!("1700.100"));
    st.updates.lock().unwrap().push(body);
    Json(json!({ "ok": true, "ts": ts }))
}
async fn pins_add(State(st): State<Arc<SlackState>>, Json(_b): Json<Value>) -> Json<Value> {
    st.pins_added.fetch_add(1, Ordering::SeqCst);
    Json(json!({ "ok": true }))
}
async fn pins_list(State(st): State<Arc<SlackState>>) -> Json<Value> {
    Json(json!({ "ok": true, "items": st.pins_items }))
}
async fn conversations_replies(State(st): State<Arc<SlackState>>) -> Json<Value> {
    Json(json!({ "ok": true, "messages": st.replies }))
}

async fn spawn_slack(pins_items: Value) -> (String, Arc<SlackState>) {
    spawn_slack_with_replies(pins_items, json!([])).await
}

async fn spawn_slack_with_replies(pins_items: Value, replies: Value) -> (String, Arc<SlackState>) {
    let state = Arc::new(SlackState {
        posts: Mutex::new(vec![]),
        updates: Mutex::new(vec![]),
        pins_added: AtomicUsize::new(0),
        pins_items,
        replies,
    });
    let app = Router::new()
        .route("/chat.postMessage", post(post_message))
        .route("/chat.update", post(chat_update))
        .route("/pins.add", post(pins_add))
        // pins.list is a GET in Slack; nostromo-slack uses api_get.
        .route("/pins.list", axum::routing::get(pins_list))
        .route("/conversations.replies", axum::routing::get(conversations_replies))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    (format!("http://{addr}"), state)
}

fn poster(base: &str) -> DigestPoster {
    let slack = Slack::with_base(Some("fixture-token".into()), base);
    DigestPoster::new(slack, ASK, INFORM)
}

#[tokio::test]
async fn ensure_digest_posts_and_pins_when_none_exists() {
    let (base, st) = spawn_slack(json!([])).await;
    let mut p = poster(&base);
    let ts = p
        .ensure_digest("No questions pending · 5 ships")
        .await
        .unwrap();
    assert_eq!(ts, "1700.100");
    assert_eq!(p.digest_ts(), Some("1700.100"));
    assert_eq!(st.posts.lock().unwrap().len(), 1, "posted the digest");
    assert_eq!(st.pins_added.load(Ordering::SeqCst), 1, "pinned it");
}

#[tokio::test]
async fn ensure_digest_reuses_the_existing_pinned_message() {
    // pins.list already carries OUR digest (text marker), so no new post.
    let items = json!([
        { "type": "message", "message": { "ts": "1699.000", "text": "*3 questions pending* across 2 ships" } }
    ]);
    let (base, st) = spawn_slack(items).await;
    let mut p = poster(&base);
    let ts = p.ensure_digest("ignored").await.unwrap();
    assert_eq!(ts, "1699.000", "re-found the existing pinned digest");
    assert_eq!(
        st.posts.lock().unwrap().len(),
        0,
        "did not post a duplicate"
    );
    assert_eq!(st.pins_added.load(Ordering::SeqCst), 0);
}

#[tokio::test]
async fn update_edits_in_place_and_coalesces() {
    let (base, st) = spawn_slack(json!([])).await;
    let mut p = poster(&base);
    p.ensure_digest("initial").await.unwrap();

    // First edit after the window → chat.update fires.
    let sent = p
        .update("*1 questions pending*", 10_000, true)
        .await
        .unwrap();
    assert!(sent);
    assert_eq!(st.updates.lock().unwrap().len(), 1);

    // A second edit within 5 s is COALESCED (no chat.update).
    let sent = p
        .update("*2 questions pending*", 12_000, true)
        .await
        .unwrap();
    assert!(!sent, "within the coalesce window");
    assert_eq!(st.updates.lock().unwrap().len(), 1, "no extra edit yet");

    // Flushing after the window applies the latest coalesced text.
    let flushed = p.flush(16_000).await.unwrap();
    assert!(flushed);
    let updates = st.updates.lock().unwrap();
    assert_eq!(updates.len(), 2);
    assert_eq!(
        updates[1]["text"], "*2 questions pending*",
        "latest text won"
    );
}

#[tokio::test]
async fn update_is_lease_gated() {
    let (base, st) = spawn_slack(json!([])).await;
    let mut p = poster(&base);
    p.ensure_digest("initial").await.unwrap();
    // Not the lease holder → no edit, even though the window has elapsed.
    let sent = p.update("edit", 100_000, false).await.unwrap();
    assert!(!sent);
    assert_eq!(
        st.updates.lock().unwrap().len(),
        0,
        "a non-holder never edits"
    );
}

#[tokio::test]
async fn shutdown_marks_the_digest_paused() {
    let (base, st) = spawn_slack(json!([])).await;
    let mut p = poster(&base);
    p.ensure_digest("initial").await.unwrap();
    p.shutdown().await.unwrap();
    let updates = st.updates.lock().unwrap();
    assert_eq!(updates.len(), 1);
    assert!(updates[0]["text"]
        .as_str()
        .unwrap()
        .contains("digest paused"));
}

#[tokio::test]
async fn heartbeat_posts_to_the_inform_channel() {
    let (base, st) = spawn_slack(json!([])).await;
    let p = poster(&base);
    p.heartbeat(7, 4, "live").await.unwrap();
    let posts = st.posts.lock().unwrap();
    assert_eq!(posts.len(), 1);
    assert_eq!(posts[0]["channel"], INFORM);
    let text = posts[0]["text"].as_str().unwrap();
    assert!(
        text.contains("[FLAG] on station · 7 ships · 4 pending"),
        "got {text}"
    );
}


#[tokio::test]
async fn digest_thread_operator_reply_is_ingested_bot_reply_is_not() {
    use nostromo_slack::operators_from_env;

    // The pinned digest thread: the PARENT digest (ts "1699.000"), then an OPERATOR reply
    // answering DALLAS-q1, then a BOT reply for the same question. conversations.replies is
    // oldest-first with the parent first.
    let thread = json!([
        { "ts": "1699.000", "text": "*2 questions pending* across 1 ships" },
        { "ts": "1699.100", "user": "U_OP",    "text": "DALLAS-q1 option 2" },
        { "ts": "1699.200", "bot_id": "B_FLAG", "user": "U_OP", "text": "DALLAS-q1 option 3" }
    ]);
    // a pinned digest already exists so digest_ts resolves without a post
    let pins = json!([
        { "type": "message", "message": { "ts": "1699.000", "text": "*2 questions pending* across 1 ships" } }
    ]);
    let (base, _st) = spawn_slack_with_replies(pins, thread).await;
    let mut p = poster(&base);
    p.ensure_digest("ignored").await.unwrap();
    assert_eq!(p.digest_ts(), Some("1699.000"));

    let operators = operators_from_env(Some("U_OP"));
    let open_ids = vec!["DALLAS-q1".to_string()];
    let intents = p.poll_thread_answers(&operators, &open_ids).await;

    // EXACTLY ONE ingested answer — the operator reply. The bot reply (same question, same
    // `user`) is NOT ingested (R-3.1).
    assert_eq!(intents.len(), 1, "one operator answer ingested, the bot reply dropped: {intents:?}");
    assert_eq!(intents[0].question_id, "DALLAS-q1");
    assert_eq!(intents[0].option_key, Some(2));
    assert_eq!(intents[0].by, "slack:U_OP");

    // idempotent: a second poll (cursor advanced past both replies) ingests nothing more.
    let again = p.poll_thread_answers(&operators, &open_ids).await;
    assert!(again.is_empty(), "the answer is ingested exactly once: {again:?}");
}
