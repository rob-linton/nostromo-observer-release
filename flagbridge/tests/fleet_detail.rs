//! Per-ship drill-in telemetry (S6 console UX): a REPORTING ship (its bridge streams a
//! flag-wire `roster` frame with panes + a Mission summary) populates the fleet card AND
//! `ship_detail` (the /api/ships/:id drill-in) — crew roster (per-worker role/label/topic)
//! plus the full Mission summary. Proves the "empty card" is a NOT-REPORTING ship, not a
//! console wiring gap: the same dock with NO roster stays 0-crew / no-summary.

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

async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        // A reporting bridge streams a `roster` frame: two panes (an XO + a Crew worker)
        // and a Mission summary with the rich plan fields (dod/steps/workers).
        let roster = json!({
            "t": "roster",
            "broker": "online",
            "panes": [
                { "id": "p-xo", "label": "xo", "role": "controller", "ready": true,
                  "paused": false, "user_active": false, "connected": true,
                  "idle_for_secs": 3, "topic": "orchestrating the sprint", "model": "Opus 4.8" },
                { "id": "p-w1", "label": "crew-1", "role": "worker", "ready": false,
                  "paused": false, "user_active": false, "connected": true,
                  "idle_for_secs": 0, "topic": "wiring the console UX", "model": "Opus 4.8" }
            ],
            "summary": {
                "schema": "nostromo.harness-summary/1",
                "generated_at": "2099-01-01T00:00:00+00:00",
                "plan": {
                    "loaded": true, "name": "NOSTROMO Flag Bridge", "state": "IN_FLIGHT",
                    "master_plan_sha": "abc1234",
                    "dod": { "done": 4, "total": 6 },
                    "steps": { "shipped": 12, "total": 20 },
                    "summary": "wiring the S6 fleet UX into the serve path"
                },
                "workers": [ { "label": "crew-1", "category": "on_plan", "topic": "console UX", "current_step": "S6.1" } ]
            }
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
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

async fn spawn_ship(with_ws: bool) -> String {
    let mut appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity));
    if with_ws {
        appr = appr.route("/ws", get(ship_ws));
    }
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
async fn a_reporting_ship_populates_the_card_and_the_drill_in() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship(true).await).await;
    assert_eq!(iid, IID);

    // The roster frame folds into the fleet model within a moment.
    let m = mgr.clone();
    assert!(
        wait_until(
            || m.ship_detail(IID)
                .and_then(|d| d["crew_panes"].as_array().map(|a| a.len()))
                .unwrap_or(0)
                == 2,
            5,
        )
        .await,
        "the reporting ship's roster (2 panes) folded in"
    );

    // Fleet card: crew count + plan populated (NOT "no summary").
    let fleet = mgr.fleet_snapshot();
    let ship = &fleet["ships"][0];
    assert_eq!(ship["crew"], 2, "crew count from the roster");
    assert_eq!(ship["plan"]["name"], "NOSTROMO Flag Bridge");
    assert_eq!(ship["plan"]["state"], "IN_FLIGHT");

    // Drill-in detail: the per-worker roster (role/label/topic) + the FULL Mission summary,
    // including the rich plan fields (dod/steps) preserved through the console's parse.
    let d = mgr.ship_detail(IID).expect("ship_detail");
    let panes = d["crew_panes"].as_array().unwrap();
    assert_eq!(panes.len(), 2);
    assert_eq!(panes[0]["role"], "controller"); // console maps to "XO" display-side
    assert_eq!(panes[1]["role"], "worker"); // → "Crew"
    assert_eq!(panes[1]["topic"], "wiring the console UX");
    let plan = &d["summary"]["plan"];
    assert_eq!(plan["name"], "NOSTROMO Flag Bridge");
    assert_eq!(
        plan["dod"]["done"], 4,
        "rich plan fields preserved (PlanSummary.extra)"
    );
    assert_eq!(plan["steps"]["total"], 20);
    assert_eq!(d["summary"]["workers"][0]["label"], "crew-1");
}

#[tokio::test]
async fn a_docked_but_non_reporting_ship_shows_empty_until_it_streams() {
    // Same dock, but the ship serves NO /ws → no roster/summary streamed. This is the
    // "unpaired/0-crew/no-summary" the operator saw: a dock without live telemetry.
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let iid = dock(&mgr, spawn_ship(false).await).await;
    assert_eq!(iid, IID);
    tokio::time::sleep(Duration::from_millis(300)).await;

    let ship = mgr.fleet_snapshot()["ships"][0].clone();
    assert_eq!(ship["crew"], 0, "no roster streamed → 0 crew");
    assert!(ship["plan"].is_null(), "no summary streamed → no plan");
    let d = mgr.ship_detail(IID).unwrap();
    assert_eq!(d["crew_panes"].as_array().unwrap().len(), 0);
    assert!(d["summary"].is_null());
}

