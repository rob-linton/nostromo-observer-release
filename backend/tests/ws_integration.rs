//! Full WebSocket + alert + ack integration test. Spins up the server on an
//! ephemeral port, connects a client, pokes events, and verifies the expected
//! `snapshot` / `event` / `state` / `alert` messages arrive in order.

use futures_util::sink::SinkExt as _;
use futures_util::StreamExt;
use observerd::{app::router, db, ingest::AppState};
use serde_json::{json, Value};
use std::time::Duration;
use tempfile::TempDir;
use tokio::net::TcpListener;
use tokio_tungstenite::{connect_async, tungstenite::Message};

#[tokio::test]
async fn ws_snapshot_then_event_and_alert() {
    let tmp = TempDir::new().unwrap();
    db::harden_umask();
    let pool = db::open_pool_in(tmp.path()).await.unwrap();
    let state = AppState::new(pool);
    let app = router(state);

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let server = tokio::spawn(async move {
        axum::serve(listener, app).await.ok();
    });

    // Give the server a moment to start.
    tokio::time::sleep(Duration::from_millis(100)).await;

    let ws_url = format!("ws://{addr}/ws");
    let (mut ws, _) = connect_async(&ws_url).await.unwrap();

    // First frame must be a snapshot.
    let first = recv_json(&mut ws).await;
    assert_eq!(first["type"], "snapshot");
    assert!(first["sessions"].is_array());
    assert!(first["unack_alerts"].is_array());
    assert!(first["high_water_id"].is_i64());

    // POST a Notification:permission_prompt — expect state + alert.
    let http = reqwest::Client::new();
    let event = json!({
        "session_id":"itS","cwd":"/tmp/p","hook_event_name":"Notification",
        "notification_kind":"permission_prompt","_ts":1776_700_000.0
    });
    let resp = http
        .post(format!("http://{addr}/event?hook=Notification"))
        .json(&event)
        .send()
        .await
        .unwrap();
    assert_eq!(resp.status(), reqwest::StatusCode::ACCEPTED);

    // Collect the next several frames (state, alert, event in any order).
    let mut got_state = false;
    let mut got_alert = false;
    let mut got_event = false;
    let mut alert_id: Option<i64> = None;

    for _ in 0..5 {
        let Some(v) = recv_json_timeout(&mut ws, Duration::from_secs(2)).await else {
            break;
        };
        match v["type"].as_str().unwrap_or("") {
            "state" => {
                assert_eq!(v["state"], "waiting_input");
                got_state = true;
            }
            "alert" => {
                assert_eq!(v["kind"], "waiting_input");
                alert_id = v["alert_id"].as_i64();
                got_alert = true;
            }
            "event" => {
                assert_eq!(v["event"]["hook_event"], "Notification");
                got_event = true;
            }
            "session_new" => { /* expected on first event for new session */ }
            "ping" => {}
            _ => panic!("unexpected frame: {v}"),
        }
        if got_state && got_alert && got_event {
            break;
        }
    }
    assert!(got_state, "expected state broadcast");
    assert!(got_alert, "expected alert broadcast");
    assert!(got_event, "expected event broadcast");

    // POST a *second* permission_prompt within 30 s → should debounce; no new alert.
    let event2 = json!({
        "session_id":"itS","cwd":"/tmp/p","hook_event_name":"Notification",
        "notification_kind":"permission_prompt","_ts":1776_700_010.0
    });
    http.post(format!("http://{addr}/event?hook=Notification"))
        .json(&event2)
        .send()
        .await
        .unwrap();

    let mut saw_second_alert = false;
    // Listen for a short window.
    let deadline = tokio::time::Instant::now() + Duration::from_millis(800);
    while tokio::time::Instant::now() < deadline {
        let Some(v) = recv_json_timeout(&mut ws, Duration::from_millis(200)).await else {
            continue;
        };
        if v["type"] == "alert" {
            saw_second_alert = true;
            break;
        }
    }
    assert!(!saw_second_alert, "duplicate alert within debounce window");

    // Ack the first alert via REST.
    let id = alert_id.expect("alert id");
    let ack = http
        .post(format!("http://{addr}/alerts/{id}/ack"))
        .send()
        .await
        .unwrap();
    assert_eq!(ack.status(), reqwest::StatusCode::OK);
    let body: Value = ack.json().await.unwrap();
    assert_eq!(body["ok"], true);

    // /alerts?unacknowledged=1 should now be empty.
    let list: Value = http
        .get(format!("http://{addr}/alerts?unacknowledged=1"))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(list.as_array().map(|a| a.len()), Some(0));

    let _ = ws.close(None).await;
    server.abort();
}

async fn recv_json(
    ws: &mut tokio_tungstenite::WebSocketStream<
        tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>,
    >,
) -> Value {
    loop {
        match ws.next().await {
            Some(Ok(Message::Text(t))) => return serde_json::from_str(&t).unwrap(),
            Some(Ok(_)) => continue,
            Some(Err(e)) => panic!("ws recv err: {e}"),
            None => panic!("ws closed unexpectedly"),
        }
    }
}

async fn recv_json_timeout(
    ws: &mut tokio_tungstenite::WebSocketStream<
        tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>,
    >,
    t: Duration,
) -> Option<Value> {
    match tokio::time::timeout(t, ws.next()).await {
        Ok(Some(Ok(Message::Text(t)))) => serde_json::from_str(&t).ok(),
        _ => None,
    }
}
