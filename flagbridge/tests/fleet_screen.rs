//! The live SHIP terminal (S6.4): the console keeps a per-pane byte tail from the ship's
//! `out`/`snap` stream and relays it to the browser over a WebSocket (a `snap` first frame
//! then live `out`). Proves both halves: (1) the per-pane tail POPULATES from the stream;
//! (2) a real login-gated WS delivers the snap first frame + live output. Console-only, no
//! wire change.

use std::sync::Arc;
use std::time::{Duration, Instant};

use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    response::Response,
    routing::{get, post},
    Json, Router,
};
use base64::Engine as _;
use futures_util::StreamExt;
use serde_json::{json, Value};

use flagbridge::server::{app, Auth, DockRequest, FleetManager};

const IID: &str = "iid-RIPLEY-01";

fn b64(s: &str) -> String {
    base64::engine::general_purpose::STANDARD.encode(s.as_bytes())
}

/// A fake ship that streams roster then a steady `out` for p-w1 (a known marker line).
async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        let roster = json!({
            "t": "roster", "broker": "online",
            "panes": [{ "id": "p-w1", "label": "crew-1", "role": "worker", "ready": true, "connected": true }]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        let mut seq = 1u64;
        loop {
            let frame = json!({ "t": "out", "id": "p-w1", "seq": seq, "b64": b64("SHIP-VIEW-LINE\r\n"), "kind": "pty" })
                .to_string();
            if socket.send(Message::Text(frame)).await.is_err() {
                break;
            }
            seq += 1;
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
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

async fn dock(mgr: &FleetManager, endpoint: String) {
    mgr.dock(DockRequest {
        endpoint,
        cred_hex: "c".into(),
        pin: None,
        nickname: Some("RIPLEY".into()),
        client_label: None,
        client_id: None,
    })
    .await
    .expect("dock");
}

#[tokio::test]
async fn the_per_pane_tail_populates_from_the_ship_stream() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship().await).await;

    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        let tail = mgr
            .ship_screens(IID)
            .map(|s| s.tail("p-w1"))
            .unwrap_or_default();
        if String::from_utf8_lossy(&tail).contains("SHIP-VIEW-LINE") {
            break;
        }
        assert!(Instant::now() < deadline, "the p-w1 tail never populated");
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
}

#[tokio::test]
async fn the_ship_view_ws_delivers_a_snap_first_frame_then_live_output() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship().await).await;
    let auth = Arc::new(Auth::new("sekret".into()));
    let router = app(mgr, auth);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });

    // Log in for a session cookie (the SHIP-view WS is session-gated).
    let http = reqwest::Client::new();
    let ok = http
        .post(format!("http://{base}/login"))
        .json(&json!({ "password": "sekret" }))
        .send()
        .await
        .unwrap();
    let cookie = ok
        .headers()
        .get("set-cookie")
        .unwrap()
        .to_str()
        .unwrap()
        .to_string();

    // Give the tail a moment to fill, then open the SHIP-view WS with the cookie.
    tokio::time::sleep(Duration::from_millis(300)).await;
    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    let mut req = format!("ws://{base}/api/ships/{IID}/ws?pane=p-w1")
        .into_client_request()
        .unwrap();
    req.headers_mut().insert("cookie", cookie.parse().unwrap());
    let (mut ws, _resp) = tokio_tungstenite::connect_async(req)
        .await
        .expect("ws connect");

    // First frame MUST be a snap (the byte tail); it already contains streamed output.
    let first = next_json(&mut ws).await.expect("first frame");
    assert_eq!(first["t"], "snap", "first frame is a snapshot");
    let snap_bytes = decode(&first);
    assert!(
        snap_bytes.contains("SHIP-VIEW-LINE"),
        "the snap first frame replays the accumulated screen"
    );

    // Then a LIVE `out` frame arrives (the ship keeps streaming).
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        let f = next_json(&mut ws).await.expect("a live frame");
        if f["t"] == "out" && decode(&f).contains("SHIP-VIEW-LINE") {
            break;
        }
        assert!(Instant::now() < deadline, "no live out frame arrived");
    }
}

async fn next_json<S>(ws: &mut S) -> Option<Value>
where
    S: StreamExt<
            Item = Result<
                tokio_tungstenite::tungstenite::Message,
                tokio_tungstenite::tungstenite::Error,
            >,
        > + Unpin,
{
    while let Some(Ok(msg)) = ws.next().await {
        if let tokio_tungstenite::tungstenite::Message::Text(t) = msg {
            return serde_json::from_str(&t).ok();
        }
    }
    None
}

