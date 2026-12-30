//! S5.1 integration tests: the `BridgeAdapter` against a FAKE ship — an axum
//! server emitting the frozen `flag-wire v1` envelopes. Proves the four gate
//! behaviours (§5 S5.1 / §9.12 S5 "Rust integration tests against a fake ship"):
//!
//!   1. reconnect / backoff   — the stream re-dials after the socket drops.
//!   2. seq dedupe            — an `out` with `seq <= applied` is dropped.
//!   3. 401 → Unpaired        — a revoked credential ends the stream, no retry loop.
//!   4. pin mismatch aborts   — a wrong SPKI returns PinMismatch with `/pair` never hit.
//!
//! Plus both-halves read/write coverage (identity, roster, summary, input allowed
//! vs guard-refused). Every test asserts it observed the thing under test
//! (non-vacuity), never merely "did not error".

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Path, State,
    },
    http::{HeaderMap, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use futures_util::StreamExt;
use serde_json::{json, Value};

use flagbridge::adapter::{HarnessAdapter, HarnessEvent, InputOpts, PaneRef};
use flagbridge::model::{Health, PairingRecord, Scope, Secret, UnpairReason};
use flagbridge::pin::{spki_sha256, CertError, CertSource};
use flagbridge::{BridgeAdapter, BridgeConfig};

// ---- the fake ship ----------------------------------------------------------

const SPKI_A: &[u8] = b"fake-ship-A-subject-public-key-info-der";
const INSTANCE_ID: &str = "iid-DALLAS-0001";

#[derive(Clone, Copy, PartialEq)]
enum WsMode {
    /// Send a roster + one snap, then keep the socket open.
    Normal,
    /// Send one snap then close — forces the client to reconnect.
    CloseAfterInitial,
    /// Refuse the upgrade with 401 (revoked credential).
    Unauthorized,
    /// snap(5), out(6), out(4 — stale), out(7); then hold open.
    SeqScript,
    /// Two `question{opened}` then one `question{answered}`; then hold open.
    Questions,
    /// Read + record the console's inbound `sub` frame; then hold open.
    RecordSub,
}

struct FakeState {
    pair_hits: AtomicUsize,
    ws_conns: AtomicUsize,
    ws_mode: WsMode,
    subs_received: Mutex<Vec<Value>>,
    answers: Mutex<Vec<Value>>,
}

fn snap(id: &str, seq: u64) -> String {
    json!({ "t": "snap", "id": id, "seq": seq, "b64": "" }).to_string()
}
fn out(id: &str, seq: u64) -> String {
    json!({ "t": "out", "id": id, "seq": seq, "b64": "" }).to_string()
}
fn question_delta(event: &str, id: &str, callsign: &str, severity: &str, status: &str) -> String {
    json!({
        "t": "question", "event": event,
        "question": {
            "schema": "nostromo.question/1", "id": id, "instance_id": "iid",
            "callsign": callsign, "severity": severity, "question": "merge #6931?",
            "asked_at": 1000, "seq": 1, "status": status
        }
    })
    .to_string()
}
fn roster_frame() -> String {
    json!({
        "t": "roster",
        "broker": "online",
        "identity": { "instance_id": INSTANCE_ID, "login": "sample-user", "hostname": "test-host" },
        "panes": [ { "id": "p", "label": "w1", "role": "controller", "ready": true } ]
    })
    .to_string()
}

async fn ws_handler(State(st): State<Arc<FakeState>>, ws: WebSocketUpgrade) -> Response {
    st.ws_conns.fetch_add(1, Ordering::SeqCst);
    if st.ws_mode == WsMode::Unauthorized {
        return (StatusCode::UNAUTHORIZED, "revoked").into_response();
    }
    let mode = st.ws_mode;
    let st2 = st.clone();
    ws.on_upgrade(move |socket| drive_ws(socket, mode, st2))
}

async fn drive_ws(mut socket: WebSocket, mode: WsMode, st: Arc<FakeState>) {
    match mode {
        WsMode::RecordSub => {
            if let Some(Ok(Message::Text(t))) = socket.recv().await {
                if let Ok(v) = serde_json::from_str::<Value>(&t) {
                    st.subs_received.lock().unwrap().push(v);
                }
            }
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
        WsMode::CloseAfterInitial => {
            let _ = socket.send(Message::Text(snap("p", 1))).await;
            // return → socket closes → client reconnects
        }
        WsMode::SeqScript => {
            let _ = socket.send(Message::Text(snap("p", 5))).await;
            let _ = socket.send(Message::Text(out("p", 6))).await;
            let _ = socket.send(Message::Text(out("p", 4))).await; // stale
            let _ = socket.send(Message::Text(out("p", 7))).await;
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
        WsMode::Normal => {
            let _ = socket.send(Message::Text(roster_frame())).await;
            let _ = socket.send(Message::Text(snap("p", 1))).await;
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
        WsMode::Questions => {
            let _ = socket
                .send(Message::Text(question_delta(
                    "opened",
                    "DALLAS-q1",
                    "DALLAS",
                    "high",
                    "open",
                )))
                .await;
            let _ = socket
                .send(Message::Text(question_delta(
                    "opened", "KANE-q1", "KANE", "routine", "open",
                )))
                .await;
            let _ = socket
                .send(Message::Text(question_delta(
                    "answered",
                    "DALLAS-q1",
                    "DALLAS",
                    "high",
                    "answered",
                )))
                .await;
            tokio::time::sleep(Duration::from_secs(10)).await;
        }
        WsMode::Unauthorized => {}
    }
}

async fn pair_handler(State(st): State<Arc<FakeState>>, Json(_body): Json<Value>) -> Response {
    st.pair_hits.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "client_id": "cid-1",
        "scope": "control",
        "identity": { "instance_id": INSTANCE_ID, "login": "sample-user", "hostname": "test-host" },
        "expires_at": "2026-12-01T00:00:00+10:00"
    }))
    .into_response()
}

async fn identity_handler() -> Response {
    Json(json!({
        "schema": "nostromo.identity/1",
        "instance_id": INSTANCE_ID, "login": "sample-user", "hostname": "test-host",
        "callsign": "DALLAS", "version": "test", "now_ms": 0
    }))
    .into_response()
}

async fn summary_handler() -> Response {
    Json(json!({
        "schema": "nostromo.harness-summary/1",
        "generated_at": "2026-09-04T12:00:00+10:00", "generator": "tick",
        "plan": { "loaded": true, "name": "NOSTROMO Flag Bridge", "state": "IN_FLIGHT" }
    }))
    .into_response()
}

async fn panes_handler() -> Response {
    Json(json!([
        { "id": "p", "label": "w1", "role": "controller", "ready": true, "topic": "console scaffold" }
    ]))
    .into_response()
}

async fn pairing_clients_handler() -> Response {
    Json(json!({ "ok": true, "clients": [
        { "client_id": "cid-1", "label": "laptop", "scope": "control", "control_open": true, "expires_at": 1893456000000i64 },
        { "client_id": "cid-2", "label": "phone", "scope": "view", "control_open": false, "expires_at": null }
    ] }))
    .into_response()
}

async fn input_handler(Path(id): Path<String>, Json(_b): Json<Value>) -> Response {
    // Both halves: one pane refuses (guard), the rest accept.
    if id == "paused-pane" {
        (StatusCode::FORBIDDEN, "paused").into_response()
    } else {
        StatusCode::OK.into_response()
    }
}

/// Simulates the bridge's console-auth scope gate on the answer route: a `view`
/// credential is refused `view-scope`; a control credential lands the answer.
async fn answer_handler(
    State(st): State<Arc<FakeState>>,
    Path(id): Path<String>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Response {
    let bearer = headers
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if bearer.contains("view") {
        return (
            StatusCode::FORBIDDEN,
            Json(json!({ "ok": false, "error": "view-scope" })),
        )
            .into_response();
    }
    st.answers.lock().unwrap().push(json!({
        "id": id, "text": body.get("text"), "option_key": body.get("option_key"),
    }));
    Json(json!({ "ok": true })).into_response()
}

/// Bind an ephemeral port, spawn the fake ship, return `(base_http, state)`.
async fn spawn_ship(ws_mode: WsMode) -> (String, Arc<FakeState>) {
    let state = Arc::new(FakeState {
        pair_hits: AtomicUsize::new(0),
        ws_conns: AtomicUsize::new(0),
        ws_mode,
        subs_received: Mutex::new(vec![]),
        answers: Mutex::new(vec![]),
    });
    let app = Router::new()
        .route("/ws", get(ws_handler))
        .route("/pair", post(pair_handler))
        .route("/api/identity", get(identity_handler))
        .route("/api/summary", get(summary_handler))
        .route("/api/panes", get(panes_handler))
        .route("/api/panes/:id/input", post(input_handler))
        .route("/api/questions/:id/answer", post(answer_handler))
        .route("/api/pairing/clients/active", get(pairing_clients_handler))
        .with_state(state.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    (format!("http://{addr}"), state)
}

// ---- injected cert source ---------------------------------------------------

/// Returns a fixed SPKI, so a test controls whether the pin matches.
struct FixedCert(Vec<u8>);

#[async_trait::async_trait]
impl CertSource for FixedCert {
    async fn peer_spki(&self, _endpoint: &str) -> Result<Vec<u8>, CertError> {
        Ok(self.0.clone())
    }
}

fn adapter(base: &str, spki: &[u8], backoff_fast: bool) -> BridgeAdapter {
    let mut cfg = BridgeConfig::new(base, "console-client-A");
    if backoff_fast {
        cfg.backoff.base = Duration::from_millis(20);
        cfg.backoff.cap = Duration::from_millis(120);
    }
    BridgeAdapter::new(cfg, Arc::new(FixedCert(spki.to_vec())))
}

fn record_for(spki_for_pin: &[u8], cred: &str) -> PairingRecord {
    let pin = spki_sha256(spki_for_pin)[..12].to_vec();
    PairingRecord {
        endpoint: "127.0.0.1:0".into(),
        pin,
        client_id: "console-client-A".into(),
        credential: Secret::new(cred),
        colour: None,
        nickname: Some("DALLAS".into()),
        order: 0,
    }
}

// ---- tests ------------------------------------------------------------------

#[tokio::test]
async fn pin_mismatch_aborts_before_pair() {
    let (base, st) = spawn_ship(WsMode::Normal).await;
    // The cert source presents SPKI_A; the record pins a DIFFERENT key → mismatch.
    let a = adapter(&base, SPKI_A, false);
    let bad = record_for(b"a-totally-different-ship", "nkc1_secret");

    let err = a.connect(&bad).await.unwrap_err();
    assert!(
        matches!(err, flagbridge::adapter::ConnectError::PinMismatch),
        "expected PinMismatch, got {err:?}"
    );
    // The load-bearing property: NOTHING was sent to /pair.
    assert_eq!(
        st.pair_hits.load(Ordering::SeqCst),
        0,
        "credential must not leave the console on a pin mismatch"
    );
}

#[tokio::test]
async fn pin_match_pairs_once() {
    // Positive control (the other half): a matching pin DOES call /pair, exactly once.
    let (base, st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    let good = record_for(SPKI_A, "nkc1_secret");

    a.connect(&good)
        .await
        .expect("connect should succeed on a matching pin");
    assert_eq!(
        st.pair_hits.load(Ordering::SeqCst),
        1,
        "exactly one /pair call"
    );
    // Read path works after pairing (identity works even with no readable pane).
    let id = a.identity().await.expect("identity");
    assert_eq!(id.login, "sample-user");
    assert_eq!(id.instance_id, INSTANCE_ID);
}

#[tokio::test]
async fn reconnect_after_socket_drop() {
    let (base, st) = spawn_ship(WsMode::CloseAfterInitial).await;
    let a = adapter(&base, SPKI_A, true);
    a.resume(
        Secret::new("nkc1_secret"),
        INSTANCE_ID.into(),
        Scope::Control,
    );

    let mut stream = a.subscribe(&[]);
    let mut snaps = 0usize;
    let mut link_losts = 0usize;
    let deadline = Instant::now() + Duration::from_secs(8);
    // Read until we have collected 3 re-paints (each reconnect yields one snap), so
    // the counter can't race ahead of the events we actually observed.
    while Instant::now() < deadline && snaps < 3 {
        match tokio::time::timeout(Duration::from_millis(300), stream.next()).await {
            Ok(Some(HarnessEvent::Snap { seq, .. })) => {
                assert_eq!(seq, 1);
                snaps += 1;
            }
            Ok(Some(HarnessEvent::Health(Health::LinkLost { .. }))) => link_losts += 1,
            Ok(Some(_)) => {}
            Ok(None) => break,
            Err(_) => {}
        }
    }
    // The socket dropped repeatedly and the client re-dialled each time.
    assert!(
        st.ws_conns.load(Ordering::SeqCst) >= 3,
        "expected >=3 reconnects, saw {}",
        st.ws_conns.load(Ordering::SeqCst)
    );
    assert!(
        snaps >= 3,
        "each reconnect re-paints a snapshot (saw {snaps})"
    );
    assert!(
        link_losts >= 1,
        "a dropped socket surfaces LinkLost (saw {link_losts})"
    );
}

#[tokio::test]
async fn out_frames_are_seq_deduped() {
    let (base, _st) = spawn_ship(WsMode::SeqScript).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(
        Secret::new("nkc1_secret"),
        INSTANCE_ID.into(),
        Scope::Control,
    );

    let mut stream = a.subscribe(&[]);
    let mut seen: Vec<(char, u64)> = Vec::new(); // ('s'=snap,'o'=out, seq)
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline && seen.len() < 3 {
        match tokio::time::timeout(Duration::from_millis(300), stream.next()).await {
            Ok(Some(HarnessEvent::Snap { seq, pane, .. })) => {
                assert_eq!(pane.instance_id, INSTANCE_ID, "pane ids are namespaced");
                seen.push(('s', seq));
            }
            Ok(Some(HarnessEvent::Out { seq, .. })) => seen.push(('o', seq)),
            Ok(Some(_)) => {}
            Ok(None) => break,
            Err(_) => {}
        }
    }
    // snap(5) applied; out(6) and out(7) applied; out(4) — stale — DROPPED.
    assert_eq!(
        seen,
        vec![('s', 5), ('o', 6), ('o', 7)],
        "seq dedupe kept {seen:?}"
    );
    assert!(
        !seen.iter().any(|(_, s)| *s == 4),
        "the stale out(seq=4) must have been dropped"
    );
}

#[tokio::test]
async fn unauthorized_becomes_unpaired_with_no_retry_loop() {
    let (base, st) = spawn_ship(WsMode::Unauthorized).await;
    let a = adapter(&base, SPKI_A, true);
    // A credential IS present, so the Unpaired verdict comes from the 401 path,
    // not the no-credential shortcut (that would be a vacuous pass).
    a.resume(
        Secret::new("nkc1_secret"),
        INSTANCE_ID.into(),
        Scope::Control,
    );

    let mut stream = a.subscribe(&[]);
    let first = tokio::time::timeout(Duration::from_secs(2), stream.next())
        .await
        .expect("stream should yield promptly")
        .expect("one event");
    assert!(
        matches!(
            first,
            HarnessEvent::Health(Health::Unpaired {
                reason: UnpairReason::Revoked
            })
        ),
        "401 must map to Unpaired, got {first:?}"
    );
    // The stream ENDS — no silent retry loop.
    let next = tokio::time::timeout(Duration::from_secs(1), stream.next())
        .await
        .expect("stream should end promptly, not hang");
    assert!(
        next.is_none(),
        "subscribe must end after Unpaired, not retry"
    );
    // Exactly one WS attempt was made.
    assert_eq!(
        st.ws_conns.load(Ordering::SeqCst),
        1,
        "a revoked credential must not spin a reconnect loop"
    );
}

#[tokio::test]
async fn question_deltas_flow_through_the_adapter_into_the_inbox() {
    let (base, _st) = spawn_ship(WsMode::Questions).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(Secret::new("nkc1_secret"), INSTANCE_ID.into(), Scope::View);

    let mut stream = a.subscribe(&[]);
    let mut inbox = flagbridge::inbox::FleetInbox::new();
    let mut applied = 0usize;
    let deadline = Instant::now() + Duration::from_secs(5);
    while Instant::now() < deadline && applied < 3 {
        match tokio::time::timeout(Duration::from_millis(300), stream.next()).await {
            Ok(Some(HarnessEvent::Question { event, question })) => {
                inbox.apply(event, *question, 1_000 + applied as i64);
                applied += 1;
            }
            Ok(Some(_)) => {}
            Ok(None) => break,
            Err(_) => {}
        }
    }
    assert_eq!(
        applied, 3,
        "three question deltas flowed through subscribe()"
    );
    // DALLAS-q1 was answered, KANE-q1 still open → 1 open, 2 active (DALLAS delivering).
    assert_eq!(inbox.open_count(), 1, "one question still needs an answer");
    assert_eq!(
        inbox.active_sorted().len(),
        2,
        "both remain in the live list"
    );
}

#[tokio::test]
async fn subscribe_sends_a_sub_frame_for_the_requested_panes() {
    let (base, st) = spawn_ship(WsMode::RecordSub).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(Secret::new("nkc1_secret"), INSTANCE_ID.into(), Scope::View);

    let panes = [
        PaneRef::new(INSTANCE_ID, "p"),
        PaneRef::new(INSTANCE_ID, "q"),
    ];
    let mut stream = a.subscribe(&panes);
    let deadline = Instant::now() + Duration::from_secs(3);
    while Instant::now() < deadline && st.subs_received.lock().unwrap().is_empty() {
        let _ = tokio::time::timeout(Duration::from_millis(200), stream.next()).await;
    }
    let subs = st.subs_received.lock().unwrap();
    assert_eq!(subs.len(), 1, "one sub frame sent on connect");
    assert_eq!(subs[0]["t"], "sub");
    // Bare pane ids, not namespaced (the bridge keys on bare ids).
    assert_eq!(subs[0]["panes"], serde_json::json!(["p", "q"]));
}

#[tokio::test]
async fn subscribe_with_no_panes_sends_no_sub_frame() {
    let (base, st) = spawn_ship(WsMode::RecordSub).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(Secret::new("nkc1_secret"), INSTANCE_ID.into(), Scope::View);

    let mut stream = a.subscribe(&[]); // empty = all panes, no sub frame
    let deadline = Instant::now() + Duration::from_secs(1);
    while Instant::now() < deadline {
        let _ = tokio::time::timeout(Duration::from_millis(200), stream.next()).await;
    }
    assert!(
        st.subs_received.lock().unwrap().is_empty(),
        "an empty pane list means 'all' — no sub frame is sent"
    );
}

#[tokio::test]
async fn answer_question_refused_for_a_view_scope_console() {
    // Both halves (deny): the bridge's scope gate refuses a view credential.
    let (base, st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(Secret::new("view-cred"), INSTANCE_ID.into(), Scope::View);
    let err = a
        .answer_question("DALLAS-q17", "after the cert run", Some(2))
        .await
        .unwrap_err();
    assert_eq!(
        err,
        flagbridge::adapter::Rejection::ViewScope,
        "a view console cannot answer"
    );
    assert!(st.answers.lock().unwrap().is_empty(), "nothing landed");
}

#[tokio::test]
async fn answer_question_accepted_for_a_control_console_lands_the_answer() {
    // Both halves (allow): a control credential lands an answered record; the console
    // never sends provenance (the bridge stamps `by` server-side).
    let (base, st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    a.resume(
        Secret::new("control-cred"),
        INSTANCE_ID.into(),
        Scope::Control,
    );
    a.answer_question("DALLAS-q17", "after the cert run", Some(2))
        .await
        .expect("control answer accepted");
    let answers = st.answers.lock().unwrap();
    assert_eq!(answers.len(), 1);
    assert_eq!(answers[0]["id"], "DALLAS-q17");
    assert_eq!(answers[0]["text"], "after the cert run");
    assert_eq!(answers[0]["option_key"], 2);
}

#[tokio::test]
async fn list_consoles_reads_the_paired_list() {
    let (base, _st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    a.connect(&record_for(SPKI_A, "control-cred"))
        .await
        .unwrap();
    let consoles = a.list_consoles().await.expect("list");
    assert_eq!(consoles.len(), 2);
    assert_eq!(consoles[0].client_id, "cid-1");
    assert_eq!(consoles[0].scope, "control");
    assert!(consoles[0].control_open);
    assert_eq!(consoles[0].expires_at, Some(1893456000000));
    assert_eq!(consoles[1].scope, "view");
    assert_eq!(consoles[1].expires_at, None);
}

#[tokio::test]
async fn read_path_roster_and_summary() {
    let (base, _st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    a.connect(&record_for(SPKI_A, "nkc1_secret")).await.unwrap();

    let roster = a.roster().await.expect("roster");
    assert_eq!(roster.len(), 1);
    assert_eq!(roster[0].role, "controller", "wire role value is unchanged");
    assert_eq!(roster[0].topic.as_deref(), Some("console scaffold"));

    let summary = a.summary().await.expect("summary").expect("some summary");
    assert_eq!(summary.plan.name, "NOSTROMO Flag Bridge");
    assert_eq!(summary.plan.state, "IN_FLIGHT");
}

#[tokio::test]
async fn input_both_halves_allowed_and_guard_refused() {
    let (base, _st) = spawn_ship(WsMode::Normal).await;
    let a = adapter(&base, SPKI_A, false);
    a.connect(&record_for(SPKI_A, "nkc1_secret")).await.unwrap();

    // Allowed: a normal crew pane accepts the send.
    let ok_pane = PaneRef::new(INSTANCE_ID, "p");
    a.input(
        &ok_pane,
        "echo hi",
        InputOpts {
            press_enter: false,
            submit: true,
            confirm: false,
        },
    )
    .await
    .expect("send to a normal pane should be accepted");

    // Refused: a guarded pane returns the frozen `paused` reason, typed.
    let paused_pane = PaneRef::new(INSTANCE_ID, "paused-pane");
    let err = a
        .input(&paused_pane, "echo hi", InputOpts::default())
        .await
        .unwrap_err();
    assert_eq!(
        err,
        flagbridge::adapter::Rejection::Paused,
        "guard reason mapped"
    );
}
