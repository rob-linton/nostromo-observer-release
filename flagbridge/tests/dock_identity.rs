//! The console's identity has to outlive its own process, or the durable dock store is
//! useless from the SECOND restart onwards.
//!
//! A ship binds a Docking Code to the first `client_id` that presents it and refuses every
//! other one thereafter — `broker/src/pairing.rs`: `Some(_) => Err(ConsumeError::BoundElsewhere)`.
//! The console used to mint a fresh `flag-console-<random>` on every start (the live
//! console's env sets no `FLAGBRIDGE_CLIENT_ID` — checked on the box, 2026-09-06), so:
//!
//!   restart 1 — no `peers.json` yet, operator re-docks, a random id binds, store written
//!   restart 2 — the store restores perfectly, replays the dock under ANOTHER random id,
//!               and the ship refuses it. The dock is lost anyway.
//!
//! Which would have made the whole "docking credentials survive a restart" change look
//! like it worked once and then quietly stopped. Two things prevent it, and both are
//! tested here: the console's identity is persisted, AND each dock record remembers the id
//! its credential is actually bound to, so a replay is exact even if the console's own
//! identity ever changes.
//!
//! The fake ship here ENFORCES the binding, as a real broker does. A fixture that ignores
//! `client_id` would pass whatever the console did, which is why this file exists.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{DockRequest, FlagbridgeConfig, FleetManager};

const IID: &str = "iid-RIPLEY-01";

#[derive(Clone)]
struct ShipCfg {
    /// The client_id this ship's Docking Code is bound to, once something has claimed it.
    bound_to: Arc<Mutex<Option<String>>>,
    /// `/pair` attempts refused because a DIFFERENT client_id presented the credential.
    refused_bound_elsewhere: Arc<AtomicUsize>,
    accepted: Arc<AtomicUsize>,
}

fn roster_frame() -> String {
    json!({
        "t": "roster", "broker": "online",
        "identity": {
            "instance_id": IID, "login": "operator2", "hostname": "reviewnode",
            "callsign": "RIPLEY"
        },
        "panes": [ { "id": "p-xo", "label": "xo", "role": "controller", "ready": true } ]
    })
    .to_string()
}

async fn ship_ws(State(_cfg): State<ShipCfg>, up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        let _ = socket.send(Message::Text(roster_frame())).await;
        while socket.recv().await.is_some() {}
    })
}

/// `/pair`, with the broker's real binding rule.
async fn ship_pair(State(cfg): State<ShipCfg>, body: Json<Value>) -> Response {
    let who = body
        .0
        .get("client_id")
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    let mut bound = cfg.bound_to.lock().unwrap();
    match bound.as_deref() {
        // First use binds the code to whoever presented it.
        None => *bound = Some(who.clone()),
        // An idempotent re-pair by the SAME id is fine…
        Some(b) if b == who => {}
        // …anything else is refused, exactly as the broker does.
        Some(_) => {
            cfg.refused_bound_elsewhere.fetch_add(1, Ordering::SeqCst);
            return (StatusCode::FORBIDDEN, "cred-bound-elsewhere").into_response();
        }
    }
    cfg.accepted.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true, "client_id": who, "scope": "control", "first_bind": true,
        "identity": {
            "instance_id": IID, "login": "operator2", "hostname": "reviewnode",
            "callsign": "RIPLEY"
        },
        "expires_at": 1_893_456_000_000i64
    }))
    .into_response()
}

async fn ship_identity() -> Json<Value> {
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": IID, "login": "operator2",
        "hostname": "reviewnode", "callsign": "RIPLEY"
    }))
}

struct Ship {
    endpoint: String,
    cfg: ShipCfg,
}

async fn spawn_ship() -> Ship {
    let cfg = ShipCfg {
        bound_to: Arc::new(Mutex::new(None)),
        refused_bound_elsewhere: Arc::new(AtomicUsize::new(0)),
        accepted: Arc::new(AtomicUsize::new(0)),
    };
    let router = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws))
        .with_state(cfg.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    Ship { endpoint, cfg }
}

fn manager(dir: &std::path::Path, client_id: &str) -> Arc<FleetManager> {
    Arc::new(
        FleetManager::new(dir.into(), client_id.into())
            .with_poll_interval(Duration::from_millis(200)),
    )
}

fn req(endpoint: &str) -> DockRequest {
    DockRequest {
        endpoint: endpoint.to_string(),
        cred_hex: "deadbeef".into(),
        pin: None,
        nickname: Some("RIPLEY".into()),
        client_label: Some("test".into()),
        client_id: None,
    }
}

