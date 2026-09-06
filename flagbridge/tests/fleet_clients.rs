//! S11 CONNECTED CLIENTS, end to end: a ship that reports who is attached to it
//! (`{t:"whoami"}` + `{t:"clients"}`, frozen flag-wire v1) populates `ship_detail`'s
//! `clients` list and `console_client_id`.
//!
//! Why this test exists. Both frames have ALWAYS arrived at the console and both were
//! ALWAYS thrown away: `Envelope::Whoami` was discarded in the adapter as carrying "no
//! fleet-model event", and `HarnessEvent::Clients` fell into a `_ => {}` at the bottom of
//! `run_ship`'s match. Nothing failed — the console simply rendered an approximation of who
//! was on a ship and carried a comment saying so. A dropped frame is invisible precisely
//! because it is silent, so the guard against it has to be a test that reads the far end.
//!
//! `console_client_id` is not cosmetic: the bridge registers EVERY websocket connection in
//! the same `clients` map, so the console is one of the rows. Without its own id it cannot
//! mark the right row "(you)", and the viewer would have to guess by IP — wrong the moment
//! two consoles share a host, which is the normal case on a dev box.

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

const IID: &str = "iid-CLIENTS-01";

/// A bridge answering a new connection the way the real one does
/// (`bridge/src/fanout.rs::browser_conn`): `whoami` FIRST, then the client list.
async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        // This console's own id on the ship's fan-out.
        let whoami = json!({ "t": "whoami", "id": 7, "ip": "192.0.2.105" }).to_string();
        let _ = socket.send(Message::Text(whoami)).await;

        // Three attached clients on two IPs — one of them (id 7) is this console. The
        // duplicate IP is deliberate: it is what makes "(you)" impossible to derive from
        // the address alone, which is the whole reason `whoami` has to be read.
        let clients = json!({
            "t": "clients",
            "clients": [
                { "id": 5, "ip": "192.0.2.105", "since_ms": 1_700_000_000_000i64 },
                { "id": 7, "ip": "192.0.2.105", "since_ms": 1_700_000_000_100i64 },
                { "id": 9, "ip": "192.0.2.65", "since_ms": 1_700_000_000_200i64 }
            ]
        })
        .to_string();
        let _ = socket.send(Message::Text(clients)).await;

        // A roster too, so the ship looks like a normal reporting ship rather than one
        // that only ever sends the frames under test.
        let roster = json!({
            "t": "roster",
            "broker": "online",
            "panes": [
                { "id": "p-xo", "label": "xo", "role": "controller", "ready": true,
                  "paused": false, "user_active": false, "connected": true,
                  "idle_for_secs": 1, "console_active_by": "captain-laptop" }
            ]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        tokio::time::sleep(Duration::from_secs(30)).await;
    })
}

/// A ship whose bridge predates these frames: it reports a roster and nothing else.
async fn silent_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        let roster = json!({
            "t": "roster", "broker": "online",
            "panes": [ { "id": "p-xo", "label": "xo", "role": "controller", "ready": true,
                         "paused": false, "user_active": false, "connected": true, "idle_for_secs": 1 } ]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        tokio::time::sleep(Duration::from_secs(30)).await;
    })
}

async fn ship_pair(Json(_b): Json<Value>) -> Json<Value> {
    Json(json!({
        "ok": true, "client_id": "c", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "RIPLEY" },
        "expires_at": 1893456000000i64
    }))
}

async fn ship_identity() -> Json<Value> {
    Json(
        json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "RIPLEY" }),
    )
}

async fn spawn_ship(reports_clients: bool) -> String {
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity));
    // Two async fns are distinct opaque types, so the handler has to be chosen by branching
    // on the route registration rather than by selecting a function value.
    let appr = if reports_clients {
        appr.route("/ws", get(ship_ws))
    } else {
        appr.route("/ws", get(silent_ws))
    };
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
async fn a_ship_that_reports_its_clients_populates_the_drill_in() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship(true).await).await;
    assert_eq!(iid, IID);

    let m = mgr.clone();
    assert!(
        wait_until(
            || m.ship_detail(IID)
                .and_then(|d| d["clients"].as_array().map(|a| a.len()))
                .unwrap_or(0)
                == 3,
            5,
        )
        .await,
        "the ship's `clients` frame folded into ship_detail — if this fails the frame is \
         being dropped again, which is silent everywhere else"
    );

    let d = mgr.ship_detail(IID).expect("ship_detail");

    // The list survives the console's parse with every field the viewer groups on.
    let clients = d["clients"].as_array().unwrap();
    assert_eq!(clients.len(), 3);
    let ids: Vec<i64> = clients.iter().map(|c| c["id"].as_i64().unwrap()).collect();
    assert_eq!(ids, vec![5, 7, 9], "ids preserved, in the ship's order");
    let ips: Vec<&str> = clients.iter().map(|c| c["ip"].as_str().unwrap()).collect();
    assert_eq!(ips, vec!["192.0.2.105", "192.0.2.105", "192.0.2.65"]);
    assert_eq!(
        clients[0]["since_ms"].as_i64(),
        Some(1_700_000_000_000),
        "since_ms preserved (the bridge's own field, not re-derived)"
    );

    // …and the console knows which of those rows is itself.
    assert_eq!(
        d["console_client_id"].as_i64(),
        Some(7),
        "the `whoami` id reached ship_detail — without it the viewer cannot mark (you) \
         and must not guess, because two of these rows share an IP"
    );

    // The roster still arrives alongside: reading these frames did not cost the others.
    assert_eq!(d["crew_panes"].as_array().map(|a| a.len()), Some(1));
    assert_eq!(d["crew_panes"][0]["console_active_by"], "captain-laptop");
}

#[tokio::test]
async fn a_ship_that_reports_nothing_yields_an_empty_list_and_no_id() {
    // The control. Without it the test above could pass on a console that fabricated a
    // client list from the roster, or defaulted console_client_id to something non-null —
    // and "the feature works" would be indistinguishable from "the feature invents data".
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship(false).await).await;

    let m = mgr.clone();
    assert!(
        wait_until(
            || m.ship_detail(&iid)
                .and_then(|d| d["crew_panes"].as_array().map(|a| a.len()))
                .unwrap_or(0)
                == 1,
            5,
        )
        .await,
        "the silent ship still reports its roster, so the link is genuinely up"
    );

    let d = mgr.ship_detail(&iid).expect("ship_detail");
    assert_eq!(
        d["clients"].as_array().map(|a| a.len()),
        Some(0),
        "no clients frame means an EMPTY list — the console does not invent one"
    );
    assert!(
        d["console_client_id"].is_null(),
        "and no whoami means the console admits it does not know its own id, rather than \
         defaulting to a number that would mark an arbitrary row as (you)"
    );
}