/// The XO's PANE ID belongs on the FLEET card, not only on the per-ship detail.
///
/// `/api/fleet`'s `xo` is a derived XoState (fleet.rs:55), not an id. A wall of N tiles
/// that needs to open the XO pane of every ship therefore had to poll the fleet and then
/// make N MORE round trips to /api/ships/:id just to learn which pane to open — N+1 where
/// one would do. This is the field that lets N sockets open from ONE poll.
#[tokio::test]
async fn the_fleet_card_carries_the_xo_pane_id_so_a_wall_needs_one_poll() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship(true).await).await;
    let m = mgr.clone();
    assert!(
        wait_until(
            || m.ship_detail(IID)
                .and_then(|d| d["crew_panes"].as_array().map(|a| a.len()))
                .unwrap_or(0)
                == 2,
            5,
        )
        .await,
        "roster folded in"
    );
    let fleet = mgr.fleet_snapshot();
    let ship = &fleet["ships"][0];
    assert_eq!(
        ship["xo_pane_id"], "p-xo",
        "the fleet card must name the XO pane, so the grid does not need a second round trip"
    );
    // and it is the CONTROLLER pane, not merely the first one
    let panes = mgr.ship_detail(IID).unwrap();
    let xo = panes["crew_panes"]
        .as_array()
        .unwrap()
        .iter()
        .find(|p| p["id"] == "p-xo")
        .unwrap()
        .clone();
    assert_eq!(xo["role"], "controller", "the id named is the controller pane's");
    // `xo` stays the derived STATE — the two are different facts and both are needed.
    assert!(ship["xo"].is_string(), "the derived XO state is still there");
}

/// A ship that has not reported a roster has no XO pane, and the card must say NULL
/// rather than guess. An id invented for a ship that never spoke is worse than absent:
/// the grid would open a socket to a pane that does not exist.
#[tokio::test]
async fn a_silent_ship_reports_a_null_xo_pane_id_rather_than_a_guess() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    dock(&mgr, spawn_ship(false).await).await;
    let fleet = mgr.fleet_snapshot();
    let ship = &fleet["ships"][0];
    assert!(
        ship["xo_pane_id"].is_null(),
        "no roster means no XO pane id, got {:?}",
        ship["xo_pane_id"]
    );
}

/// A mock ship whose active-pairings list (`GET /api/pairing/clients/active`, what
/// `adapter.list_consoles()` reads) is caller-supplied — so a test can put a console the
/// operator did NOT dock into the ship's bindings and assert the console notices.
async fn spawn_ship_with_pairings(clients: Value) -> String {
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws))
        .route(
            "/api/pairing/clients/active",
            get(move || {
                let c = clients.clone();
                async move { Json(json!({ "clients": c })) }
            }),
        );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    addr.to_string()
}

/// §9.8 / runbook 09 — the SET-TRUE path that never existed. A console the operator did not
/// dock (a `client_id` in the ship's LIVE pairings that is not this console's own "c") makes
/// `poll_ship_health` set `new_console_paired` on the card, which `ranking.mjs` raises as the
/// "new console paired" attention row. Proves the whole serve path, not just the pure matcher.
#[tokio::test]
async fn a_foreign_paired_console_raises_the_new_console_signal() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(
        FleetManager::new(dir.path().into(), "c".into())
            .with_poll_interval(Duration::from_millis(100)),
    );
    // The ship's bindings carry a console we did NOT dock (alongside our own "c").
    let pairings = json!([
        { "client_id": "c", "label": "flag@test-host", "scope": "control", "control_open": true, "expires_at": 1893456000000i64 },
        { "client_id": "attacker-99", "label": "unknown", "scope": "control", "control_open": false, "expires_at": 1893456000000i64 }
    ]);
    dock(&mgr, spawn_ship_with_pairings(pairings).await).await;
    let m = mgr.clone();
    assert!(
        wait_until(
            || m.fleet_snapshot()["ships"][0]["new_console_paired"].as_bool() == Some(true),
            5,
        )
        .await,
        "a bound console we did not dock sets new_console_paired on the card"
    );
}

/// The other half: only THIS console (client_id "c") is bound — the steady state — so the
/// signal must NOT fire. Non-vacuous by construction: the sibling test above proves the poll
/// runs and CAN set it true at this same 100 ms cadence, so a `false` here after several polls
/// is a computed false, not an un-run poll.
#[tokio::test]
async fn only_our_own_paired_console_raises_no_signal() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(
        FleetManager::new(dir.path().into(), "c".into())
            .with_poll_interval(Duration::from_millis(100)),
    );
    let pairings = json!([
        { "client_id": "c", "label": "flag@test-host", "scope": "control", "control_open": true, "expires_at": 1893456000000i64 }
    ]);
    dock(&mgr, spawn_ship_with_pairings(pairings).await).await;
    // Several poll cycles (>> 100 ms) so the signal is a computed false, not the init default.
    tokio::time::sleep(Duration::from_millis(600)).await;
    assert_eq!(
        mgr.fleet_snapshot()["ships"][0]["new_console_paired"].as_bool(),
        Some(false),
        "only our own binding must not raise the new-console alarm"
    );
}
