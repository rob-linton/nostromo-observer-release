//! The console→ship CONTROL path (S6 Stage 2b, arm-to-type): `FleetManager::send_input`
//! posts typed text to the ship's `/api/panes/:id/input`, GATED on the ship's granted
//! scope. Proves: (1) a `control` console's input REACHES the ship; (2) a `view` console
//! is REFUSED before any write; (3) typing into the XO (controller) pane needs the
//! second-arm `confirm`. Console-only (the adapter's input() + the pair-scope capture
//! already exist); no frozen wire value changes.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    extract::{Path, State},
    response::Response,
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{DockRequest, FleetManager};

const IID: &str = "iid-RIPLEY-01";

type Recorded = Arc<Mutex<Vec<(String, String)>>>; // (pane_id, text)

async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        let roster = json!({
            "t": "roster", "broker": "online",
            "panes": [
                { "id": "p-xo", "label": "xo", "role": "controller", "ready": true, "connected": true },
                { "id": "p-w1", "label": "crew-1", "role": "worker", "ready": false, "connected": true }
            ]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        tokio::time::sleep(Duration::from_secs(30)).await;
    })
}

async fn pane_input(
    State(rec): State<Recorded>,
    Path(pane_id): Path<String>,
    Json(body): Json<Value>,
) -> Json<Value> {
    let text = body
        .get("text")
        .and_then(|t| t.as_str())
        .unwrap_or("")
        .to_string();
    rec.lock().unwrap().push((pane_id, text));
    Json(json!({ "ok": true }))
}

fn ship_pair_scope(scope: &'static str) -> impl Fn() -> Json<Value> + Clone {
    move || {
        Json(json!({
            "ok": true, "client_id": "c", "scope": scope, "first_bind": true,
            "identity": { "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "RIPLEY" },
            "expires_at": 1893456000000i64
        }))
    }
}

async fn ship_identity() -> Json<Value> {
    Json(
        json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "RIPLEY" }),
    )
}

/// Spawn a fake ship granting `scope`, recording every `/api/panes/:id/input`.
async fn spawn_ship(scope: &'static str) -> (String, Recorded) {
    let rec: Recorded = Arc::new(Mutex::new(Vec::new()));
    let pair = ship_pair_scope(scope);
    let appr = Router::new()
        .route("/pair", post(move |_b: Json<Value>| async move { pair() }))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws))
        .route("/api/panes/:id/input", post(pane_input))
        .with_state(rec.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    (addr, rec)
}

async fn dock(mgr: &FleetManager, endpoint: String) -> String {
    mgr.dock(DockRequest {
        endpoint,
        cred_hex: "c".into(),
        pin: None,
        nickname: Some("RIPLEY".into()),
        client_label: None,
        client_id: None,
    })
    .await
    .expect("dock")
}

async fn wait_roster(mgr: &Arc<FleetManager>) {
    for _ in 0..100 {
        if mgr
            .ship_detail(IID)
            .and_then(|d| d["crew_panes"].as_array().map(|a| a.len()))
            .unwrap_or(0)
            == 2
        {
            return;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("roster never folded in");
}

#[tokio::test]
async fn control_scope_console_input_reaches_the_ship() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let (addr, rec) = spawn_ship("control").await;
    let iid = dock(&mgr, addr).await;
    assert_eq!(iid, IID);
    wait_roster(&mgr).await;

    // A control console types into a crew pane → the ship receives it verbatim.
    mgr.send_input(IID, "p-w1", "run the tests", true, false)
        .await
        .expect("control input accepted");
    let got = rec.lock().unwrap().clone();
    assert_eq!(got, vec![("p-w1".to_string(), "run the tests".to_string())]);

    // The exposed scope reads `control` so the UI shows the arm-to-type panel.
    assert_eq!(mgr.ship_detail(IID).unwrap()["scope"], "control");
}

#[tokio::test]
async fn typing_into_the_xo_needs_the_second_arm_confirm() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let (addr, rec) = spawn_ship("control").await;
    dock(&mgr, addr).await;
    wait_roster(&mgr).await;

    // Without confirm, an XO-pane write is refused BEFORE reaching the ship.
    let err = mgr
        .send_input(IID, "p-xo", "/compact", true, false)
        .await
        .unwrap_err();
    assert_eq!(err, "xo-confirm-required");
    assert!(rec.lock().unwrap().is_empty(), "nothing sent to the ship");

    // With the confirm, it goes through.
    mgr.send_input(IID, "p-xo", "/compact", true, true)
        .await
        .expect("confirmed XO input accepted");
    assert_eq!(
        rec.lock().unwrap().clone(),
        vec![("p-xo".to_string(), "/compact".to_string())]
    );
}

#[tokio::test]
async fn a_view_scope_console_is_refused_before_any_write() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let (addr, rec) = spawn_ship("view").await;
    dock(&mgr, addr).await;
    wait_roster(&mgr).await;

    assert_eq!(
        mgr.ship_detail(IID).unwrap()["scope"],
        "view",
        "view scope surfaced"
    );
    let err = mgr
        .send_input(IID, "p-w1", "run the tests", true, false)
        .await
        .unwrap_err();
    assert!(err.starts_with("view-scope"), "refused: {err}");
    assert!(
        rec.lock().unwrap().is_empty(),
        "a view console never writes to the ship"
    );
}
