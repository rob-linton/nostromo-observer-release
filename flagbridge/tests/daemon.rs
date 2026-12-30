//! S5.3 integration: the `nostromo-flagbridge` daemon composed end-to-end against a
//! fake ship. Proves the whole assembly — FleetManager dials the ship, folds the
//! flag-wire stream into the fleet model + Fleet Inbox, an answer routes back to the
//! right ship, and the HTTP layer serves the login-gated API + the viewer.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Path, State,
    },
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{app, Auth, DockRequest, FleetManager};

const IID: &str = "iid-DALLAS-0001";

struct ShipState {
    answers: Mutex<Vec<Value>>,
    pairs: AtomicUsize,
}

async fn ws(State(st): State<Arc<ShipState>>, up: WebSocketUpgrade) -> Response {
    let _ = &st;
    up.on_upgrade(|mut socket: WebSocket| async move {
        let q = json!({
            "t": "question", "event": "opened",
            "question": {
                "schema": "nostromo.question/1", "id": "DALLAS-q1", "instance_id": IID,
                "callsign": "DALLAS", "severity": "high", "question": "merge #6931?",
                "asked_at": 1000, "seq": 1, "status": "open"
            }
        })
        .to_string();
        let _ = socket.send(Message::Text(q)).await;
        tokio::time::sleep(Duration::from_secs(10)).await;
    })
}

async fn pair(State(st): State<Arc<ShipState>>, Json(_b): Json<Value>) -> Response {
    st.pairs.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true, "client_id": "cid-1", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "DALLAS" },
        "expires_at": 1893456000000i64
    }))
    .into_response()
}

async fn identity() -> Response {
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": IID,
        "login": "sample-user", "hostname": "test-host", "callsign": "DALLAS"
    }))
    .into_response()
}

async fn answer(
    State(st): State<Arc<ShipState>>,
    Path(id): Path<String>,
    Json(b): Json<Value>,
) -> Response {
    st.answers
        .lock()
        .unwrap()
        .push(json!({ "id": id, "text": b.get("text") }));
    Json(json!({ "ok": true })).into_response()
}

async fn spawn_fake_ship() -> (String, Arc<ShipState>) {
    let st = Arc::new(ShipState {
        answers: Mutex::new(vec![]),
        pairs: AtomicUsize::new(0),
    });
    let appr = Router::new()
        .route("/ws", get(ws))
        .route("/pair", post(pair))
        .route("/api/identity", get(identity))
        .route("/api/questions/:id/answer", post(answer))
        .with_state(st.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    (addr.to_string(), st) // host:port (dock prepends http://)
}

async fn wait_until<F: Fn() -> bool>(f: F, secs: u64) -> bool {
    let deadline = Instant::now() + Duration::from_secs(secs);
    while Instant::now() < deadline {
        if f() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    f()
}

#[tokio::test]
async fn daemon_docks_ingests_a_question_and_routes_an_answer() {
    let (endpoint, ship) = spawn_fake_ship().await;
    let dir = tempfile::tempdir().unwrap();
    let manager = Arc::new(FleetManager::new(
        dir.path().into(),
        "flag-console-test".into(),
    ));

    let iid = manager
        .dock(DockRequest {
            endpoint,
            cred_hex: "control-cred".into(),
            pin: None,
            nickname: Some("DALLAS".into()),
            client_label: None,
            client_id: None,
        })
        .await
        .expect("dock");
    assert_eq!(iid, IID);
    assert_eq!(ship.pairs.load(Ordering::SeqCst), 1, "the daemon paired");

    // The per-ship task ingests the question into the Fleet Inbox.
    let m = manager.clone();
    assert!(
        wait_until(
            || m.questions_snapshot()["questions"]
                .as_array()
                .map(|a| !a.is_empty())
                .unwrap_or(false),
            5,
        )
        .await,
        "question ingested into the inbox"
    );

    // OP-15: the console reports the count as UNKNOWN until the link's replay window has
    // settled — right after a connect an empty set means "still reading", not "clear", and
    // saying `0` there is the exact conflation this release removes. Wait for it to settle
    // before asserting a number.
    let m = manager.clone();
    assert!(
        wait_until(
            || m.fleet_snapshot()["ships"][0]["inbox_state"] == "live",
            5,
        )
        .await,
        "the ship's inbox becomes authoritative once the replay window settles"
    );

    // FLEET snapshot carries the ship with its identity + one open question.
    let fleet = manager.fleet_snapshot();
    let ships = fleet["ships"].as_array().unwrap();
    assert_eq!(ships.len(), 1);
    assert_eq!(ships[0]["callsign"], "DALLAS");
    assert_eq!(ships[0]["login_host"], "sample-user@test-host");
    assert_eq!(ships[0]["open_questions"], 1);

    // Answering routes to the owning ship (via the question's instance_id).
    manager
        .answer("DALLAS-q1", "after the cert run", None)
        .await
        .expect("answer routed");
    let s = ship.clone();
    assert!(
        wait_until(|| !s.answers.lock().unwrap().is_empty(), 5).await,
        "the answer reached the ship"
    );
    let ans = ship.answers.lock().unwrap();
    assert_eq!(ans[0]["id"], "DALLAS-q1");
    assert_eq!(ans[0]["text"], "after the cert run");
}

#[tokio::test]
async fn http_layer_is_login_gated_and_serves_the_viewer() {
    let dir = tempfile::tempdir().unwrap();
    let manager = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let auth = Arc::new(Auth::new("sekret".into()));
    let router = app(manager, auth);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    let http = reqwest::Client::new();

    // The API is gated: no cookie → 401.
    let r = http.get(format!("{base}/api/fleet")).send().await.unwrap();
    assert_eq!(r.status(), 401);

    // Wrong password → 401 (and a fixed delay); right password → a session cookie.
    let bad = http
        .post(format!("{base}/login"))
        .json(&json!({"password": "nope"}))
        .send()
        .await
        .unwrap();
    assert_eq!(bad.status(), 401);

    let ok = http
        .post(format!("{base}/login"))
        .json(&json!({"password": "sekret"}))
        .send()
        .await
        .unwrap();
    assert!(ok.status().is_success());
    let cookie = ok
        .headers()
        .get("set-cookie")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.split(';').next())
        .unwrap()
        .to_string();

    // With the cookie, the API answers.
    let fleet = http
        .get(format!("{base}/api/fleet"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert!(fleet.status().is_success());
    let body: Value = fleet.json().await.unwrap();
    assert!(body["ships"].is_array());

    // The viewer index is served (public shell; the API behind it is gated).
    let index = http.get(format!("{base}/")).send().await.unwrap();
    // Unauthenticated `/` redirects to /login (reqwest follows → 200 login page).
    assert!(index.status().is_success());
}
