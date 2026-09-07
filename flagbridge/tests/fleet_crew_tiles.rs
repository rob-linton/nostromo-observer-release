//! The crew pane list reaches the FLEET card, end to end — the backend half of the
//! operator's nested-tiling directive (2026-09-07):
//!
//! > "When you tile all of the ship bridges, make it so i can display the full
//! > functionality of the ship bridge in the tile. so if i want to show all of the terms
//! > tiled in the ship bridge, i can, so its like the original ship bridge, but with the
//! > ability to tile them for the entire fleet"
//!
//! A tile is a full ship bridge, so it must render that ship's TERMS. The fleet card
//! carried `crew: 6` — a COUNT, which tells a wall how many crew a ship has and nothing
//! about who they are. `bin/check-tile-full-ship-bridge.sh` reads exactly that as
//! *"the ship card exposes no crew pane list — a tile cannot render the ship's terms"*.
//!
//! **Why this is an integration test and not only a unit test.** `crew_tiles` is a pure
//! function and unit-tested as one, but a pure function nobody calls serves nothing: the
//! failure mode being guarded here is the projection existing and being wired to the
//! DRILL-IN only, leaving the wall to fetch `/api/ships/:id` per ship — 120–354 KB each,
//! measured live on reviewnode — to obtain the ~2 KB it needs. So this test reads the fleet
//! snapshot, which is the document the wall actually loads.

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

const IID: &str = "iid-CREWTILES-01";

/// A ship reporting a roster shaped like the real docked ship on reviewnode: six panes, one
/// pty controller and five HEADLESS workers. That ratio is the point — it is why a tile
/// cannot simply pipe pane output into a terminal widget.
async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        let roster = json!({
            "t": "roster",
            "broker": "online",
            "panes": [
                { "id": "p-w1", "label": "sampleproject2", "role": "worker",
                  "ready": true, "connected": true, "headless": true,
                  "headless_state": "working", "idle_for_secs": 0 },
                { "id": "p-xo", "label": "ctrl", "role": "controller",
                  "ready": true, "connected": true, "headless": false,
                  "idle_for_secs": 141 },
                { "id": "p-w2", "label": "sampleproject3", "role": "worker",
                  "ready": true, "connected": true, "headless": true,
                  "headless_state": "idle", "idle_for_secs": 2751 },
                { "id": "p-w3", "label": "docs-build", "role": "worker",
                  "ready": true, "connected": true, "headless": true,
                  "headless_state": "error", "idle_for_secs": 12 },
                { "id": "p-w4", "label": "sampleproject4", "role": "worker",
                  "ready": true, "connected": true, "headless": true,
                  "headless_state": "starting", "idle_for_secs": 3 },
                { "id": "p-w5", "label": "docs-deploy", "role": "worker",
                  "ready": true, "connected": true, "headless": true,
                  "headless_state": "idle", "idle_for_secs": 3566 }
            ]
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
    Json(json!({ "schema": "nostromo.identity/1", "instance_id": IID,
                 "login": "operator2", "hostname": "reviewnode", "callsign": "RIPLEY" }))
}

async fn spawn_ship() -> String {
    let app = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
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

fn ship0(snap: &Value) -> Value {
    snap["ships"][0].clone()
}

#[tokio::test]
async fn the_fleet_card_carries_the_crew_pane_list_not_just_a_count() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship().await).await;
    assert_eq!(iid, IID);

    let m = mgr.clone();
    assert!(
        wait_until(
            || ship0(&m.fleet_snapshot())["crew_tiles"]["panes"]
                .as_array()
                .map(|a| a.len())
                == Some(6),
            5,
        )
        .await,
        "the roster must reach the FLEET snapshot — this is the document the wall loads; \
         if it only reaches ship_detail the wall pays 120–354 KB per ship for it"
    );

    let s = ship0(&mgr.fleet_snapshot());
    let panes = s["crew_tiles"]["panes"].as_array().unwrap();

    // The count is still there and still right — the list is ADDITIVE, so nothing that
    // reads `crew` today breaks.
    assert_eq!(s["crew"], 6, "the existing count is unchanged");
    assert_eq!(panes.len(), 6);

    // The XO is nameable. Without this the per-tile "XO only vs all crew tiled" toggle
    // has no way to know which pane to keep when a tile is collapsed.
    assert_eq!(s["crew_tiles"]["xo_pane_id"], "p-xo");

    // Roster ORDER survives: the wall lays its grid out in it, and a reshuffle between
    // refreshes would move the operator's tiles under their cursor for no reason.
    let ids: Vec<&str> = panes.iter().map(|p| p["id"].as_str().unwrap()).collect();
    assert_eq!(ids, vec!["p-w1", "p-xo", "p-w2", "p-w3", "p-w4", "p-w5"]);
}

#[tokio::test]
async fn every_pane_carries_the_fields_a_tile_must_branch_on() {
    // The trap: five of six panes are headless, and a headless pane's scrollback comes
    // back EMPTY (its output is NDJSON in the raw ring, which the text ring never sees).
    // A tile therefore has to branch on `headless` and render state instead of output —
    // so `headless` and `headless_state` must survive the projection. If either is
    // dropped, five tiles in six render blank and nothing reports an error.
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship().await).await;

    let m = mgr.clone();
    assert!(
        wait_until(
            || ship0(&m.fleet_snapshot())["crew_tiles"]["panes"]
                .as_array()
                .map(|a| a.len())
                == Some(6),
            5,
        )
        .await
    );
    let s = ship0(&mgr.fleet_snapshot());
    let panes = s["crew_tiles"]["panes"].as_array().unwrap().clone();

    let headless: Vec<&Value> = panes
        .iter()
        .filter(|p| p["headless"].as_bool() == Some(true))
        .collect();
    assert_eq!(
        headless.len(),
        5,
        "five of six panes are headless — that ratio is why a terminal-widget tile is \
         the wrong default, so the flag has to be readable per pane"
    );

    // `headless_state` is the closed set {starting, working, idle, error} from
    // nostromo_headless::headless_state. A tile renders it in place of output, so an
    // unknown value would be a styling hole rather than a crash — pin the set.
    let allowed = ["starting", "working", "idle", "error"];
    for p in &headless {
        let st = p["headless_state"]
            .as_str()
            .unwrap_or_else(|| panic!("headless pane {} has no headless_state", p["id"]));
        assert!(
            allowed.contains(&st),
            "unexpected headless_state {st:?} — the tile's state styling is keyed to a \
             closed set"
        );
    }

    // Every pane, headless or not, must carry what a tile header needs.
    for p in &panes {
        for field in ["id", "label", "role"] {
            assert!(
                p[field].as_str().is_some_and(|v| !v.is_empty()),
                "pane {} is missing {field}, which a tile header renders",
                p["id"]
            );
        }
        assert!(p["ready"].is_boolean());
        assert!(p["connected"].is_boolean());
        assert!(p["idle_for_secs"].is_i64());
    }

    // The pty pane must NOT claim a headless_state — that is what tells a tile to use
    // the terminal path for it rather than the state path.
    let pty: Vec<&Value> = panes
        .iter()
        .filter(|p| p["headless"].as_bool() != Some(true))
        .collect();
    assert_eq!(pty.len(), 1);
    assert!(
        pty[0].get("headless_state").is_none() || pty[0]["headless_state"].is_null(),
        "a pty pane must not carry a headless_state, or a tile cannot tell the two \
         render paths apart"
    );
}