async fn wait_until<F: FnMut() -> bool>(mut cond: F, secs: u64) -> bool {
    for _ in 0..(secs * 40) {
        if cond() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    false
}

#[tokio::test]
async fn a_restored_dock_is_replayed_under_the_client_id_the_ship_bound() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;

    // ---- first console process: identity "console-A" ----
    let a = manager(dir.path(), "console-A");
    assert_eq!(a.dock(req(&ship.endpoint)).await.expect("dock"), IID);
    assert_eq!(
        ship.cfg.bound_to.lock().unwrap().as_deref(),
        Some("console-A"),
        "the ship bound the credential to the console that presented it"
    );
    let stored: Value =
        serde_json::from_slice(&std::fs::read(dir.path().join("peers.json")).unwrap()).unwrap();
    assert_eq!(
        stored["peers"][0]["client_id"], "console-A",
        "the dock record remembers the id it bound with: {stored}"
    );
    drop(a);

    // ---- restart, with a DIFFERENT console identity ----
    // (what happened in production every single time: a fresh random id per process)
    let b = manager(dir.path(), "console-B");
    assert_eq!(b.restore_peers(), 1);
    assert!(
        wait_until(|| b.ship_count() == 1, 10).await,
        "the restored dock must succeed — it is replayed under console-A, the id the ship \
         bound, not under this process's own identity"
    );
    assert_eq!(
        ship.cfg.refused_bound_elsewhere.load(Ordering::SeqCst),
        0,
        "and the ship never had to refuse it"
    );

    // NON-VACUITY: the ship really does enforce the binding, so the pass above is not the
    // fixture being permissive. A dock under this console's own identity is refused.
    let direct = b.dock(req(&ship.endpoint)).await;
    assert!(
        direct.is_err(),
        "the fixture must reject a foreign client_id, or this test proves nothing"
    );
    assert!(
        ship.cfg.refused_bound_elsewhere.load(Ordering::SeqCst) >= 1,
        "the refusal really came from the binding rule"
    );
    let err = direct.unwrap_err();
    assert!(
        err.contains("bound-elsewhere") || err.contains("403"),
        "and it is the binding refusal, not some other failure: {err}"
    );
}

#[tokio::test]
async fn a_legacy_record_without_a_bound_id_still_docks_when_the_identity_is_stable() {
    // Records written before the `client_id` field existed carry `None`. They replay under
    // the console's own identity — which is only correct BECAUSE that identity is now
    // durable. This is the upgrade path for the very first deploy's records.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;

    let a = manager(dir.path(), "console-stable");
    assert_eq!(a.dock(req(&ship.endpoint)).await.expect("dock"), IID);
    drop(a);

    // Rewrite the record as a legacy one (no bound id).
    let path = dir.path().join("peers.json");
    let mut stored: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    stored["peers"][0]["client_id"] = Value::Null;
    std::fs::write(&path, serde_json::to_vec_pretty(&stored).unwrap()).unwrap();

    // Same console identity as before (what persistence guarantees) → still docks.
    let b = manager(dir.path(), "console-stable");
    assert_eq!(b.restore_peers(), 1);
    assert!(
        wait_until(|| b.ship_count() == 1, 10).await,
        "a legacy record restores when the console's identity is unchanged"
    );
    assert_eq!(ship.cfg.refused_bound_elsewhere.load(Ordering::SeqCst), 0);
}

#[test]
fn the_console_identity_is_generated_once_and_reused_for_ever() {
    // This is the property that makes the legacy path above safe, and without which the
    // durable dock store restores a set of records the ship will refuse.
    //
    // `from_env` reads process-global environment, so this lives in its own test binary
    // where nothing else can race it.
    let dir = tempfile::tempdir().unwrap();
    std::env::set_var("NOSTROMO_REVIEW_FLAGBRIDGE_DIR", dir.path());
    std::env::remove_var("FLAGBRIDGE_CLIENT_ID");

    let first = FlagbridgeConfig::from_env().client_id;
    assert!(
        first.starts_with("flag-console-"),
        "generated on first start: {first}"
    );
    let id_file = dir.path().join("client-id");
    assert!(id_file.exists(), "and written down");
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&id_file).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600);
    }

    // …a restart reads it back rather than minting a new one.
    let second = FlagbridgeConfig::from_env().client_id;
    assert_eq!(
        first, second,
        "the console keeps the identity every docked ship has bound its credential to"
    );

    // An explicit env var still wins, for an operator who wants to pin it.
    std::env::set_var("FLAGBRIDGE_CLIENT_ID", "flag-console-pinned");
    assert_eq!(
        FlagbridgeConfig::from_env().client_id,
        "flag-console-pinned"
    );
    std::env::remove_var("FLAGBRIDGE_CLIENT_ID");
    std::env::remove_var("NOSTROMO_REVIEW_FLAGBRIDGE_DIR");
}