fn decode(frame: &Value) -> String {
    let b64 = frame["b64"].as_str().unwrap_or("");
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(b64)
        .unwrap_or_default();
    String::from_utf8_lossy(&bytes).to_string()
}

// ---- lag must RESYNC, never be swallowed --------------------------------------
//
// `ship_terminal_ws` used to answer a broadcast overflow with
//     Err(RecvError::Lagged(_)) => {}   // a slow viewer skipped some — keep going
// Terminal output is a byte stream where every escape sequence matters, so skipping
// chunks leaves the client's screen PERMANENTLY diverged from the ship's. Not visibly
// broken — quietly wrong. On a single drill-in a human notices; on a wall of N tiles
// nobody is staring at any one, so a diverged tile can misreport a ship indefinitely.

#[tokio::test]
async fn a_lagging_viewer_is_resynced_and_told_rather_than_silently_diverged() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship().await).await;
    let screens = {
        let deadline = Instant::now() + Duration::from_secs(5);
        loop {
            if let Some(s) = mgr.ship_screens(IID) {
                break s;
            }
            assert!(Instant::now() < deadline, "ship never registered screens");
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
    };
    let auth = Arc::new(Auth::new("sekret".into()));
    let router = app(mgr.clone(), auth);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    let http = reqwest::Client::new();
    let cookie = http
        .post(format!("http://{base}/login"))
        .json(&json!({ "password": "sekret" }))
        .send()
        .await
        .unwrap()
        .headers()
        .get("set-cookie")
        .unwrap()
        .to_str()
        .unwrap()
        .to_string();

    use tokio_tungstenite::tungstenite::client::IntoClientRequest;
    let mut req = format!("ws://{base}/api/ships/{IID}/ws?pane=p-lag")
        .into_client_request()
        .unwrap();
    req.headers_mut().insert("cookie", cookie.parse().unwrap());
    let (mut ws, _r) = tokio_tungstenite::connect_async(req).await.expect("ws connect");

    // Do NOT read. Flood far past the fan-out capacity so the handler's own send
    // backs up, it stops draining the broadcast, and the channel overflows — which is
    // exactly what a slow or busy tile does on a wall.
    for seq in 1..=6000u64 {
        screens.push("p-lag", false, seq, format!("line-{seq}\r\n").as_bytes());
    }

    // Now drain. Somewhere in the stream there must be a snapshot that ADMITS the gap.
    let mut saw_resync = false;
    let mut dropped_reported = 0u64;
    let mut resync_seq = 0u64;
    let deadline = Instant::now() + Duration::from_secs(20);
    while Instant::now() < deadline {
        let Some(v) = next_json(&mut ws).await else { break };
        if v["t"] == "snap" && v["resync"] == json!(true) {
            saw_resync = true;
            dropped_reported = v["dropped"].as_u64().unwrap_or(0);
            resync_seq = v["seq"].as_u64().unwrap_or(0);
            break;
        }
    }
    assert!(
        saw_resync,
        "the viewer lagged and was never told: no resync snapshot arrived, so its screen \
         is diverged from the ship's and nothing on either side knows"
    );
    assert!(dropped_reported > 0, "a resync must say HOW MUCH was lost, got {dropped_reported}");
    // The resync is stamped with the seq its bytes already account for; a `0` here would
    // make every still-queued chunk look new and re-paint bytes the tail already has.
    assert!(
        resync_seq > 0,
        "the resync snapshot must carry the seq its tail accounts for, got {resync_seq}"
    );
}

#[test]
fn the_tail_reports_the_seq_its_bytes_account_for() {
    let s = flagbridge::screen::PaneScreens::new();
    assert_eq!(s.tail_at("p"), (Vec::new(), 0), "an unknown pane accounts for nothing");
    s.push("p", false, 7, b"abc");
    s.push("p", false, 9, b"de");
    let (bytes, seq) = s.tail_at("p");
    assert_eq!(bytes, b"abcde".to_vec());
    assert_eq!(seq, 9, "the tail knows how far it has been filled");
    // a snapshot clears the bytes but must not rewind the seq
    s.push("p", true, 12, b"XY");
    assert_eq!(s.tail_at("p"), (b"XY".to_vec(), 12));
}
