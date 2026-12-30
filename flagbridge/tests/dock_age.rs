//! A ship that docked and never spoke must say HOW LONG it has been silent.
//!
//! `fleet::derive_health` degrades a ship whose summary is older than three cadences —
//! but that arm is `summary_age_secs.is_some_and(...)`, so it cannot fire for a ship
//! that has NEVER reported a summary. Such a ship reads `online` for as long as its
//! link answers, and that is defensible: `Online` is a LINK verdict and every claim it
//! makes about the link is true (see `tests/health_never_reported.rs`).
//!
//! The gap it leaves is not the verdict, it is the CLOCK. The card carried
//! `summary_age_ms` (null — there is no summary) and `last_seen_ms` (link liveness,
//! which keeps ticking because the link is fine). Nothing said how long the ship had
//! been docked and silent, so:
//!
//!     a ship docked 30 seconds ago   and   a ship docked six hours ago that never spoke
//!
//! were IDENTICAL on the wall. That is how a silent ship stops being noticeable, and it
//! is the same complaint class as the pending question nobody picked up.
//!
//! `docked_at` already existed in the durable record (`peers.rs`), preserved across
//! re-docks. It simply never reached the card. These tests pin that it does, and that it
//! is present for exactly the ship that needs it: one that has never identified.
//!
//! The fake ship here answers `/pair` and `/api/identity` — enough to DOCK — but sends
//! no roster and no summary, so `ship_shape_extras` computes `identified = false`. That
//! is the operator's ship reproduced, not simulated.
use std::sync::Arc;
use std::time::Duration;

use axum::{
    extract::ws::{WebSocket, WebSocketUpgrade},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{DockRequest, FleetManager};

const IID: &str = "iid-SILENT-01";

/// Accepts the upgrade and says NOTHING — no roster frame, ever. This is the ship whose
/// XO never reported: the link is healthy, the ship is silent.
async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        while socket.recv().await.is_some() {}
    })
}

async fn ship_pair(body: Json<Value>) -> Response {
    let who = body
        .0
        .get("client_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    Json(json!({
        "ok": true, "client_id": who, "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host" },
        "expires_at": 1_893_456_000_000i64
    }))
    .into_response()
}

/// Identifies itself enough to dock — but carries no callsign, no crew, no summary.
async fn ship_identity() -> Json<Value> {
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": IID,
        "login": "sample-user", "hostname": "test-host"
    }))
}

async fn spawn_silent_ship() -> String {
    let router = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    endpoint
}

fn req(endpoint: &str) -> DockRequest {
    DockRequest {
        endpoint: endpoint.to_string(),
        cred_hex: "deadbeef".into(),
        pin: None,
        nickname: None,
        client_label: Some("test".into()),
        client_id: None,
    }
}

fn card_of(mgr: &Arc<FleetManager>) -> Value {
    let snap = mgr.fleet_snapshot();
    snap.get("ships")
        .and_then(Value::as_array)
        .and_then(|v| v.first())
        .cloned()
        .expect("the docked ship must appear on the wall")
}

#[tokio::test]
async fn a_ship_that_never_spoke_still_reports_how_long_it_has_been_docked() {
    let endpoint = spawn_silent_ship().await;
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(
        FleetManager::new(dir.path().into(), "flag-console-test".into())
            .with_poll_interval(Duration::from_millis(200)),
    );
    mgr.dock(req(&endpoint)).await.expect("the ship docks");

    let card = card_of(&mgr);

    // The premise: this IS the operator's ship — docked, healthy link, never spoke.
    // Asserted BEFORE the property, so the test cannot pass on a fixture that was
    // never in the state it claims to test.
    assert_eq!(
        card.get("identified"),
        Some(&Value::Bool(false)),
        "fixture must be an UNIDENTIFIED ship (no roster, no summary)"
    );
    assert!(
        card.get("summary_age_ms").map(Value::is_null).unwrap_or(true),
        "fixture must have NO summary age — that is the whole point"
    );

    // The property: there is now a clock that does not depend on a summary.
    let age = card
        .get("dock_age_ms")
        .unwrap_or(&Value::Null)
        .as_i64()
        .expect("dock_age_ms must be a NUMBER — a ship with no summary still has a dock time");
    assert!(
        (0..60_000).contains(&age),
        "a just-docked ship reads a small dock age, got {age}ms"
    );
}

#[tokio::test]
async fn the_dock_clock_advances_so_silence_becomes_visible() {
    let endpoint = spawn_silent_ship().await;
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(
        FleetManager::new(dir.path().into(), "flag-console-test".into())
            .with_poll_interval(Duration::from_millis(200)),
    );
    mgr.dock(req(&endpoint)).await.expect("the ship docks");

    let first = card_of(&mgr)
        .get("dock_age_ms")
        .and_then(Value::as_i64)
        .expect("dock_age_ms present");
    tokio::time::sleep(Duration::from_millis(1200)).await;
    let later = card_of(&mgr)
        .get("dock_age_ms")
        .and_then(Value::as_i64)
        .expect("dock_age_ms present");

    assert!(
        later > first,
        "the dock clock must ADVANCE — otherwise 'docked 30s ago' and 'docked 6h ago and \
         never spoke' stay indistinguishable ({first}ms then {later}ms)"
    );
}
