//! Per-ship LIVE ACTIVITY + BUS/TRAFFIC feed (S6 Stage 2a): a ship that streams flag-wire
//! `out` (per-pane output) and `bus` frames now populates `ship_detail`'s `activity` +
//! `bus` — which `run_ship` used to DROP (`_ => {}`). Proves the both-halves: the fold
//! lands the events AND `/api/ships/:id` exposes them, cleaned + ordered. Console-only, no
//! wire change (the frozen flag-wire set already carries `out`/`bus`).

use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    response::Response,
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{DockRequest, FleetManager};

const IID: &str = "iid-RIPLEY-01";

// base64(STANDARD) of "\x1b[32mwiring the bus feed\x1b[0m\r\nnode --test: 90 pass\r\n" —
// two real lines wrapped in ANSI colour codes, CRLF-separated. After the console's clean
// pass this is exactly two feed lines: "wiring the bus feed" and "node --test: 90 pass".
const OUT_B64: &str = "G1szMm13aXJpbmcgdGhlIGJ1cyBmZWVkG1swbQ0Kbm9kZSAtLXRlc3Q6IDkwIHBhc3MNCg==";

async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        // Roster first, so the console can resolve pane `p-w1` → label `crew-1`.
        let roster = json!({
            "t": "roster",
            "broker": "online",
            "panes": [
                { "id": "p-xo", "label": "xo", "role": "controller", "ready": true, "connected": true },
                { "id": "p-w1", "label": "crew-1", "role": "worker", "ready": false, "connected": true }
            ]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;

        // A per-worker output chunk for crew-1 (seq 1 > cursor 0 → accepted).
        let out = json!({ "t": "out", "id": "p-w1", "seq": 1, "b64": OUT_B64, "kind": "pty" }).to_string();
        let _ = socket.send(Message::Text(out)).await;

        // A bus/traffic event (structured JSON, retained verbatim).
        let bus = json!({
            "t": "bus",
            "ev": { "id": 1, "from": "xo", "kind": "git_pull",
                    "payload": { "note": "pull at your earliest convenience", "sha": "abc1234" } }
        })
        .to_string();
        let _ = socket.send(Message::Text(bus)).await;

        tokio::time::sleep(Duration::from_secs(30)).await;
    })
}

async fn ship_pair(Json(_b): Json<Value>) -> Json<Value> {
    Json(json!({
        "ok": true, "client_id": "c", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" },
        "expires_at": 1893456000000i64
    }))
}

async fn ship_identity() -> Json<Value> {
    Json(
        json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" }),
    )
}

async fn spawn_ship() -> String {
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    addr.to_string()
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
async fn a_streaming_ship_populates_the_activity_and_bus_feed() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship().await).await;
    assert_eq!(iid, IID);

    // The out chunk folds into two cleaned activity lines within a moment.
    let m = mgr.clone();
    assert!(
        wait_until(
            || m.ship_detail(IID)
                .and_then(|d| d["activity"].as_array().map(|a| a.len()))
                .unwrap_or(0)
                == 2,
            5,
        )
        .await,
        "the ship's `out` chunk folded into two cleaned activity lines"
    );

    let d = mgr.ship_detail(IID).expect("ship_detail");

    // ACTIVITY: ANSI stripped, CRLF split, pane resolved to its roster label.
    let act = d["activity"].as_array().unwrap();
    assert_eq!(act.len(), 2);
    assert_eq!(
        act[0]["pane"], "crew-1",
        "pane id resolved to the roster label"
    );
    assert_eq!(
        act[0]["text"], "wiring the bus feed",
        "ANSI colour codes stripped"
    );
    assert_eq!(act[1]["text"], "node --test: 90 pass");
    assert_eq!(act[0]["seq"], 1, "the flag-wire out seq is carried");
    // Monotonic ordering key across the feed.
    assert!(act[0]["n"].as_u64().unwrap() < act[1]["n"].as_u64().unwrap());

    // BUS/TRAFFIC: retained verbatim (the browser formats it defensively).
    let bus = d["bus"].as_array().unwrap();
    assert_eq!(bus.len(), 1, "the bus event folded in");
    assert_eq!(bus[0]["kind"], "git_pull");
    assert_eq!(bus[0]["from"], "xo");
    assert_eq!(bus[0]["payload"]["sha"], "abc1234");
}

#[tokio::test]
async fn a_ship_that_streams_nothing_has_empty_feeds_not_missing_fields() {
    // A docked-but-quiet ship: the drill-in must expose EMPTY arrays (so the browser
    // renders "no activity yet"), never absent fields.
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));

    // Dock a ship whose /ws never sends out/bus (only pair + identity exist).
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    let iid = dock(&mgr, addr).await;
    assert_eq!(iid, IID);
    tokio::time::sleep(Duration::from_millis(200)).await;

    let d = mgr.ship_detail(IID).expect("ship_detail");
    assert_eq!(
        d["activity"].as_array().unwrap().len(),
        0,
        "empty, not missing"
    );
    assert_eq!(d["bus"].as_array().unwrap().len(), 0, "empty, not missing");
}
